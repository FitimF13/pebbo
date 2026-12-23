"""Everyday answers end after two sentences. Requests for more, safety and tools do not."""

import asyncio
from typing import Any

import pytest
from pipecat.frames.frames import (
    Frame,
    InterruptionFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
    TTSSpeakFrame,
)
from pipecat.processors.frame_processor import FrameDirection

from pebbo.voice.brevity import (
    ShortAnswer,
    ShortAnswerFilter,
    needs_full_answer,
    shorten,
    split_sentences,
)
from pebbo.voice.honesty import HonestSpeech

LONG = "Heute wird es richtig schön. Nimm eine Jacke mit. Ich mag ja Sonne. Und du so?"
SHORT = "Heute wird es richtig schön. Nimm eine Jacke mit."


def asks(text: str) -> list[dict[str, Any]]:
    return [{"role": "user", "content": text}]


def streamed(text: str, size: int, *, full: bool = False) -> str:
    short = ShortAnswer()
    short.start(full=full)
    pieces = [short.feed(text[i : i + size]) for i in range(0, len(text), size)]
    return ("".join(pieces) + short.flush()).strip()


@pytest.mark.parametrize("size", [1, 4, 1000])
def test_an_everyday_answer_ends_after_two_sentences(size: int) -> None:
    assert streamed(LONG, size) == SHORT
    assert streamed(LONG, size, full=True) == LONG
    # An opening word is not a sentence, and dates and abbreviations do not end one.
    assert streamed(f"Hoi! Klar, gern! {LONG}", size) == f"Hoi! Klar, gern! {SHORT}"
    dates = "Am 3. Januar kommt Dr. Meier vorbei. Das ist z. B. ein Montag."
    assert streamed(f"{dates} Freust du dich darauf?", size) == dates


@pytest.mark.parametrize("size", [1, 4, 1000])
def test_a_warning_is_never_cut(size: int) -> None:
    late = "Das putzt beides gut. Nimm davon wenig. Misch es nie. Sonst entsteht giftiges Gas! Lüfte sofort."
    assert streamed(late, size) == late
    early = "Ruf sofort die 144 an. Bleib bei der Person. Leg sie auf die Seite. Halt sie warm."
    assert streamed(early, size) == early
    guest = "Ich mag Gäste sehr gern. Sie bringen Kuchen mit. Einen Gast brauche ich immer."
    assert streamed(guest, size) == "Ich mag Gäste sehr gern. Sie bringen Kuchen mit."


def test_the_offer_of_a_morning_overview_is_kept() -> None:
    offered = f"{SHORT} Magst du einen Überblick über den Tag?"
    assert shorten(offered, asks("Guten Morgen Pebbo")) == offered


@pytest.mark.parametrize(
    "text",
    [
        "Erklär mir ausführlich, wie ein Regenbogen entsteht.",
        "Erzähl mir eine kurze Geschichte.",
        "Hast du ein Rezept für Rösti?",
        "Was weisst du über mich?",
        "Welche Lichter sind noch an?",
        "Und weiter?",
        "Es riecht nach Gas in der Küche!",
        "Ich habe mich verbrannt, sag es in einem Satz.",
    ],
)
def test_requests_for_more_and_safety_get_the_full_answer(text: str) -> None:
    assert needs_full_answer(asks(text))
    assert shorten(LONG, asks(text)) == LONG


@pytest.mark.parametrize(
    "text",
    [
        "Wie wird das Wetter heute?",
        "Ich brauche eine Pause.",
        "Erklär mir das in einem Satz.",
        "Ja gern",
        "Danke!",
    ],
)
def test_everything_else_gets_a_short_answer(text: str) -> None:
    assert shorten(LONG, asks(text)) == SHORT


def test_agreeing_to_an_offer_asks_for_more() -> None:
    offer = {"role": "assistant", "content": "Das ist Physik. Soll ich es dir genauer erklären?"}
    assert needs_full_answer([offer, *asks("Ja, bitte!")])
    assert not needs_full_answer([offer, *asks("Nein danke")])
    other = {"role": "assistant", "content": "Ich erzähl gern. Hast du Hunger?"}
    assert not needs_full_answer([other, *asks("Ja, bitte!")])
    assert not needs_full_answer([])


def test_sentences_are_split_without_cutting_dates() -> None:
    assert split_sentences("Am 3. Januar fahren wir. Kommst du mit? Ja") == [
        "Am 3. Januar fahren wir.",
        "Kommst du mit?",
        "Ja",
    ]
    assert split_sentences("") == []


class Speech:
    """Runs streamed answers through the filter as the pipeline does."""

    def __init__(self) -> None:
        self.messages = asks("Wie wird das Wetter?")
        self.honest = HonestSpeech()
        self.filter = ShortAnswerFilter(lambda: self.messages, self.honest.filter)
        self.frames: list[Frame] = []

        async def push(frame: Frame, _direction: FrameDirection = FrameDirection.DOWNSTREAM) -> None:
            self.frames.append(frame)

        self.filter.push_frame = push  # type: ignore[method-assign,assignment]

    def run(self, *frames: Frame) -> str:
        self.frames.clear()

        async def process() -> None:
            for frame in frames:
                await self.filter.process_frame(frame, FrameDirection.DOWNSTREAM)

        asyncio.run(process())
        return "".join(f.text for f in self.frames if isinstance(f, LLMTextFrame)).strip()


def answer(text: str) -> list[Frame]:
    words = [LLMTextFrame(f"{word} ") for word in text.split()]
    return [LLMFullResponseStartFrame(), *words, LLMFullResponseEndFrame()]


def test_the_spoken_answer_is_short_and_tools_speak_in_full() -> None:
    speech = Speech()
    read_back = "Du hast drei Termine. Um neun Zahnarzt. Um elf Training. Um drei Kaffee mit Leon."
    assert speech.run(*answer(LONG), TTSSpeakFrame(read_back)) == SHORT
    assert isinstance(speech.frames[-1], TTSSpeakFrame) and speech.frames[-1].text == read_back
    assert isinstance(speech.frames[-2], LLMFullResponseEndFrame)

    speech.messages = asks("Erklär mir das Wetter.")
    assert speech.run(*answer(LONG)) == LONG
    speech.messages = asks("Und morgen?")
    assert speech.run(*answer(LONG)) == SHORT

    # A warning in the very last words comes before the end of the answer.
    late = f"{SHORT} Bei Sturm besteht Gefahr"
    assert speech.run(*answer(late)[:-2], LLMTextFrame("Gefahr"), LLMFullResponseEndFrame()) == late
    assert isinstance(speech.frames[-1], LLMFullResponseEndFrame)


def test_a_sentence_that_is_not_spoken_does_not_count() -> None:
    speech = Speech()
    claimed = f"Ich habe mir das gemerkt. {LONG}"
    assert speech.run(*answer(claimed)) == f"Ich habe mir das gemerkt. {SHORT}"


def test_an_interruption_starts_over() -> None:
    speech = Speech()
    speech.run(*answer(LONG)[:-1], InterruptionFrame())
    assert speech.run(*answer(LONG)) == SHORT
