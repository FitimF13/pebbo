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
    speaker,
    text_argument,
)
from pebbo.voice.forgetting import content_words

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

_SENTENCES: dict[str, dict[str, str]] = {
    "de": {
        "added": "Notiert {where}: {entries}.",
        "known": "Das steht schon {where}: {entries}.",
        "which list": "Auf welche Liste soll das?",
        "which entry": "Welchen Eintrag meinst du? Nenn ihn bitte so, wie er da steht.",
        "several": "Da passen mehrere: {entries}. Welchen meinst du?",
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
        "removed": "Eintrag entfernt: {entry}.",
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
        "removed": "Entry removed: {entry}.",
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
    return near or f"on {day:%A}, {day:%B} {day.day}" + (f", {day.year}" if day.year != today.year else "")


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


def _selected(
    context: ToolContext, person: Person, arguments: dict[str, Any], *, done: bool | None = None
) -> ListEntry | ToolResult:
    """The one entry the sentence means, or what Pebbo asks instead. It never guesses.

    The words of the call have to stand in the entry as a whole and must come from the sentence: a
    small model fills in what it saw earlier. An entry the sentence names in full goes before one that
    only contains the words, and the longest such name counts ("Milch für Oma" beside "Milch").
    """
    seen: EntryView | None = context.entries
    if seen is None or seen.person.id != person.id:
        # Run without the registry, so nothing says which entry was meant by these words.
        text = ONLY_IN_THE_APP_EN if context.language == "en" else ONLY_IN_THE_APP
        return ToolResult(text, ok=False, outcome="changed")
    what, name = text_argument(arguments, "what"), shown_name(text_argument(arguments, "list"))
    said = context.utterance
    if not content_words(what) or (said and not content_words(what) <= content_words(said)):
        return _no(context, "which entry", "ambiguous")
    entries = list(seen.entries)
    if name and content_words(name) <= content_words(said or name):
        entries = [e for e in entries if list_key(e.list_name) == list_key(name)]
    entries = [e for e in entries if done is None or e.done == done]
    pattern = _phrase(what)
    found = [e for e in entries if pattern.search(" ".join(e.text.casefold().split()))]
    # What is crossed out is only meant if nothing open is.
    found = [e for e in found if not e.done] or found
    if len(found) > 1:
        sentence = " ".join((said or what).casefold().split())
        in_full = [e for e in found if _phrase(e.text).search(sentence)]
        found = [e for e in in_full if not any(_within(e, other) for other in in_full)] or found
    if not found:
        return _no(context, "missing", "missing")
    if len(found) > 1:
        named = [f"{e.text} ({_heading(context, e.kind, e.list_name)})" for e in found[:3]]
        return _no(context, "several", "ambiguous", entries=_listed(context, named))
    return found[0]


def _within(entry: ListEntry, other: ListEntry) -> bool:
    """Whether one text is only a part of the other."""
    return not same_text(entry.text, other.text) and bool(_phrase(entry.text).search(other.text.casefold()))


def _last_look(context: ToolContext) -> ToolResult | None:
    return context.still_stands() if context.still_stands is not None else None


async def finish_entry(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    person = speaker(context)
    if (refused := _refused(context)) is not None:
        return refused
    done = arguments.get("open_again") is not True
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
    return ToolResult(
        _text(context, "done" if done else "open", entry=entry.text), outcome="done" if done else "open"
    )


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
    return ToolResult(_text(context, key, old=entry.text, new=_spoken(context, changed)), outcome="changed")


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
    return ToolResult(_text(context, "removed", entry=entry.text), outcome="removed")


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
        where = f" (Liste «{values['list']}»)" if values["list"] else ""
        return Preview(template.format(**values, change=change, where=where), problem=NOT_IN_A_ROUTINE)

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
            preview=_plan("den Eintrag «{what}»{where} abhaken"),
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
