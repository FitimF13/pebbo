"""Who agreed that Pebbo may recognise their voice: when, to what and in which way (decision 183).

Pebbo recognises a voice and learns from it only while the consent of that person is stored here.
Nobody agrees for someone else. The store (``pebbo.store``) checks this, last of all, in the same
transaction as what it writes. This module holds the table, the meaning of its rows and the
sentences with which a person agrees in a conversation.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from typing import Literal

# Names what a person agrees to: Pebbo stores a fingerprint of their voice on this instance, never a
# recording, recognises them by it and improves it with speech that is surely theirs. Give it a new
# name when that changes, and everyone is asked again.
AGREED_TO = "voice-1"

# "conversation": said by the voice itself. "phone": on the person's own paired phone.
# "control centre": only the owner, for their own voice.
Via = Literal["conversation", "phone", "control centre"]
# "ask": a voice is stored, but nobody can show that its person agreed. Pebbo does not use it.
VoiceStatus = Literal["on", "paused", "ask", "off"]
# What became of a decision about one's own voice. "other_text": agreed to something else than this.
VoiceAnswer = Literal["done", "no_person", "child", "not_theirs", "other_text", "not_agreed"]

TABLE = """
CREATE TABLE IF NOT EXISTS voice_consents (
    person_id INTEGER PRIMARY KEY REFERENCES people(id) ON DELETE CASCADE,
    agreed_to TEXT NOT NULL,
    agreed_at REAL NOT NULL,
    via TEXT NOT NULL CHECK (via IN ('conversation', 'phone', 'control centre')),
    paused_at REAL
)
"""
# An earlier version of Pebbo knows only the switch in the profile. Whoever is switched off there took
# their consent back, and switching on there is nobody's own yes, also not after a pause. This version
# notes a pause before it switches off, and ends it before it switches on. They have to stay in the
# database file, because that version does not add them. A backup leaves them out (pebbo.setup.backup).
TRIGGERS = ("voice_switched_off", "voice_switched_on")
_TRIGGERS = """
CREATE TRIGGER IF NOT EXISTS voice_switched_off AFTER UPDATE OF voice_enabled ON people
WHEN NEW.voice_enabled = 0
BEGIN
    DELETE FROM voice_consents WHERE person_id = NEW.id AND paused_at IS NULL;
END;
CREATE TRIGGER IF NOT EXISTS voice_switched_on AFTER UPDATE OF voice_enabled ON people
WHEN NEW.voice_enabled <> 0
BEGIN
    DELETE FROM voice_consents WHERE person_id = NEW.id AND paused_at IS NOT NULL;
END;
"""
SCHEMA = f"{TABLE};{_TRIGGERS}"


class NotAgreed(LookupError):
    """Nobody agreed that this voice may be kept, not even until someone confirms whose it is."""


class NameUnclear(LookupError):
    """The name fits several people, so nobody can tell who agreed."""


class SomeoneElsesName(NameUnclear):
    """Someone who belongs to a person Pebbo knows, such as "Saras Mann". That is no name of their own."""


class ChildsVoice(NotAgreed):
    """The name belongs to a child. Pebbo keeps no voice of a child."""


@dataclass(frozen=True)
class VoiceConsent:
    agreed_to: str
    agreed_at: float
    via: Via
    paused_at: float | None = None


def add_missing_columns(db: sqlite3.Connection) -> None:
    """Requests from before consents were stored agree to nothing."""
    if not any(row[1] == "agreed_to" for row in db.execute("PRAGMA table_info(voice_claims)")):
        db.execute("ALTER TABLE voice_claims ADD COLUMN agreed_to TEXT")


def switch_off_without_consent(db: sqlite3.Connection) -> None:
    """Leave the switch on only for people whose consent stands, within the caller's transaction.

    This version does not go by it, but an earlier one would recognise everyone whose switch is on. What
    is lost is a setting that was on for everyone by default. Stored voices stay. It only writes if there
    is someone to switch off, so an ordinary start does not wait for whoever else uses the file.
    """
    without = (
        "voice_enabled <> 0 AND id NOT IN "
        "(SELECT person_id FROM voice_consents WHERE agreed_to = ? AND paused_at IS NULL)"
    )
    if db.execute(f"SELECT 1 FROM people WHERE {without}", (AGREED_TO,)).fetchone():  # noqa: S608
        # It decides anew who that is, because someone can agree between the two.
        db.execute(f"UPDATE people SET voice_enabled = 0 WHERE {without}", (AGREED_TO,))  # noqa: S608


def consent_of(db: sqlite3.Connection, person_id: int) -> VoiceConsent | None:
    """The consent of a person that covers what Pebbo does with a voice now."""
    row = db.execute(
        "SELECT agreed_to, agreed_at, via, paused_at FROM voice_consents WHERE person_id = ? "
        "AND agreed_to = ?",
        (person_id, AGREED_TO),
    ).fetchone()
    return VoiceConsent(*row) if row else None


def status(switched_on: bool, samples: int, consent: VoiceConsent | None) -> VoiceStatus:
    """What Pebbo may do with a voice. Only "on" lets it recognise or learn anything.

    The switch alone allows nothing: before consents were stored, every new profile had it on.
    """
    if consent is not None and consent.paused_at is not None:
        return "paused"
    if consent is not None and switched_on:
        return "on"
    return "ask" if samples else "off"


# Agreeing in a conversation ---------------------------------------------------------

_WORD = r"[^\W\d_]+(?:['-][^\W\d_]+)*"
# As few words as the rest of the sentence allows. ``_is_name`` then says whether they are a name.
_NAME = rf"{_WORD}(?: {_WORD}){{0,4}}?"
_PARTICLES = {"al", "da", "de", "del", "den", "der", "di", "du", "el", "la", "le", "ten", "van", "von", "zu"}

_START = (
    r"(?:(?:hey|hallo|hoi|hi|ok|okay|hello|grüezi)(?: zusammen)?[,!]? )?(?:pebbo[,.!]? )?"
    r"(?:(?:ja|yes|gerne|klar|sure|okay)[,.!]? ){0,2}"
)
_END = r"(?:,? (?:bitte|danke|tschüss|please|thanks|thank you|bye))?[.!]?"
# Between the two halves.
_THEN = r"[,.!]? (?:(?:und|and),? )?(?:(?:ja|yes),? )?"

# With an article only one word: "der Freund von Sara" is not Sara.
_IS_DE = rf"(?:ich bin (?:die|der) (?P<given>{_WORD})|(?:ich bin|ich heisse|mein name ist) (?P<name>{_NAME}))"
_IS_EN = rf"(?:i am|i'm|my name is) (?P<name>{_NAME})"
_THAT_DE = (
    r"(?:damit )?einverstanden,? dass (?:du|pebbo) (?:dir |sich )?meine stimme "
    r"(?:merkst|merkt|erkennst|erkennt|lernst|lernt|speicherst|speichert)"
)
_ALLOW_DE = r"erlaube dir,? (?:dass du dir meine stimme merkst|meine stimme zu merken)"
_AGREES_DE = (
    r"(?:(?:du darfst|pebbo darf) (?:dir |sich )?(?:gerne? )?meine stimme (?:gerne? )?"
    r"(?:merken|erkennen|lernen|speichern)|merk dir (?:bitte )?meine stimme"
    rf"|ich bin {_THAT_DE}|ich {_ALLOW_DE})"
)
_AGREES_EN = (
    r"(?:(?:you|pebbo) (?:may|can) (?:remember|recogni[sz]e|learn|store|save) my voice"
    r"|(?:please )?remember my voice"
    r"|i agree that you (?:may )?(?:remember|recogni[sz]e|learn|store|save) my voice)"
)
# The only sentences that count, from their first to their last word.
_AGREEMENTS = [
    re.compile(_START + sentence + _END, re.IGNORECASE)
    for sentence in (
        _IS_DE + _THEN + _AGREES_DE,
        # Without a second "ich" only after "und": "Ich bin nicht einverstanden" has none.
        rf"{_IS_DE},? und (?:(?:bin )?{_THAT_DE}|{_ALLOW_DE})",
        _AGREES_DE + _THEN + _IS_DE,
        _IS_EN + _THEN + _AGREES_EN,
        _AGREES_EN + _THEN + _IS_EN,
    )
]


def _as_written(sentence: str) -> str:
    return " ".join(re.sub("[’‘ʼ`´]", "'", sentence.replace("ß", "ss")).split())


def same_name(one: str, other: str) -> bool:
    """Whether two names have the same parts, written with or without capitals and hyphens."""
    return name_parts(one) == name_parts(other)


def name_parts(name: str) -> list[str]:
    return _as_written(name).lower().replace("-", " ").split()


_GENITIVE = re.compile(r"'s\b", re.IGNORECASE)


def _is_name(words: str) -> bool:
    """Whether every word is written like a name, as speech recognition does. "nicht" is not, and
    neither is "Sara's", which is somebody who belongs to her."""
    parts = words.split()
    return not _GENITIVE.search(words) and all(
        (part[0].isupper() and any(letter.islower() for letter in part[1:]))
        or (part in _PARTICLES and 0 < place < len(parts) - 1)
        for place, part in enumerate(parts)
    )


def agreed_name(sentence: str) -> str | None:
    """The name with which someone agrees that Pebbo may remember their voice, else ``None``.

    Name and permission must be the whole sentence, so they come from one voice in one turn. Only the
    sentences in ``_AGREEMENTS`` count, and only with something in the place of the name that is
    written like one. Everything else, such as a refusal, a condition, a quote, a question or a no at
    the end, is no consent, and Pebbo asks again. Neither is a no in the place of the name.
    """
    text = _as_written(sentence)
    if takes_back(text, right_after=True):
        return None
    for agreement in _AGREEMENTS:
        found = agreement.fullmatch(text)
        if found is not None:
            groups = found.groupdict()
            name: str = groups.get("given") or groups["name"]
            return name if _is_name(name) else None
    return None


# Saying who one is without the permission, and saying no --------------------------------

_I_AM = r"(?:ich bin(?:'s)?|ich heisse|mein name ist|i am|i'm|my name is)"
_THE = r",? (?:(?:die|der|auch) )*"
# Somebody else can say the last ones about a person who stands next to them. It only looks ahead, so
# one introduction right behind another is found too.
_INTRODUCES = re.compile(
    rf"(?=\b(?:{_I_AM}|hier ist|hier spricht|nenn mich|this is){_THE}(?P<name>{_WORD}(?: {_WORD}){{0,4}})"
    # "Sara hier", but not "Ist Sara hier".
    rf"|(?:^|[,.!] |\b(?:hallo|hey|hoi|hi|hello|pebbo) )(?P<here>{_WORD}) (?:hier|here)\b(?!\?))",
    re.IGNORECASE,
)
_ONLY_I_AM = re.compile(rf"{_START}{_I_AM}{_THE}(?P<name>{_NAME}){_END}", re.IGNORECASE)
_NO = re.compile(
    r"\b(?:nicht|nie|niemals|kaum|kein\w*|nöd|not|never|\w+n't"
    r"|verbiet\w*|verbot\w*|untersag\w*|verweiger\w*|weiger\w*|lehn\w*\b.*\bab|ablehn\w*|abgelehnt"
    r"|widersprech\w*|widerspr[iu]ch\w*|widerruf\w*"
    r"|forbid\w*|refus\w*|prohibit\w*|object|declin\w*|disagree\w*|revok\w*|withdraw\w*)\b",
    re.IGNORECASE,
)
_VOICE = re.compile(
    r"\b(?:meiner? (?:stimme|zustimmung|einwilligung|erlaubnis)|my (?:voice|consent|permission))\b",
    re.IGNORECASE,
)
# Every other way to take back what was said just before. Too much costs only a new introduction.
_TAKES_BACK = re.compile(
    r"\b(?:nein|nei|ne|nee|nö|ned|stopp?|halt|warte\w*|moment|vergiss|lösch\w*|lass|abbrechen|abbruch|zurück\w*"
    r"|hör\w* auf|aufhören|rückgängig|fehler|irrtum|versehen"
    r"|umentschieden|anders überlegt|dagegen|lieber|quatsch"
    r"|no|nope|nah|dont|cannot|stop|wait|hold on|forget|delete|cancel|undo|scratch|actually|rather|remove"
    r"|mistake|against|(?:take|took) (?:it|that|this) back|chang\w+ my mind)\b",
    re.IGNORECASE,
)


def _name_in(words: str) -> str:
    """The name at the beginning of what was said: "Kim Keller" of "Kim Keller und wohne auch"."""
    first, *more = words.split()
    while more and not _is_name(" ".join(("X-x", *more, "X-x"))):
        more.pop()
    while more and more[-1] in _PARTICLES:
        more.pop()
    return " ".join((first, *more))


def introduced_names(sentence: str) -> list[str]:
    """The names that someone may give themselves in a sentence, or give a person next to them."""
    found = _INTRODUCES.finditer(_as_written(sentence))
    return [_name_in(match["here"] or match["name"]) for match in found]


def own_name(sentence: str) -> str | None:
    """The name of the speaker, if "I am" with one name is the whole sentence.

    Whatever else is in it can be a no, or say that somebody else is meant. Then Pebbo asks.
    """
    found = _ONLY_I_AM.fullmatch(_as_written(sentence))
    return found["name"] if found is not None and _is_name(found["name"]) else None


def takes_back(sentence: str, *, right_after: bool) -> bool:
    """Whether a sentence takes back that a voice may be kept. ``right_after`` the consent any no is
    enough, whatever it is about, and later it has to be about the voice."""
    text = _as_written(sentence)
    if not right_after and _VOICE.search(text) is None:
        return False
    return _NO.search(text) is not None or _TAKES_BACK.search(text) is not None
