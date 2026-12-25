"""How people and models write days, numbers and limits: intervals, exceptions and gaps.

A routine knows days of the week, a gap between runs and a daily limit. It knows no intervals
("every second Monday") and no holidays, dates or seasons (decision 165). A model that is asked for one
still writes it somewhere. :func:`limits_in` recognises it there by the name of the field and by its words.
The words of the calendar are lists. What makes a limit of them is the form: "nicht an ...", "nur im ...",
"bis ...". A field that merely mentions one is ordinary text: "Licht für die Feiertage" limits nothing.

The patterns see folded text: small letters, no umlauts, and spaces for underscores and hyphens. Only
"14-täglich" and compounds of the calendar such as "August-Ordner" become one word, the latter not in
``not_possible``, triggers and conditions, where the mere word is enough. The month "May" becomes "mai".
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from typing import Any, Literal, NamedTuple

# Where a text stands. "when" can only say when a routine runs, so there a mere "Feiertage" is a limit.
# "speech" is a name or what Pebbo says it does. There only a whole phrase is one. "own limit" is the gap or
# the daily limit itself, whose number is read elsewhere.
Place = Literal["when", "field", "speech", "own limit"]


class Limit(NamedTuple):
    """What a field limits.

    A "gap" is an interval of minutes or hours, which a gap between runs may hold. "times a day" asks
    for several runs, a "daily limit" only allows them. "weekly" is a rhythm without a number.
    """

    kind: Literal[
        "interval", "weekly", "days a week", "times a week", "gap", "cooldown", "times a day", "daily limit",
        "exception", "other exception",
    ]  # fmt: skip
    # Minutes of a gap, otherwise days or runs. ``None`` if the words do not tell.
    number: int | None = None
    # Whether fewer days a week are fine, too.
    most: bool = False


DAY_NAMES = {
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
WORKDAYS = (
    "werktag", "werktags", "werktage", "werktagen", "wochentag", "wochentags", "wochentage",
    "wochentagen", "arbeitstag", "arbeitstags", "arbeitstage", "arbeitstagen", "mo-fr",
    "montag bis freitag", "weekday", "weekdays", "workday", "workdays", "mon-fri", "monday to friday",
)  # fmt: skip
NUMBERS = {
    1: "ein eins eine einen one",
    2: "zwei zwo two",
    3: "drei three",
    4: "vier four",
    5: "fünf fuenf five",
    6: "sechs six",
    7: "sieben seven",
    8: "acht eight",
    9: "neun nine",
    10: "zehn ten",
    11: "elf eleven",
    12: "zwölf zwoelf twelve",
    15: "fünfzehn fuenfzehn fifteen",
    20: "zwanzig twenty",
    30: "dreissig thirty",
    60: "sechzig sixty",
}


def split_words(name: str) -> str:
    """The words of a name: ``intervalWeeks`` becomes "interval Weeks"."""
    return re.sub(r"(?<=[a-zäöü])(?=[A-Z])", " ", name)


def fold(text: str) -> str:
    """Text as the patterns here expect it. "14-täglich" becomes one word."""
    text = re.sub(r"-(?=(?i:täg|taeg|wöch|woech|monat)lich)", "", split_words(text)).casefold()
    for umlaut, letters in (("ä", "ae"), ("ö", "oe"), ("ü", "ue")):
        text = text.replace(umlaut, letters)
    return " ".join(re.sub(r"[_\-–\"'’«»„“”!?]", " ", text).split())


def _any(words: Iterable[str]) -> str:
    return "|".join(sorted(words, key=len, reverse=True))


# Numbers ----------------------------------------------------------------------

_WORDS = {fold(word): number for number, words in NUMBERS.items() for word in words.split()}
_ONCE = {"once": 1, "twice": 2, "thrice": 3}
_NUMBER = rf"(?:[0-9]{{1,6}}|{_any(_WORDS)})"
_PER_DAY = r"(?:(?:am|pro|je|a|per|each|every) (?:tag|day)|taeglich|daily)"
_PER_WEEK = (
    r"(?:(?:in der|die|pro|je|jede|a|per|each|every) (?:einzelne |single )?(?:woche|week)"
    r"|woechentlich|weekly)"
)
_AT_MOST = r"(?:hoechstens|maximal|max(?:imum)?\.?|limit|nur|at most|up to|only)"
_TIMES = rf"(?:(?P<number>{_NUMBER})(?P<times> ?(?:mal|x|times?))?|(?P<once>{_any(_ONCE)}))"
_LETTER = re.compile(r"[^\W\d_]")
_DAILY_LIMIT = re.compile(rf"(?:{_AT_MOST} )?{_TIMES}(?: {_PER_DAY})?")
_RUNS = rf"(?P<most>\b{_AT_MOST} )?(?<![:.0-9])\b{_TIMES}(?P<days> (?:tage?n?|days?))?"
_A_DAY = re.compile(rf"{_RUNS} {_PER_DAY}\b")
_A_WEEK = re.compile(rf"{_RUNS} {_PER_WEEK}\b")
_DAYS_A_WEEK_NAME = re.compile(rf"\b(?:days?|tage?n?) {_PER_WEEK}\b")

# Intervals --------------------------------------------------------------------

_SEVERAL = _any(word for word, number in _WORDS.items() if number > 1)
_MANY = rf"(?:[2-9]|[1-9][0-9]+|paar|few|couple of|{_SEVERAL})"
_DAY = rf"(?:(?:{_any(fold(name) for name in (*DAY_NAMES, *WORKDAYS) if name.isalpha())})(?:(?<=tag)en?)?)"
_UNIT = (
    rf"(?:{_DAY}|tage?n?|wochen?|wochenenden?|monate?n?|jahre?n?|quartale?|abende?|morgen|naechte?|nacht|mal"
    r"|days?|weeks?|weekends?|fortnights?|months?|years?|quarters?|evenings?|mornings?|nights?|times?)\b"
)
_SHORT = r"(?:stunden?|minuten?|sekunden?|hours?|minutes?|mins?|seconds)\b"
_ORDINAL = (
    r"(?:(?:erst|zweit|dritt|viert|fuenft|sechst|siebt|acht|neunt|zehnt|letzt|uebernaechst)e[nrsm]?"
    r"|[0-9]{1,2}(?:\.|st|nd|rd|th)|first|second|third|fourth|fifth|sixth|last|other|alternate)"
)
_ORDINALS = rf"{_ORDINAL}(?:(?: und| oder| and| or|,) (?:jeden )?{_ORDINAL}){{0,4}}"
_EVERY = r"\b(?:every|each|alle|jede[nrsm]?)"
_OF_THE_MONTH = r"(?:im|des|of the|in the|of each|of every|in jedem) (?:monate?s?|month|jahre?s?|year)\b"
_INTERVAL = re.compile(
    rf"{_EVERY} {_MANY} {_UNIT}|{_EVERY} {_ORDINALS} {_UNIT}"
    rf"|{_EVERY} (?:1 |one |einen? )?(?:monate?s?|jahre?s?|quartal|months?|years?|quarters?)\b"
    rf"|\b{_ORDINALS} {_DAY} {_OF_THE_MONTH}|\b(?:am|on the) {_ORDINAL} {_OF_THE_MONTH}"
    r"|(?:mal|x|times|once|twice) (?:im|pro|a|per) (?:monat|jahr|month|year)\b"
    rf"|\b(?:abstand von|interval of) {_MANY} {_UNIT}"
    r"|\b(?:un)?geraden? (?:kalender)?wochen?\b|\b(?:odd|even|alternate|alternating) (?:calendar )?weeks?\b"
    r"|\b(?:monatlich|vierteljaehrlich|halbjaehrlich|jaehrlich|monthly|quarterly|yearly|annually)\b"
    # As one word. "Um zwei täglich" names a time.
    rf"|\b(?:{_MANY}|vierzehn)(?:woechentlich|taeglich|monatlich)\b|\b(?:14|vierzehn) ?taegig\b"
    r"|\b(?:bi ?weekly|bi ?monthly|fortnightly)\b|\binterval ?= ?(?:[2-9]|[1-9][0-9])"
    r"|\b(?:day|weekday|week|tag|wochentag) of (?:the )?(?:month|year)\b"
)
_EVERY_WEEK = re.compile(
    rf"{_EVERY} (?:1 |one |einen? |einzelne |single )?(?:woche|week)\b|\b(?:woechentlich|weekly)\b"
)
_GAP = re.compile(
    rf"{_EVERY} (?:{_NUMBER} |halbe |half (?:an )?|{_ORDINAL} )?{_SHORT}"
    r"|\b(?:halb)?stuendlich\b|\b(?:half )?hourly\b|\bminuetlich\b"
)
_COOLDOWN = re.compile(
    rf"\b(?:{_NUMBER}|an) {_SHORT} (?:pause|abstand|dazwischen|apart|between)\b"
    rf"|\b(?:pause|abstand|gap) (?:von|of) {_NUMBER} {_SHORT}"
)
_AT_LEAST = re.compile(r"\b(?:mindestens|at least)\b")
_LENGTH = re.compile(
    rf"\b(?P<number>{_NUMBER}|halbe|half(?: an)?|an|every|each|jede|pro|per)"
    r" (?P<unit>stunde|hour|min|sekunde|seconds)"
)

# Holidays, dates and seasons --------------------------------------------------

_FREE_DAY = (
    r"(?:\w*(?:ferien|feiertag|urlaub|brueckentag)(?:s|en?|tage?n?|zeit|wochen?)?"
    r"|weihnacht(?:en|stage?n?)|heilig ?abend|silvester|neujahr(?:stage?n?)?|kar ?freitag"
    r"|christi himmelfahrt|(?<=\ban )auffahrt|(?:oster|pfingst)(?:n|en| ?(?:sonntag|montag|tage?n?))"
    r"|holidays?|vacations?|christmas|easter|new year)\b"
)
_SHORT_MONTH = r"(?:jan|feb|maer|mar|apr|jun|jul|aug|sept?|o[kc]t|nov|de[zc])\b\.?"
# A short month may be a name or a word, so it counts after "in" or "im". "Only in Jan's room" is none.
_MONTH = (
    r"(?:(?:januar|februar|maerz|april|mai|jun[ie]|jul[iy]|august|september|o[kc]tober|november|de[zc]ember"
    rf"|january|february|march)\b|(?:(?<=\bin )|(?<=\bim )){_SHORT_MONTH})(?! s\b)"
)
_SEASON = r"(?:fruehling|fruehjahr|sommer|herbst|winter|spring|summer|autumn)s?(?:zeit|monate?n?|halbjahr)?\b"
_DAY_NUMBER = r"(?:0?[1-9]|[12][0-9]|3[01])"
_DAY_ENDING = r"(?:\.|st|nd|rd|th)?"
_MONTH_NUMBER = r"(?:0?[1-9]|1[0-2])"
_DATE_MONTH = rf"(?:{_MONTH}|{_SHORT_MONTH})"
_TO_NEXT = r"(?:(?: bis| to| und| and|,)? |,)"
# "May" is the month with a day, before another month, after a word for a time or a limit, before a year at
# the start, and alone. Otherwise it is the verb.
_MAY = re.compile(
    r"^may(?=$| [0-9]{4}\b)|(?P<before>\b(?:in|from|until|till|during|between|except|only"
    rf"|{_MONTH} (?:and|to)|(?<![:.]){_DAY_NUMBER}{_DAY_ENDING}(?: of)?) )may\b"
    rf"|\bmay(?= {_DAY_NUMBER}(?:st|nd|rd|th)?\b|{_TO_NEXT}{_DATE_MONTH})"
)
# In a field that can only say when, also at the start and after a short month ("Oct-May only").
_MAY_IN_TIME = re.compile(rf"(^|\b{_DATE_MONTH}{_TO_NEXT})may\b")
_ON_THE = r"(?:(?<=\bam )|(?<=\bdem )|(?<=\bden ))"
_DATE = (
    rf"(?:\b[0-9]{{4}} [0-9]{{2}} [0-9]{{2}}(?![0-9])|\b{_DAY_NUMBER}\. ?{_MONTH_NUMBER}\."
    rf"|{_ON_THE}{_DAY_NUMBER}\.{_MONTH_NUMBER}\b|\b{_DAY_NUMBER}/{_MONTH_NUMBER}/[0-9]{{2,4}}\b"
    rf"|\b(?:{_DAY_NUMBER}{_DAY_ENDING}(?: und| bis| and| to|,) )?"
    rf"{_DAY_NUMBER}{_DAY_ENDING}(?: of)? ?{_DATE_MONTH}"
    rf"|{_ON_THE}\w+te[nrsm]? {_MONTH}"
    rf"|\b{_DATE_MONTH} {_DAY_NUMBER}(?:st|nd|rd|th)?\b(?![:.]?[0-9]| ?(?:uhr|am|pm)\b))"
)
_A_DATE = re.compile(_DATE)
_OUTSIDE_WEEK = rf"(?:{_FREE_DAY}|{_DATE}|{_MONTH}|{_SEASON})"

_WITHOUT = r"\b(?:ausser|ausgenommen|except|excluding|exclude|skip|unless)"
_NOT_OR_ONLY = r"\b(?:nicht|nie|keine?[nrsm]?|not|no|never|don t|nur|only)"
_ON = r"(?:an|am|in|im|on|at|zu|during|waehrend|ueber|over)"
_IF = r"(?:wenn|falls|solange|if|when|while)"
_BETWEEN = (
    rf"(?: (?:{_ON}|{_IF}|it|s|is|es|ist|sind|gerade|heute|today|a|eine?[nrsm]?|for|den|der|die|dem|the"
    rf"|public|national|bank|school|all|allen|gesetzlichen|und|oder"
    rf"|and|or|sonn|anfang|mitte|ende|monate?n?|months?|{_DAY})){{0,8}}"
)
# Up to three words may stand between, as in "Kein Licht an Feiertagen". "Nicht vergessen ..." is no limit.
_NOT_ON = rf"{_NOT_OR_ONLY}(?: (?!vergessen|forget)\w+){{0,3}}(?: {_ON}|,? {_IF}){_BETWEEN} {_OUTSIDE_WEEK}"
_LEFT_OUT = r"(?:ausgenommen|ausnehmen|auslassen|ueberspringen|excluded)\b"
_NOT_OR_ONLY_AFTER = (
    rf"(?:{_LEFT_OUT}|(?:only|no|nein|nicht|nie|not|never|exclude|skip|except)\b(?! vergessen))"
)
_EXCEPTION = re.compile(
    rf"{_NOT_ON}|{_WITHOUT}{_BETWEEN} {_OUTSIDE_WEEK}"
    rf"|(?:{_NOT_OR_ONLY}|\b(?:ohne|every|jede[nrsm]?)){_BETWEEN} (?:{_FREE_DAY}|{_DATE})"
    rf"|\b{_OUTSIDE_WEEK} {_NOT_OR_ONLY_AFTER}"
    rf"|^(?:{_ON}|{_IF}){_BETWEEN} {_OUTSIDE_WEEK}(?: (?:ist|sind|is))?$|^{_NOT_OR_ONLY} {_MONTH}$"
    rf"|^(?:{_ON}{_BETWEEN} )?{_DATE} (?:um|at)\b"
    # A period. "Noch zehn Tage bis Weihnachten" is none.
    rf"|(?<!tage )(?<!days )\b(?:ab|bis|until|till|starting|through){_BETWEEN} {_OUTSIDE_WEEK}"
    rf"|\b(?:from|von|vom){_BETWEEN} {_OUTSIDE_WEEK} (?:to|bis)\b|\b{_MONTH}(?: to)? {_MONTH}"
    rf"|\b(?:between|zwischen){_BETWEEN} {_OUTSIDE_WEEK}"
)
_SAID_EXCEPTION = re.compile(
    rf"{_NOT_ON}|{_WITHOUT} {_ON}{_BETWEEN} {_OUTSIDE_WEEK}"
    rf"|\b{_ON}{_BETWEEN} {_OUTSIDE_WEEK} {_NOT_OR_ONLY_AFTER}|\b{_FREE_DAY} {_LEFT_OUT}"
    rf"|\b{_IF}(?: \w+){{0,3}} (?:nicht|keine?[nrsm]?|not|no){_BETWEEN} {_FREE_DAY}"
    # Only at the end or before a time: "Alle Termine ausser Ferien vorlesen" is about the events.
    rf"|(?:{_WITHOUT}|{_NOT_OR_ONLY}|\bohne){_BETWEEN} (?:{_FREE_DAY}|{_DATE})"
    rf"(?:,?{_BETWEEN} (?:{_FREE_DAY}|{_DATE})){{0,3}}(?=\.?$| (?:um|at)\b)"
)
_SOME_FREE_DAY = re.compile(rf"\b{_FREE_DAY}")
_SOME_OUTSIDE_WEEK = re.compile(rf"\b{_OUTSIDE_WEEK}")
# In "monthly report" and "Christmas tree" the first word only describes the second.
_DESCRIBING = re.compile(
    r"\b(?:(?:bi ?)?(?:weekly|monthly)|quarterly|yearly|holiday|vacation|christmas|easter"
    r"|spring|summer|autumn) (?=[a-z])(?!(?:on|at|in|and|or|um|am|is|eve|days?|evenings?|nights?|months?|time"
    r"|break|season|monday|sunday|runs?|schedule|interval|please)\b)"
)
_HYPHENATED = re.compile(r"[^\W\d_]+(?:-(?:[A-ZÄÖÜ]|ferien|feiertag|urlaub)[^\W\d_]*)+")
_CALENDAR = re.compile(rf"{_FREE_DAY}|{_MONTH}|{_SEASON}|{_SHORT_MONTH}|may")
# With these the hyphen joins no compound: "Montag-Abend", "kein-licht-an-feiertagen".
_APART = re.compile(rf"{_DAY}|{_NOT_OR_ONLY}|{_WITHOUT}|ohne|{_ON}|{_IF}")
# Nothing but months, so here a short one is no name and "may" no verb.
_LISTED = rf"(?:{_DATE_MONTH}|may\b)"
_MONTHS = re.compile(rf"(?:(?:{_NOT_OR_ONLY}|{_WITHOUT}) )?{_LISTED}(?:{_TO_NEXT}{_LISTED}){{0,11}}")

# Names of fields --------------------------------------------------------------

_RHYTHM_NAME = re.compile(
    r"\b(?:every\w*|each|interval\w*|repeat\w*|recur\w*|rrule|freq\w*|rhythm\w*|turnus|takt|alle|jede[nrsm]?)\b"
)
_COUNTING_NAME = re.compile(r"\b(?:every|interval\w*|turnus|takt|alle|jede[nrsm]?)\b")
_WEEKLY_NAME = re.compile(rf"\b{_PER_WEEK}\b")
_EXCEPTION_NAME = re.compile(
    r"\b(?:except\w*|exclu\w*|unless|ausser|ausnahmen?|ausgenommen|ausgeschlossen\w*|es sei denn)\b"
)
_NOT_NAME = re.compile(r"\b(?:skip\w*|not|no|nicht|ohne|without|keine?)\b")
# Fields that say when, so a date in one is a limit.
_WHEN_NAME = re.compile(
    r"\b(?:dates?|datum|days?|tage?|on|am|only|nur|when|wann|schedule|period|zeitraum|start\w*|beginn?|end\w*"
    r"|until|bis|valid|limits?|months?|monate?|years?|jahre?|seasons?|jahreszeit(?:en)?)\b"
)
_MONTH_NAME = re.compile(r"\b(?:months?|monate?|not possible)\b")
_CALENDAR_NAME = re.compile(r"\b(?:months?|monate?|years?|jahre?)\b")
_MOST_NAME = re.compile(rf"\b{_AT_MOST}\b|limit")
_COOLDOWN_NAME = re.compile(
    r"\bcool ?down\b|\bmin(?:imum|destens)? ?(?:gap|interval|pause|abstand)\b|\bmindestabstand\b|\bdebounce\b"
)
_DAILY_LIMIT_NAME = re.compile(
    r"\bdaily (?:limit|max\w*)\b|\btages ?limit\b"
    r"|\b(?:limit|max|maximum|times|runs|once|twice|einmal|mal|hoechstens)\b(?: \w+){0,5}"
    r" (?:per|a|pro|am) (?:day|tag)\b"
    r"|\bmax(?:imum)? (?:daily )?(?:runs|times|executions)\b"
)
# What models write into a field they have nothing for.
_NOTHING = {"none", "null", "nil", "n/a", "keine", "keiner", "keins", "kein", "nichts", "nein", "no", "false"}


def number_word(value: Any) -> Any:
    """A small number written as a word, such as "zwei". Anything else comes back as it is."""
    return _WORDS.get(fold(value), value) if isinstance(value, str) and "-" not in value else value


def times_per_day(value: Any) -> Any:
    """A count such as "einmal", "höchstens 3 mal pro Tag" or "twice". Anything else comes back as it is."""
    if not isinstance(value, str) or not _LETTER.search(value) or value.strip().startswith("-"):
        return value
    match = _DAILY_LIMIT.fullmatch(fold(value))
    return _times(match) if match else value


def _times(match: re.Match[str]) -> int:
    return _ONCE[match["once"]] if match["once"] else _WORDS.get(match["number"]) or int(match["number"])


def names_a_limit(field: str) -> bool:
    """Whether a field is named after a daily limit, such as ``max_per_day``."""
    return bool(_DAILY_LIMIT_NAME.search(fold(field)))


def names_a_date(text: str) -> bool:
    """Whether a text holds a day with its month, such as "1. August", "May 3" or "am 3.5."."""
    return _A_DATE.search(_MAY.sub(_as_mai, fold(text))) is not None


def names_a_rhythm(kind: str) -> bool:
    """Whether a kind of trigger or condition is an interval, such as "interval" or "every_n_weeks"."""
    return bool(_RHYTHM_NAME.search(fold(kind)))


def names_days_a_week(field: str) -> bool:
    """Whether a field is named after a number of days, such as ``days_per_week``."""
    return bool(_DAYS_A_WEEK_NAME.search(fold(field)))


def _as_mai(match: re.Match[str]) -> str:
    return f"{match['before'] or ''}mai"


def _text(value: str, place: Place, says_when: bool) -> str:
    """Folded text, in which a compound of the calendar is one word and the month "May" is "mai"."""

    def whole(match: re.Match[str]) -> str:
        parts = [fold(part) for part in match[0].split("-")]
        if any(_APART.fullmatch(part) for part in parts):
            return match[0]
        if all(_CALENDAR.fullmatch(part) for part in parts):
            return " ".join("mai" if part == "may" else part for part in parts)
        return "".join(parts) if any(_CALENDAR.fullmatch(part) for part in parts) else match[0]

    text = fold(value if place == "when" else _HYPHENATED.sub(whole, value))
    if says_when:
        text = _MAY_IN_TIME.sub(r"\1mai", text)
    return _MAY.sub(_as_mai, text)


def _says_when(name: str, place: Place) -> bool:
    """Whether a field can only say when, or when not. There the mere word is enough."""
    return place == "when" or any(
        pattern.search(name) for pattern in (_EXCEPTION_NAME, _NOT_NAME, _WHEN_NAME)
    )


def limits_in(name: str, value: Any, place: Place = "field") -> Iterator[Limit]:
    """Every limit that a single value in a field called ``name`` stands for. Ordinary text has none.

    ``name`` may be several names, from the outer field to the inner one.
    """
    name = fold(name)
    number = number_word(value)
    if isinstance(number, str) and re.fullmatch(r"[0-9]{1,6}", number.strip()):
        number = int(number)
    if not isinstance(number, int) or isinstance(number, bool):
        number = None
    text = _text(value, place, _says_when(name, place)) if isinstance(value, str) else ""
    if place != "when":
        text = _DESCRIBING.sub("", text)
    off = value is False or value == 0 or text in _NOTHING
    if not off:
        yield from (
            limit for limit in _rhythms(name, number, text) if place != "own limit" or limit.kind != "gap"
        )
    if exception := _exception(name, number, text, off, place):
        yield exception
    if value is not False and place != "own limit":
        yield from _counts(name, value, number, text, off, place)


def _rhythms(name: str, number: int | None, text: str) -> Iterator[Limit]:
    if _COOLDOWN_NAME.search(name):
        return
    if _INTERVAL.search(name):
        yield Limit("interval")
    if number is not None:
        if _DAYS_A_WEEK_NAME.search(name):
            # A whole word: in "limits": {"days_per_week": 5} the outer name does not say "at most".
            yield Limit("days a week", number, bool(re.search(rf"\b{_AT_MOST}\b", name)))
        elif _WEEKLY_NAME.search(name):
            yield Limit("times a week", number)
        elif _COUNTING_NAME.search(name) and re.search(_SHORT, name):
            yield Limit("gap", _minutes(name, number))
        elif _COUNTING_NAME.search(name) and number > 1:
            yield Limit("interval")
        return
    # "every": "2 weeks" says as much as "every 2 weeks". A switch says it with its name alone.
    named = _RHYTHM_NAME.search(name)
    for words in (text or name, *(f"{word} {text}" for word in ("every", "jeden") if named)):
        if _INTERVAL.search(words):
            yield Limit("interval")
        for count in _counted(_A_WEEK, words):
            yield Limit(
                "days a week" if count["days"] else "times a week", _times(count), bool(count["most"])
            )
            words = words.replace(count[0], "")
        if _EVERY_WEEK.search(words):
            yield Limit("weekly")
        for gap in _GAP.finditer(words):
            yield Limit("gap", _minutes(gap[0]))


def _counted(pattern: re.Pattern[str], text: str) -> list[re.Match[str]]:
    """The numbers of runs or days. In "um zwei täglich" the bare number is a time."""
    groups = ("most", "times", "once", "days")
    return [match for match in pattern.finditer(text) if any(match[group] for group in groups)]


def _minutes(words: str, number: int | None = None) -> int | None:
    """The length of a gap, rounded up. ``number`` counts the unit in ``words``, otherwise they hold both."""
    if number is None:
        if (match := _LENGTH.search(words)) is None:
            return None
        words, count = match["unit"], match["number"]
        if count.startswith("hal"):
            return 30 if words in ("stunde", "hour") else 1
        number = int(count) if count.isdecimal() else _WORDS.get(count, 1)
    if re.search(r"stunde|hour", words):
        return number * 60
    return -(-number // 60) if re.search(r"sekunde|second", words) else number


def _exception(name: str, number: int | None, text: str, off: bool, place: Place) -> Limit | None:
    named = _EXCEPTION_NAME.search(name)
    negated = named or _NOT_NAME.search(name)
    if _SOME_FREE_DAY.search(name) and bool(negated) != off:
        # "skip_holidays": true and "holidays": false say the same.
        return Limit("exception")
    if off:
        return None
    if place == "speech":
        return Limit("exception") if _SAID_EXCEPTION.search(text) else None
    if (
        _EXCEPTION.search(text)
        or _EXCEPTION.search(f"{name} {text}")
        or (_says_when(name, place) and _SOME_OUTSIDE_WEEK.search(text))
        or (_MONTH_NAME.search(name) and _MONTHS.fullmatch(text))
        or (number is not None and _CALENDAR_NAME.search(name))
    ):
        return Limit("exception")
    return Limit("other exception") if named else None


def _counts(name: str, value: Any, number: int | None, text: str, off: bool, place: Place) -> Iterator[Limit]:
    if _COOLDOWN_NAME.search(name) and not isinstance(value, bool):
        yield Limit("cooldown", number and _minutes(name, number))
    for gap in _COOLDOWN.finditer(text):
        if place != "speech" or _AT_LEAST.search(text):
            yield Limit("cooldown", _minutes(gap[0]))
    if not _DAILY_LIMIT_NAME.search(name):
        for count in _counted(_A_DAY, text):
            several = _times(count) > 1 and not count["most"]
            yield Limit("times a day" if several else "daily limit", _times(count))
    elif not off:
        if number is None:
            told = times_per_day(value if text else name)
            number = told if isinstance(told, int) else None
        most = number is None or number == 1 or _MOST_NAME.search(f"{name} {text}")
        yield Limit("daily limit" if most else "times a day", number)
