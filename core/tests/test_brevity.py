"""Closing pleasantries are dropped from long answers. Everything else is always said."""

import asyncio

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

from pebbo.voice.brevity import ShortAnswer, ShortAnswerFilter, shorten, split_sentences
from pebbo.voice.honesty import HonestSpeech

SHORT = "Heute wird es richtig schön. Nimm eine Jacke mit."
LONG = f"{SHORT} Und wie kann ich dir sonst noch helfen? Sag einfach Bescheid!"


def streamed(text: str, size: int) -> str:
    short = ShortAnswer()
    pieces = [short.feed(text[i : i + size]) for i in range(0, len(text), size)]
    return ("".join(pieces) + short.flush()).strip()


@pytest.mark.parametrize("size", [1, 4, 1000])
def test_closing_pleasantries_are_dropped_after_two_sentences(size: int) -> None:
    assert streamed(LONG, size) == SHORT
    assert streamed(f"Hoi! Klar, gern! {LONG}", size) == f"Hoi! Klar, gern! {SHORT}"
    # A short answer keeps them, and so does one in which something else follows.
    for whole in ("Hoi Sara! Wie kann ich dir helfen?", f"{LONG} Der Herd ist noch an."):
        assert streamed(whole, size) == whole


@pytest.mark.parametrize("size", [1, 4, 1000])
@pytest.mark.parametrize(
    "answer",
    [
        "Der Föhn geht schon. Trockne dir die Hände. Das Kabel ist beschädigt. Zieh den Stecker.",
        "Das putzt gut. Nimm wenig davon. Dein Kind darf nicht an den Reiniger. Stell ihn ganz nach oben.",
        "Das kannst du machen. Es dauert ungefähr zehn Minuten. Die Platte wird heiss. Fass sie nicht an",
        "Heute ist viel los. Um neun hast du Zahnarzt. Um elf ist Training. Und denk an das Paket.",
        "Guten Morgen! Du bist ja schon wach. Heute wird es sonnig. Magst du einen Überblick?",
        "Ruf die 144 an. Bleib bei der Person. Leg sie auf die Seite. Kann ich dir helfen, sie zu drehen?",
        "Es war einmal ein Roboter. Er wollte backen. Er fragte: Was gibt es Neues? Niemand wusste es.",
    ],
)
def test_nothing_else_is_ever_cut(answer: str, size: int) -> None:
    assert streamed(answer, size) == answer


def test_sentences_are_split_without_cutting_dates() -> None:
    assert split_sentences("Am 3. Januar fahren wir. Kommst du mit? Ja") == [
        "Am 3. Januar fahren wir.",
        "Kommst du mit?",
        "Ja",
    ]
    assert split_sentences("Dr. Meier kommt z. B. am Montag.") == ["Dr. Meier kommt z. B. am Montag."]
    assert shorten("") == "" and split_sentences("") == []


class Speech:
    """Runs streamed answers through the filter as the pipeline does."""

    def __init__(self) -> None:
        self.honest = HonestSpeech()
        self.filter = ShortAnswerFilter(self.honest.filter)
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

    # The last words of an answer come before its end.
    late = f"{SHORT} Sag einfach Bescheid! Der Herd ist noch an"
    assert speech.run(*answer(late)) == late
    assert isinstance(speech.frames[-1], LLMFullResponseEndFrame)


def test_a_sentence_that_is_not_spoken_does_not_count() -> None:
    speech = Speech()
    claimed = "Ich habe mir das gemerkt. Das ist jetzt notiert. Wie kann ich dir helfen?"
    assert speech.run(*answer(claimed)) == claimed  # Otherwise nothing at all would be said.


def test_an_interruption_starts_over() -> None:
    speech = Speech()
    speech.run(*answer(LONG)[:-1], InterruptionFrame())
    assert speech.run(*answer(LONG)) == SHORT
