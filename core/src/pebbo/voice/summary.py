"""After a conversation: what the person said, in their own words (decision 101).

A summary written by the language model could repeat Pebbo's own mistakes, or invent new
ones, and bring them back in every later conversation. So a summary quotes the person
instead: at most two of their statements with the corrections that followed. Pebbo's
answers are never read, and no model is involved.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from loguru import logger

from pebbo.store import QUOTED_SUMMARY, Person, Store
from pebbo.voice.brevity import split_sentences
from pebbo.voice.wake import GREETINGS, KNOWN_SPELLINGS

# Words that make a sentence small talk only, not worth a summary.
_SMALL_TALK = frozenset([
    "hey", "hallo", "hi", "hoi", "pebbo", "pebo", "danke", "merci", "tschüss", "tschüs", "ciao", "bye",
    "gute", "nacht", "ja", "nein", "ok", "okay", "mhm", "genau", "gut", "super", "cool", "bis", "bald",
    "später", "morgen", "wie", "geht", "s", "es", "dir", "heute", "und", "selbst", "auch", "mir",
    "bitte",
])  # fmt: skip
# "Nein, das stimmt nicht" usually answers Pebbo. Next to the person's own statement it would
# read as if they took it back, so only a correction that says something new is kept.
_BARE_DENIAL = _SMALL_TALK | frozenset([
    "nee", "nö", "doch", "das", "stimmt", "nicht", "falsch", "so", "war", "ist", "gar", "quatsch",
    "aber", "überhaupt", "richtig",
])  # fmt: skip
_CORRECTION = re.compile(
    r"^\W*(?:nein|nee|nö|doch|falsch|quatsch|sondern|nicht|(?:das\s+)?stimmt\s+nicht|korrektur|ich\s+mein(?:e|te))\b"
    r"|\bmich\s+(?:geirrt|vertan|versprochen)\b|\bich\s+korrigier",
    re.IGNORECASE,
)
_FORGET = re.compile(
    r"^\W*(?:bitte\s+)?(?:vergiss|vergesse|lösch\w*|streich\w*)\b(?!\s+(?:bitte\s+)?nicht\b)"
    r"|\b(?:kannst|sollst)\s+du\b.*\b(?:vergessen|löschen)\b"
    r"|\bmerk\s+dir\s+(?:das\s+)?(?:bitte\s+)?nicht\b",
    re.IGNORECASE,
)
_WORD = re.compile(r"\w+")
_MIN_STATEMENT_WORDS = 3
_MIN_QUESTION_WORDS = 4
_MAX_STATEMENTS = 2
_MAX_CHARS = 400


@dataclass
class _Statement:
    """Something the person said, with the corrections that followed it."""

    turns: list[str]
    question: bool


def _content_words(text: str, ignored: frozenset[str] = _SMALL_TALK) -> int:
    return sum(word not in ignored for word in _WORD.findall(text.lower()))


def _without_wake_phrase(text: str) -> str:
    """The sentence without a leading "Hey Pebbo"."""
    tokens = text.split()
    words = [token.lower().strip(".,!?") for token in tokens[:2]]
    start = 1 if words and words[0] in GREETINGS else 0
    if len(words) <= start or words[start] not in KNOWN_SPELLINGS:
        return " ".join(tokens)
    rest = " ".join(tokens[start + 1 :])
    return rest[:1].upper() + rest[1:]


def _forget(statements: list[_Statement], request: str) -> list[_Statement]:
    """What is left after "Vergiss das", or after "Vergiss das mit dem Kaffee"."""
    if re.search(r"\balles\b", request, re.IGNORECASE):
        return []
    # German nouns are capitalised, so they name what is meant.
    topics = {word.lower() for word in _WORD.findall(request)[1:] if word[0].isupper()}
    meant = [s for s in statements if topics & set(_WORD.findall(" ".join(s.turns).lower()))]
    return [s for s in statements if s not in (meant or statements[-1:])]


def _statements(messages: Sequence[dict[str, Any]]) -> list[_Statement]:
    statements: list[_Statement] = []
    for message in messages:
        content = message.get("content")
        if message.get("role") != "user" or not isinstance(content, str):
            continue
        text = _without_wake_phrase(content)
        if _FORGET.search(text):
            statements = _forget(statements, text)
        elif _CORRECTION.search(text) and not _content_words(text, _BARE_DENIAL):
            continue
        elif _CORRECTION.search(text) and statements:
            statements[-1].turns.append(text)
            statements[-1].question = False
        else:
            question = text.endswith("?")
            if _content_words(text) >= (_MIN_QUESTION_WORDS if question else _MIN_STATEMENT_WORDS):
                statements.append(_Statement([text], question))
    return statements


def _fit(turns: list[str]) -> list[str]:
    """Drop the oldest sentences until the rest is short enough. Later ones correct earlier ones."""
    turns, cut = list(turns), False
    while turns and sum(map(len, turns)) > _MAX_CHARS:
        rest = split_sentences(turns[0])[1:]
        turns[:1] = [" ".join(rest)] if rest else []
        cut = bool(rest)
    return [f"… {turns[0]}", *turns[1:]] if cut and turns else turns


def summarize(messages: Sequence[dict[str, Any]], name: str) -> str | None:
    """What the person said, quoted, or ``None`` if nothing worth keeping was said.

    Statements are preferred over questions and later ones over earlier ones.
    """
    statements = _statements(messages)
    told = [s for s in statements if not s.question][-_MAX_STATEMENTS:]
    asked = [s for s in statements if s.question][-(_MAX_STATEMENTS - len(told)) :] if len(told) < 2 else []
    chosen = [s for s in statements if any(s is kept for kept in (*told, *asked))]
    turns = _fit([turn for statement in chosen for turn in statement.turns])
    return f"{name} sagte: {' '.join(f'«{turn}»' for turn in turns)}" if turns else None


def keep_summary(store: Store, person: Person, messages: Sequence[dict[str, Any]]) -> None:
    """Keep a short summary of a conversation for the person it belongs to."""
    text = summarize(messages, person.name)
    if text is None:
        return
    try:
        store.add_memory(person.id, "summary", text, source=QUOTED_SUMMARY)
        store.prune_summaries(person.id)
    except Exception:  # The next conversation starts either way.
        logger.exception("Could not store the conversation summary")
        return
    logger.info("Stored a conversation summary for person {}", person.id)
