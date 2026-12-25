"""Whether a question may leave the home: easy (local), hard, or private.

Only a "hard" question may go to a provider. That needs a clear sign that it asks for general
knowledge or an explanation, and no sign at all of anything private. The rules are plain word lists
and patterns, so they can be read and tested, and no model decides about it. They are meant to keep
too much at home rather than too little. What they cannot know is listed in ``docs/providers.md``.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Literal

from pebbo.store import SIMILAR_NAME
from pebbo.voice.wake import GREETINGS, is_name, only_a_call

Kind = Literal["local", "hard", "private"]
# Why a question gets its kind. The control centre has a text for each.
Reason = Literal["general", "everyday", "length", "contact", "personal", "topic", "name", "stored"]

# A longer text is rarely one question. It may be a letter someone pasted.
MAX_QUESTION = 500
_MIN_WORDS = 4


@dataclass(frozen=True)
class Judgement:
    kind: Kind
    reason: Reason


def fold(text: str) -> str:
    """Small letters without accents, so "Zoé", "ZOE" and "Zoe" or "Müller" and "Mueller" are the same."""
    text = text.casefold().replace("ä", "ae").replace("ö", "oe").replace("ü", "ue")
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def _words(folded: str) -> list[str]:
    return re.findall(r"[^\W_]+", folded)


def _set(text: str) -> frozenset[str]:
    return frozenset(fold(text).split())


# Words that say nothing about anyone. They may be in a question and in a stored entry alike.
_COMMON = _set(
    """
    aber alle allem allen aller alles als also am an ander andere anderen anderer anders auch auf aus bei
    beim beide bevor bin bis bist bitte da dann darum das dass dem den denn der des die dies diese diesem
    diesen dieser dieses doch dort du durch ein eine einem einen einer eines einfach einige er erst es etwa
    etwas fast fuer ganz geben gegen gehen geht genau genug gern gerne gibt gilt gross grosse grossen gut
    gute guten haben hat hatte haette hier hinter immer in ins ist ja jede jedem jeden jeder jedes jetzt
    kann kannst kein keine keinen keiner klein kleine koennen koennte koenntest kommen kommt kurz lang lange
    lassen laesst macht machen mag manche manchmal mehr mehrere meist meistens mit moechte muss muessen nach
    nacheinander neben nein nicht nichts nie noch nun nur ob oben oder oft ohne ploetzlich schon sehr sein
    seit selbst sich sind so sogar soll sollte sonst soviel statt trotz ueber ueberhaupt um und unter viel
    viele vielen vom von vor waere waren warum was weder weil welche welchem welchen welcher welches wenig
    weniger wenn wer werden weshalb wie wieder wieso wieviel wird wo wobei wodurch wohin worden wozu wurde
    wurden wuerde zu zum zur zwischen zwei drei vier funktioniert funktionieren entsteht entstehen erklaer
    erklaere erklaeren vergleich vergleiche vergleichen unterschied unterschiede bedeutet passiert
    a about after all also an and any are as at be because been before between both but by can could did do
    does each explain for from get gets had has have how if in into is it its just like many may mean means
    more most much no not of off on one only or other out over should so some such than that the then there
    these this those to too two under up very was were what when where which while who why will with would
    you compare difference happen happens work works
    """
)

# Whoever says one of these speaks about themselves, about someone they know or about what was said
# before. The provider gets no conversation, so such a question would make no sense there anyway.
_PERSONAL = _set(
    """
    ich mich mir wir uns er sie ihn ihm ihnen ihr ihre ihrem ihren ihrer ihres seine seinem seinen seiner
    seines jemand jemandem jemanden davon damit darueber dabei daran darauf dafuer dagegen vorhin eben gerade
    vorher nochmal nochmals gestern heute morgen
    i me my mine myself we us our ours he she him her his hers they them their theirs someone somebody
    yesterday today tomorrow tonight earlier again
    """
)
_PERSONAL_STEMS = tuple(fold("mein unser dein euer eure").split())

# The beginnings of words about health, money, the law, love and access, which are nobody else's business
# even in a general question, and about family, friends and the home.
_TOPICS = tuple(
    fold(
        """
        krank krebs depress schwanger geburtstag arzt ärzt medikament medizin therap psych symptom diagnos
        schmerz blutdruck diabet allerg impf hiv aids sucht süchtig alkohol droge suizid selbstmord fieber
        operation gehalt lohn schulden kredit steuer konto iban passwort kennwort pincode versicher
        scheidung affäre sex schwul lesb anwalt anwält straf polizei gericht kündig arbeitslos
        sick illness cancer pregnan birthday doctor medic therap disease diagnos pain addict alcohol drug
        suicid salary wage debt loan mortgage tax bank password insurance divorce affair gay lawyer police
        court unemploy fired
        mama papa mutter vater eltern bruder schwester sohn tochter oma opa grossmutter grossvater onkel
        tante cousin ehemann ehefrau freund nachbar chef kolleg familie verwandt
        mother father mom dad parent brother sister daughter grandma grandpa grandmother grandfather uncle
        aunt husband wife friend neighbo boss colleague coworker family relative
        lampe heizung thermostat rolllad rollad storen timer wecker erinner termin kalender einkaufsliste
        wohnzimmer schlafzimmer kinderzimmer badezimmer esszimmer küche keller zuhause daheim haushalt
        wohnung alarmanlage kamera
        lamp heating thermostat blinds alarm remind appointment calendar shopping livingroom bedroom bathroom
        kitchen basement household apartment camera
        """
    ).split()
)

# What makes a question a hard one: it asks for a reason, an explanation or a comparison.
_HARD = re.compile(
    fold(
        r"\b(?:warum|wieso|weshalb|erkläre?n?|vergleiche?|unterschiede?|ursachen?|vorteile|nachteile|berechne"
        r"|beweise|wie\s+funktionier\w*|wie\s+entsteh\w*|wie\s+kommt\s+es|was\s+bedeutet|was\s+passiert"
        r"|was\s+wäre|was\s+würde"
        r"|why|explain|compare|differences?|causes?|advantages|disadvantages|calculate|prove"
        r"|how\s+(?:do|does|did|is|are|can)|what\s+(?:does|do)\b.*\bmean|what\s+(?:happens|would\s+happen))\b"
    )
)

# "Kannst du mir erklären" is about the explanation, not about the person.
_POLITE = re.compile(
    r"\b(?:(?P<ask>erklaere?|sage?|verrate?|kannst\s+du|koenntest\s+du|wuerdest\s+du|tell|give|explain\s+to|can\s+you"
    r"\s+tell|could\s+you\s+tell|can\s+you\s+explain\s+to|could\s+you\s+explain\s+to)\s+(?:bitte\s+)?"
    r"(?:mir|uns|me|us)\b|ich\s+(?:moechte|wuerde\s+gerne?)\s+wissen\b|i\s+(?:would\s+like|want)\s+to\s+know\b)"
)

_STREET = r"(?:strasse|str|gasse|weg|platz|allee|ring|street|road|avenue|lane|drive)"
_CONTACT = (
    re.compile(r"\S@\S"),
    re.compile(r"://|\bwww\.|\b[\w-]+\.(?:ch|de|at|li|com|net|org|io|info|eu|local|lan)\b"),
    re.compile(rf"\w*{_STREET}\b\.?\s*(?:nummer\s+)?\d"),
    re.compile(rf"\b\d+[a-z]?\s+(?:\w+\s+)?{_STREET}\b"),
    re.compile(r"\w{3,}(?:strasse|gasse)\b"),
    # A phone number, a date of birth, a customer number: five digits, however they are grouped.
    re.compile(r"\d(?:[\s./()+-]*\d){4,}"),
)
_POSTAL_CODE = re.compile(r"\b\d{4}\s+[^\W\d_a-zäöü]")
_NUMBER_WORDS = _set(
    """
    null eins ein zwei zwo drei vier fuenf sechs sieben acht neun zehn elf zwoelf
    zero oh one two three four five six seven eight nine ten eleven twelve double
    """
)


def _dictates_a_number(words: list[str]) -> bool:
    """Four number words in a row, as someone says a phone number."""
    row = 0
    for word in words:
        row = row + 1 if word in _NUMBER_WORDS or word.isdigit() else 0
        if row == 4:
            return True
    return False


def _visible(text: str) -> str:
    """The text on one line without hidden characters, which could split a name for the rules below."""
    shown = (c for c in unicodedata.normalize("NFC", text) if c.isspace() or c.isprintable())
    return " ".join("".join(shown).split())


def wording(text: str) -> str:
    """The question as it would be sent: on one line, without hidden characters and "Hey Pebbo"."""
    words = _visible(text).split()
    for length in (3, 2, 1):
        start = words[:length]
        call = [word for word in start if fold(word).strip(".,!?") not in ("ok", "okay")]
        if len(words) > length and call and only_a_call(" ".join(call)):
            words = words[length:]
            break
    if len(words) > 1 and words[-2].endswith(",") and is_name(words[-1].strip(".,!?")):
        end = "?" if words[-1].endswith("?") else ""
        words = [*words[:-2], words[-2].rstrip(",") + end]
    question = " ".join(words)
    return question[:1].upper() + question[1:]


def _names_someone(words: list[str], names: Iterable[str]) -> bool:
    for name in names:
        for part in _words(fold(name)):
            for word in words:
                if word == part:
                    return True
                if len(part) >= 3 and word.startswith(part) and len(word) - len(part) <= 2:
                    return True  # "Toms", "Saras"
                misheard = min(len(word), len(part)) >= 4 and word not in _COMMON
                if misheard and SequenceMatcher(None, word, part).ratio() >= SIMILAR_NAME:
                    return True
    return False


def _telling(words: Iterable[str]) -> set[str]:
    """The words that can tell what an entry is about."""
    return {
        word
        for word in words
        if word not in _COMMON
        and word not in GREETINGS
        and (len(word) >= 3 or (word.isdigit() and len(word) > 1))
    }


def _is_stored(words: list[str], entries: Iterable[str]) -> bool:
    asked = _telling(words)
    stored = {word for entry in entries for word in _telling(_words(fold(entry)))}
    if asked & stored:
        return True
    # "Honig" and "Honigs", "Velo" and "Velotour".
    return any(
        a.startswith(b) or b.startswith(a) for a in asked if len(a) >= 4 for b in stored if len(b) >= 4
    )


def judge(text: str, names: Iterable[str], entries: Iterable[str]) -> Judgement:
    """Decide about one question of a recognised person.

    ``names`` are the people of the household. ``entries`` is everything Pebbo keeps about anyone:
    facts, summaries, reminders, appointments, routines and what the integrations said about devices.
    """
    text = _visible(text)
    folded = fold(text)
    words = _words(folded)
    if len(text) > MAX_QUESTION:
        return Judgement("private", "length")
    if (
        any(pattern.search(folded) for pattern in _CONTACT)
        or _POSTAL_CODE.search(text)
        or _dictates_a_number(words)
    ):
        return Judgement("private", "contact")
    impersonal = _words(_POLITE.sub(lambda match: match["ask"] or "", folded))
    if any(word in _PERSONAL or word.startswith(_PERSONAL_STEMS) for word in impersonal):
        return Judgement("private", "personal")
    if any(word.startswith(_TOPICS) for word in words):
        return Judgement("private", "topic")
    if _names_someone(words, names):
        return Judgement("private", "name")
    if _is_stored(words, entries):
        return Judgement("private", "stored")
    asked = _words(fold(wording(text)))
    if len(asked) < _MIN_WORDS or not _telling(asked) or not _HARD.search(folded):
        return Judgement("local", "everyday")
    return Judgement("hard", "general")
