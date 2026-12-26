"""Tools for a person's own lists, tasks and plans (decision 182).

They only ever see the entries of the person whose voice or phone asked, and only while one of them
runs: no prompt holds an entry. Which entry is meant is decided here by comparing words, never by the
model alone. If more than one fits, or the sentence does not name the one the model chose, Pebbo asks.

The registry checks right before the effect whether the person still wants it, as for reminders and
facts (decision 176): adding and ticking off can be undone and happen in doubt, changing and removing
an entry are read a second time first.

The sentences are German or English, as the Pebbo they are said at speaks.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import date
from typing import Any

from pebbo import clock
from pebbo.calendars.times import spoken_day
from pebbo.calendars.tools import parse_day
from pebbo.lists import (
    KINDS,
    MAX_NAME,
    MAX_TEXT,
    EntryChanged,
    EntryKind,
    EntryView,
    ListEntry,
    TooMany,
    entry_book,
    list_key,
    shown_name,
)
from pebbo.store import Person
from pebbo.tools.corrections import same_text
from pebbo.tools.registry import (
    TOOL_CHANGED,
    VOICE_UNSURE,
    Preview,
    Tool,
    ToolContext,
    ToolRegistry,
    ToolResult,
    flag,
    speaker,
    text_argument,
)
from pebbo.voice.forgetting import content_words, subject_words
from pebbo.voice.honesty import ENTRY_REMOVED, ENTRY_REMOVED_EN

ONLY_IN_THE_APP = "Diesen Eintrag kannst du nur in der App ändern oder entfernen."
ONLY_IN_THE_APP_EN = "You can only change or remove this entry in the app."
# A routine would say or change private things without its person being there.
NOT_IN_A_ROUTINE = (
    "Listen, Aufgaben und Pläne kann ich nur im Gespräch mit dir führen, nicht in einer Routine."
)
# How many entries Pebbo reads out at once.
_MOST_READ = 10
# "The list" names none.
_JUST_A_LIST = ("", "list", "liste", "listen")
# What people call the entries that stand on no list of their own, by their kind.
_NAMELESS: dict[EntryKind, tuple[str, ...]] = {
    "list": (),
    "task": ("aufgabe", "aufgaben", "task", "to do", "todo"),
    "plan": ("plan", "pläne"),
}
_WORD = re.compile(r"[\w'’]+|[^\s\w«»\"„“”‚‘-]")
_LIST_WORD = re.compile(r"\w+liste|(?:check|shopping|todo|wish)list", re.IGNORECASE)
# Words before "list" that say what to do or which one, and do not belong to its name.
_NOT_A_NAME = re.compile(
    r"ab|änder\w*|ganze\w*|gleiche\w*|hak\w*|diese\w*|change|cross|entire|finish\w*|mark|off|put|same|tick|whole",
    re.IGNORECASE,
)
_CALLED = ("called", "named", "namens")
# "Von der Party" may mean a list the person does not have. Only the word for a list would say so.
_SAYS_WHERE = re.compile(
    r"\b(?:(?:von|aus|auf|off|from|on)\s+(?:der|dem|den|the|my|meine[rmn]?)|vom)\s+(?!list)\w", re.IGNORECASE
)
# "Die erledigte Milch" tells two entries apart. "Die Milch ist erledigt, weg damit" does not.
_SAYS_OPEN = re.compile(
    r"\b(?:offene|unerledigte|nicht (?:erledigte|abgehakte))[nrsm]?\b"
    r"|\b(?:the|my|that) (?:still )?(?:open|unfinished)\b"
)
_SAYS_DONE = re.compile(
    r"(?<!nicht )\b(?:erledigte|abgehakte)[nrsm]?\b"
    r"|\b(?:the|my|that) (?:already )?(?:done|finished|completed|ticked[ -]off|crossed[ -]out)\b"
)

_SENTENCES: dict[str, dict[str, str]] = {
    "de": {
        "added": "Notiert {where}: {entries}.",
        "known": "Das steht schon {where}: {entries}.",
        "which list": "Auf welche Liste soll das?",
        "which entry": "Welchen Eintrag meinst du? Nenn ihn bitte so, wie er da steht.",
        "several": "Da passen mehrere: {entries}. Welchen meinst du?",
        "is done": "{entry}, schon erledigt",
        "is open": "{entry}, noch offen",
        "not there": "{where} finde ich diesen Eintrag nicht. Welchen meinst du?",
        "list meant": "Welche Liste meinst du?",
        "missing": "Dazu finde ich bei dir keinen Eintrag.",
        "new text": "Wie soll der Eintrag neu heissen?",
        "past": "Dieser Tag liegt in der Vergangenheit.",
        "no day": "Den Tag habe ich nicht verstanden.",
        "too long": "Das ist zu lang für einen Eintrag.",
        "too many": "Bei dir stehen schon zu viele Einträge. Entferne zuerst einige in der App.",
        "done": "Erledigt: {entry}.",
        "open": "Wieder offen: {entry}.",
        "changed": "Eintrag geändert: {old} heisst jetzt {new}.",
        "changed day": "Eintrag geändert: {new}.",
        "removed": f"{ENTRY_REMOVED} {{entry}}.",
        "nothing open": "Da steht bei dir nichts Offenes.",
        "no list": "Eine Liste {name} finde ich bei dir nicht.",
        "more": "Und {count} weitere. Alle stehen in der App.",
        "by": "{text}, fällig {day}",
        "on list": "auf der Liste {name}",
        "on plan": "im Plan {name}",
        "on plans": "bei deinen Plänen",
        "on tasks": "bei deinen Aufgaben",
        "list": "Liste {name}",
        "plan": "Plan {name}",
        "plans": "Deine Pläne",
        "tasks": "Deine Aufgaben",
        "and": "und",
    },
    "en": {
        "added": "Noted {where}: {entries}.",
        "known": "That is already {where}: {entries}.",
        "which list": "Which list should that go on?",
        "which entry": "Which entry do you mean? Please name it the way it is written there.",
        "several": "Several fit: {entries}. Which one do you mean?",
        "is done": "{entry}, already done",
        "is open": "{entry}, still open",
        "not there": "{where} I can't find that entry. Which one do you mean?",
        "list meant": "Which list do you mean?",
        "missing": "I can't find an entry of yours like that.",
        "new text": "What should the entry say now?",
        "past": "That day is in the past.",
        "no day": "I did not understand the day.",
        "too long": "That is too long for one entry.",
        "too many": "You already have too many entries. Please remove some in the app first.",
        "done": "Done: {entry}.",
        "open": "Open again: {entry}.",
        "changed": "Entry changed: {old} is now {new}.",
        "changed day": "Entry changed: {new}.",
        "removed": f"{ENTRY_REMOVED_EN} {{entry}}.",
        "nothing open": "You have nothing open there.",
        "no list": "I can't find a list of yours called {name}.",
        "more": "And {count} more. They are all in the app.",
        "by": "{text}, due {day}",
        "on list": "on the list {name}",
        "on plan": "in the plan {name}",
        "on plans": "with your plans",
        "on tasks": "with your tasks",
        "list": "List {name}",
        "plan": "Plan {name}",
        "plans": "Your plans",
        "tasks": "Your tasks",
        "and": "and",
    },
}


def _text(context: ToolContext, key: str, **values: Any) -> str:
    return _SENTENCES.get(context.language, _SENTENCES["de"])[key].format(**values)


def _no(context: ToolContext, key: str, outcome: str, **values: Any) -> ToolResult:
    return ToolResult(_text(context, key, **values), ok=False, outcome=outcome)


def _day(context: ToolContext, day: date) -> str:
    today = clock.now().date()
    if context.language != "en":
        year = f" {day.year}" if day.year != today.year and (day - today).days > 2 else ""
        return spoken_day(day) + year
    near = {0: "today", 1: "tomorrow"}.get((day - today).days)
    year = f", {day.year}" if day.year != today.year else ""
    # Not strftime, which speaks the language of the computer.
    return near or f"on {clock.WEEKDAYS_EN[day.weekday()]}, {clock.MONTHS_EN[day.month - 1]} {day.day}{year}"


def _spoken(context: ToolContext, entry: ListEntry) -> str:
    return (
        _text(context, "by", text=entry.text, day=_day(context, entry.due_on)) if entry.due_on else entry.text
    )


def _listed(context: ToolContext, texts: Sequence[str]) -> str:
    """Told apart by a semicolon where an entry has a comma of its own."""
    comma = "; " if any("," in text for text in texts) else ", "
    if len(texts) < 2:
        return "".join(texts)
    return f"{comma.join(texts[:-1])}{';' if comma == '; ' else ''} {_text(context, 'and')} {texts[-1]}"


def _where(context: ToolContext, kind: EntryKind, name: str) -> str:
    key = {"list": "on list", "task": "on tasks", "plan": "on plans"}[kind]
    if name and kind != "list":
        key = "on plan" if kind == "plan" else "on list"
    return _text(context, key, name=f"«{name}»")


def _placed(context: ToolContext, entry: ListEntry, text: str, *, always: bool = False) -> str:
    """The text with where it stands, if the person has more than one list or may have meant another
    one. Without brackets: they are not spoken."""
    places = {(e.kind if not e.list_name else "", e.list_name) for e in _bound(context)}
    said = _without(context.utterance, [entry.text])
    elsewhere = _SAYS_WHERE.search(said) and not _named_lists(
        said, {_key(name) for _, name in places if name}
    )
    if len(places) < 2 and not elsewhere and not always:
        return text
    comma = "," if entry.due_on is not None and text == _spoken(context, entry) else ""
    return f"{text}{comma} {_where(context, entry.kind, entry.list_name)}"


def _bound(context: ToolContext) -> tuple[ListEntry, ...]:
    seen: EntryView | None = context.entries
    return seen.entries if seen is not None else ()


def _heading(context: ToolContext, kind: EntryKind, name: str) -> str:
    if name:
        return _text(context, "plan" if kind == "plan" else "list", name=f"«{name}»")
    return _text(context, {"list": "tasks", "task": "tasks", "plan": "plans"}[kind])


def _kind(arguments: dict[str, Any]) -> EntryKind | None:
    value = text_argument(arguments, "kind").lower()
    return next((kind for kind in KINDS if kind == value), None)


def _source(context: ToolContext) -> str:
    return "app" if context.origin.startswith("phone:") else "voice"


def _refused(context: ToolContext) -> ToolResult | None:
    """What the registry does not check itself: a list belongs into a conversation with its person."""
    if context.unsure:
        return ToolResult(VOICE_UNSURE, ok=False, outcome="denied")
    if context.origin.startswith("routine:"):
        return ToolResult(NOT_IN_A_ROUTINE, ok=False, outcome="unavailable")
    return None


def _due(context: ToolContext, arguments: dict[str, Any]) -> date | ToolResult | None:
    value = text_argument(arguments, "due")
    if not value:
        return None
    try:
        day = parse_day(value)
    except ValueError:
        return _no(context, "no day", "invalid")
    return day if day >= clock.now().date() else _no(context, "past", "invalid")


async def add_entry(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    person = speaker(context)
    if (refused := _refused(context)) is not None:
        return refused
    given = arguments.get("entries")
    texts = (
        [str(text) for text in given if text]
        if isinstance(given, list)
        else [text_argument(arguments, "entries")]
    )
    texts = [" ".join(text.split()).rstrip(".") for text in texts]
    texts = [text[:1].upper() + text[1:] for text in texts if text]
    if not texts:
        return ToolResult(ok=False, outcome="empty")
    name = shown_name(text_argument(arguments, "list"))
    kind = _kind(arguments) or ("list" if name else "task")
    if any(len(text) > MAX_TEXT for text in texts) or len(name) > MAX_NAME:
        return _no(context, "too long", "invalid")
    due = _due(context, arguments)
    if isinstance(due, ToolResult):
        return due
    book = entry_book(context.store)
    if kind == "list" and list_key(name) in _JUST_A_LIST:
        # "Auf die Liste" is clear only if there is a single one.
        names = {list_key(e.list_name): e.list_name for e in book.entries(person.id) if e.kind == "list"}
        if len(names) != 1:
            return _no(context, "which list", "ambiguous")
        name = next(iter(names.values()))
    try:
        added, known = book.add(
            person,
            kind,
            name,
            texts,
            due,
            source=_source(context),
            origin=context.origin,
            pairing=context.pairing,
        )
    except TooMany:
        return _no(context, "too many", "full")
    except LookupError:
        return ToolResult(ok=False, outcome="revoked")
    where = _where(context, (added or known)[0].kind, (added or known)[0].list_name)
    says = [
        _text(context, key, where=where, entries=_listed(context, [_spoken(context, e) for e in some]))
        for key, some in (("added", added), ("known", known))
        if some
    ]
    return ToolResult(" ".join(says), outcome="added" if added else "known")


async def show_entries(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    person = speaker(context)
    if (refused := _refused(context)) is not None:
        return refused
    name, kind = shown_name(text_argument(arguments, "list")), _kind(arguments)
    entries = entry_book(context.store).entries(person.id)
    if list_key(name) not in _JUST_A_LIST:
        entries = [e for e in entries if e.list_name and list_key(e.list_name) == list_key(name)]
        if not entries:
            return ToolResult(_text(context, "no list", name=f"«{name}»"), outcome="listed")
    elif kind is not None:
        entries = [e for e in entries if e.kind == kind]
    entries = [e for e in entries if not e.done]
    if not entries:
        return ToolResult(_text(context, "nothing open"), outcome="listed")
    # By list, in the order in which the lists began.
    groups: dict[tuple[EntryKind, str], list[ListEntry]] = {}
    for entry in entries:
        groups.setdefault((entry.kind, entry.list_name), []).append(entry)
    says, left = [], _MOST_READ
    for (kind_, name_), some in groups.items():
        if left:
            read = [_spoken(context, entry) for entry in some[:left]]
            says.append(f"{_heading(context, kind_, name_)}: {_listed(context, read)}.")
            left -= len(read)
    if len(entries) > _MOST_READ:
        says.append(_text(context, "more", count=len(entries) - _MOST_READ))
    return ToolResult(" ".join(says), outcome="listed")


def _prepare(context: ToolContext) -> None:
    # A conversation bound them before it waited for anything. Direct registry calls start here.
    if context.entries is None and not context.unsure:
        context.entries = entry_book(context.store).view(speaker(context))


def _phrase(text: str) -> re.Pattern[str]:
    return re.compile(rf"(?<!\w){re.escape(' '.join(text.casefold().split()).rstrip('.'))}(?!\w)")


def _key(name: str) -> str:
    """Like :func:`list_key`, also for a name with a hyphen or in quotes: "Party-Liste", "«Party»"."""
    return list_key(" ".join(_WORD.findall(name)))


def _stands_on(entry: ListEntry, key: str) -> bool:
    if entry.list_name and _key(entry.list_name) == key:
        return True
    return key in _NAMELESS["task" if entry.kind == "list" and not entry.list_name else entry.kind]


def _without(sentence: str, texts: Sequence[str]) -> str:
    """The sentence without the first of these texts that stands in it. Its words name no list."""
    for text in sorted(filter(None, texts), key=len, reverse=True):
        parts = re.split(rf"(?<!\w){re.escape(text)}(?!\w)", sentence, maxsplit=1, flags=re.IGNORECASE)
        if len(parts) == 2:
            return " | ".join(parts)
    return sentence


def _named_lists(sentence: str, known: set[str]) -> dict[str, str]:
    """The lists a sentence names, by :func:`_key`, each as it was said.

    A list the person has, or the call names, may be named alone: "von der Party". Any other one is
    recognised by the word for a list: "Partyliste", "the party list", "Liste Party".
    """
    words = _WORD.findall(sentence)
    named: list[tuple[int, int]] = []
    for i, word in enumerate(words):
        lower = word.casefold()
        if _LIST_WORD.fullmatch(word):
            named.append((i, i + 1))
        elif lower in ("list", "liste"):
            first = i
            if [w.casefold() for w in words[max(0, i - 2) : i]] == ["to", "do"]:
                first = i - 2
            while first and subject_words(words[first - 1]) and not _NOT_A_NAME.fullmatch(words[first - 1]):
                first -= 1
            after = i + 1 + (words[i + 1 : i + 2] != [] and words[i + 1].casefold() in _CALLED)
            last = after
            while last < len(words) and words[last][0].isupper() and subject_words(words[last]):
                last += 1
            if first < i:
                named.append((first, i + 1))
            elif last > after:
                named.append((after, last))
    longest = 1 + max((len(key.split()) for key in known), default=0)
    for first in range(len(words)):
        for last in range(first + 1, min(first + longest, len(words)) + 1):
            if _key(" ".join(words[first:last])) in known and subject_words(words[first]):
                named.append((first, last))
    # "The birthday party list" is not the one called "Party".
    whole = [a for a in named if not any(b[0] <= a[0] and a[1] <= b[1] and a != b for b in named)]
    said = [" ".join(words[first:last]) for first, last in whole]
    return {_key(name): shown_name(name) for name in said if _key(name) not in _JUST_A_LIST}


def _on_the_list(
    context: ToolContext, arguments: dict[str, Any], matching: list[ListEntry]
) -> list[ListEntry] | ToolResult:
    """Those of the matching entries that stand on the list the sentence or the call names.

    A list that was named is never dropped: if it is unknown, holds no such entry or is not the one of the
    sentence, Pebbo asks.
    """
    name, what = shown_name(text_argument(arguments, "list")), text_argument(arguments, "what")
    asked = "" if _key(name) in _JUST_A_LIST else _key(name)
    lists = {_key(e.list_name) for e in _bound(context) if e.list_name}
    said = _without(context.utterance, [*(e.text for e in matching), what])
    new = text_argument(arguments, "text")
    if not _named_lists(new, set()):
        said = _without(said, [new])
    named = _named_lists(said, {*lists, asked} - {""})
    if asked and not named:
        # Without a sentence there is only the call. Else the model alone chose this list, which is fine
        # only if it changes nothing: all that fits stands there anyway.
        if context.utterance and not (matching and all(_stands_on(e, asked) for e in matching)):
            return _no(context, "list meant", "ambiguous")
        named = {asked: name}
    if not named:
        return matching
    if len(named) > 1 or (asked and asked not in named):
        return _no(context, "list meant", "ambiguous")
    [(key, shown)] = named.items()
    there = [e for e in _bound(context) if _stands_on(e, key)]
    if not there and key not in {word for words in _NAMELESS.values() for word in words}:
        says = [_text(context, "no list", name=f"«{shown}»"), _text(context, "list meant")]
        return ToolResult(" ".join(says), ok=False, outcome="missing")
    found = [e for e in matching if e in there]
    if not found:
        where = _where(context, there[0].kind, there[0].list_name) if there else ""
        if not where:
            return _no(context, "missing", "missing")
        return _no(context, "not there", "missing", where=where[:1].upper() + where[1:])
    return found


def _selected(
    context: ToolContext, person: Person, arguments: dict[str, Any], *, done: bool | None = None
) -> ListEntry | ToolResult:
    """The one entry the sentence means, or what Pebbo asks instead. It never guesses.

    The words of the call have to stand in the entry as a whole and must come from the sentence: a
    small model fills in what it saw earlier. An entry the sentence names in full goes before one that
    only contains the words, and the longest such name counts ("Milch für Oma" beside "Milch"). An open
    and a finished entry are told apart only by the sentence, unless ``done`` says which one it is about.
    """
    seen: EntryView | None = context.entries
    if seen is None or seen.person.id != person.id:
        # Run without the registry, so nothing says which entry was meant by these words.
        text = ONLY_IN_THE_APP_EN if context.language == "en" else ONLY_IN_THE_APP
        return ToolResult(text, ok=False, outcome="changed")
    what = text_argument(arguments, "what")
    said = context.utterance
    if not content_words(what) or (said and not content_words(what) <= content_words(said)):
        return _no(context, "which entry", "ambiguous")
    pattern = _phrase(what)
    matching = [e for e in seen.entries if pattern.search(" ".join(e.text.casefold().split()))]
    on_the_list = _on_the_list(context, arguments, matching)
    if isinstance(on_the_list, ToolResult):
        return on_the_list
    if done is None:
        done = _said_state(said, [*(e.text for e in matching), what], text_argument(arguments, "text"))
    fitting = found = [e for e in on_the_list if done is None or e.done == done]
    if len(found) > 1:
        sentence = " ".join((said or what).casefold().split())
        in_full = [e for e in found if _phrase(e.text).search(sentence)]
        found = [e for e in in_full if not any(_within(e, other) for other in in_full)] or found
        if all(e.done for e in found) and not all(e.done for e in fitting):
            found = fitting  # What is finished is rarely meant while something open fits too.
    if not found:
        return _no(context, "missing", "missing")
    if len(found) > 1:
        named = [_placed(context, e, e.text, always=True) for e in found[:3]]
        if len({e.done for e in found}) > 1:
            # One of each first, so the question never leaves out a state.
            ordered = sorted(found, key=lambda e: [o for o in found if o.done == e.done].index(e))
            named = [
                _text(
                    context,
                    "is done" if e.done else "is open",
                    entry=_placed(context, e, e.text, always=True),
                )
                for e in ordered[:3]
            ]
        return _no(context, "several", "ambiguous", entries=_listed(context, named))
    return found[0]


def _said_state(sentence: str, texts: Sequence[str], new: str) -> bool | None:
    """Whether the sentence says "die erledigte" or "die offene" of the entry, outside of its text."""
    said = " ".join(_without(_without(sentence, texts), [new]).casefold().split())
    opened, finished = _SAYS_OPEN.search(said), _SAYS_DONE.search(said)
    return None if bool(opened) == bool(finished) else bool(finished)


def _within(entry: ListEntry, other: ListEntry) -> bool:
    """Whether one text is only a part of the other."""
    return not same_text(entry.text, other.text) and bool(_phrase(entry.text).search(other.text.casefold()))


def _last_look(context: ToolContext) -> ToolResult | None:
    return context.still_stands() if context.still_stands is not None else None


async def finish_entry(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    person = speaker(context)
    if (refused := _refused(context)) is not None:
        return refused
    done = not flag(arguments, "open_again")
    entry = _selected(context, person, arguments, done=not done)
    if isinstance(entry, ToolResult):
        return entry
    if (stopped := _last_look(context)) is not None:
        return stopped
    book = entry_book(context.store)
    try:
        book.change(person, entry, done=done, origin=context.origin, pairing=context.pairing)
    except EntryChanged:
        return ToolResult(TOOL_CHANGED, ok=False, outcome="changed")
    except LookupError:
        return ToolResult(ok=False, outcome="revoked")
    key = "done" if done else "open"
    return ToolResult(_text(context, key, entry=_placed(context, entry, entry.text)), outcome=key)


async def change_entry(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    person = speaker(context)
    if (refused := _refused(context)) is not None:
        return refused
    text = text_argument(arguments, "text").rstrip(".")
    if len(text) > MAX_TEXT:
        return _no(context, "too long", "invalid")
    due = _due(context, arguments)
    if isinstance(due, ToolResult):
        return due
    if not text and due is None:
        return _no(context, "new text", "empty")
    entry = _selected(context, person, arguments)
    if isinstance(entry, ToolResult):
        return entry
    if (stopped := _last_look(context)) is not None:
        return stopped
    try:
        changed = entry_book(context.store).change(
            person,
            entry,
            text=text[:1].upper() + text[1:] if text else None,
            due_on=due or "keep",
            origin=context.origin,
            pairing=context.pairing,
        )
    except EntryChanged:
        return ToolResult(TOOL_CHANGED, ok=False, outcome="changed")
    except LookupError:
        return ToolResult(ok=False, outcome="revoked")
    key = "changed day" if changed.text == entry.text else "changed"
    new = _placed(context, changed, _spoken(context, changed))
    return ToolResult(_text(context, key, old=entry.text, new=new), outcome="changed")


async def remove_entry(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    person = speaker(context)
    if (refused := _refused(context)) is not None:
        return refused
    entry = _selected(context, person, arguments)
    if isinstance(entry, ToolResult):
        return entry
    if (stopped := _last_look(context)) is not None:
        return stopped
    try:
        entry_book(context.store).remove(person, entry, origin=context.origin, pairing=context.pairing)
    except EntryChanged:
        return ToolResult(TOOL_CHANGED, ok=False, outcome="changed")
    except LookupError:
        return ToolResult(ok=False, outcome="revoked")
    return ToolResult(_text(context, "removed", entry=_placed(context, entry, entry.text)), outcome="removed")


def _plan(template: str) -> Any:
    """What a call would do, for the second look. A routine cannot use these tools."""

    def preview(arguments: dict[str, Any]) -> Preview:
        values = {key: text_argument(arguments, key) for key in ("what", "text", "due", "entries", "list")}
        change = " und ".join(
            part
            for part in (
                f"in «{values['text']}» ändern" if values["text"] else "",
                f"auf den Tag {values['due']} setzen" if values["due"] else "",
            )
            if part
        )
        change = change or "ändern"
        step = "wieder öffnen" if flag(arguments, "open_again") else "abhaken"
        where = f" (Liste «{values['list']}»)" if values["list"] else ""
        return Preview(
            template.format(**values, change=change, step=step, where=where), problem=NOT_IN_A_ROUTINE
        )

    return preview


def register_list_tools(registry: ToolRegistry) -> None:
    kind = {
        "type": "string",
        "enum": list(KINDS),
        "description": "list für eine Liste, task für eine Aufgabe, plan für ein Vorhaben",
    }
    which_list = {"type": "string", "description": "Genannte Liste, z. B. 'Einkaufsliste', sonst weglassen"}
    what = {"type": "string", "description": "Der genannte Eintrag, sonst leer"}
    registry.register(
        Tool(
            name="add_entry",
            description=(
                "Schreibt etwas auf eine Liste, zu den Aufgaben oder zu den Plänen der Person, wenn sie "
                "darum bittet, z. B. 'Setz Milch auf die Einkaufsliste'. Für Uhrzeiten gibt es set_reminder."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "entries": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Jede Sache einzeln, z. B. ['Milch', 'Brot']",
                    },
                    "kind": kind,
                    "list": which_list,
                    "due": {"type": "string", "description": "Genannter Tag als JJJJ-MM-TT, sonst weglassen"},
                },
                "required": ["entries", "kind"],
            },
            run=add_entry,
            revocable="undoable",
            preview=_plan("«{entries}» notieren{where}"),
        )
    )
    registry.register(
        Tool(
            name="show_entries",
            description=(
                "Liest der Person ihre offenen Listen, Aufgaben oder Pläne vor, wenn sie danach fragt, z. B. "
                "'Was steht auf der Einkaufsliste?'."
            ),
            parameters={"type": "object", "properties": {"kind": kind, "list": which_list}},
            run=show_entries,
            preview=_plan("Listen, Aufgaben oder Pläne vorlesen"),
        )
    )
    registry.register(
        Tool(
            name="finish_entry",
            description=(
                "Hakt einen Eintrag einer Liste, eine Aufgabe oder einen Plan ab, wenn die Person sagt, dass "
                "er erledigt ist. Nur den genannten, nie selbst einen auswählen."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "what": what,
                    "list": which_list,
                    "open_again": {"type": "boolean", "description": "true, wenn er doch noch offen ist"},
                },
                "required": ["what"],
            },
            run=finish_entry,
            revocable="undoable",
            prepare=_prepare,
            not_approvable=ONLY_IN_THE_APP,
            not_approvable_en=ONLY_IN_THE_APP_EN,
            preview=_plan("den Eintrag «{what}»{where} {step}"),
        )
    )
    registry.register(
        Tool(
            name="change_entry",
            description=(
                "Ändert den Text oder den Tag eines Eintrags auf einer Liste, einer Aufgabe oder eines "
                "Plans. Nur den genannten, nie selbst einen auswählen."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "what": what,
                    "list": which_list,
                    "text": {"type": "string", "description": "Der neue Text, sonst weglassen"},
                    "due": {"type": "string", "description": "Neuer Tag als JJJJ-MM-TT, sonst weglassen"},
                },
                "required": ["what"],
            },
            run=change_entry,
            consent=True,
            prepare=_prepare,
            not_approvable=ONLY_IN_THE_APP,
            not_approvable_en=ONLY_IN_THE_APP_EN,
            preview=_plan("den Eintrag «{what}»{where} {change}"),
        )
    )
    registry.register(
        Tool(
            name="remove_entry",
            description=(
                "Entfernt einen Eintrag von einer Liste, eine Aufgabe oder einen Plan, wenn die Person ihn "
                "nicht mehr will. Nur den genannten, nie selbst einen auswählen. Für Gemerktes ist forget da."
            ),
            parameters={
                "type": "object",
                "properties": {"what": what, "list": which_list},
                "required": ["what"],
            },
            run=remove_entry,
            consent=True,
            prepare=_prepare,
            not_approvable=ONLY_IN_THE_APP,
            not_approvable_en=ONLY_IN_THE_APP_EN,
            preview=_plan("den Eintrag «{what}»{where} entfernen"),
        )
    )
