"""How people and models write limits: small numbers as words, intervals, exceptions and gaps.

A routine knows days of the week, a gap between runs and a daily limit. It knows no intervals
("every second Monday") and no holidays or dates (decision 165). A model that is asked for one still
writes it somewhere. :func:`limit_in` recognises it there by the name of the field and by its words.
A field that merely mentions such a thing is ordinary text: "Licht für die Feiertage" limits nothing.

The patterns see folded text: small letters, no umlauts, and spaces for underscores and hyphens.
"""

from __future__ import annotations

import re
from typing import Any, Literal

# What a field limits. "gap" is an interval of minutes or hours, which a gap between runs may hold.
Limit = Literal["interval", "gap", "exception", "other exception", "cooldown", "daily limit"]

_NUMBERS = {
    1: "ein eins eine einen one",
    2: "zwei zwo two",
    3: "drei three",
    4: "vier four",
    5: "fuenf five",
    6: "sechs six",
    7: "sieben seven",
    8: "acht eight",
    9: "neun nine",
    10: "zehn ten",
    11: "elf eleven",
    12: "zwoelf twelve",
    15: "fuenfzehn fifteen",
    20: "zwanzig twenty",
    30: "dreissig thirty",
    60: "sechzig sixty",
}
_WORDS = {word: number for number, words in _NUMBERS.items() for word in words.split()}
_ONCE = {"once": 1, "twice": 2, "thrice": 3}
_NUMBER = rf"(?:[0-9]{{1,6}}|{'|'.join(sorted(_WORDS, key=len, reverse=True))})"
_PER_DAY = r"(?:(?:am|pro|je|a|per|each|every) (?:tag|day)|taeglich|daily)"
_TIMES = rf"(?:(?P<number>{_NUMBER})(?: ?(?:mal|x|times?))?|(?P<once>{'|'.join(_ONCE)}))"
_AT_MOST = r"(?:hoechstens|maximal|max\.?|nur|at most|up to|only)"
_LETTER = re.compile(r"[^\W\d_]")
_DAILY_LIMIT = re.compile(rf"(?:{_AT_MOST} )?{_TIMES}(?: {_PER_DAY})?")

_SEVERAL = "|".join(word for word, number in _WORDS.items() if number > 1)
_MANY = rf"(?:[2-9]|[1-9][0-9]+|paar|few|couple of|{_SEVERAL})"
_DAY = (
    r"(?:(?:mon|diens|donners|frei|sams|sonn)tage?s?|mittwochs?|sonnabende?s?|wochentage?|werktage?"
    r"|(?:mon|tues|wednes|thurs|fri|satur|sun|week)days?|mo|di|mi|do|fr|sa|so|mon|tue|wed|thu|fri|sat|sun)"
)
_UNIT = (
    rf"(?:{_DAY}|tage?n?|wochen?|wochenenden?|monate?n?|jahre?n?|quartale?|abende?|morgen|naechte?|nacht|mal"
    r"|days?|weeks?|weekends?|fortnights?|months?|years?|quarters?|evenings?|mornings?|nights?|times?)\b"
)
_SHORT = r"(?:stunden?|minuten?|sekunden?|hours?|minutes?|mins?|seconds)\b"
_ORDINAL = (
    r"(?:(?:erst|zweit|dritt|viert|fuenft|sechst|siebt|acht|neunt|zehnt|letzt|uebernaechst)e[nrsm]?"
    r"|[0-9]{1,2}(?:\.|st|nd|rd|th)|first|second|third|fourth|fifth|sixth|last|other|alternate)"
)
_ORDINALS = rf"{_ORDINAL}(?:(?: und| oder| and| or|,) (?:jeden )?{_ORDINAL})*"
_EVERY = r"\b(?:every|each|alle|jede[nrsm]?)"
_OF_THE_MONTH = r"(?:im|des|of the|in the|of each|of every|in jedem) (?:monate?s?|month|jahre?s?|year)\b"
_INTERVAL = re.compile(
    rf"{_EVERY} {_MANY} {_UNIT}|{_EVERY} {_ORDINALS} {_UNIT}"
    rf"|{_EVERY} (?:1 |one |einen? )?(?:monate?s?|jahre?s?|quartal|months?|years?|quarters?)\b"
    rf"|\b{_ORDINALS} {_DAY} {_OF_THE_MONTH}|\b(?:am|on the) {_ORDINAL} {_OF_THE_MONTH}"
    r"|\b(?:einmal|zweimal|once|twice) (?:im|pro|a|per) (?:monat|jahr|month|year)\b"
    rf"|\b(?:abstand von|interval of) {_MANY} {_UNIT}"
    r"|\b(?:un)?geraden? (?:kalender)?wochen?\b|\b(?:odd|even|alternate|alternating) (?:calendar )?weeks?\b"
    r"|\b(?:monatlich|vierteljaehrlich|halbjaehrlich|jaehrlich|monthly|quarterly|yearly|annually)\b"
    # "Um zwei täglich" and "14:30 täglich" name a time.
    rf"|(?<!\bum )(?<!\bat )(?<![:.0-9])\b{_MANY} ?(?:woechentlich|taeglich|monatlich)\b"
    r"|\bvierzehn ?(?:taeglich|taegig)\b|\b14 ?taegig\b"
    r"|\b(?:bi ?weekly|bi ?monthly|fortnightly)\b|\binterval ?= ?(?:[2-9]|[1-9][0-9])"
    r"|\b(?:day|weekday|week|tag|wochentag) of (?:the )?(?:month|year)\b"
)
_GAP = re.compile(
    rf"{_EVERY} (?:{_NUMBER} |halbe |half (?:an )?|{_ORDINAL} )?{_SHORT}"
    r"|\b(?:halb)?stuendlich\b|\b(?:half )?hourly\b|\bminuetlich\b"
)
_COOLDOWN = re.compile(
    rf"\b(?:{_NUMBER}|an) {_SHORT} (?:pause|abstand|dazwischen|apart|between)\b"
    rf"|\b(?:pause|abstand|gap) (?:von|of) {_NUMBER} {_SHORT}"
)
_SOME_DAILY_LIMIT = re.compile(
    rf"\b(?:{_AT_MOST} {_NUMBER}|{_NUMBER} ?(?:mal|x|times?)|{'|'.join(_ONCE)}) {_PER_DAY}\b"
)

_FREE_DAY = (
    r"(?:(?:schul|sommer|winter|herbst|fruehlings)?ferien\w*|feiertag\w*|urlaub\w*|weihnacht\w*"
    r"|ostern|neujahr|silvester|holidays?|vacations?|christmas|easter)\b"
)
_MONTH = (
    r"(?:januar|februar|maerz|april|mai|juni|juli|august|september|oktober|november|dezember"
    r"|january|february|march|may|june|july|october|december)\b"
)
_DATE = r"(?:[0-9]{4} [0-9]{2} [0-9]{2}\b|[0-9]{1,2}\. ?[0-9]{1,2}\.)"
_NOT = (
    r"\b(?:nicht|keine?[nrsm]?|ausser|ohne|ausgenommen|not|no|never|nie|except|excluding|exclude|unless|skip)"
)
_BETWEEN = (
    rf"(?: (?:an|am|in|im|on|at|for|during|waehrend|den|der|die|dem|the|public|national|bank|school|all|allen"
    rf"|gesetzlichen|und|oder|and|or|sonn|{_DAY}))*"
)
_EXCEPTION = re.compile(
    rf"{_NOT}{_BETWEEN} (?:{_FREE_DAY}|{_DATE})"
    rf"|\b(?:ausser|ausgenommen|except|excluding){_BETWEEN} {_MONTH}"
    rf"|\b{_FREE_DAY} (?:ausgenommen|ausnehmen|auslassen|excluded|no|nein|nicht|exclude|skip|except)\b"
    rf"|\b(?:nur|only) (?:an|in|am|on|during|waehrend){_BETWEEN} {_FREE_DAY}"
)
_SOME_FREE_DAY = re.compile(rf"\b{_FREE_DAY}")
_SOME_DATE = re.compile(rf"\b(?:{_FREE_DAY}|{_MONTH}|{_DATE})")

# Names of fields.
_RHYTHM_NAME = re.compile(
    r"\b(?:every\w*|each|interval\w*|repeat\w*|recur\w*|rrule|freq\w*|rhythm\w*|turnus|takt|alle|jede[nrsm]?)\b"
)
_COUNTING_NAME = re.compile(r"\b(?:every|interval\w*|turnus|takt|alle|jede[nrsm]?)\b")
_EXCEPTION_NAME = re.compile(
    r"\b(?:except\w*|exclu\w*|unless|ausser|ausnahmen?|ausgenommen|ausgeschlossen\w*|es sei denn)\b"
)
_NOT_NAME = re.compile(r"\b(?:skip\w*|not|no|nicht|ohne|without|keine?)\b")
_COOLDOWN_NAME = re.compile(
    r"\bcool ?down\b|\bmin(?:imum|destens)? ?(?:gap|interval|pause|abstand)\b|\bmindestabstand\b|\bdebounce\b"
)
_DAILY_LIMIT_NAME = re.compile(
    r"\bdaily (?:limit|max\w*)\b|\btages ?limit\b"
    r"|\b(?:limit|max|maximum|times|runs|once|twice|einmal|mal|hoechstens)\b(?: \w+)*"
    r" (?:per|a|pro|am) (?:day|tag)\b"
    r"|\bmax(?:imum)? (?:daily )?(?:runs|times|executions)\b"
)
# What models write into a field they have nothing for.
_NOTHING = {"none", "null", "nil", "n/a", "keine", "keiner", "keins", "kein", "nichts", "nein", "no", "false"}


def fold(text: str) -> str:
    """Text as the patterns here expect it. ``intervalWeeks`` becomes "interval weeks"."""
    text = re.sub(r"(?<=[a-zäöü])(?=[A-Z][a-zäöü])", " ", text).casefold()
    for umlaut, letters in (("ä", "ae"), ("ö", "oe"), ("ü", "ue")):
        text = text.replace(umlaut, letters)
    return " ".join(re.sub(r"[_\-–\"'«»„“”!?]", " ", text).split())


def number_word(value: Any) -> Any:
    """A small number written as a word, such as "zwei". Anything else comes back as it is."""
    return _WORDS.get(fold(value), value) if isinstance(value, str) and "-" not in value else value


def times_per_day(value: Any) -> Any:
    """A count such as "einmal", "höchstens 3 mal pro Tag" or "twice". Anything else comes back as it is."""
    if not isinstance(value, str) or not _LETTER.search(value) or value.strip().startswith("-"):
        return value
    match = _DAILY_LIMIT.fullmatch(fold(value))
    if match is None:
        return value
    if match["once"]:
        return _ONCE[match["once"]]
    return _WORDS.get(match["number"]) or int(match["number"])


def names_a_limit(field: str) -> bool:
    """Whether a field is named after a daily limit, such as ``max_per_day``."""
    return bool(_DAILY_LIMIT_NAME.search(fold(field)))


def names_a_rhythm(kind: str) -> bool:
    """Whether a kind of trigger or condition is an interval, such as "interval" or "every_n_weeks"."""
    return bool(_RHYTHM_NAME.search(fold(kind)))


def limit_in(name: str, value: Any, *, about_days: bool = False) -> Limit | None:
    """The limit that a single value in a field called ``name`` stands for, or ``None`` for ordinary text.

    ``name`` may be several names, from the outer field to the inner one. With ``about_days`` the field
    can only say when a routine runs, so there a mere "Feiertage" is one as well.
    """
    name = fold(name)
    number = number_word(value)
    if isinstance(number, str) and re.fullmatch(r"[0-9]{1,6}", number.strip()):
        number = int(number)
    text = fold(value) if isinstance(value, str) else ""
    off = value is False or value == 0 or text in _NOTHING
    return (
        _rhythm(name, None if isinstance(number, (str, bool)) else number, text, off)
        or _exception(name, text, off, about_days)
        or _count(name, value, text, off)
    )


def _rhythm(name: str, number: Any, text: str, off: bool) -> Limit | None:
    if off:
        return None
    if _COOLDOWN_NAME.search(name):
        return None
    if _INTERVAL.search(name):
        return "interval"
    # "every": "2 weeks" says as much as "every 2 weeks".
    named = _RHYTHM_NAME.search(name)
    texts = [text, *(f"{word} {text}" for word in ("every", "jeden"))] if named else [text]
    if number is not None:
        texts = []
        if _COUNTING_NAME.search(name):
            if re.search(_SHORT, name):
                return "gap"
            if number > 1:
                return "interval"
    if any(_INTERVAL.search(words) for words in texts):
        return "interval"
    return "gap" if any(_GAP.search(words) for words in texts) else None


def _exception(name: str, text: str, off: bool, about_days: bool) -> Limit | None:
    negated = _EXCEPTION_NAME.search(name) or _NOT_NAME.search(name)
    if _SOME_FREE_DAY.search(name) and bool(negated) != off:
        # "skip_holidays": true and "holidays": false say the same.
        return "exception"
    if off:
        return None
    if _EXCEPTION.search(text) or _EXCEPTION.search(f"{name} {text}"):
        return "exception"
    if (negated and _SOME_DATE.search(text)) or (about_days and _SOME_FREE_DAY.search(text)):
        return "exception"
    return "other exception" if _EXCEPTION_NAME.search(name) else None


def _count(name: str, value: Any, text: str, off: bool) -> Limit | None:
    if _DAILY_LIMIT_NAME.search(name):
        return None if off else "daily limit"
    if _COOLDOWN_NAME.search(name):
        return None if isinstance(value, bool) else "cooldown"
    if _COOLDOWN.search(text):
        return "cooldown"
    return "daily limit" if _SOME_DAILY_LIMIT.search(text) else None
