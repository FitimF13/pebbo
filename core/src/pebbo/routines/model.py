"""What a routine is made of, how it is read from the action agent and how Pebbo says it.

A routine has one trigger, any number of conditions and one or more actions, stored as small
JSON objects in Pebbo's own format:

- Triggers: ``time`` (``at`` HH:MM, optional ``weekdays``), ``sunrise`` and ``sunset``
  (optional ``offset_minutes`` and ``weekdays``), ``arrive`` and ``leave`` (``who`` is a
  person id, ``"anyone"``, ``"first"`` or ``"last"``), ``device`` (``entity``, optional ``to``).
- Conditions: ``weekday`` (``days``), ``time_window`` (``from``, ``to``), ``quiet_hours``,
  ``outside_quiet_hours``, ``person_home`` and ``person_away`` (``who``), ``nobody_home``,
  ``someone_home``, ``device_state`` (``entity``, ``state``).
- Actions: ``say`` (``text``), ``remind`` (``text``, optional ``in_minutes``), ``tool``
  (``tool``, ``arguments``) for any tool in the registry, so smart home tools work too.

The action agent fills these in from a sentence. :func:`normalise` accepts the loose shapes
small models produce and turns them into the stored format, or explains what is
missing. :func:`describe` reads a routine back in natural sentences, always from the stored
parts. What a tool action does comes from the tool (:class:`~pebbo.tools.registry.Preview`), or
its name and arguments are read back too, so the person hears what will really run.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Collection, Iterator, Sequence
from typing import Any

from pebbo import clock
from pebbo.languages import Phrase, capitalised, joined, listed, within
from pebbo.routines.wording import (
    DAY_NAMES,
    NUMBERS,
    WORKDAYS,
    Limit,
    Place,
    limits_in,
    names_a_limit,
    names_a_rhythm,
    names_days_a_week,
    number_word,
    split_words,
    times_per_day,
)
from pebbo.store import Person, Store
from pebbo.tools.registry import Preview

TRIGGER_TYPES = ("time", "sunrise", "sunset", "arrive", "leave", "device")
CONDITION_TYPES = (
    "weekday",
    "time_window",
    "quiet_hours",
    "outside_quiet_hours",
    "person_home",
    "person_away",
    "nobody_home",
    "someone_home",
    "device_state",
)
# What only the clock decides. Presence comes from recognised voices, and a device may be one that
# anybody can switch by voice, so neither proves that somebody may do what needs an approval.
CLOCK_TRIGGERS = frozenset({"time", "sunrise", "sunset"})
CLOCK_CONDITIONS = frozenset({"weekday", "time_window", "quiet_hours", "outside_quiet_hours"})
ACTION_TYPES = ("say", "remind", "tool")
# Tools a routine may not call: teaching routines from routines would loop.
ROUTINE_TOOLS = (
    "teach_routine",
    "confirm_routine",
    "discard_routine",
    "list_routines",
    "pause_routine",
    "test_routine",
)
# Works out what a tool call would do (see ToolRegistry.preview).
PreviewTool = Callable[[str, dict[str, Any]], Preview]
# The names of the arguments a tool takes.
ToolFields = Callable[[str], Collection[str]]
DEFAULT_COOLDOWN_MINUTES = 15
DEFAULT_DAILY_LIMIT = 6
LIMITS = ("cooldown_minutes", "daily_limit")
MAX_ACTIONS = 10

_SHORT_DAYS = tuple(
    map(Phrase, ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"), ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"))
)
_WEEKEND = ("wochenende", "wochenenden", "wochenends", "am wochenende", "weekend", "weekends", "sa-so")
_EVERY_DAY = ("täglich", "taeglich", "jeden tag", "daily", "every day", "alle tage", "immer")
_ASK_DAYS = Phrase(
    "An welchen Wochentagen soll die Routine laufen?", "On which days of the week should the routine run?"
)
_ASK_TIME = Phrase(
    "Die Uhrzeit habe ich nicht verstanden. Wann genau soll die Routine laufen? "
    "Sag es bitte so: um 14 Uhr 30.",
    "I didn't understand the time. When exactly should the routine run? Please say it like this: at 14:30.",
)
_ASK_WINDOW = Phrase(
    "Von wann bis wann soll das gelten? Sag es bitte so: von 14 Uhr 30 bis 18 Uhr.",
    "From when until when should that apply? Please say it like this: from 14:30 to 18:00.",
)
_ASK_MIDNIGHT = Phrase(
    "Meinst du Mitternacht am Anfang oder am Ende des Tages? "
    "Sag mir bitte den Tag mit 0 Uhr, zum Beispiel: Samstag um 0 Uhr.",
    "Do you mean midnight at the beginning or at the end of the day? "
    "Please tell me the day with 00:00, for example: Saturday at 00:00.",
)
_ASK_OFFSET = Phrase(
    "Wie viele Minuten vor oder nach {event} soll die Routine laufen? Höchstens 720.",
    "How many minutes before or after {event} should the routine run? At most 720.",
)
_ASK_DELAY = Phrase(
    "Wie viele Minuten später soll ich dich erinnern? Höchstens 1440.",
    "How many minutes later should I remind you? At most 1440.",
)
_ASK_COOLDOWN = Phrase(
    "Wie viele Minuten sollen zwischen zwei Läufen mindestens vergehen? Höchstens 10080, das ist eine Woche.",
    "How many minutes should pass between two runs at least? At most 10080, which is a week.",
)
_ASK_DAILY_LIMIT = Phrase(
    "Wie oft am Tag soll die Routine höchstens laufen? Möglich ist 1- bis 100-mal.",
    "How often a day should the routine run at most? It can be 1 to 100 times.",
)
_ASK_START = Phrase(
    "Mir fehlt noch, wann die Routine starten soll.", "I still need to know when the routine should start."
)
_ASK_AT = Phrase("Um welche Uhrzeit soll das passieren?", "At what time should that happen?")
_ASK_DEVICE = Phrase("Welches Gerät meinst du?", "Which device do you mean?")
_ASK_DEVICE_STATE = Phrase(
    "Welches Gerät in welchem Zustand meinst du?", "Which device in which state do you mean?"
)
_ASK_WHAT_TO_DO = Phrase("Was soll ich dann tun?", "What should I do then?")
_ASK_WHAT_TO_SAY = Phrase("Was soll ich dann sagen?", "What should I say then?")
_ASK_REMIND_OF = Phrase("Woran soll ich dich dann erinnern?", "What should I remind you of then?")
_SUN_EVENTS = {
    "sunrise": Phrase("Sonnenaufgang", "sunrise"),
    "sunset": Phrase("Sonnenuntergang", "sunset"),
}
_UNCLEAR_CONDITION = Phrase(
    "Eine Bedingung habe ich nicht verstanden.", "There is a condition I didn't understand."
)
_UNCLEAR_TRIGGER = Phrase(
    "Eine Angabe zum Start habe ich nicht verstanden. Wann soll die Routine laufen?",
    "There is something about the start I didn't understand. When should the routine run?",
)
# What the format cannot hold yet, with what it can (decision 165).
_NO_INTERVAL = Phrase(
    "Abstände wie «jeden zweiten Montag» oder «alle zwei Stunden» kann ich noch nicht. "
    "Feste Wochentage gehen, zum Beispiel jeden Montag. Wann soll die Routine laufen?",
    "I can't do intervals like «every other Monday» or «every two hours» yet. "
    "Fixed days of the week work, for example every Monday. When should the routine run?",
)
_ASK_LESS_A_DAY = Phrase(
    "Eine Grenze pro Woche kann ich noch nicht. Ein kleineres Tageslimit geht, zum Beispiel einmal am Tag. "
    "Wie oft am Tag soll die Routine höchstens laufen?",
    "I can't do a limit per week yet. A lower daily limit works, for example once a day. "
    "How often a day should the routine run at most?",
)
_NO_EXCEPTION = Phrase(
    "Feiertage, Ferien und einzelne Kalendertage kenne ich noch nicht. "
    "Feste Wochentage gehen, zum Beispiel Montag bis Freitag. Wann soll die Routine laufen?",
    "I don't know public holidays, school holidays or single calendar days yet. "
    "Fixed days of the week work, for example Monday to Friday. When should the routine run?",
)
_UNCLEAR_ACTION = Phrase(
    "Was genau ich dann tun soll, habe ich nicht verstanden. Sag es bitte noch einmal.",
    "I didn't understand what exactly I should do then. Please say it again.",
)
_WHO_IS_THAT = Phrase(
    "Wen meinst du mit «{who}»? Diese Person kenne ich nicht.",
    "Who do you mean by «{who}»? I don't know that person.",
)
_NO_PLACE = Phrase(
    "Für Sonnenaufgang und Sonnenuntergang braucht Pebbo den Standort. Der Besitzer kann ihn in "
    "den Einstellungen mit PEBBO_LATITUDE und PEBBO_LONGITUDE eintragen.",
    "For sunrise and sunset Pebbo needs its location. The owner can enter it in "
    "the settings with PEBBO_LATITUDE and PEBBO_LONGITUDE.",
)
_NOT_IN_A_ROUTINE = Phrase(
    "Das kann ich in einer Routine noch nicht: {name}.", "I can't do that in a routine yet: {name}."
)
_TOO_MUCH = Phrase("Eine Routine kann höchstens {most} Dinge tun.", "A routine can do {most} things at most.")
_FIXED_STEP = Phrase(
    "Diesen Schritt kannst du hier nicht ändern. Bring mir die Routine dafür neu bei.",
    "You can't change this step here. Teach me the routine again for that.",
)
_NO_TEXT = Phrase("Der Text darf nicht leer sein.", "The text must not be empty.")
# What the core reads of a routine: beside its parts, and in each kind of part besides its type.
ROUTINE_FIELDS = frozenset(
    (
        *("name", "text", "trigger", "conditions", "actions", "report", "affects_others"),
        *("cooldown_minutes", "daily_limit", "not_possible"),
    )
)
# Where the model writes down what fits nowhere else. It is searched for limits and then left out.
_LEFTOVERS = "not_possible"
READ_FIELDS: dict[str, dict[str, tuple[str, ...]]] = {
    "trigger": {
        "time": ("at", "weekdays"),
        "sunrise": ("offset_minutes", "weekdays"),
        "sunset": ("offset_minutes", "weekdays"),
        "arrive": ("who",),
        "leave": ("who",),
        "device": ("entity", "to"),
    },
    "conditions": {
        "weekday": ("days", "weekdays"),
        "time_window": ("from", "to"),
        "quiet_hours": (),
        "outside_quiet_hours": (),
        "person_home": ("who",),
        "person_away": ("who",),
        "nobody_home": (),
        "someone_home": (),
        "device_state": ("entity", "state"),
    },
    "actions": {
        "say": ("text", "spoken"),
        "remind": ("text", "spoken", "in_minutes"),
        "tool": ("tool", "arguments", "spoken"),
    },
}
# The fields of each kind whose text is said, or names a person, a device or its state. It limits nothing.
_CONTENT = {
    **dict.fromkeys(("say", "remind"), ("text", "spoken")),
    **dict.fromkeys(("arrive", "leave", "person_home", "person_away"), ("who",)),
    "device": ("entity", "to"),
    "device_state": ("entity", "state"),
    # The arguments are searched on their own.
    "tool": ("tool", "arguments"),
}
# The fields that hold a time of day.
_TIME_FIELDS = {"time": ("at",), "time_window": ("from", "to")}
# The forms parse_time_of_day knows. Digits count 24 hours, with am or pm they count twelve.
_CLOCK_24 = re.compile(r"([0-9]{1,2})(?:[:.h]([0-9]{2})(?::00)?(?: ?uhr)?| ?h| ?uhr(?: ([0-9]{1,2}))?)?")
_CLOCK_12 = re.compile(r"(0?[1-9]|1[0-2])(?:[:.]([0-9]{2})(?::00)?)? ?([ap])\.?m\.?")
_NAMED_TIMES = {"noon": (12, 0), "mittag": (12, 0), "midnight": (24, 0), "mitternacht": (24, 0)}
# The names parse_weekdays knows, found within longer words and sentences. The short ones have to be
# words of their own.
_NAMED_DAYS = {
    **{name: {day} for name, day in DAY_NAMES.items()},
    **{name: set(range(5)) for name in WORKDAYS},
    **{name: {5, 6} for name in _WEEKEND},
}
_LONG_DAYS = re.compile(
    "|".join(name for name in _NAMED_DAYS if re.fullmatch(r"\w{6,}", name)), re.IGNORECASE
)
_SHORT_NAMES = frozenset(name for name in DAY_NAMES if len(name) <= 5)
# The fields a model mixes up with those that hold the days.
_DAYS_FIELDS = frozenset({"day", "days", "weekday", "weekdays"})
# A text of nothing but days and a time, such as "Jeden Montag um zwei".
_HOUR = rf"(?:\d{{1,2}}|{'|'.join(word for hour in range(1, 13) for word in NUMBERS[hour].split())})"
_TIME = rf"(?:(?:um|at)\s+{_HOUR}(?:[:.]\d{{2}})?|\d{{1,2}}:\d{{2}})(?:\s+uhr)?"
_FILLER = "jeden|am|und|every|on|and"
_DAY_OR_FILLER = rf"(?:{'|'.join(name for name in _NAMED_DAYS if name.isalpha())})\.?|{_FILLER}"
_JUST_DAYS = re.compile(rf"(?:(?:{_TIME}|{_DAY_OR_FILLER})(?:[\s,]+|\.?$))+", re.IGNORECASE)
_DAY_WORD = re.compile(r"(?<![^\W\d_])(?:days?(?:of\w*)?|tage?n?)(?![^\W\d_])", re.IGNORECASE)
_CONDITION_FIELD = re.compile(r"condition|bedingung", re.IGNORECASE)
_SELF = {"", "ich", "mich", "mir", "i", "me", "myself", "self", "selbst", "du", "dich", "you"}
_ANYONE = {
    "jemand",
    "irgendwer",
    "irgendjemand",
    "anyone",
    "anybody",
    "someone",
    "somebody",
    "egal",
    "wer auch immer",
    "alle",
}
_LAST = {"letzte", "der letzte", "die letzte", "letzter", "last", "the last", "niemand mehr", "zuletzt"}
_FIRST = {"erste", "der erste", "die erste", "erster", "first", "the first"}


class RoutineError(ValueError):
    """A routine that cannot be saved. The message is a phrase and spoken to the person."""


class UnclearField(RoutineError):
    """The model filled in a field that cannot be used. The model reads the question at its next attempt.

    So it is always one of the fixed questions of this module, never one that quotes what someone said.
    """


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        return " ".join(str(item) for item in value).strip()
    return str(value).strip()


# What a tool action does is read back as "werde ich <spoken>", so it must end in an infinitive.
# Small models wrote "Licht in der Küche an" or "Alle Lichter ausgeschaltet".
_PARTICLE_VERBS = {
    "an": "anschalten",
    "aus": "ausschalten",
    "ein": "einschalten",
    "auf": "aufmachen",
    "zu": "zumachen",
}
_PARTICIPLES = {
    "angeschaltet": "anschalten",
    "ausgeschaltet": "ausschalten",
    "eingeschaltet": "einschalten",
    "abgeschaltet": "abschalten",
    "angemacht": "anmachen",
    "ausgemacht": "ausmachen",
    "geöffnet": "öffnen",
    "geschlossen": "schliessen",
    "pausiert": "pausieren",
    "gestartet": "starten",
    "gestoppt": "stoppen",
}


def _infinitive(spoken: str) -> str:
    """A tool action's description as a phrase ending in an infinitive, e.g. "Licht anschalten"."""
    words = spoken.strip().rstrip(".!").split()
    if not words:
        return ""
    last = words[-1].lower()
    if last in _PARTICLE_VERBS:
        words[-1] = _PARTICLE_VERBS[last]
    elif last in _PARTICIPLES:
        words[-1] = _PARTICIPLES[last]
    if words[0].lower() in ("alle", "die", "das", "den", "der"):
        words[0] = words[0].lower()
    return " ".join(words)


def _with_details(spoken: str, tool: str, arguments: dict[str, Any]) -> str:
    """The model's description of a tool call, with the tool and every value it left out.

    The description is the model's own text. On its own it could say "Küchenlicht einschalten"
    while the call names another device.
    """
    said = spoken.casefold()
    details = [f"«{tool}»"]
    for key, value in arguments.items():
        items = value if isinstance(value, list) else [value]
        left_out = [str(item) for item in items if str(item).casefold() not in said]
        if left_out:
            details.append(f"{key}: {', '.join(left_out)}")
    return f"{spoken} ({', '.join(details)})"


def _read_time(value: Any) -> tuple[int, int] | None:
    """The hour, up to 24, and the minute a time field names, or ``None`` if that is not certain."""
    if isinstance(value, list) and len(value) == 1:
        value = value[0]
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None
    text = re.sub(r"^(?:um|at) ", "", " ".join(str(value).lower().split()))
    if text in _NAMED_TIMES:
        return _NAMED_TIMES[text]
    if match := _CLOCK_12.fullmatch(text):
        hour, minute = int(match[1]) % 12 + (12 if match[3] == "p" else 0), int(match[2] or 0)
    elif match := _CLOCK_24.fullmatch(text):
        hour, minute = int(match[1]), int(match[2] or match[3] or 0)
    else:
        return None
    return (hour, minute) if minute < 60 and (hour < 24 or (hour, minute) == (24, 0)) else None


def parse_time_of_day(value: Any, question: str = _ASK_TIME) -> str:
    """Convert a time in teaching input to the stored HH:MM. Raises ``question`` for anything unclear.

    The whole value has to be one time. Picking the digits out of it would lose what else it says,
    such as "pm", "not", a second time or a date.
    """
    found = _read_time(value)
    if found is None:
        raise UnclearField(question)
    return f"{found[0] % 24:02d}:{found[1]:02d}"


def parse_number(value: Any, usual: int, low: int, high: int, question: str) -> int:
    """A whole number in teaching input. Raises ``question`` for anything else that is not blank.

    "-2 Stunden" taken for the usual 0, or 900 for the largest number, would be another time.
    """
    if _blank(value):
        return usual
    digits = isinstance(value, str) and re.fullmatch(r"[+-]?[0-9]{1,6}", value.strip())
    if digits or (isinstance(value, float) and value.is_integer()):
        value = int(value)
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise UnclearField(question)
    return value


def parse_weekdays(value: Any) -> list[int]:
    """Convert teaching input (Monday = 1) to stored days (Monday = 0).

    An empty result means every day. Never drop an invalid item to get there.
    """
    if isinstance(value, str):
        items = re.split(r"[,;/]|\b(?:und|and)\b", value, flags=re.IGNORECASE)
    else:
        items = value if isinstance(value, list) else [value]
    days: set[int] = set()
    for item in items:
        if isinstance(item, str):
            item = item.strip().lower()
            item = int(item) if re.fullmatch("[1-7]", item) else item.removesuffix(".")
        if isinstance(item, int) and not isinstance(item, bool) and 1 <= item <= 7:
            days.add(item - 1)
        elif not isinstance(item, str):
            raise UnclearField(_ASK_DAYS)
        elif item in DAY_NAMES:
            days.add(DAY_NAMES[item])
        elif item in WORKDAYS:
            days.update(range(5))
        elif item in _WEEKEND:
            days.update((5, 6))
        elif item in _EVERY_DAY and len(items) == 1:
            return []
        else:
            raise UnclearField(_ASK_DAYS)
    return [] if len(days) == 7 else sorted(days)


def _blank(value: Any) -> bool:
    """Whether a field says nothing. Small models fill in unused ones like this. 0 and false say something."""
    return value is None or value in ("", [], {})


def _days_in(text: str) -> set[int]:
    """The days of the week a text names, also within a sentence."""
    days: set[int] = set()
    for long_name in _LONG_DAYS.findall(text):
        days |= _NAMED_DAYS.get(long_name.lower(), {0})  # "Dıenstag" matches, too, and has to ask.
    words = re.findall(r"[^\W\d_]+", text)
    for before, word, after in zip(["", *words], words, [*words[1:], ""], strict=False):
        # In a sentence a small "so" or "do" is an ordinary word, except where a day belongs.
        # "So wie" always is.
        expected = before.lower() in ("jeden", "nur", "am", "und") or after.lower() == "um"
        ordinary = len(words) > 1 and word in ("so", "do") and not expected
        ordinary = ordinary or (word.lower() == "so" and after == "wie")
        if word.lower() in _SHORT_NAMES and not ordinary:
            days |= _NAMED_DAYS[word.lower()]
    return days


def _names_a_day(value: Any) -> bool:
    """Whether a value names a day of the week anywhere, also inside a list, an object or a sentence."""
    if isinstance(value, dict):
        return any(
            (_is_day_field(field) and not _counts_days(field, inner)) or _names_a_day(inner)
            for field, inner in value.items()
        )
    if isinstance(value, list):
        return any(_names_a_day(item) for item in value)
    return isinstance(value, str) and bool(_days_in(value))


def _is_day_field(field: str) -> bool:
    if names_a_limit(field):
        return False  # "max_per_day" is about how often, not when.
    words = split_words(field)
    return bool(_DAY_WORD.search(words)) or _names_a_day(words)


def _counts_days(field: str, value: Any) -> bool:
    """Whether a field only counts the days, as ``days_per_week`` does. The number is compared with them."""
    return names_days_a_week(field) and str(number_word(value)).strip().isdecimal()


def _allows_every_day(value: Any) -> bool:
    try:
        return not parse_weekdays(value)
    except RoutineError:
        return False


def _understood_days(routine: dict[str, Any]) -> set[int]:
    """The days the trigger and the conditions limit the routine to. All seven, or none if unclear."""
    days = set(range(7))
    for place in ("trigger", "conditions"):
        for part in _parts_of(routine, place):
            read = READ_FIELDS[place].get(_text(part.get("type")).lower(), ())
            for field in ("days", "weekdays"):
                if field in read and field in part:
                    try:
                        days &= set(parse_weekdays(part[field])) or days
                    except RoutineError:
                        return set()
    return days


def _only_repeats(field: str, value: Any, understood: set[int], *, words: bool) -> bool:
    """Whether a field names just the days that limit the routine anyway, so leaving it out loses none.

    With ``words`` also a text of nothing but days and a time, where models add descriptions.
    """
    if field in _DAYS_FIELDS:
        try:
            days = set(parse_weekdays(value))
        except RoutineError:
            return False
        return bool(days) and days == understood
    if _counts_days(field, value):
        return True
    if not words or not isinstance(value, str) or _is_day_field(field) or not _JUST_DAYS.fullmatch(value):
        return False
    named = [_NAMED_DAYS.get(word.lower(), set()) for word in re.findall(r"\w+", value)]
    return any(named) and set().union(*named) == understood


def _parts_of(routine: dict[str, Any], place: str) -> list[dict[str, Any]]:
    parts = routine.get(place)
    return [part for part in (parts if isinstance(parts, list) else [parts]) if isinstance(part, dict)]


def _action_kind(raw: dict[str, Any]) -> str:
    return _text(raw.get("type")).lower() or ("tool" if raw.get("tool") else "")


def refuse_lost_limits(routine: dict[str, Any], tool_fields: ToolFields) -> None:
    """Ask when the model named a limit where nothing reads it. Leaving it out would allow more runs.

    First what is no day: intervals, exceptions, and a daily limit or a gap in the wrong place. Then days.
    Needs the routine as the model sent it, before anything is cut from it. A trigger and a condition
    say when a routine may run, so there a field the format does not have is refused whatever it says.
    Elsewhere models add harmless fields, so only those that name a day count. A field that only repeats
    the days is no loss.
    """
    understood = _understood_days(routine)
    _refuse_other_limits(routine, tool_fields, understood)
    _refuse_lost_in("routine", routine, ROUTINE_FIELDS - {_LEFTOVERS}, understood)
    for place, kinds in READ_FIELDS.items():
        for part in _parts_of(routine, place):
            kind = _action_kind(part)
            if kind not in kinds:
                continue  # normalise refuses the part.
            if any(_names_a_day(part.get(field)) for field in _TIME_FIELDS.get(kind, ())):
                raise UnclearField(_ASK_DAYS)
            _refuse_lost_in(place, part, {"type", *kinds[kind]}, understood)
            arguments = part.get("arguments")
            if kind != "tool" or _blank(arguments):
                continue
            if not isinstance(arguments, dict):
                # Taken for none, they would lose the device too, and the tool would reach every one.
                raise UnclearField(_ASK_DAYS if _names_a_day(arguments) else _UNCLEAR_ACTION)
            # A day that the tool asks for is the tool's.
            taken = tool_fields(_text(part.get("tool")))
            for name, given in arguments.items():
                if name in taken or _blank(given) or _only_repeats(name, given, understood, words=True):
                    continue
                if _names_a_day({name: given}):
                    raise UnclearField(_ASK_DAYS)


def _refuse_other_limits(routine: dict[str, Any], tool_fields: ToolFields, days: set[int]) -> None:
    for part_of in ("trigger", "conditions"):
        kinds = {_action_kind(part) for part in _parts_of(routine, part_of)} - set(READ_FIELDS[part_of])
        if any(names_a_rhythm(kind) for kind in kinds):
            raise UnclearField(_NO_INTERVAL)
    kinds = {_action_kind(part) for part in _parts_of(routine, "trigger")}
    by_event = bool(kinds & (set(TRIGGER_TYPES) - CLOCK_TRIGGERS))
    for part_of, field, value, place in _searched(routine, tool_fields):
        for name, leaf in _leaves(field, value):
            for limit in limits_in(name, leaf, place):
                if limit.kind == "other exception":
                    if _names_a_day(leaf):
                        raise UnclearField(_ASK_DAYS)
                    raise UnclearField(_UNCLEAR_ACTION if part_of == "actions" else _UNCLEAR_CONDITION)
                # In a text, "once a day at two" only describes what the clock does anyway.
                if limit.kind != "daily limit" or by_event or (names_a_limit(name) and limit.number != 1):
                    _refuse_limit(routine, limit, days, by_event)


def _refuse_limit(routine: dict[str, Any], limit: Limit, days: set[int], by_event: bool) -> None:
    """Ask unless the routine keeps this limit anyway or has it in its own field, too."""
    match limit:
        case ("interval", _, _):
            raise UnclearField(_NO_INTERVAL)
        case ("exception", _, _):
            raise UnclearField(_NO_EXCEPTION)
        # The clock starts a routine once a day at its time, whatever gap or daily limit it has.
        case ("gap" | "times a day", _, _) if not by_event:
            raise UnclearField(_NO_INTERVAL)
        # Any days hold a rhythm of weeks, but not all seven.
        case ("weekly", _, _) if len(days) == 7:
            raise UnclearField(_NO_INTERVAL)
        case ("days a week", int(number), most) if len(days) > number or (len(days) < number and not most):
            raise UnclearField(_ASK_DAYS)
        case ("times a week", int(number), _):
            daily = routine.get("daily_limit")
            if len(days) > number:
                raise UnclearField(_NO_INTERVAL)
            if by_event and len(days) * limits(None, daily)[1] > number:
                # Once a day always fits. The usual limit was not named yet, any other one was too high.
                raise UnclearField(_ASK_DAILY_LIMIT if _blank(daily) else _ASK_LESS_A_DAY)
        case ("gap" | "cooldown", number, _) if not _repeats_limit(routine, "cooldown_minutes", number):
            raise UnclearField(_ASK_COOLDOWN)
        case ("times a day" | "daily limit", number, _) if not _repeats_limit(routine, "daily_limit", number):
            raise UnclearField(_ASK_DAILY_LIMIT)


def _repeats_limit(routine: dict[str, Any], field: str, number: int | None) -> bool:
    """Whether a limit was given in its own field, too. Only another number is another limit."""
    given = routine.get(field)
    if _blank(given):
        return False
    given = times_per_day(given) if field == "daily_limit" else given
    return number is None or str(number_word(given)).strip() == str(number)


def _searched(routine: dict[str, Any], tool_fields: ToolFields) -> Iterator[tuple[str, str, Any, Place]]:
    """Each part, field and value that could hold a limit, and what kind of text it is.

    A field of the format comes without its name, so only its words count: "daily_limit" is no
    misplaced daily limit. What a routine says, waits for or passes to a tool is not searched.
    """
    for field, value in routine.items():
        if field in ("name", _LEFTOVERS):
            yield "routine", "" if field == "name" else field, value, "speech" if field == "name" else "when"
        elif field in LIMITS:
            yield "routine", "", value, "own limit"
        elif field not in ("trigger", "conditions", "actions", "text"):
            yield "routine", "" if field in ROUTINE_FIELDS else field, value, "field"
    for place, kinds in READ_FIELDS.items():
        parts = routine.get(place)
        for part in parts if isinstance(parts, list) else [parts]:
            usual: Place = "field" if place == "actions" else "when"
            if isinstance(part, str) and usual == "when":
                yield place, "", part, usual
            if not isinstance(part, dict):
                continue
            kind = _action_kind(part)
            read = ("type", *kinds.get(kind, ()))
            for field, value in part.items():
                if field in _CONTENT.get(kind, ()):
                    continue
                if field == "spoken" and field in read:
                    yield place, "", value, "speech"
                elif field in _TIME_FIELDS.get(kind, ()):
                    # A date in a time of day prompts the question about the time.
                    yield place, "", value, "field"
                else:
                    yield place, "" if field in read else field, value, usual
            arguments = part.get("arguments")
            if kind == "tool" and isinstance(arguments, dict):
                taken = tool_fields(_text(part.get("tool")))
                for name, value in arguments.items():
                    if name not in taken:
                        yield place, name, value, "field"


def _leaves(name: str, value: Any) -> Iterator[tuple[str, Any]]:
    """The single values in a field, each with the names that lead to it."""
    if isinstance(value, dict):
        for field, inner in value.items():
            yield from _leaves(f"{name} {field}".strip(), inner)
    elif isinstance(value, list):
        for item in value:
            yield from _leaves(name, item)
    elif not _blank(value):
        yield name, value


def _refuse_lost_in(place: str, part: dict[str, Any], read: Collection[str], understood: set[int]) -> None:
    """Check one part. ``read`` is what this kind of part uses."""
    known_there = set().union(*READ_FIELDS.get(place, {}).values())
    holds_days = place == "routine" or "weekdays" in read
    strict = place in ("trigger", "conditions")
    for field, value in part.items():
        if field in read:
            # Parts and days are checked on their own. Any other field holds a single value.
            own = field in ("trigger", "conditions", "actions", "arguments", "days", "weekdays")
            if isinstance(value, (dict, list)) and _names_a_day(value) and not own:
                raise UnclearField(_ASK_DAYS)
            continue
        if _blank(value) or _only_repeats(field, value, understood, words=not strict):
            continue
        if field in _DAYS_FIELDS and not holds_days and _allows_every_day(value):
            continue  # Models fill these in for "every day", which loses nothing where no days are read.
        if _is_day_field(field) or _names_a_day(value):
            raise UnclearField(_ASK_DAYS)
        if field in known_there:
            continue
        if place == "conditions" or _CONDITION_FIELD.search(field):
            raise UnclearField(_UNCLEAR_CONDITION)
        if place == "trigger":
            raise UnclearField(_UNCLEAR_TRIGGER)


def _who(value: Any, store: Store, person: Person, allowed: Sequence[str]) -> int | str:
    """A person reference: a person id, or "anyone", "first" or "last" where allowed."""
    word = _text(value).lower().strip(" .!")
    if isinstance(value, int) and not isinstance(value, bool) and store.person(value):
        return value
    if word in _SELF:
        return person.id
    for keyword, words in (("anyone", _ANYONE), ("last", _LAST), ("first", _FIRST)):
        if keyword in allowed and (word in words or word == keyword):
            return keyword
    found = store.find_similar_person(word)
    if found is None:
        raise RoutineError(_WHO_IS_THAT.fill(who=_text(value)))
    return found.id


def sun_configured() -> bool:
    return bool(os.environ.get("PEBBO_LATITUDE") and os.environ.get("PEBBO_LONGITUDE"))


def normalise_trigger(raw: Any, store: Store, person: Person) -> dict[str, Any]:
    if isinstance(raw, str):
        raw = {"type": raw}
    if not isinstance(raw, dict) or not raw.get("type"):
        raise UnclearField(_ASK_START)
    kind = _text(raw.get("type")).lower()
    if kind not in TRIGGER_TYPES:
        raise UnclearField(_ASK_START)
    if kind == "time":
        if _blank(raw.get("at")):
            raise UnclearField(_ASK_AT)
        at = parse_time_of_day(raw["at"])
        return {"type": "time", "at": at, "weekdays": parse_weekdays(raw.get("weekdays", []))}
    if kind in ("sunrise", "sunset"):
        if not sun_configured():
            raise RoutineError(_NO_PLACE)
        question = _ASK_OFFSET.fill(event=_SUN_EVENTS[kind])
        offset = parse_number(raw.get("offset_minutes"), 0, -720, 720, question)
        return {"type": kind, "offset_minutes": offset, "weekdays": parse_weekdays(raw.get("weekdays", []))}
    if kind in ("arrive", "leave"):
        allowed = ("anyone", "first") if kind == "arrive" else ("anyone", "last")
        return {"type": kind, "who": _who(raw.get("who"), store, person, allowed)}
    entity = _text(raw.get("entity"))
    if not entity:
        raise UnclearField(_ASK_DEVICE)
    trigger: dict[str, Any] = {"type": "device", "entity": entity}
    if _text(raw.get("to")):
        trigger["to"] = _text(raw.get("to"))
    return trigger


def normalise_condition(raw: Any, store: Store, person: Person) -> dict[str, Any]:
    if isinstance(raw, str):
        raw = {"type": raw}
    kind = _text(raw.get("type") if isinstance(raw, dict) else "").lower()
    if not isinstance(raw, dict) or kind not in CONDITION_TYPES:
        raise UnclearField(_UNCLEAR_CONDITION)
    if kind == "weekday":
        if "days" in raw and "weekdays" in raw:
            raise UnclearField(_ASK_DAYS)
        days = parse_weekdays(raw.get("days", raw.get("weekdays")))
        if not days:
            raise UnclearField(_ASK_DAYS)
        return {"type": kind, "days": days}
    if kind == "time_window":
        start, end = (parse_time_of_day(raw.get(field), _ASK_WINDOW) for field in ("from", "to"))
        if start == end:
            raise UnclearField(_ASK_WINDOW)  # Such a window is never open.
        return {"type": kind, "from": start, "to": end}
    if kind in ("person_home", "person_away"):
        return {"type": kind, "who": _who(raw.get("who"), store, person, ())}
    if kind == "device_state":
        entity, state = _text(raw.get("entity")), _text(raw.get("state"))
        if not entity or not state:
            raise UnclearField(_ASK_DEVICE_STATE)
        return {"type": kind, "entity": entity, "state": state}
    return {"type": kind}


def normalise_action(raw: Any, preview: PreviewTool) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise UnclearField(_ASK_WHAT_TO_DO)
    kind = _action_kind(raw)
    if kind == "say":
        text = _text(raw.get("text")) or _text(raw.get("spoken"))
        if not text:
            raise UnclearField(_ASK_WHAT_TO_SAY)
        return {"type": "say", "text": text}
    if kind == "remind":
        text = _text(raw.get("text")) or _text(raw.get("spoken"))
        if not text:
            raise UnclearField(_ASK_REMIND_OF)
        delay = parse_number(raw.get("in_minutes"), 0, 0, 24 * 60, _ASK_DELAY)
        return {"type": "remind", "text": text, "in_minutes": delay}
    if kind == "tool":
        name = _text(raw.get("tool"))
        if name in ROUTINE_TOOLS:
            raise RoutineError(_NOT_IN_A_ROUTINE.fill(name=name))
        arguments = raw.get("arguments")
        if _blank(arguments):
            arguments = {}
        if not isinstance(arguments, dict):
            raise UnclearField(_UNCLEAR_ACTION)
        # Tools may reject the empty values of unused arguments.
        given = {key: value for key, value in arguments.items() if not _blank(value)}
        plan = preview(name, given)
        if plan.problem:
            raise RoutineError(plan.problem)
        action: dict[str, Any] = {"type": "tool", "tool": name, "arguments": given}
        if plan.binding:
            action["binding"] = plan.binding
        spoken = _infinitive(_text(raw.get("spoken"))[:80])
        # An explicit false distinguishes a checked device from older, unmarked steps.
        action["guarded"] = plan.needs_owner
        if plan.text:
            keep_spoken(action, plan.text)
        elif spoken:
            action["spoken"] = _with_details(spoken, name, given)
        return action
    raise UnclearField(_ASK_WHAT_TO_DO)


def keep_spoken(action: dict[str, Any], text: str) -> None:
    """Store what a step does, in both languages if the tool has it: the core may change its language."""
    action["spoken"] = within(text, "de")
    action.pop("spoken_en", None)
    if (english := within(text, "en")) != action["spoken"]:
        action["spoken_en"] = english


def normalise(
    routine: dict[str, Any],
    store: Store,
    person: Person,
    preview: PreviewTool,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """Check and clean what the action agent sent. Raises :class:`RoutineError`.

    Reads only the fields it knows, so :func:`refuse_lost_limits` has to come first.
    """
    conditions, actions = routine.get("conditions"), routine.get("actions")
    clean_trigger = normalise_trigger(routine.get("trigger"), store, person)
    raw_conditions = (
        conditions if isinstance(conditions, list) else [] if _blank(conditions) else [conditions]
    )
    clean_conditions = [normalise_condition(c, store, person) for c in raw_conditions]
    # A sun offset can move the event to another day, when the conditions are checked.
    possible = set(range(7))
    if clean_trigger.get("weekdays") and not clean_trigger.get("offset_minutes"):
        possible.intersection_update(clean_trigger["weekdays"])
    for condition in clean_conditions:
        if condition["type"] == "weekday":
            possible.intersection_update(condition["days"])
    if not possible:
        raise UnclearField(_ASK_DAYS)
    on_certain_days = clean_trigger.get("weekdays") or any(c["type"] == "weekday" for c in clean_conditions)
    if on_certain_days and _starts_at_24(routine):
        raise UnclearField(_ASK_MIDNIGHT)
    raw_actions = actions if isinstance(actions, list) else [actions] if actions else []
    if not raw_actions:
        raise UnclearField(_ASK_WHAT_TO_DO)
    if len(raw_actions) > MAX_ACTIONS:
        raise RoutineError(_TOO_MUCH.fill(most=MAX_ACTIONS))
    clean_actions = [normalise_action(a, preview) for a in raw_actions]
    return clean_trigger, clean_conditions, clean_actions


def _starts_at_24(routine: dict[str, Any]) -> bool:
    """Whether a start is given as 24:00 or midnight, which on a certain day can be either end of it."""
    starts = [part.get("at") for part in _parts_of(routine, "trigger") if _action_kind(part) == "time"]
    starts += [
        part.get("from") for part in _parts_of(routine, "conditions") if _action_kind(part) == "time_window"
    ]
    return any(_read_time(start) == (24, 0) for start in starts)


def limits(cooldown: Any, daily_limit: Any) -> tuple[int, int]:
    """Cooldown in minutes and runs per day. Small numbers may be words, such as "einmal" (decision 165).

    The usual ones apply only if nothing was given.
    """
    return (
        parse_number(number_word(cooldown), DEFAULT_COOLDOWN_MINUTES, 0, 7 * 24 * 60, _ASK_COOLDOWN),
        parse_number(times_per_day(daily_limit), DEFAULT_DAILY_LIMIT, 1, 100, _ASK_DAILY_LIMIT),
    )


def named_limits(routine: dict[str, Any], before: Collection[str] = ()) -> frozenset[str]:
    """The limits to read back: those the model filled in, and those of the draft it changed.

    One of the draft that is missing now is the usual one again. Whether someone wanted that or the
    model forgot it, nobody knows, so the person has to hear it.
    """
    return frozenset(field for field in LIMITS if field in before or not _blank(routine.get(field)))


def describe_limits(agreed: dict[str, int]) -> Phrase:
    """The limits to read back, so each of them is heard."""
    parts: list[Phrase] = []
    cooldown, daily = (agreed.get(field) for field in LIMITS)
    if cooldown == 0:
        parts.append(Phrase("Sie darf sofort wieder laufen.", "It may run again at once."))
    elif cooldown == 1:
        parts.append(
            Phrase(
                "Zwischen zwei Läufen vergeht mindestens eine Minute.",
                "At least one minute passes between two runs.",
            )
        )
    elif cooldown:
        gap = Phrase(
            "Zwischen zwei Läufen vergehen mindestens {minutes} Minuten.",
            "At least {minutes} minutes pass between two runs.",
        )
        parts.append(gap.fill(minutes=cooldown))
    if daily:
        often = Phrase("einmal", "once") if daily == 1 else Phrase("{n}-mal", "{n} times").fill(n=daily)
        most = Phrase("Sie läuft höchstens {often} am Tag.", "It runs at most {often} a day.")
        parts.append(most.fill(often=often))
    return joined(" ", parts)


def on_days(
    trigger: dict[str, Any], conditions: Sequence[dict[str, Any]], days: Collection[int]
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The same routine on other days of the week. They stay in the condition if one names them."""
    chosen = [] if len(set(days)) == 7 else sorted(set(days))
    named = [condition for condition in conditions if condition["type"] == "weekday"]
    others = [condition for condition in conditions if condition["type"] != "weekday"]
    by_clock = trigger["type"] in CLOCK_TRIGGERS
    if by_clock:
        trigger = {**trigger, "weekdays": [] if named else chosen}
    if chosen and (named or not by_clock):
        others.append({"type": "weekday", "days": chosen})
    return trigger, others


def with_text(actions: Sequence[dict[str, Any]], step: int, text: str) -> list[dict[str, Any]]:
    """The same steps with other words in one that says something or reminds of something."""
    if not 0 <= step < len(actions) or actions[step]["type"] not in ("say", "remind"):
        raise RoutineError(_FIXED_STEP)
    if not text.strip():
        raise RoutineError(_NO_TEXT)
    return [{**action, "text": text.strip()} if i == step else action for i, action in enumerate(actions)]


def people_referenced(trigger: dict[str, Any], conditions: Sequence[dict[str, Any]]) -> set[int]:
    """The people a routine watches."""
    return {part["who"] for part in [trigger, *conditions] if isinstance(part.get("who"), int)}


# Reading a routine back -------------------------------------------------------


_EVERY_DAY_TEXT = Phrase("jeden Tag", "every day")


def _days_text(days: Sequence[int]) -> str:
    if not days:
        return ""
    if list(days) == [0, 1, 2, 3, 4]:
        return Phrase("Montag bis Freitag", "Monday to Friday")
    if list(days) == [5, 6]:
        return Phrase("am Wochenende", "at the weekend")
    return Phrase("am ", "on ") + listed([clock.spoken_weekday(day) for day in days])


_SOMEBODY = Phrase("jemand", "somebody")


class Names:
    def __init__(self, store: Store, person: Person | None, lost: Collection[int] = ()) -> None:
        """``lost`` are the numbers that meant someone who was removed (``RoutineBook.lost_people``)."""
        self._store, self._person, self._lost = store, person, lost

    def lost(self, who: Any) -> bool:
        return who in self._lost

    def subject(self, who: Any) -> tuple[str, bool]:
        """A name, and whether it is the person Pebbo talks to (who is addressed as "du")."""
        if self.lost(who):
            return Phrase("eine gelöschte Person", "a removed person"), False
        if self._person is not None and who == self._person.id:
            return Phrase("du", "you"), True
        if who == "anyone":
            return _SOMEBODY, False
        if who == "first":
            return Phrase("die erste Person", "the first person"), False
        if who == "last":
            return Phrase("die letzte Person", "the last person"), False
        found = self._store.person(who) if isinstance(who, int) else None
        return (found.name if found else _SOMEBODY), False


def describe_trigger(trigger: dict[str, Any], names: Names, *, every_day: bool = True) -> tuple[str, bool]:
    """The trigger, and whether it is a "wenn" or "when" clause (otherwise a time phrase).

    A time phrase without days begins with "jeden Tag", unless a condition names the days.
    """
    kind = trigger["type"]
    days = _days_text(trigger.get("weekdays", [])) or (_EVERY_DAY_TEXT if every_day else "")
    days = days + " " if days else days
    if kind == "time":
        return days + Phrase("um {at}", "at {at}").fill(at=trigger["at"]), False
    if kind in ("sunrise", "sunset"):
        event = _SUN_EVENTS[kind]
        offset = int(trigger.get("offset_minutes", 0))
        if offset == 0:
            return days + Phrase("bei ", "at ") + event, False
        side = Phrase("nach", "after") if offset > 0 else Phrase("vor", "before")
        when = Phrase("{minutes} Minuten {side} {event}", "{minutes} minutes {side} {event}")
        return days + when.fill(minutes=abs(offset), side=side, event=event), False
    if kind in ("arrive", "leave"):
        subject, addressed = names.subject(trigger["who"])
        if kind == "arrive":
            come = Phrase("heimkommst", "come home") if addressed else Phrase("heimkommt", "comes home")
        else:
            come = Phrase("gehst", "leave") if addressed else Phrase("geht", "leaves")
        return Phrase("wenn {subject} {come}", "when {subject} {come}").fill(subject=subject, come=come), True
    if trigger.get("to"):
        changes = Phrase("wenn {entity} auf «{to}» wechselt", "when {entity} changes to «{to}»")
        return changes.fill(entity=trigger["entity"], to=trigger["to"]), True
    return Phrase("wenn {entity} sich ändert", "when {entity} changes").fill(entity=trigger["entity"]), True


def describe_condition(condition: dict[str, Any], names: Names) -> str:
    kind = condition["type"]
    if kind == "weekday":
        days = condition.get("days", [])
        if days == [0, 1, 2, 3, 4]:
            return Phrase("es ein Werktag ist", "it is a weekday")
        if days == [5, 6]:
            return Phrase("Wochenende ist", "it is the weekend")
        if not days:
            return Phrase("es ein Tag ist", "it is a day")
        named = joined(Phrase(" oder ", " or "), [clock.spoken_weekday(day) for day in days])
        return Phrase("es {days} ist", "it is {days}").fill(days=named)
    if kind == "time_window":
        window = Phrase("es zwischen {start} und {end} ist", "it is between {start} and {end}")
        return window.fill(start=condition["from"], end=condition["to"])
    if kind == "quiet_hours":
        return Phrase("gerade Ruhezeit ist", "it is quiet hours")
    if kind == "outside_quiet_hours":
        return Phrase("gerade keine Ruhezeit ist", "it is not quiet hours")
    if kind in ("person_home", "person_away"):
        subject, addressed = names.subject(condition["who"])
        verb = Phrase("bist", "are") if addressed else Phrase("ist", "is")
        where = Phrase("da", "at home") if kind == "person_home" else Phrase("weg", "away")
        return Phrase("{who} {where} {verb}", "{who} {verb} {where}").fill(
            who=subject, where=where, verb=verb
        )
    if kind == "nobody_home":
        return Phrase("niemand mehr da ist", "nobody is at home any more")
    if kind == "nobody_else_home":  # Only what the first person who comes needs, see ``RoutineEngine.run``.
        return Phrase("sonst niemand da ist", "nobody else is at home")
    if kind == "someone_home":
        return Phrase("jemand da ist", "somebody is at home")
    state = Phrase("{entity} «{state}» ist", "{entity} is «{state}»")
    return state.fill(entity=condition["entity"], state=condition["state"])


def describe_action(action: dict[str, Any], first: bool) -> str:
    """An action as a verb phrase. The first one carries the subject "ich" or "I'll"."""
    kind = action["type"]
    subject = Phrase(" ich", "I'll ") if first else ""
    if kind == "say":
        return Phrase("sage{ich} «{text}»", "{ich}say «{text}»").fill(ich=subject, text=action["text"])
    if kind == "remind":
        later = int(action.get("in_minutes", 0))
        when = Phrase(" {n} Minuten später", " {n} minutes later").fill(n=later) if later else ""
        remind = Phrase("erinnere{ich} dich{when} an «{text}»", "{ich}remind you{when} of «{text}»")
        return remind.fill(ich=subject, when=when, text=action["text"])
    spoken = str(action.get("spoken") or "").strip().rstrip(".")
    if spoken:
        # Without English words the step is older, or its words are the model's.
        does = Phrase(spoken, str(action.get("spoken_en") or spoken).strip().rstrip("."))
        return Phrase("werde{ich} {does}", "{ich}{does}").fill(ich=subject, does=does)
    arguments = ", ".join(f"{key}: {value}" for key, value in action.get("arguments", {}).items())
    detail = f" ({arguments})" if arguments else ""
    use = Phrase("nutze{ich} «{tool}»{detail}", "{ich}use «{tool}»{detail}")
    return use.fill(ich=subject, tool=action["tool"], detail=detail)


def describe(
    trigger: dict[str, Any],
    conditions: Sequence[dict[str, Any]],
    actions: Sequence[dict[str, Any]],
    report: bool,
    store: Store,
    person: Person | None,
    lost: Collection[int] = (),
) -> str:
    """The routine as one or two sentences, addressed to ``person``.

    They always say the days: those of the trigger or of a condition, otherwise "jeden Tag".
    """
    names = Names(store, person, lost)
    every_day = all(c["type"] != "weekday" for c in conditions)
    when, clause = describe_trigger(trigger, names, every_day=every_day)
    checks = [describe_condition(c, names) for c in conditions]
    doing = [describe_action(a, i == 0) for i, a in enumerate(actions)]
    both = Phrase(" und ", " and ")
    if clause:
        when = _EVERY_DAY_TEXT + ", " + when if every_day else when
        head = joined(both, [when, *checks]) + ","
    elif checks:
        head = when + Phrase(", wenn ", ", if ") + joined(both, checks) + ","
    else:
        head = when + Phrase("", ",")
    sentence = capitalised(head + " " + listed(doing) + ".")
    if report:
        sentence += Phrase(" Danach sage ich, was ich getan habe.", " Afterwards I'll say what I did.")
    return sentence


def short_days() -> tuple[str, ...]:
    return _SHORT_DAYS
