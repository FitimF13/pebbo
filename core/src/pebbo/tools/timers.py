"""Tools for short timers at the PC app or body someone is speaking to (decision 146).

They are for everyone, also for a guest, and read or keep nothing about anyone: a timer has a
length and nothing else. The timers themselves belong to the conversation of one connected PC
app or body (``pebbo.timers``). A call from anywhere else, such as the phone app's chat or a
routine, finds none and is refused. They have nothing to do with the timers of Home Assistant,
which are that integration's own tools.

The sentences are German or English, as the Pebbo they are said at speaks.
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from typing import Any

from pebbo.languages import Phrase, within
from pebbo.timers import (
    MAX_SECONDS,
    MAX_TIMERS,
    MIN_SECONDS,
    LocalTimers,
    Timer,
    ended_text,
    listed,
    spoken_length,
    spoken_rest,
)
from pebbo.tools.registry import CUT_OFF, Preview, Tool, ToolContext, ToolRegistry, ToolResult, flag
from pebbo.voice.refusals import (
    all_but,
    asks_to_cancel_timer,
    bare_choice,
    cancels_all,
    choice_and_excluded,
    corrected_choice,
    is_a_timer,
    leaves_some_open,
    says_all,
    spoken_number,
    what_stops,
)

# Said where there is no Pebbo to say the end at.
NOT_HERE = Phrase(
    "Einen Timer stelle ich nur, wenn du direkt mit einem Pebbo sprichst, nicht hier.",
    "I only set a timer when you talk to a Pebbo directly, not here.",
)
NOT_IN_A_ROUTINE = Phrase(
    "Einen Timer kann ich nur im Gespräch an einem Pebbo stellen, nicht in einer Routine.",
    "I can only set a timer in a conversation at a Pebbo, not in a routine.",
)
_UNAVAILABLE = ToolResult(NOT_HERE, ok=False, outcome="unavailable")
# Where a call comes from that was spoken at a Pebbo (``ToolContext.origin``).
VOICE = "voice"
# The conversation ended while the model decided. Nobody is there to hear a sentence about it.
_ENDED = ToolResult(ok=False, outcome="ended")
# The person spoke again, said stop or left since the sentence that asked for it. A stop word only
# reaches the timers that run when it is heard, so none is started or cancelled after it for a
# sentence from before it: nobody would hear what became of it.
_LEFT_ALONE = ToolResult(ok=False, outcome=CUT_OFF)
_PARTS = (("hours", 3600), ("minutes", 60), ("seconds", 1))

_SENTENCES = {
    "started": Phrase(
        "Timer gestellt: {length}.",
        "Timer set: {length}.",
    ),
    "changed": Phrase(
        "Timer geändert: {length}.",
        "Timer changed: {length}.",
    ),
    "known": Phrase(
        "Ein Timer über {length} läuft hier schon, noch {rest}.",
        "A timer for {length} is already running here, {rest} left.",
    ),
    "too short": Phrase(
        "Ein Timer geht hier ab {shortest}.",
        "A timer here needs at least {shortest}.",
    ),
    "too long": Phrase(
        "Ein Timer geht hier höchstens {longest}.",
        "A timer here runs for {longest} at most.",
    ),
    "full": Phrase(
        "Hier laufen schon {most} Timer, mehr gehen nicht. Brich zuerst einen ab.",
        "{most} timers are already running here, which is the most. Cancel one first.",
    ),
    "invalid": Phrase(
        "Sag mir bitte, wie lange der Timer laufen soll.",
        "Please tell me how long the timer should run.",
    ),
    "unclear": Phrase(
        "Sag mir bitte noch einmal, welchen Timer du meinst.",
        "Please tell me again which timer you mean.",
    ),
    "none": Phrase(
        "Hier läuft gerade kein Timer.",
        "No timer is running here right now.",
    ),
    "running": Phrase(
        "Der Timer über {length} läuft noch {rest}.",
        "The timer for {length} has {rest} left.",
    ),
    "cancelled": Phrase(
        "Timer abgebrochen: {length}.",
        "Timer cancelled: {length}.",
    ),
    "all cancelled": Phrase(
        "Alle Timer abgebrochen.",
        "All timers cancelled.",
    ),
    "missing": Phrase(
        "Einen Timer über {length} gibt es hier nicht.",
        "There is no timer for {length} here.",
    ),
    "which": Phrase(
        "Hier laufen {count} Timer: {lengths}. Sag mir, welchen ich abbrechen soll, oder alle.",
        "{count} timers are running here: {lengths}. Tell me which one to cancel, or all of them.",
    ),
    "kept": Phrase(
        "Hier laufen {count} Timer: {lengths}. Ich habe keinen abgebrochen.",
        "{count} timers are running here: {lengths}. I cancelled none of them.",
    ),
}


def timers_of(context: ToolContext) -> LocalTimers | None:
    """The timers of the PC app or body the call comes from, or ``None`` if it comes from elsewhere.

    Only a conversation at a Pebbo has any, and only a call that comes from what was said in it
    reaches them. A phone's chat and a routine never do, whatever state they hold.
    """
    state = context.state
    timers = getattr(state, "timers", None)
    if not isinstance(timers, LocalTimers) or getattr(state, "by_phone", False):
        return None
    return timers if context.origin == VOICE else None


def kept_sentence(timers: LocalTimers, seconds: Sequence[int]) -> str:
    """What Pebbo says when it was asked to stop "the timer" and several run.

    For a conversation that has ended by then: it tells what is so and asks nothing, because
    nobody may be listening for the answer.
    """
    lengths = [spoken_length(length, timers.language) for length in seconds]
    return _say(timers, "kept", count=len(lengths), lengths=listed(lengths, timers.language))


def _say(timers: LocalTimers, sentence: str, **values: object) -> str:
    return within(_SENTENCES[sentence].fill(**values), timers.language)


def _which(timers: LocalTimers, lengths: list[str]) -> str:
    return _say(timers, "which", count=len(lengths), lengths=listed(lengths, timers.language))


def length_of(arguments: dict[str, Any]) -> int | None:
    """The length a call names in hours, minutes and seconds, in whole seconds. ``None`` if it names none.

    Models write numbers as text now and then. Anything else is no length.

    Raises:
        ValueError: A part is no number, or not a length.
    """
    total, named = 0.0, False
    for key, factor in _PARTS:
        value = arguments.get(key)
        if value is None or value == "":
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            raise ValueError(key)
        amount = float(value)
        if not math.isfinite(amount) or amount < 0:
            raise ValueError(key)
        total, named = total + amount * factor, True
    if not named:
        return None
    # Far beyond the limit there is nothing to tell apart, and no huge number to carry around.
    return round(min(total, MAX_SECONDS + 1.0))


async def start_timer(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    timers = timers_of(context)
    if timers is None:
        return _UNAVAILABLE
    if context.cut_off():
        return _LEFT_ALONE
    language = timers.language
    try:
        seconds = length_of(arguments)
    except ValueError:
        seconds = None
    if seconds is None:
        return ToolResult(_say(timers, "invalid"), ok=False, outcome="invalid")
    outcome, timer = timers.start(seconds, replace=flag(arguments, "replace"))
    if outcome == "ended":
        return _ENDED
    length = spoken_length(seconds, language)
    values: dict[str, object] = {
        "length": length,
        "shortest": spoken_length(MIN_SECONDS, language),
        "longest": spoken_length(MAX_SECONDS, language),
        "most": MAX_TIMERS,
    }
    if outcome == "known" and timer is not None:
        # It ran when it was found. The clock may have passed its end since, and then its last
        # second is what is left to say, which is the least a remaining time is worded as.
        values["rest"] = spoken_rest(timers.left(timer), language)
    return ToolResult(
        _say(timers, outcome, **values),
        ok=outcome in ("started", "changed", "known"),
        outcome=outcome,
        data={"seconds": seconds} if timer is not None else {},
    )


async def timer_status(context: ToolContext, _arguments: dict[str, Any]) -> ToolResult:
    timers = timers_of(context)
    if timers is None:
        return _UNAVAILABLE
    if timers.closed:
        return _ENDED
    language = timers.language
    status = timers.status()
    if not status:
        return ToolResult(_say(timers, "none"), outcome="none")
    sentences = [
        _say(timers, "running", length=spoken_length(seconds, language), rest=spoken_rest(left, language))
        if left > 0
        else ended_text(seconds, language)
        for seconds, left in status
    ]
    return ToolResult(
        " ".join(sentences), outcome="running", data={"seconds": [seconds for seconds, _left in status]}
    )


_LENGTHS = re.compile(
    r"(?:\b(twenty|thirty|forty|fifty)[\s-]+)?\b(?!the\b)(\w+)[\s-]*"
    r"(hours?|stunden?|minutes?|minuten?|seconds?|sekunden?)\b"
)


_WITH_A_HALF = re.compile(
    r"\b(?:(?P<a>\w+) and a half (?P<b>hour|minute)s?|(?P<c>\w+) (?P<d>hour|minute)s? and a half"
    r"|(?P<e>\w+?)(?:und)?einhalb (?P<f>stunde|minute)n?"
    r"|(?P<g>andert|ein)(?:ein)?halb (?P<h>stunde|minute)n?)\b"
)


def _with_a_half(match: re.Match[str]) -> str:
    """ "One and a half hours", "a minute and a half" and "zweieinhalb Stunden" in seconds."""
    word = match["a"] or match["c"] or match["e"] or "one"
    unit = match["b"] or match["d"] or match["f"] or match["h"]
    number = 1 if word in ("a", "an") else spoken_number(word)
    if number is None:
        return match[0]
    return f"{number * _UNITS[unit] + _UNITS[unit] // 2} seconds"


def _half(match: re.Match[str]) -> str:
    return f"{_UNITS[match[1]] // 2} seconds"


_UNITS = {"hour": 3600, "stunde": 3600, "minute": 60}


_FOLLOWING = re.compile(rf"{_LENGTHS.pattern}(?:[\s,]*(?:and|und)?\s*{_LENGTHS.pattern})+")
_DECIMAL = re.compile(
    r"\b(?P<whole>\d+|\w+)(?:[.,]| (?:komma|point|punkt) )(?P<part>\d+|(?<= )\w+)"
    r"[ -]?(?P<unit>hour|stunde|minute)[ns]?\b"
)


def _decimal(match: re.Match[str]) -> str:
    whole, part = spoken_number(match["whole"]), spoken_number(match["part"])
    if whole is None or part is None:
        return match[0]
    digits = match["part"] if match["part"].isdecimal() else str(part)
    seconds = float(f"{whole}.{digits}") * _UNITS[match["unit"]]
    return f"{round(seconds)} seconds"


# "Timer number two", "Nummer zwei", "the 2nd" and "den 2."
_NUMBERED = re.compile(
    r"\b(?:(?P<timer>timer) )?(?:number|nummer|nr\.?|no\.) ?(?P<a>one|two|three|eins|zwei|drei|[123])\b"
    r"|\b(?:the |den |der )(?P<b>[123])(?:st|nd|rd|\.(?!\d))"
)


def _place(match: re.Match[str]) -> str:
    place = ("first", "second", "third")[(spoken_number(match["a"] or match["b"]) or 1) - 1]
    return f"the {place}{' timer' if match['timer'] else ''}"


def _in_whole_units(text: str) -> str:
    """The sentence with "1,5 Minuten", "anderthalb Minuten" and "half an hour" in whole numbers."""
    text = _DECIMAL.sub(_decimal, text.lower())
    text = _WITH_A_HALF.sub(_with_a_half, text)
    text = re.sub(r"\b(?:half an?|(?:eine[rn]? )?halben?)[ -](hour|minute|stunde)n?\b", _half, text)
    text = re.sub(
        r"\b(?:eine[rn]? )?drei[ -]?viertel[ -]?stunden?\b|\bthree quarters of an hour\b", "45 minutes", text
    )
    text = re.sub(
        r"\b(?:a )?quarter (?:of an )?hour\b|\b(?:eine[rn]? )?viertel[ -]?stunden?\b", "15 minutes", text
    )
    text = _NUMBERED.sub(_place, text)
    text = re.sub(r"(\w)[ -]?minütige?[nrsm]?\b", r"\1 minuten", text)
    # "One hour and five minutes" is one length.
    return _FOLLOWING.sub(_together, text)


def _together(match: re.Match[str]) -> str:
    total = _length_in(match[0])[1]
    return match[0] if total is None else f"{total} seconds"


def _named_length(text: str) -> tuple[bool, int | None]:
    """Whether a sentence names a length, and which if it is clear."""
    return _length_in(_in_whole_units(text))


def _length_in(text: str) -> tuple[bool, int | None]:
    """The length in whole units. Parts that follow each other are one: "one hour and five minutes"."""
    # "The second one" is a place and no length.
    text = re.sub(r"\b(the|my|our|that|this) second\b", r"\1 other", text)
    total, end, smallest = 0, None, 0
    for part in _LENGTHS.finditer(text):
        tens, word, unit = part.groups()
        number = 1 if word in ("a", "an") else spoken_number(word)
        factor = 3600 if unit.startswith(("hour", "stund")) else 60 if unit.startswith("min") else 1
        # "Five minutes and ten minutes" are two lengths.
        together = end is None or (
            factor < smallest and re.fullmatch(r"[\s,]*(?:and|und)?\s*", text[end : part.start()])
        )
        # "1/2 minutes", "five or ten minutes": the number before belongs to it too.
        before = re.search(r"(\w+)(?:[.,/]|[\s,]*\b(?:and|und|or|oder|bis|to)\s+)$", text[: part.start()])
        half_read = before is not None and spoken_number(before[1]) is not None
        if number is None or number > 999_999 or not together or half_read:
            return True, None
        total += (number + (spoken_number(tens) or 0 if tens else 0)) * factor
        end, smallest = part.end(), factor
    if end is None:
        return False, None
    # "A quarter of an hour" is no hour.
    part_of_one = re.search(r"\b(?:half|quarters?|\w*halb\w*|\w*viertel\w*)\b", text)
    return True, None if part_of_one else total


def _picked(text: str, lengths: list[int]) -> int | None:
    """The timer that "the first one" or "den kürzeren" means, in the order Pebbo named them."""
    for words, length in (
        (r"erst|first", lengths[0]),
        (r"zweit|second", lengths[1] if len(lengths) > 1 else None),
        (r"dritt|third", lengths[2] if len(lengths) > 2 else None),
        (r"letzt|last", lengths[-1]),
        (r"mittler|middle", lengths[1] if len(lengths) == 3 else None),
        (r"kürze|kurz|short", min(lengths)),
        (r"läng|lang|long", max(lengths)),
    ):
        if re.search(rf"\b(?:{words})(?:e?(?:r|st))?(?:e[nrsm]?)?\b", text, re.IGNORECASE):
            return length
    return None


# "The five and ten minute timers" and "den fünf und den zehn Minuten Timer"
_SHARED_UNIT = re.compile(
    r"\b(the|my|our|these|those|both|den|die|meinen?|unseren?|diesen?|beiden?) (?!one\b)(\w+)"
    r"((?: and (?:(?:the|my|our) )?| und (?:den|die|meinen|unseren|diesen) )(\w+)"
    r"[ -]?(hours?|stunden?|minutes?|minuten?|seconds?|sekunden?)\b)",
    re.IGNORECASE,
)


def _each_with_its_unit(text: str) -> str:
    def full(match: re.Match[str]) -> str:
        numbers = spoken_number(match[2]), spoken_number(match[4])
        return match[0] if None in numbers else f"{match[1]} {match[2]} {match[5]} timer{match[3]}"

    return _SHARED_UNIT.sub(full, text)


_RANGE = re.compile(r"\b(?P<end>erst|first|letzt|last)(?:e[nr]?)? (?P<count>beiden|\w+)\b")


def _named_timers(text: str, listed: list[int]) -> tuple[list[int], bool]:
    """The lengths of the timers that the words can mean, and whether that is clear.

    ``listed`` are the timers Pebbo named when it asked which one, so that "the first and the last" or
    "the five" says one of them. Without that question only a length counts.
    """
    lengths, clear = [], True
    # Timers that were just named, and whether by a length.
    last: tuple[set[int], bool] | None = None
    parts = re.split(r"([,;]|\b(?:and|und)\b)", text)
    for mark, part in zip([",", *parts[1::2]], parts[::2], strict=True):
        names_one, length = _length_in(part)
        meant = [length] if length is not None else []
        numbers: set[int] = set()
        if listed and not names_one and (several := _RANGE.search(part)):
            # "The last two"
            count = 2 if several["count"] == "beiden" else spoken_number(several["count"]) or 0
            if 1 < count <= len(listed):
                lengths += listed[:count] if several["end"] in ("erst", "first") else listed[-count:]
                continue
        if not names_one:
            place = _picked(part, listed) if listed else None
            words = [w for w in re.findall(r"\w+", part) if not re.fullmatch(r"one|eine?[nr]?", w)]
            numbers |= {n for w in words if (n := spoken_number(w))} if listed else set()
            if not numbers and not (listed and _picked(part, [1, 1, 1])):
                continue
            if not numbers:
                meant = [] if place is None else [place]
            elif len(numbers) == 1 and place is None:
                [number] = numbers
                # "The two" can be two minutes or two hours. Only if it is neither, it is the second.
                meant = [n for n in listed if n in (number, number * 60, number * 3600)]
                if not meant and not re.search(r"\b(?:mit|with|for|für|über|von|of)\b", part):
                    meant = listed[number - 1 : number]
        by_length = names_one or bool(
            numbers and set(meant) & {n * f for n in numbers for f in (1, 60, 3600)}
        )
        explains = re.match(r"\s*(?:also (?:den|der|die|das)|das hei(?:ß|ss)t|that is)\b", part)
        if last and set(meant) != last[0] and (explains or (mark == "," and by_length != last[1])):
            # "The first, the ten-minute one" contradicts itself if the first has five minutes.
            return [], False
        last = set(meant), by_length
        clear = clear and len(set(meant)) == 1
        lengths += meant
    return list(dict.fromkeys(lengths)), clear


def _spoke_of_a_timer(timers: LocalTimers, reply: str) -> bool:
    """Whether the last thing that Pebbo said was about a timer, so that "it" means one."""
    reply = reply.strip(" .!?")
    if reply.endswith(_say(timers, "kept", count=2, lengths="|").split("|")[1].strip(" .")):
        return True
    sentence = re.split(r"[.!?]\s+", reply)[-1]
    last = re.split(r"[,;:]\s|\b(?:and|und|but|aber)\b", sentence)[-1]
    # "The timer has 2 minutes and 10 seconds left" ends with a length.
    unit = r"(?:minutes?|minuten?|seconds?|sekunden?|hours?|stunden?)"
    length = rf"timers?\b|^(?:\s*(?:\w+ {unit}|läuft|has|noch|left)\b)+\s*$"
    return all(
        re.search(said, part, re.IGNORECASE) for said, part in ((r"timers?\b", sentence), (length, last))
    )


def _cancelled(timers: LocalTimers, about: list[Timer]) -> ToolResult:
    lengths = [spoken_length(timer.seconds, timers.language) for timer in about]
    # All are gone only if none is left. Otherwise the lengths say which ones went.
    say = (
        _say(timers, "all cancelled")
        if len(lengths) > 1 and not timers.running
        else _say(timers, "cancelled", length=listed(list(dict.fromkeys(lengths)), timers.language))
    )
    return ToolResult(say, outcome="cancelled", data={"seconds": [timer.seconds for timer in about]})


def _cancel_each(timers: LocalTimers, lengths: list[int], listed: list[int], until: int | None) -> ToolResult:
    """Cancel the timers of these lengths, or none if one of them never ran."""
    running = [length for length, _ in timers.status()]
    missing = [length for length in lengths if length not in running]
    # One that Pebbo had named may have ended since.
    if missing and (len(missing) == len(lengths) or any(length not in listed for length in missing)):
        length = spoken_length(missing[0], timers.language)
        return ToolResult(_say(timers, "missing", length=length), ok=False, outcome="missing")
    gone = [timer for length in lengths for timer in timers.cancel(length, until=until)[1]]
    return _cancelled(timers, gone) if gone else ToolResult(_say(timers, "none"), ok=False, outcome="none")


async def cancel_timer(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    timers = timers_of(context)
    if timers is None:
        return _UNAVAILABLE
    if context.cut_off():
        return _LEFT_ALONE
    language = timers.language
    everything = flag(arguments, "all")
    if context.consent is not None:
        reply = context.previous_reply.rstrip()
        asked = reply.endswith(_which(timers, ["|"]).split("|")[1])
        # The answer belongs to the timers Pebbo named, also if one of them has ended since or if the model
        # calls once for each of several.
        named_then = [spoken_length(length, language) for length in timers.asked_about]
        listed = timers.asked_about if asked and reply.endswith(_which(timers, named_then)) else []
        said = _each_with_its_unit(_in_whole_units(context.utterance))
        running = [length for length, _ in timers.status()]
        if timers.at_sentence[0] is not context.sentence:
            timers.at_sentence = context.sentence, running
        order = listed or timers.at_sentence[1] or running
        kept: list[int] = []
        not_these: list[int] = []
        rest, spared = all_but(said)
        if spared and cancels_all(what_stops(rest), choosing=asked):
            said = rest
            kept, clear = _named_timers(spared, order)
            # "Except the first one and the timer I just set" does not say all of them, so Pebbo asks.
            clear = clear and {*kept} <= {*order}
            clear = clear and not leaves_some_open(rest)
            clear = clear and all(
                is_a_timer(one) and _named_timers(one, order)[0] for one in spared.split(" and ")
            )
        else:
            # "The first and the second, let the second run"
            not_these = _named_timers(spared, order)[0] if spared else []
            said, spared = (said if spared else rest), ""
            said, excluded = choice_and_excluded(corrected_choice(bare_choice(said)) if asked else said)
            not_these = [*not_these, *_named_timers(excluded, order)[0]]
        stops = what_stops(said)
        names_a_length = _length_in(stops)[0]
        all_of_them = cancels_all(stops, choosing=asked) and not names_a_length and not spared
        if spared:
            named = [length for length in order if length not in kept]
            clear, everything = clear and bool(named), False
        else:
            named, clear = ([], True) if all_of_them else _named_timers(stops, listed)
            # "The first one, but not the first one" and "all, neither the first nor the last"
            if {*named} & {*not_these} or (
                (cancels_all(stops, choosing=asked) or (asked and says_all(said))) and leaves_some_open(said)
            ):
                clear, named, all_of_them = False, [], False
        # "All of them" means all, even if the call names only one.
        everything = (everything and len(named) < 2) or all_of_them
        of_timers = asked or _spoke_of_a_timer(timers, reply)
        if not asks_to_cancel_timer(said, choosing=asked, everything=everything, talking_of_timers=of_timers):
            return ToolResult(ok=False, outcome="unwanted")
    try:
        seconds = length_of(arguments)
    except ValueError:
        return ToolResult(_say(timers, "unclear"), ok=False, outcome="invalid")
    if context.consent is not None:
        unclear = ToolResult(_say(timers, "unclear"), ok=False, outcome="unclear")
        if re.search(r"\b(?:both|beiden?)\b", stops) and not _RANGE.search(stops):
            if all_of_them and len(listed) == 2:
                # One of the two may have ended since Pebbo named them.
                return _cancel_each(timers, list(dict.fromkeys(listed)), listed, context.timers_until)
            # Nothing runs any more after the first of several calls.
            if running and not (everything and len(running) == 2):
                return unclear
        # "Stop the timer, not the ten-minute one" while only that one runs
        if seconds in not_these or (running and not named and {*running} <= {*not_these}):
            return unclear
        if named or not clear:
            # A model may call once for each of them, or once for all.
            wrong = seconds not in named if seconds is not None else not clear
            if everything or wrong or (spared and not clear):
                return unclear
            targets = named if seconds is None else [seconds]
            return _cancel_each(timers, targets, order, context.timers_until)
        if running and not everything and _picked(stops, [1, 1, 1]):
            # "The first" without that question. Pebbo may have named others before, so the call must fit.
            place = _picked(stops, order)
            if seconds in _named_timers(stops, order)[0]:
                # "The first two" in two calls: the first of them no longer runs.
                place = seconds
            named_before = len(re.findall(r"\btimers?\b", reply, re.IGNORECASE))
            if (
                place not in running
                or asked
                or named_before > len(running)
                or (len(order) > 1 and seconds not in (None, place))
            ):
                return unclear
        seconds = None if all_of_them else seconds
    # Which timers a stop word is about is the conversation's to say, so it is no argument.
    outcome, about = timers.cancel(seconds, everything=everything, until=context.timers_until)
    if outcome == "ended":
        return _ENDED
    lengths = [spoken_length(timer.seconds, language) for timer in about]
    if outcome == "cancelled":
        return _cancelled(timers, about)
    if outcome == "missing" and seconds is not None:
        return ToolResult(
            _say(timers, "missing", length=spoken_length(seconds, language)), ok=False, outcome=outcome
        )
    if outcome == "which":
        timers.asked_about = [timer.seconds for timer in about]
        say = _which(timers, lengths)
        return ToolResult(
            say, ok=False, outcome=outcome, data={"seconds": [timer.seconds for timer in about]}
        )
    return ToolResult(_say(timers, "none"), ok=False, outcome="none")


def _not_in_a_routine(_arguments: dict[str, Any]) -> Preview:
    """A routine runs without a conversation, so there is no Pebbo to say the end at."""
    return Preview(problem=NOT_IN_A_ROUTINE)


_LENGTH: dict[str, Any] = {
    "hours": {
        "type": "number",
        "description": Phrase("Stunden, sonst weglassen", "Hours, otherwise leave out"),
    },
    "minutes": {
        "type": "number",
        "description": Phrase("Minuten, sonst weglassen", "Minutes, otherwise leave out"),
    },
    "seconds": {
        "type": "number",
        "description": Phrase("Sekunden, sonst weglassen", "Seconds, otherwise leave out"),
    },
}


def register_timer_tools(registry: ToolRegistry) -> None:
    registry.register(
        Tool(
            name="start_timer",
            description=Phrase(
                "Stellt an diesem Pebbo einen kurzen Timer, dessen Ende Pebbo einmal ansagt. Für alle, auch "
                "für Gäste. Nur wenn jemand einen Timer oder Countdown für eine Dauer möchte, zum Beispiel "
                "'Stell einen Timer auf 5 Minuten' oder 'Set a timer for 5 minutes'. Die Dauer genau wie "
                "gesagt: 'anderthalb Minuten' ist minutes 1 und seconds 30. Höchstens 2 Stunden. Nicht "
                "für eine Uhrzeit und nicht, wenn Pebbo an eine Sache erinnern soll: das ist set_reminder.",
                "Sets a short timer at this Pebbo, whose end Pebbo announces once. For everyone, also for "
                "guests. Only when somebody wants a timer or countdown for a length of time, for example "
                "'Set a timer for 5 minutes'. The length exactly as said: 'a minute and a half' is minutes "
                "1 and seconds 30. At most 2 hours. Not for a time of day, and not when Pebbo should "
                "remind of something: that is set_reminder.",
            ),
            parameters={
                "type": "object",
                "properties": {
                    **_LENGTH,
                    "replace": {
                        "type": "boolean",
                        "description": Phrase(
                            "true, wenn die Person den eben gestellten Timer korrigiert oder neu startet, "
                            "zum Beispiel 'nein, zehn Minuten'. Sonst weglassen.",
                            "true if the person corrects or restarts the timer that was just set, for "
                            "example 'no, ten minutes'. Otherwise leave out.",
                        ),
                    },
                },
            },
            run=start_timer,
            permission="everyone",
            preview=_not_in_a_routine,
        )
    )
    registry.register(
        Tool(
            name="timer_status",
            description=Phrase(
                "Sagt, wie lange die Timer an diesem Pebbo noch laufen, zum Beispiel bei 'Wie lange noch?' "
                "oder 'How much time is left?'. Pebbo weiss das nur durch dieses Werkzeug.",
                "Says how long the timers at this Pebbo still run, for example for 'How much time is "
                "left?'. Pebbo only knows that through this tool.",
            ),
            parameters={"type": "object", "properties": {}},
            run=timer_status,
            permission="everyone",
            preview=_not_in_a_routine,
        )
    )
    registry.register(
        Tool(
            name="cancel_timer",
            description=Phrase(
                "Bricht einen Timer an diesem Pebbo ab, zum Beispiel bei 'Brich den Timer ab', 'Lösch den "
                "Timer' oder 'Cancel the timer'. Laufen mehrere, die Dauer des gemeinten Timers angeben.",
                "Cancels a timer at this Pebbo, for example for 'Cancel the timer' or 'Stop the timer'. If "
                "several are running, give the length of the one that is meant.",
            ),
            parameters={
                "type": "object",
                "properties": {
                    **_LENGTH,
                    "all": {
                        "type": "boolean",
                        "description": Phrase(
                            "true, wenn alle Timer gemeint sind", "true if all timers are meant"
                        ),
                    },
                },
            },
            run=cancel_timer,
            permission="everyone",
            preview=_not_in_a_routine,
        )
    )
