"""Detect "Hey Pebbo" in transcripts.

Speech recognition spells the made-up name in many ways ("Pebo", "Bebo", "Pecco") and often
drops the "Hey". Pebbo therefore wakes up when its name, compared phonetically, is among the
first words of a transcript.
"""

from __future__ import annotations

import enum
import re
import time
from collections.abc import Callable
from difflib import SequenceMatcher

from loguru import logger
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    Frame,
    InterruptionFrame,
    TranscriptionFrame,
)
from pipecat.turns.types import ProcessFrameResult
from pipecat.turns.user_start.wake_phrase_user_turn_start_strategy import (
    WakePhraseUserTurnStartStrategy,
    _WakeState,
)

NAME = "pebbo"
KNOWN_SPELLINGS = frozenset(
    {
        "pebbo",
        "pebo",
        "peppo",
        "pepo",
        "bebo",
        "bebbo",
        "pebbu",
        "pebble",
        "pebbles",
        "peco",
        "people",
        "peppel",
        "beppo",
    }
)
GREETINGS = frozenset({"hey", "hei", "hi", "hallo", "he", "ey", "hoi", "ok", "okay"})
# "Okay" is also a yes, and begins a goodbye: "Okay, tschüss Pebbo".
_CLEAR_GREETINGS = GREETINGS - {"ok", "okay"}
# Biases Whisper towards the name. It can make Whisper hear "Bebbo" in a lone "mhm", which
# is why a name on its own never wakes Pebbo (see addresses_pebbo).
RECOGNITION_HOTWORDS = "Pebbo"

_SIMILARITY = 0.72
_SEARCH_WORDS = 3
# Speech recognition sometimes splits the name into two short words, such as "Pei Bo".
_SPLIT_PART = 4
_WORD = re.compile(r"[a-zäöüß]+")
_PHONETIC = (
    ("ph", "f"),
    ("ck", "k"),
    ("b", "p"),
    ("d", "t"),
    ("g", "k"),
    ("c", "k"),
    ("q", "k"),
    ("u", "o"),
    ("ä", "e"),
    ("y", "i"),
)


def phonetic(word: str) -> str:
    """Reduce a word to a rough sound representation, for example "Pecco" to "peko"."""
    word = word.lower()
    for source, target in _PHONETIC:
        word = word.replace(source, target)
    return re.sub(r"(.)\1+", r"\1", word)


def is_name(word: str) -> bool:
    """Return whether a single word sounds like "Pebbo"."""
    word = word.lower()
    if word in KNOWN_SPELLINGS:
        return True
    return SequenceMatcher(None, phonetic(word), phonetic(NAME)).ratio() >= _SIMILARITY


_FUSED_GREETINGS = ("hei", "hai", "ei", "ai", "he", "hi")


def greeting_with_name(token: str) -> bool:
    """Return whether one word is a greeting and the name run together, such as "Eipepo"."""
    return any(
        token.startswith(greeting) and len(token) - len(greeting) >= 3 and is_name(token[len(greeting) :])
        for greeting in _FUSED_GREETINGS
    )


def addresses_pebbo(text: str) -> bool:
    """Return whether a transcript starts by addressing Pebbo.

    The name must come with a greeting ("Hey Pebbo") or be followed by at least two more
    words ("Pebbo, wie spät ist es?"). A lone name is ignored, because speech recognition
    sometimes hears it in short sounds such as "mhm". A sentence that is only a goodbye or thanks
    calls nobody, wherever the name stands in it.
    """
    if only_a_goodbye(text):
        return False
    tokens = _WORD.findall(text.lower())
    for index, token in enumerate(tokens[: _SEARCH_WORDS + 1]):
        if index == 0 and greeting_with_name(token):
            return True
        length = _name_length(tokens, index)
        if not length:
            continue
        greeted = any(word in GREETINGS for word in tokens[:index])
        followed = len(tokens) - index - length >= 2
        return greeted or followed
    return False


def words_of(text: str) -> str:
    """The words of a text in small letters, without punctuation and digits."""
    return " ".join(_WORD.findall(text.lower()))


def only_a_call(text: str) -> bool:
    """Return whether a transcript is a greeting, Pebbo's name or both, and nothing else.

    "Okay" is not taken for a greeting here, because on its own it is a yes. Digits and letters
    of other scripts are words as well, although Pebbo does not look for its name in them.
    """
    if any(character.isalnum() for character in _WORD.sub("", text.lower())):
        return False
    tokens = _WORD.findall(text.lower())
    if not tokens:
        return False
    index = 1 if tokens[0] in _CLEAR_GREETINGS else 0
    if index < len(tokens):
        index += 1 if greeting_with_name(tokens[index]) else _name_length(tokens, index)
    return index == len(tokens)


def _name_length(tokens: list[str], index: int) -> int:
    """How many words at ``index`` form the name: 1, 2 for a split name such as "Pei Bo", or 0."""
    token = tokens[index]
    if token in GREETINGS:
        return 0
    if is_name(token):
        return 1
    following = tokens[index + 1] if index + 1 < len(tokens) else ""
    if (
        following
        and len(token) <= _SPLIT_PART
        and len(following) <= _SPLIT_PART
        and is_name(token + following)
    ):
        return 2
    return 0


# Hardly ever the name of anything. Without a word that quotes them they are the person's own.
_PLAIN_FAREWELLS = (
    "tschüss",
    "tschüssi",
    "tschüs",
    "tschau",
    "ciao",
    "bye",
    "ade",
    "adieu",
    "auf wiedersehen",
    "machs gut",
    "mach s gut",
    "servus",
)
_NIGHT_FAREWELLS = ("gute nacht", "schlaf gut")
# Also a time: "Verschiebe den Termin bis morgen".
_UNTIL_FAREWELLS = ("bis später", "bis bald", "bis morgen")
FAREWELLS = (*_PLAIN_FAREWELLS, *_NIGHT_FAREWELLS, *_UNTIL_FAREWELLS)
# Goodbyes that only show that a sentence is no call. They do not end a conversation.
_WHEN = (
    r"(?: (?:zum|am|im|in|nächste[nsr]?|next))*"
    r"(?: (?:heute|heut|morgen|übermorgen|früh|mittag|nachmittag|abend|nacht|dann|nachher|gleich|bald|später"
    r"|mal|woche|wochenende|jahr|\w+tag"
    r"|today|tonight|tomorrow|morning|later|soon|then|time|week|weekend|year|\w+day))+"
)
_MORE_FAREWELLS = (
    r"tschüss\w+",
    rf"(?:bis|until|till){_WHEN}",
    r"(?:schlaf|träum) (?:schön|süß|süss|was schönes)",
    r"(?:schönen (?:tag|abend)|schöne (?:nacht|träume)|schönes wochenende)",
    r"auf wiederhören",
    r"mach es gut",
    r"good ?(?:bye|night)",
    rf"(?:see|catch|talk to) (?:you|ya)(?:{_WHEN})?",
    r"sleep (?:well|tight)",
    r"sweet dreams",
    r"take care",
    r"have a (?:good|nice|great) (?:night|day|evening)",
)
_THANKS = re.compile(
    r"\b(?:"
    r"(?:(?:vielen|besten|herzlichen|lieben|tausend) )*dank(?: dir| euch)?"
    r"|(?:ich )?danke(?: dir| euch)?(?: sehr| schön| vielmals)?|dankeschön|merci(?: vielmals)?"
    r"|(?:many )?thanks(?: a lot)?(?: so much| very much)?|thank you(?: so much| very much)?"
    r")\b"
)
_FAREWELL = re.compile(rf"\b(?:{'|'.join((*_MORE_FAREWELLS, *map(re.escape, FAREWELLS)))})\b")
# One goodbye, also said twice: "Bye bye".
_LEAVES = re.compile(rf"\b({'|'.join(map(re.escape, (*_PLAIN_FAREWELLS, *_NIGHT_FAREWELLS)))})(?: \1)*\b")
# These two count only if nothing else is said between the commas. The English words are often the name of
# a routine or a part of one, and then a question follows that needs an answer: "Good night should turn
# off everything", "Every evening at ten, say good night".
_ENGLISH_LEAVES = re.compile(r"\bgood ?(?:bye|night)\b")
_UNTIL_LEAVES = re.compile(rf"\b(?:{'|'.join(_UNTIL_FAREWELLS)})\b")
# A quotation mark or a colon right before a goodbye makes it a quote or a name: "Durchsage: Gute Nacht".
_QUOTED = re.compile(
    r"(?::\s*|[\"«»„“”‚‘]\s?)(?:"
    + "|".join(re.escape(words).replace(r"\ ", r"[\s'’-]+") for words in FAREWELLS)
    + r"|good ?(?:bye|night))\b"
)
_SENTENCE_END = re.compile(r"[.!?…\n]+")
# Other quotation marks and hyphens end no clause ("Gute-Nacht-Routine").
_CLAUSE_END = re.compile(r"[,;]+|\s[-–—]+\s")
_NAMING = r"(?:nenne?|call|(?:re)?name)(?: (?:sie|es|it)| (?:die|the) (?:routine|szene|scene))?"
# What a comma parts from the goodbye that belongs to it: "Sag Anna, gute Nacht", "When I say, bye, ...".
_GOES_ON = re.compile(
    r"(?:(?:bitte|please|und|and|dann|then) )*(?:sage?|wünsche?|say|tell|wish)"
    r"(?: (?:to|the|my|de[mnr]|meine[mnr]?|unsere[mnr]?))* \w+"
    r"|(?:.* )?(?:ich sage|sagst|sagt|says?|called|named|namens|heißt|heisst)"
    rf"|(?:.* )?{_NAMING}"
)
# A routine or scene that is only being made has no name yet, so what follows can be its name.
_NEW_ROUTINE = re.compile(r"\b(?:an?|new|eine|neue) (?:routine|scene|szene)$")
# Where a goodbye is only spoken of.
_SAID = frozenset(
    {"sage", "sagst", "sagt", "sagen", "sagte", "gesagt", "wünsche", "wünscht", "wünschen", "gewünscht"}
    | {"say", "says", "said"}
)
_SAYING = _SAID | {"sag", "wünsch", "schreib", "schreibe", "schick", "schicke", "richte", "antworte"}
_SAYING |= {"tell", "wish"}
_MOST_ADDRESSED = 7  # "Sag jeden Abend um zehn Uhr den Kindern gute Nacht"
_I = frozenset({"ich", "wir", "mich", "i", "we", "let"})
_TO_PEBBO = frozenset({"mir", "uns", "dir", "euch", "me", "us", "you"})
# With one of these words the sentence already tells what to say, and the goodbye after it is the
# person's own. Whom to say it to stands in the dative: "Sag der Oma", but "Sag Anna, sie soll kommen".
_SAYS_WHAT = frozenset(
    {"das", "die", "sie", "er", "es", "dass", "was", "etwas", "nichts", "nicht"}
    | {"bescheid", "hallo", "hi", "danke", "thanks", "ist", "sind", "hat", "is", "are", "s"}
    | {"to", "she", "he", "they", "it"}
)
_ONE = frozenset({"ein", "eine", "einen"})
_SPLIT_VERB_ENDS = frozenset({"auf", "aus", "an", "ab"})  # "Schreib Milch auf"
_CONDITIONS = frozenset(
    {"wenn", "falls", "sobald", "dass", "ob", "nachdem", "bevor", "bis", "jeden", "jede", "jedes", "täglich"}
    | {"when", "whenever", "if", "once", "after", "until", "till", "every", "each", "soon"}
)
_ARTICLES = _ONE | {"der", "die", "das", "den", "dem", "einer", "neue", "mein", "meine", "meinen", "meiner"}
_ROUTINES = frozenset({"routine", "routinen", "szene", "szenen", "automation", "automatisierung"})
# What the goodbye right after it belongs to, as a name or a word.
_NAMED_BEFORE = re.compile(
    r"\b(?:für|als|in|zur|bei|mit|for|as|to|with"
    r"|heißt|heisst|namens|namen?|worte?n?|satz|befehl|called|named|word"
    rf"|name (?:ist|is)|{_NAMING}"
    r"|(?:start|aktivier|deaktivier|pausier|lösch|änder|lern|entfern|spiel)e?|vergiss)$"
)
_NAMED_AFTER = _ROUTINES | {"geschichte", "lied", "modus", "heißt", "heisst", "soll", "sollte", "ist"}
_BEFORE_A_NAME = frozenset({"bitte", "einfach", "doch", "lieber", "please", "just"})  # "Nenn sie bitte …"
_ADDS_NOTHING = frozenset({"bitte", "jetzt", "zusammen", "allerseits"})
_UNTIL_AN_HOUR = re.compile(r"\b(bis|until|till)(?: um)? \d{1,2}(?:[:.]\d{2})?(?: uhr)?\b(?! grad)")
_THAT_WAS_ALL = re.compile(
    r"\b(?:das wars?(?: s)?(?: alles)?|that(?: s| is| was) all|alles klar|für heute|for today)\b"
)
# What else a goodbye may hold. No request can be made of these words alone.
_AROUND_A_GOODBYE = GREETINGS | frozenset(
    {"ja", "jo", "gut", "na", "dann", "also", "so", "auch", "noch", "dir", "euch", "lieber"}
    | {"then", "too", "my", "dear"}
)
# The usual remarks after a goodbye, each to its last word. A request can begin like any of them ("für
# zehn Minuten Musik", "bis Montag einen Termin eintragen"), and a lost request is worse than waking for
# nothing. So whatever is not listed here is a call.
_VERY = r"(?:(?:so|sehr|echt|wirklich|total|ganz|really|very|so much) )*"
_PRAISE = (
    r"(?:nett|lieb|süß|süss|super|toll|prima|perfekt|klasse|spitze|schön|hilfreich"
    r"|great|nice|kind|lovely|perfect|awesome|helpful|the best|well done|good job|great job)"
)
_NOW = r"(?: (?:jetzt|dann|mal|schon|auch|now|then))*"
_REMARK = re.compile(
    "|".join(
        (
            # "bis nach dem Essen", "bis zum Sommer", "bis Weihnachten"
            r"bis (?:(?:nach|vor|zu[mr]?|in) (?:de[mnr] )?)?(?!wann\b)\w+",
            r"(?:für|for) (?:alles|everything|(?:heute|today)"
            r"|(?:deine|die|your|the|all your|all the) (?:\w+ )?"
            r"(?:hilfe|mühe|unterstützung|auskunft|antwort|geduld|help|support|answer|patience)"
            r"|helping(?: me)?(?: out)?)",
            r"dass du (?!.*\b(?:nicht|kein\w*|vergessen)\b)(?:\w+ ){0,4}(?:\w*ge\w+|erinnert) (?:hast|bist)",
            r"du hast (?:mir |uns )?" + _VERY + r"geholfen",
            r"(?:du bist|du warst|you are|you re|you were) (?:mir )?" + _VERY + _PRAISE,
            r"du bist (?:ein|der|die|das) (?:schatz|engel|held|beste)",
            r"(?:(?:das|es) (?:war|ist)|(?:that|it) (?:was|is|s)) "
            + _VERY
            + _PRAISE
            + "(?: von dir| of you)?",
            _VERY + _PRAISE + r"(?: gemacht| von dir| of you)?",
            r"gemacht",  # "Gut" before it says nothing on its own.
            r"das hat (?:mir |uns )?" + _VERY + r"(?:" + _PRAISE + r" )?(?:geholfen|geklappt|gereicht)",
            r"das reicht(?: mir| uns)?" + _NOW,
            r"that helped(?: me)?(?: a lot| so much)?",
            # "ich geh jetzt ins Bett", "wir sind dann mal weg", "I'm going to bed"
            r"(?:ich|wir) (?:geh|gehe|gehen|bin|sind|muss|müssen)" + _NOW + " "
            r"(?:ins bett|schlafen|los|weg|heim|nach hause|müde)",
            r"(?:i m|i am|we re|we are)" + _NOW + r" (?:going to (?:bed|sleep)|leaving|tired)",
            rf"wir (?:sehen|hören|sprechen) uns(?:{_WHEN})?",
        )
    )
)
SLEEP_WORDS = frozenset(
    {"stopp", "stop", "halt", "ruhe", "schluss", "aufhören", "schlafen", "still", "pause"}
)
_SLEEP_COMMAND_MAX_WORDS = 5
_FAREWELL_REPLY_SECONDS = 10.0


def is_farewell(text: str) -> bool:
    """Return whether a transcript says goodbye, for example "Okay, tschüss Pebbo".

    A goodbye the sentence only speaks of is none: "Sag Anna gute Nacht" is a request, and "Create a
    good night routine" needs an answer to the question that follows it.
    """
    clauses: list[tuple[str, bool]] = []  # Whether the clause stands between two parts of its sentence.
    for sentence in _SENTENCE_END.split(_without_quotes(text.lower())):
        parts = [part for part in map(words_of, _CLAUSE_END.split(sentence)) if part]
        quiet = [_says_nothing_else(part.split()) for part in parts]
        clauses += (
            (part, not all(quiet[:index]) and not all(quiet[index + 1 :])) for index, part in enumerate(parts)
        )
    before = previous = ""
    for said, between in clauses:
        silent = _says_nothing_else(said.split())
        new = _NEW_ROUTINE.search(before) is not None
        goes_on = any(map(_GOES_ON.fullmatch, (before, previous))) or _belongs_to(before, said)
        if not goes_on:
            last = said.rpartition(" und ")[2]  # "Mach das Licht aus und bis morgen"
            if _UNTIL_LEAVES.search(last) and _says_nothing_else(last.split()):
                return True
            if _ENGLISH_LEAVES.search(said) and silent and not (between or new):
                return True
        whole = f"{before} {said}" if goes_on else said
        start = 0
        for match in _LEAVES.finditer(whole):
            plain = match[1] in _PLAIN_FAREWELLS
            name = new and between if plain else new or (between and silent)
            words = whole[start : match.start()].split(), whole[match.end() :].split()
            if not name and not _only_spoken_of(*words, plain=plain):
                return True
            start = match.end()
        before, previous = whole, said
    return False


def _without_quotes(lowered: str) -> str:
    """Put a word for every goodbye that is quoted. A text that is nothing but a quote stays as it is."""

    def quote(match: re.Match[str]) -> str:
        alone = _says_nothing_else(words_of(lowered[: match.start()]).split())
        return match[0] if alone else " quote "

    return _QUOTED.sub(quote, lowered)


def _belongs_to(before: str, said: str) -> bool:
    """Whether the words before a comma tell when Pebbo is to say what follows, or who says it."""
    goodbye = _LEAVES.match(said)
    if goodbye and not _SAID.isdisjoint(said[goodbye.end() :].split()[:1]):
        return not _says_nothing_else(before.split())  # "Eine Routine, die abschließt, gute Nacht sagt"
    verb = next((word for word in said.split() if word not in {"dann", "then", "please"} | _ADDS_NOTHING), "")
    return verb in ("sagt", "says") or (verb in _SAYING and not _CONDITIONS.isdisjoint(before.split()))


def _only_spoken_of(before: list[str], after: list[str], *, plain: bool) -> bool:
    """Whether a goodbye between these words is a name, a quote or a message for someone else.

    One's own goodbye stands at the start or the end of what someone says, or on its own. There it is
    taken for one in doubt, as in "Ich sag dann mal tschüss" or "Sag tschüss". ``plain`` tells that it
    is a word such as "tschüss", which no routine is named after unless the sentence says so.
    """
    name = next((index for index, word in enumerate(after) if is_name(word)), len(after))
    after = [word for word in after[:name] if word not in _ADDS_NOTHING]
    verb = after[1:2] if after[:1] == ["zu"] else after[:1]
    reported = not _CONDITIONS.isdisjoint(before)
    if before and not _SAID.isdisjoint(verb):
        return reported or _I.isdisjoint(before)  # "Kannst du Anna gute Nacht sagen?"
    if before and before[-1] == "und":
        return False  # "Schreib Milch auf und tschüss"
    if not _says_nothing_else(before) and not _says_nothing_else(after):
        return True  # "Erstelle eine Gute-Nacht-Routine", "Sag gute Nacht im Kinderzimmer"
    if plain and _NEW_ROUTINE.search(" ".join(before)):
        return True  # "Erstelle eine Routine Tschüss", but "Lösch die Routine tschüss"
    while before and before[-1] in _BEFORE_A_NAME:
        before = before[:-1]
    # "Vergiss das tschüss" is about something else, "Lösche die Gute Nacht" is not.
    while before and before[-1] in (_ONE if plain else _ARTICLES):
        before = before[:-1]
    if _NAMED_BEFORE.search(" ".join(before)) or not _NAMED_AFTER.isdisjoint(after[:1]):
        return True
    if not plain and before and before[-1] in _ROUTINES:
        return True
    said_at = next((i for i in reversed(range(len(before))) if before[i] in _SAYING), None)
    if said_at is None:
        return False
    to = before[said_at + 1 :]
    if len(to) > _MOST_ADDRESSED or any(map(is_name, to)) or not _SPLIT_VERB_ENDS.isdisjoint(to[-1:]):
        return False
    # "Schick Anna eine Nachricht tschüss", but "Wünsch Anna eine schöne gute Nacht"
    if not (_SAYS_WHAT | _ONE if plain else _SAYS_WHAT).isdisjoint(to):
        return False
    if reported:
        return True
    if said_at and before[said_at - 1] in _I:
        return False
    if to:
        return _I.isdisjoint(to) and to[0] not in _TO_PEBBO  # "Sag Anna von mir gute Nacht"
    return said_at > 0 and _I.isdisjoint(before)


def _says_nothing_else(words: list[str]) -> bool:
    """Whether these words beside a goodbye are only thanks, another goodbye or a short remark."""
    rest = _THAT_WAS_ALL.sub(" ", _FAREWELL.sub(" ", without_thanks(" ".join(words)))).split()
    return _asks_for_nothing([word for word in rest if word not in ("und", "and") and not is_name(word)])


def without_thanks(text: str) -> str:
    """Leave every "danke" or "thank you" out of words in small letters without punctuation."""
    return _THANKS.sub(" ", text)


def only_a_goodbye(text: str) -> bool:
    """Whether a transcript says goodbye or thanks and nothing else, such as "Okay, tschüss Pebbo".

    One of a few usual remarks may stand with it ("Danke Pebbo, sehr nett"), but nothing else: it may be
    a request or a question, and with a question mark it always is. A greeting right before the name
    ("Hey Pebbo, danke") is the wake phrase and stays a call.
    """
    if "?" in text:
        return False
    lowered = _UNTIL_AN_HOUR.sub(r"\1 dann", text.lower())
    if any(character.isalnum() for character in _WORD.sub("", lowered)):
        return False  # Digits and letters of other scripts are words as well.
    tokens = _WORD.findall(lowered)
    for index, token in enumerate(tokens):
        if greeting_with_name(token):
            return False
        if token in _CLEAR_GREETINGS and index + 1 < len(tokens) and _name_length(tokens, index + 1):
            return False
    parts = _parts(lowered)
    rests = [_THAT_WAS_ALL.sub(" ", _FAREWELL.sub(" ", without_thanks(part))) for part in parts]
    if all(_THAT_WAS_ALL.sub(" ", part) == rest for part, rest in zip(parts, rests, strict=True)):
        return False
    return all(_asks_for_nothing(rest.split()) for rest in rests)


def _names_pebbo(text: str) -> bool:
    tokens = _WORD.findall(text.lower())
    return any(_name_length(tokens, index) for index in range(len(tokens)))


def _parts(lowered: str) -> list[str]:
    """The words of a sentence between its commas, its "und" and Pebbo's name."""
    parts: list[str] = []
    for clause in re.split(r"[^\w\s'’]+|\b(?:und|and)\b", lowered):
        tokens, index = _WORD.findall(clause), 0
        part: list[str] = []
        while index < len(tokens):
            length = _name_length(tokens, index)
            if length:
                parts.append(" ".join(part))
                part = []
            else:
                part.append(tokens[index])
            index += length or 1
        parts.append(" ".join(part))
    return [part for part in parts if part]


def _asks_for_nothing(rest: list[str]) -> bool:
    """Whether what a part holds besides a goodbye or thanks is nothing or a short remark."""
    while rest and rest[0] in _AROUND_A_GOODBYE:
        rest = rest[1:]
    said = " ".join(rest)
    if all(word in _AROUND_A_GOODBYE for word in rest):
        return True
    return _REMARK.fullmatch(said) is not None


def is_sleep_command(text: str) -> bool:
    """Return whether a short transcript tells Pebbo to stop, for example "Halt, stopp bitte"."""
    tokens = _WORD.findall(text.lower())
    return 0 < len(tokens) <= _SLEEP_COMMAND_MAX_WORDS and any(token in SLEEP_WORDS for token in tokens)


def is_fragment(text: str) -> bool:
    """Return whether a transcript is only a short start of an utterance, such as "Hey"."""
    return len(_WORD.findall(text.lower())) <= 3


class _Goodbye(enum.Enum):
    """How far a goodbye is, from the person's to the end of the conversation."""

    HEARD = "heard"
    ANSWERING = "answering"
    # Pebbo has said its own and still does what was asked for.
    ANSWERED = "answered"


class PebboWakeStrategy(WakePhraseUserTurnStartStrategy):
    """Pipecat's wake phrase strategy with phonetic matching of Pebbo's name.

    A short pause after "Hey Pebbo," splits speech into two transcripts. A short fragment is
    therefore kept for a few seconds and checked together with the next transcript. So is a goodbye or
    thanks with Pebbo's name, however long: a request may follow after a pause.

    While awake, "Stopp" or "Ruhe" ends the conversation at once without an answer, and a
    goodbye ends it after Pebbo has said goodbye.

    ``owes`` tells whether Pebbo still does what the sentence with the goodbye asked for ("Stell einen
    Timer, tschüss") or has not said so yet. Then the conversation ends right after that (decision
    161). ``on_only_work_left`` runs when Pebbo has said goodbye and that is still to come: whoever
    speaks from then on speaks in the next conversation. Of what is said meanwhile, a transcript that
    ``changes_nothing`` (a "danke", an echo) is ignored, and everything else ends the conversation at
    once. What the tools then still do about the sentence before is theirs to decide. A new call
    begins the next conversation in the same moment.

    ``second_goodbye`` tells whether a transcript is another goodbye that is surely not Pebbo's own voice.
    The person has left then, so nothing that is still open is begun any more.

    ``on_last_words`` is told a transcript that ends the conversation while that still goes on, and a
    second goodbye: it may take back what was asked for there (decision 176).

    ``on_end`` ends a conversation, however it came to its end. It runs before the next transcript is
    looked at, so the words of a new call that is already there are not taken away with the old ones.

    ``own_voice`` tells whether a transcript is only Pebbo's own voice, whose words count for
    nothing of this. ``overheard`` tells whether a transcript holds something Pebbo said to one
    person besides other words. Nobody knows who said its name then, so it does not wake Pebbo.

    ``on_stop`` is told the sentence that ended the conversation, after it
    ended. Nothing said to a sleeping Pebbo gets there. A stop word said to a sleeping Pebbo goes
    to ``on_stop_again``: it has nothing to stop and wakes nothing, but whoever still waits whether
    the sentence that ended the conversation goes on learns that it was said once more.

    ``on_dropped`` runs when speech is ignored because Pebbo sleeps, with whether its transcript
    is of the latest speech.
    """

    def __init__(
        self,
        *,
        timeout: float,
        fragment_seconds: float = 4.0,
        own_voice: Callable[[str], bool] = lambda _text: False,
        overheard: Callable[[str], bool] = lambda _text: False,
        on_stop: Callable[[str], object] = lambda _text: None,
        on_stop_again: Callable[[str], object] = lambda _text: None,
        on_dropped: Callable[[bool], None] | None = None,
        owes: Callable[[], bool] = lambda: False,
        changes_nothing: Callable[[str], bool] = lambda _text: False,
        second_goodbye: Callable[[str], bool] = lambda _text: False,
        on_only_work_left: Callable[[], None] = lambda: None,
        on_last_words: Callable[[str], None] = lambda _text: None,
        on_end: Callable[[], None] = lambda: None,
    ) -> None:
        super().__init__(phrases=["hey pebbo"], timeout=timeout)
        self._own_voice, self._overheard = own_voice, overheard
        self._on_stop, self._on_stop_again = on_stop, on_stop_again
        self._on_dropped = on_dropped
        self._owes, self._changes_nothing = owes, changes_nothing
        self._second_goodbye = second_goodbye
        self._on_only_work_left, self._on_end = on_only_work_left, on_end
        self._on_last_words = on_last_words
        self._fragment = ""
        self._fragment_at = 0.0
        self._fragment_seconds = fragment_seconds
        self._goodbye: _Goodbye | None = None
        # When it was heard, and once Pebbo has answered it, when that answer ended.
        self._goodbye_at = 0.0

    async def process_frame(self, frame: Frame) -> ProcessFrameResult | None:
        if self.state == _WakeState.AWAKE:
            said = frame.text if isinstance(frame, TranscriptionFrame) else ""
            if self._own_voice(said):
                said = ""
            if is_sleep_command(said):
                logger.info("Sleep command heard")
                self._on_last_words(said)
                await self.broadcast_frame(InterruptionFrame)
                await self.trigger_reset_aggregation()
                self.go_to_sleep()
                self._on_stop(said)
                return None
            if (
                self._goodbye in (_Goodbye.HEARD, _Goodbye.ANSWERING)
                and isinstance(frame, TranscriptionFrame)
                and said
                and self._second_goodbye(said)
            ):
                # Take back the request without starting a new turn for "Good night".
                self._on_last_words(said)
                await self.trigger_reset_aggregation()
                self._dropped(frame)
                return None
            if self._goodbye_ends_with(frame, said):
                if said:
                    self._on_last_words(said)
                self.go_to_sleep()
                if isinstance(frame, TranscriptionFrame):
                    # It was no call. Looked at once more, it would be half of one, or its own echo.
                    await self.trigger_reset_aggregation()
                    self._dropped(frame)
                return None
        elif isinstance(frame, TranscriptionFrame) and is_sleep_command(frame.text):
            self._on_stop_again(frame.text)
        result = await super().process_frame(frame)
        if isinstance(frame, TranscriptionFrame) and self.asleep:
            self._dropped(frame)
        return result

    def _dropped(self, frame: TranscriptionFrame) -> None:
        if self._on_dropped is not None:
            self._on_dropped(frame.finalized)

    def _goodbye_ends_with(self, frame: Frame, said: str) -> bool:
        """Follow a goodbye from step to step. Whether the conversation ends with this frame."""
        late = time.monotonic() - self._goodbye_at > _FAREWELL_REPLY_SECONDS
        if self._goodbye is _Goodbye.ANSWERED:
            waits = self._owes() and not late
            if not isinstance(frame, TranscriptionFrame):
                return not waits
            if self._calls(frame.text):
                self._begin_anew()
                return False
            return not waits or not self._changes_nothing(frame.text) or self._second_goodbye(frame.text)
        answering = self._goodbye is _Goodbye.ANSWERING
        if is_farewell(said) and not (answering and self._changes_nothing(said)):
            self._goodbye, self._goodbye_at = _Goodbye.HEARD, time.monotonic()
        elif isinstance(frame, BotStartedSpeakingFrame) and self._goodbye is _Goodbye.HEARD:
            self._goodbye = _Goodbye.ANSWERING
        elif isinstance(frame, BotStoppedSpeakingFrame) and answering:
            if not self._owes():
                return True
            self._goodbye, self._goodbye_at = _Goodbye.ANSWERED, time.monotonic()
            self._on_only_work_left()
        else:
            return self._goodbye is _Goodbye.HEARD and late  # Pebbo never answered it.
        return False

    def _begin_anew(self) -> None:
        """Someone calls Pebbo, which only finished what the goodbye's sentence asked for."""
        logger.debug("A new call after the goodbye")
        self._goodbye, self._fragment = None, ""
        self._refresh_timeout()  # The silence before the call belongs to the old conversation.
        self._on_end()

    @property
    def leaving(self) -> bool:
        """Whether the conversation ends with what Pebbo still says and does."""
        return self._goodbye is not None

    @property
    def asleep(self) -> bool:
        return self.state != _WakeState.AWAKE

    def wake_up(self) -> None:
        """Wake Pebbo without the phrase, for example when a body's own wake word fired."""
        if self._goodbye is _Goodbye.ANSWERED:
            self._begin_anew()
        elif self.state != _WakeState.AWAKE:
            self._fragment = ""
            self._transition_to_awake("hey pebbo")

    def go_to_sleep(self) -> None:
        """End the conversation until the next wake phrase."""
        if self.state == _WakeState.AWAKE:
            self._transition_to_idle()

    def _transition_to_idle(self) -> None:
        """Also after a long silence. What was said before is no half of a call after it."""
        self._goodbye, self._fragment = None, ""
        super()._transition_to_idle()
        self._on_end()

    def _check_wake_phrase(self, text: str) -> bool:
        if not self._calls(text):
            return False
        logger.debug("Wake phrase detected")
        self._transition_to_awake("hey pebbo")
        return True

    def _calls(self, text: str) -> bool:
        """Whether someone calls Pebbo with ``text``, alone or together with the fragment before it."""
        if self._own_voice(text) or self._overheard(text):
            return False
        now = time.monotonic()
        recent = self._fragment if now - self._fragment_at <= self._fragment_seconds else ""
        whole = f"{recent} {text}".strip()
        if addresses_pebbo(text) or addresses_pebbo(whole):
            self._fragment = ""
            return True
        if _names_pebbo(whole) and only_a_goodbye(whole):
            self._fragment = whole
        else:
            self._fragment = text if is_fragment(text) else ""
        self._fragment_at = now
        return False
