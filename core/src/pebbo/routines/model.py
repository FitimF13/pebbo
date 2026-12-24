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
small models produce and turns them into the stored format, or explains in German what is
missing. :func:`describe` reads a routine back in natural German, always from the stored
parts. What a tool action does comes from the tool (:class:`~pebbo.tools.registry.Preview`), or
its name and arguments are read back too, so the person hears what will really run.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Collection, Sequence
from typing import Any

from pebbo import clock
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
MAX_ACTIONS = 10

_SHORT_DAYS = ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So")
_DAY_NAMES = {
    name: day
    for day, names in enumerate(
        (
            ("mo", "montag", "montags", "mon", "monday", "mondays"),
            ("di", "dienstag", "dienstags", "tue", "tues", "tuesday", "tuesdays"),
            ("mi", "mittwoch", "mittwochs", "wed", "weds", "wednesday", "wednesdays"),
            ("do", "donnerstag", "donnerstags", "thu", "thur", "thurs", "thursday", "thursdays"),
            ("fr", "freitag", "freitags", "fri", "friday", "fridays"),
            ("sa", "samstag", "samstags", "sonnabend", "sonnabends", "sat", "saturday", "saturdays"),
            ("so", "sonntag", "sonntags", "sun", "sunday", "sundays"),
        )
    )
    for name in names
}
_WORKDAYS = (
    "werktag", "werktags", "werktage", "werktagen", "wochentag", "wochentags", "wochentage",
    "wochentagen", "arbeitstag", "arbeitstags", "arbeitstage", "arbeitstagen", "mo-fr",
    "montag bis freitag", "weekday", "weekdays", "workday", "workdays", "mon-fri", "monday to friday",
)  # fmt: skip
_WEEKEND = ("wochenende", "wochenenden", "wochenends", "am wochenende", "weekend", "weekends", "sa-so")
_EVERY_DAY = ("täglich", "taeglich", "jeden tag", "daily", "every day", "alle tage", "immer")
_ASK_DAYS = "An welchen Wochentagen soll die Routine laufen?"
_UNCLEAR_CONDITION = "Eine Bedingung habe ich nicht verstanden."
# Every field of the format. Texts, names and devices in them may contain a day without meaning one.
FORMAT_FIELDS = frozenset(
    [
        "name",
        "text",
        "trigger",
        "conditions",
        "actions",
        "report",
        "affects_others",
        "cooldown_minutes",
        "daily_limit",
        "type",
        "at",
        "weekdays",
        "offset_minutes",
        "who",
        "entity",
        "to",
        "days",
        "from",
        "state",
        "in_minutes",
        "tool",
        "arguments",
        "spoken",
    ]
)
_DAY_FIELD = re.compile(r"day|tag(?:e|en|s)?(?![a-z])|mittwoch|sonnabend|wochenende|weekend", re.IGNORECASE)
_CONDITION_FIELD = re.compile(r"condition|bedingung", re.IGNORECASE)
_SELF = {"", "ich", "mich", "mir", "me", "self", "selbst", "du", "dich"}
_ANYONE = {"jemand", "irgendwer", "irgendjemand", "anyone", "someone", "egal", "wer auch immer", "alle"}
_LAST = {"letzte", "der letzte", "die letzte", "letzter", "last", "niemand mehr", "zuletzt"}
_FIRST = {"erste", "der erste", "die erste", "erster", "first"}


class RoutineError(ValueError):
    """A routine that cannot be saved. The message is German and spoken to the person."""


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


def _clock_text(value: Any) -> str:
    hour, minute = clock.parse_clock_time(_text(value))
    return f"{hour:02d}:{minute:02d}"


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
            raise RoutineError(_ASK_DAYS)
        elif item in _DAY_NAMES:
            days.add(_DAY_NAMES[item])
        elif item in _WORKDAYS:
            days.update(range(5))
        elif item in _WEEKEND:
            days.update((5, 6))
        elif item in _EVERY_DAY and len(items) == 1:
            return []
        else:
            raise RoutineError(_ASK_DAYS)
    return [] if len(days) == 7 else sorted(days)


def _names_a_day(value: Any) -> bool:
    items = value if isinstance(value, list) else re.split(r"[,;/]", value) if isinstance(value, str) else []
    names = {item.strip().lower().removesuffix(".") for item in items if isinstance(item, str)}
    return not names.isdisjoint({*_DAY_NAMES, *_WORKDAYS, *_WEEKEND})


def _refuse_lost_days(value: Any, tool_fields: ToolFields, place: str = "routine") -> None:
    """Ask when days or conditions stand where nothing reads them. Dropping them would allow more days.

    This one walk covers everything the model sent. ``place`` is the field a part came in, or
    ``"unread"`` for whatever the format does not know.
    """
    if isinstance(value, list):
        for item in value:
            _refuse_lost_days(item, tool_fields, place)
    if not isinstance(value, dict):
        return
    kind = _text(value.get("type")).lower()
    part = place in ("trigger", "conditions", "actions")
    read: Collection[str] = ()
    if place == "trigger" and kind in CLOCK_TRIGGERS:
        read = ("weekdays",)
    elif place == "conditions" and kind == "weekday":
        read = ("days", "weekdays")
    for field, inner in value.items():
        if field in read:
            continue
        if _DAY_FIELD.search(field):
            # Where days are never read, a blank one or "every day" loses nothing.
            if read or not part or parse_weekdays(inner):
                raise RoutineError(_ASK_DAYS)
        elif field not in FORMAT_FIELDS and _names_a_day(inner):
            raise RoutineError(_ASK_DAYS)
        if place == "actions" and field == "arguments" and isinstance(inner, dict):
            # A day that a tool asks for is the tool's.
            known = tool_fields(_text(value.get("tool")))
            inner = {name: given for name, given in inner.items() if name not in known}
        inside = place == "routine" and field in ("trigger", "conditions", "actions")
        _refuse_lost_days(inner, tool_fields, field if inside else "unread")
        if inner and not inside and _CONDITION_FIELD.search(field):
            raise RoutineError(_UNCLEAR_CONDITION)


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
        raise RoutineError(f"Wen meinst du mit «{_text(value)}»? Diese Person kenne ich nicht.")
    return found.id


def sun_configured() -> bool:
    return bool(os.environ.get("PEBBO_LATITUDE") and os.environ.get("PEBBO_LONGITUDE"))


def normalise_trigger(raw: Any, store: Store, person: Person) -> dict[str, Any]:
    if isinstance(raw, str):
        raw = {"type": raw}
    if not isinstance(raw, dict) or not raw.get("type"):
        raise RoutineError("Mir fehlt noch, wann die Routine starten soll.")
    kind = _text(raw.get("type")).lower()
    if kind not in TRIGGER_TYPES:
        raise RoutineError("Mir fehlt noch, wann die Routine starten soll.")
    if kind == "time":
        if not raw.get("at"):
            raise RoutineError("Um welche Uhrzeit soll das passieren?")
        try:
            at = _clock_text(raw["at"])
        except ValueError as error:
            raise RoutineError(str(error)) from error
        return {"type": "time", "at": at, "weekdays": parse_weekdays(raw.get("weekdays", []))}
    if kind in ("sunrise", "sunset"):
        if not sun_configured():
            raise RoutineError(
                "Für Sonnenaufgang und Sonnenuntergang braucht Pebbo den Standort. Der Besitzer kann ihn in "
                "den Einstellungen mit PEBBO_LATITUDE und PEBBO_LONGITUDE eintragen."
            )
        offset = _int(raw.get("offset_minutes"), 0, -720, 720)
        return {"type": kind, "offset_minutes": offset, "weekdays": parse_weekdays(raw.get("weekdays", []))}
    if kind in ("arrive", "leave"):
        allowed = ("anyone", "first") if kind == "arrive" else ("anyone", "last")
        return {"type": kind, "who": _who(raw.get("who"), store, person, allowed)}
    entity = _text(raw.get("entity"))
    if not entity:
        raise RoutineError("Welches Gerät meinst du?")
    trigger: dict[str, Any] = {"type": "device", "entity": entity}
    if _text(raw.get("to")):
        trigger["to"] = _text(raw.get("to"))
    return trigger


def normalise_condition(raw: Any, store: Store, person: Person) -> dict[str, Any]:
    if isinstance(raw, str):
        raw = {"type": raw}
    kind = _text(raw.get("type") if isinstance(raw, dict) else "").lower()
    if not isinstance(raw, dict) or kind not in CONDITION_TYPES:
        raise RoutineError(_UNCLEAR_CONDITION)
    if kind == "weekday":
        if "days" in raw and "weekdays" in raw:
            raise RoutineError(_ASK_DAYS)
        days = parse_weekdays(raw.get("days", raw.get("weekdays")))
        if not days:
            raise RoutineError(_ASK_DAYS)
        return {"type": kind, "days": days}
    if kind == "time_window":
        try:
            start, end = _clock_text(raw.get("from")), _clock_text(raw.get("to"))
        except ValueError as error:
            raise RoutineError("Von wann bis wann soll das gelten?") from error
        return {"type": kind, "from": start, "to": end}
    if kind in ("person_home", "person_away"):
        return {"type": kind, "who": _who(raw.get("who"), store, person, ())}
    if kind == "device_state":
        entity, state = _text(raw.get("entity")), _text(raw.get("state"))
        if not entity or not state:
            raise RoutineError("Welches Gerät in welchem Zustand meinst du?")
        return {"type": kind, "entity": entity, "state": state}
    return {"type": kind}


def normalise_action(raw: Any, preview: PreviewTool) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise RoutineError("Was soll ich dann tun?")
    kind = _text(raw.get("type")).lower()
    if not kind and raw.get("tool"):
        kind = "tool"
    if kind == "say":
        text = _text(raw.get("text")) or _text(raw.get("spoken"))
        if not text:
            raise RoutineError("Was soll ich dann sagen?")
        return {"type": "say", "text": text}
    if kind == "remind":
        text = _text(raw.get("text")) or _text(raw.get("spoken"))
        if not text:
            raise RoutineError("Woran soll ich dich dann erinnern?")
        return {"type": "remind", "text": text, "in_minutes": _int(raw.get("in_minutes"), 0, 0, 24 * 60)}
    if kind == "tool":
        name = _text(raw.get("tool"))
        if name in ROUTINE_TOOLS:
            raise RoutineError(f"Das kann ich in einer Routine noch nicht: {name}.")
        arguments = raw.get("arguments")
        # Small models fill unused arguments with empty values, which tools may reject.
        given = {
            key: value
            for key, value in (arguments if isinstance(arguments, dict) else {}).items()
            if value not in (None, "", [], {})
        }
        plan = preview(name, given)
        if plan.problem:
            raise RoutineError(plan.problem)
        action: dict[str, Any] = {"type": "tool", "tool": name, "arguments": given}
        spoken = _infinitive(_text(raw.get("spoken"))[:80])
        if plan.needs_owner:
            action["guarded"] = True
        if plan.text:
            action["spoken"] = plan.text
        elif spoken:
            action["spoken"] = _with_details(spoken, name, given)
        return action
    raise RoutineError("Was soll ich dann tun?")


def normalise(
    routine: dict[str, Any],
    store: Store,
    person: Person,
    preview: PreviewTool,
    tool_fields: ToolFields,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """Check and clean what the action agent sent. Raises :class:`RoutineError`."""
    conditions, actions = routine.get("conditions"), routine.get("actions")
    clean_trigger = normalise_trigger(routine.get("trigger"), store, person)
    raw_conditions = conditions if isinstance(conditions, list) else [conditions] if conditions else []
    clean_conditions = [normalise_condition(c, store, person) for c in raw_conditions]
    _refuse_lost_days(routine, tool_fields)
    # A sun offset can move the event to another day, when the conditions are checked.
    possible = set(range(7))
    if clean_trigger.get("weekdays") and not clean_trigger.get("offset_minutes"):
        possible.intersection_update(clean_trigger["weekdays"])
    for condition in clean_conditions:
        if condition["type"] == "weekday":
            possible.intersection_update(condition["days"])
    if not possible:
        raise RoutineError(_ASK_DAYS)
    raw_actions = actions if isinstance(actions, list) else [actions] if actions else []
    if not raw_actions:
        raise RoutineError("Was soll ich dann tun?")
    if len(raw_actions) > MAX_ACTIONS:
        raise RoutineError(f"Eine Routine kann höchstens {MAX_ACTIONS} Dinge tun.")
    clean_actions = [normalise_action(a, preview) for a in raw_actions]
    return clean_trigger, clean_conditions, clean_actions


def _int(value: Any, default: int, low: int, high: int) -> int:
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


def limits(cooldown: Any, daily_limit: Any) -> tuple[int, int]:
    """Cooldown in minutes and runs per day, within sensible bounds."""
    return (
        _int(cooldown, DEFAULT_COOLDOWN_MINUTES, 0, 7 * 24 * 60),
        _int(daily_limit, DEFAULT_DAILY_LIMIT, 1, 100),
    )


def describe_limits(cooldown: int, daily: int) -> str:
    """The limits in German when they are not the usual ones, so an invented limit is heard."""
    parts = []
    if cooldown == 0:
        parts.append("Sie darf sofort wieder laufen.")
    elif cooldown != DEFAULT_COOLDOWN_MINUTES:
        parts.append(f"Zwischen zwei Läufen vergehen mindestens {cooldown} Minuten.")
    if daily != DEFAULT_DAILY_LIMIT:
        parts.append(f"Sie läuft höchstens {daily}-mal am Tag.")
    return " ".join(parts)


def people_referenced(trigger: dict[str, Any], conditions: Sequence[dict[str, Any]]) -> set[int]:
    """The people a routine watches."""
    return {part["who"] for part in [trigger, *conditions] if isinstance(part.get("who"), int)}


# Reading a routine back -------------------------------------------------------


def _days_text(days: Sequence[int]) -> str:
    if not days:
        return ""
    if list(days) == [0, 1, 2, 3, 4]:
        return "Montag bis Freitag"
    if list(days) == [5, 6]:
        return "am Wochenende"
    names = [clock.WEEKDAYS[day] for day in days]
    return "am " + (names[0] if len(names) == 1 else ", ".join(names[:-1]) + " und " + names[-1])


def _join(parts: Sequence[str]) -> str:
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " und " + parts[-1]


class Names:
    def __init__(self, store: Store, person: Person | None) -> None:
        self._store, self._person = store, person

    def subject(self, who: Any) -> tuple[str, bool]:
        """A name, and whether it is the person Pebbo talks to (who is addressed as "du")."""
        if self._person is not None and who == self._person.id:
            return "du", True
        if who == "anyone":
            return "jemand", False
        if who == "first":
            return "die erste Person", False
        if who == "last":
            return "die letzte Person", False
        found = self._store.person(who) if isinstance(who, int) else None
        return (found.name if found else "jemand"), False


def describe_trigger(trigger: dict[str, Any], names: Names) -> tuple[str, bool]:
    """The trigger in German, and whether it is a "wenn" clause (otherwise a time phrase)."""
    kind = trigger["type"]
    if kind == "time":
        days = _days_text(trigger.get("weekdays", []))
        return (f"{days} um {trigger['at']}" if days else f"jeden Tag um {trigger['at']}"), False
    if kind in ("sunrise", "sunset"):
        event = "Sonnenaufgang" if kind == "sunrise" else "Sonnenuntergang"
        offset = int(trigger.get("offset_minutes", 0))
        when = (
            f"bei {event}"
            if offset == 0
            else f"{abs(offset)} Minuten {'nach' if offset > 0 else 'vor'} {event}"
        )
        days = _days_text(trigger.get("weekdays", []))
        return (f"{days} {when}" if days else f"jeden Tag {when}"), False
    if kind in ("arrive", "leave"):
        subject, addressed = names.subject(trigger["who"])
        if kind == "arrive":
            return f"wenn {subject} {'heimkommst' if addressed else 'heimkommt'}", True
        return f"wenn {subject} {'gehst' if addressed else 'geht'}", True
    target = f" auf «{trigger['to']}» wechselt" if trigger.get("to") else " sich ändert"
    return f"wenn {trigger['entity']}{target}", True


def describe_condition(condition: dict[str, Any], names: Names) -> str:
    kind = condition["type"]
    if kind == "weekday":
        days = condition.get("days", [])
        if days == [0, 1, 2, 3, 4]:
            return "es ein Werktag ist"
        if days == [5, 6]:
            return "Wochenende ist"
        return "es " + " oder ".join(clock.WEEKDAYS[d] for d in days) + " ist" if days else "es ein Tag ist"
    if kind == "time_window":
        return f"es zwischen {condition['from']} und {condition['to']} ist"
    if kind == "quiet_hours":
        return "gerade Ruhezeit ist"
    if kind == "outside_quiet_hours":
        return "gerade keine Ruhezeit ist"
    if kind in ("person_home", "person_away"):
        subject, addressed = names.subject(condition["who"])
        verb = "bist" if addressed else "ist"
        return f"{subject} {'da' if kind == 'person_home' else 'weg'} {verb}"
    if kind == "nobody_home":
        return "niemand mehr da ist"
    if kind == "someone_home":
        return "jemand da ist"
    return f"{condition['entity']} «{condition['state']}» ist"


def describe_action(action: dict[str, Any], first: bool) -> str:
    """An action as a verb phrase. The first one carries the subject "ich"."""
    kind = action["type"]
    if kind == "say":
        return f"sage ich «{action['text']}»" if first else f"sage «{action['text']}»"
    if kind == "remind":
        later = int(action.get("in_minutes", 0))
        when = f" {later} Minuten später" if later else ""
        return (
            f"erinnere ich dich{when} an «{action['text']}»"
            if first
            else f"erinnere dich{when} an «{action['text']}»"
        )
    spoken = str(action.get("spoken") or "").strip().rstrip(".")
    if spoken:
        return f"werde ich {spoken}" if first else f"werde {spoken}"
    arguments = ", ".join(f"{key}: {value}" for key, value in action.get("arguments", {}).items())
    detail = f" ({arguments})" if arguments else ""
    return f"nutze ich «{action['tool']}»{detail}" if first else f"nutze «{action['tool']}»{detail}"


def describe(
    trigger: dict[str, Any],
    conditions: Sequence[dict[str, Any]],
    actions: Sequence[dict[str, Any]],
    report: bool,
    store: Store,
    person: Person | None,
) -> str:
    """The routine as one or two German sentences, addressed to ``person``."""
    names = Names(store, person)
    when, clause = describe_trigger(trigger, names)
    checks = [describe_condition(c, names) for c in conditions]
    doing = [describe_action(a, i == 0) for i, a in enumerate(actions)]
    if clause:
        head = when + (" und " + " und ".join(checks) if checks else "") + ","
    else:
        head = when + (", wenn " + " und ".join(checks) + "," if checks else "")
    sentence = f"{head} {_join(doing)}."
    sentence = sentence[:1].upper() + sentence[1:]
    if report:
        sentence += " Danach sage ich, was ich getan habe."
    return sentence


def short_days() -> tuple[str, ...]:
    return _SHORT_DAYS
