"""After a conversation: what the person said, in their own words (decision 101).

A summary written by the language model could repeat Pebbo's own mistakes, or invent new
ones, and bring them back in every later conversation. So a summary quotes the person
instead: at most two of their statements. Pebbo's answers are never quoted, no model is
involved, and only turns in which the person's own voice was recognised count.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from loguru import logger

from pebbo.languages import DEFAULT, Phrase, within
from pebbo.store import QUOTED_SUMMARY, Edit, Memory, Person, Store
from pebbo.voice.brevity import split_sentences
from pebbo.voice.forgetting import gives_up_quotes, is_everyday_request, is_outdated
from pebbo.voice.wake import GREETINGS, KNOWN_SPELLINGS

# Words that make a sentence small talk only, not worth a summary.
_SMALL_TALK = frozenset([
    "hey", "hallo", "hi", "hoi", "pebbo", "pebo", "danke", "merci", "tschüss", "tschüs", "ciao", "bye",
    "gute", "nacht", "ja", "nein", "ok", "okay", "mhm", "genau", "gut", "super", "cool", "bis", "bald",
    "später", "morgen", "wie", "geht", "s", "es", "dir", "heute", "und", "selbst", "auch", "mir",
    "bitte", "hello", "thanks", "thank", "you", "good", "night", "morning", "yes", "no", "how", "are", "is",
    "it", "going", "today", "and", "see", "later", "please", "fine",
])  # fmt: skip
# "Nein danke" declines an offer and takes nothing back.
_DECLINE = frozenset([
    "nein", "nee", "nö", "danke", "bitte", "merci", "pebbo", "schon", "gut", "no", "nope", "thanks",
    "thank", "you",
])  # fmt: skip
_CORRECTION = re.compile(
    r"^\W*(?:(?:ach|oh|äh|ähm|also|und|aber|halt|moment|okay|ok|ja|um|uh|well|and|but|wait|sorry)\W+)*"
    r"(?:nein|nee|nö|doch|falsch|quatsch|sondern"
    r"|nicht|(?:das\s+)?stimmt\s+(?:so\s+)?nicht|korrektur|ich\s+mein(?:e|te)"
    r"|no|nope|wrong|correction|actually|i\s+meant?|(?:that|it)(?:['’]s|\s+is)\s+(?:not\s+(?:right|true)|wrong))\b"
    r"|\bmich\s+(?:geirrt|vertan|versprochen)\b|\bich\s+korrigier|\bi\s+was\s+(?:wrong|mistaken)\b",
    re.IGNORECASE,
)
_QUOTE = re.compile(r"«([^»]*)»")
_WORD = re.compile(r"\w+")
_SAID = Phrase("{name} sagte: {quotes}", "{name} said: {quotes}")
_MIN_STATEMENT_WORDS = 3
_MIN_QUESTION_WORDS = 4
_MAX_STATEMENTS = 2
_MAX_CHARS = 400


@dataclass
class _Statement:
    """Something the person said, with the corrections that followed it."""

    turns: list[str]
    # A question, or a request such as "Lösch die Erinnerung". It says less about the person.
    minor: bool


def _content_words(text: str) -> int:
    return sum(word not in _SMALL_TALK for word in _WORD.findall(text.lower()))


def _without_wake_phrase(text: str) -> str:
    """The sentence without a leading "Hey Pebbo"."""
    tokens = text.split()
    words = [token.lower().strip(".,!?") for token in tokens[:2]]
    start = 1 if words and words[0] in GREETINGS else 0
    if len(words) <= start or words[start] not in KNOWN_SPELLINGS:
        return " ".join(tokens)
    rest = " ".join(tokens[start + 1 :])
    return rest[:1].upper() + rest[1:]


def withdraw_if_asked(store: Store, person: Person | None, text: str) -> None:
    """Stop using quotes from earlier conversations when the person asks to forget something.

    Which of them is meant is not guessed from the words. All of the person's quotes stay in
    the database, but none reaches the language model again.
    """
    if person is not None and gives_up_quotes(text):
        try:
            store.withdraw_summaries(person.id, epoch=person.voice_epoch)
        except LookupError:
            return  # The request no longer belongs to whoever has this number.


def quotes_of(store: Store, person_id: int) -> list[Memory]:
    """The summaries of a person's conversations that are in use."""
    return store.memories(person_id, kind="summary", source=QUOTED_SUMMARY, limit=1000)


def withdraw_outdated(
    store: Store,
    person_id: int,
    old: str,
    new: str,
    *,
    among: Sequence[Memory] | None = None,
    epoch: int | None = None,
) -> None:
    """Stop using the quotes that repeat a fact as it was before a correction. The others stay in use.

    With ``among`` only those are looked at. With ``epoch``, raises ``LookupError`` if this number's
    voice was deleted since.
    """
    quotes = quotes_of(store, person_id) if among is None else among
    outdated = [quote for quote in quotes if is_outdated(_quoted(quote.text), old, new)]
    if outdated:
        store.withdraw_summaries(person_id, outdated, epoch=epoch)


def edit_fact(store: Store, fact: Memory, text: str, *, origin: str = "", pairing: str = "") -> None:
    """Change a fact as it was shown on a screen, for the control centre and the phone alike.

    An old quote must not bring back what was just corrected. Raises like ``Store.update_memory``.
    """

    def outdated(summary: str) -> bool:
        return is_outdated(_quoted(summary), fact.text, text)

    store.update_memory(fact.id, text, seen=fact, outdated=outdated, origin=origin, pairing=pairing)


def outdated_messages(messages: Sequence[Any], edits: Sequence[Edit]) -> set[int]:
    """The ``id()`` of the messages that repeat a fact as it was before an edit.

    A question goes with its answer. Without one of them the other would say something else.
    """
    found: set[int] = set()
    exchange: list[dict[str, Any]] = []
    for message in [*(m for m in messages if isinstance(m, dict)), {"role": "user"}]:
        if message.get("role") == "user":
            said = [str(m.get("content") or "") for m in exchange if m.get("role") in ("user", "assistant")]
            if any(is_outdated(text, edit.old, edit.new) for text in said for edit in edits):
                found |= {id(m) for m in exchange}
            exchange = []
        exchange.append(message)
    return found


def _quoted(summary: str) -> str:
    """Only the person's words in a summary, without "Sara sagte"."""
    return " ".join(_QUOTE.findall(summary)) or summary


def _corrects(text: str) -> bool:
    """Whether a sentence may take something back. "Nein, mach das Licht aus" only asks for the light."""
    if not _CORRECTION.search(text) or set(_WORD.findall(text.lower())) <= _DECLINE:
        return False
    return not is_everyday_request(text)


def _statements(messages: Sequence[dict[str, Any]]) -> list[_Statement]:
    """What the person surely said and did not take back, as far as the code can tell.

    In doubt the statements so far are given up. After Pebbo has answered, "Nein, am
    Samstag" may correct the person's own statement or Pebbo's answer, so it is not quoted
    either. A turn whose speaker is not certain may still be the person correcting themselves.
    """
    statements: list[_Statement] = []
    answered = False
    for message in messages:
        content = message.get("content")
        if not isinstance(content, str) or message.get("role") not in ("user", "assistant"):
            continue
        if message["role"] == "assistant":
            answered = True
            continue
        text = _without_wake_phrase(content)
        confirmed, after_answer, answered = message.get("confirmed") is True, answered, False
        if message.get("forgets") or gives_up_quotes(text):
            statements = []
            continue
        if _corrects(text):
            if confirmed and statements and not after_answer:
                statements[-1].turns.append(text)
                statements[-1].minor = False
                statements = [*_still_true(statements[:-1], message), statements[-1]]
            else:
                statements = []
            continue
        statements = _still_true(statements, message)
        question = text.endswith("?")
        enough = _content_words(text) >= (_MIN_QUESTION_WORDS if question else _MIN_STATEMENT_WORDS)
        if confirmed and enough:
            statements.append(_Statement([text], question or is_everyday_request(text)))
    return statements


def _still_true(statements: list[_Statement], message: dict[str, Any]) -> list[_Statement]:
    """The statements that a fact corrected in this turn does not contradict."""
    corrected: Sequence[tuple[str, str]] = message.get("corrected") or ()
    return [s for s in statements if not any(is_outdated(" ".join(s.turns), *facts) for facts in corrected)]


def _fit(turns: list[str]) -> list[str]:
    """Drop the oldest sentences until the rest is short enough. Later ones correct earlier ones."""
    turns, cut = list(turns), False
    while turns and sum(map(len, turns)) > _MAX_CHARS:
        rest = split_sentences(turns[0])[1:]
        turns[:1] = [" ".join(rest)] if rest else []
        cut = bool(rest)
    return [f"… {turns[0]}", *turns[1:]] if cut and turns else turns


def summarize(messages: Sequence[dict[str, Any]], name: str, language: str = DEFAULT) -> str | None:
    """What the person said, quoted, or ``None`` if nothing worth keeping was said.

    ``messages`` come from ``ConversationState.with_speakers``: only turns marked as
    ``confirmed`` are quoted. Statements are preferred over questions and requests about a
    reminder or a device, and later ones over earlier ones.
    """
    statements = _statements(messages)
    told = [s for s in statements if not s.minor][-_MAX_STATEMENTS:]
    asked = [s for s in statements if s.minor][-(_MAX_STATEMENTS - len(told)) :] if len(told) < 2 else []
    chosen = [s for s in statements if any(s is kept for kept in (*told, *asked))]
    turns = _fit([turn for statement in chosen for turn in statement.turns])
    if not turns:
        return None
    said = _SAID.fill(name=name, quotes=" ".join(f"«{turn}»" for turn in turns))
    return within(said, language)


def keep_summary(store: Store, person: Person, messages: Sequence[dict[str, Any]]) -> None:
    """Keep a short summary of a conversation for the person it belongs to."""
    text = summarize(messages, person.name, store.language)
    try:
        # A request in the very last turn may not have been handled before the end.
        for message in messages:
            if message.get("role") == "user":
                withdraw_if_asked(store, person, str(message.get("content")))
        if text is None:
            return
        store.add_memory(person.id, "summary", text, source=QUOTED_SUMMARY, epoch=person.voice_epoch)
        store.prune_summaries(person.id, epoch=person.voice_epoch)
    except LookupError:
        logger.info("No conversation summary: the person or their voice was removed")
        return
    except Exception:  # The next conversation starts either way.
        logger.exception("Could not store the conversation summary")
        return
    logger.info("Stored a conversation summary for person {}", person.id)
