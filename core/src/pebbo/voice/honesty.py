"""Keep Pebbo from claiming actions it did not carry out.

The conversation model has no tools. Remembering, forgetting and reminders are decided and
carried out separately (see ``pebbo.voice.actions``), and the system confirms them with
fixed sentences. Small models still sometimes say "Ich hab's mir gemerkt" on their own,
also to guests for whom nothing is stored. Such sentences are not spoken. When the system did
carry out an action, the answer may confirm it. Sentences the system speaks itself, such as
due reminders, are registered here and always pass.

The first clause of an answer is spoken before the rest of its sentence is written (see
``pebbo.voice.first_words``). For speech, the rest is therefore judged together with that
clause (:meth:`HonestSpeech.speak`), so a claim cannot pass in two halves, and when the
clause is dropped the rest goes with it.
"""

from __future__ import annotations

import re
from collections import deque

_CALENDAR_CLAIM = re.compile(
    r"\b(?:termin(?:e)?|appointments?|events?)\b[^.!?]{0,60}"
    r"\b(?:abgesagt|storniert|gelöscht|entfernt|cancelled|canceled|deleted|removed)\b"
    r"|\bi(?:['’]ve| have)?\s+(?:cancelled|canceled|deleted|removed)\s+"
    r"[^.!?]{0,40}\b(?:appointments?|events?)\b",
    re.IGNORECASE,
)


def _calendar_claim(text: str) -> bool:
    return bool(
        _CALENDAR_CLAIM.search(text)
        and "?" not in text
        and not re.search(r"\b(?:nicht|nie|kein\w*|not|never)\b|n['’]t\b", text, re.IGNORECASE)
    )


_CLAIMS = [
    # "Ich hab's mir gemerkt", "Habe ich notiert", "hab das gelöscht"
    r"\b(?:hab|habe|hab's|habs|hab ich|habe ich)\b.{0,30}?"
    r"\b(?:gemerkt|notiert|gespeichert|abgespeichert|gelöscht|vergessen|eingetragen|eingeplant|vermerkt)\b",
    # "Ich merke mir das", "merk ich mir", "Das merke ich mir"
    r"\b(?:ich\s+merke?(?:['’]?s)?\s+(?:mir|es|das|dir)|merke?\s+ich\s+mir)\b",
    # "Alles gemerkt!", "ich notier's mir", "notiere ich"
    r"\balles\s+(?:klar,?\s+)?(?:gemerkt|notiert|gespeichert)\b",
    r"\bnotier(?:e|'|’)?s?\s+(?:ich\s+)?(?:mir|es|das)\b|\bnotiere\s+ich\b",
    # "Gemerkt!", "Notiert.", "Erledigt, gespeichert."
    r"^\W*(?:gemerkt|notiert|gespeichert|vermerkt|gelöscht|eingetragen)\b",
    # "Ist notiert", "ist gespeichert", "ist gelöscht"
    r"\b(?:ist|sind|wurde|wurden)\s+(?:jetzt\s+|nun\s+)?(?:gemerkt|notiert|gespeichert|gelöscht|vergessen|eingetragen)\b",
    # "Ich erinnere dich morgen um sieben", "erinnere ich dich"
    r"\b(?:ich\s+erinnere\s+dich|erinnere\s+ich\s+dich|ich\s+sag\s+dir\s+(?:dann\s+)?bescheid)\b",
    # "Die Erinnerung ist gesetzt", "Erinnerung gestellt"
    r"\berinnerung\b.{0,20}\b(?:gesetzt|gestellt|eingerichtet|erstellt|drin|bestätigt|gespeichert)\b",
    # "*Erinnerung bestätigt: ...", "Eintrag gespeichert": the system's confirmations, imitated
    r"\b(?:eintrag|notiz|stimme)\b.{0,20}\b(?:bestätigt|gespeichert|gesetzt|erstellt)\b",
    r"\b(?:erinnerung|timer|wecker|alarm)\b.{0,20}\b(?:aktiviert|gestartet|eingestellt|programmiert|geplant)\b",
    # "(Nach der Antwort: ...": the prompt's wording, imitated as a note
    r"\bnach\s+(?:der|meiner)\s+antwort\b",
    # "Ich schick dir gleich eine Erinnerung"
    r"\bich\s+(?:schick|schicke|sende|send|stell|stelle)\s+dir\b.{0,30}\berinnerung",
    # "Die Routine läuft jetzt", "Deine Routine ist eingerichtet": only the routine tools know that.
    r"\broutine\b[^.!?]{0,30}\b(?:gespeichert|eingerichtet|angelegt|erstellt|aktiv|aktiviert|gelöscht|"
    r"pausiert|läuft|gilt)\b(?![^.!?]*\?)",
    # Passing something on, which Pebbo cannot do: "Ich sag's der Sarah", "Ich richte es ihr aus"
    r"\b(?:ich\s+(?:sag|sage|erzähl|erzähle)|(?:sag|sage|erzähl|erzähle)\s+ich)(?:['’]?s)?\s+(?:es\s+|das\s+)?"
    r"(?:der|dem|ihr|ihm)\b",
    r"\bich\s+bring\w*(?:['’]?s)?\s+(?:es\s+|das\s+)?(?:ihr|ihm)\b",
    r"\b(?:ich\s+(?:richte|richt|gebe|geb|sage|sag)|(?:richte|richt|gebe|geb|sage|sag)\s+ich)\b[^.!?]{0,25}"
    r"\b(?:aus|weiter)\b",
    # Device actions: "Die Küche ist jetzt dunkel", "Die Musik ist jetzt pausiert"
    r"\b(?:ist|sind)\s+(?:jetzt|nun)\s+(?:\w+\s+){0,2}?(?:an|aus|ein|eingeschaltet|ausgeschaltet|angeschaltet|"
    r"abgeschaltet|dunkel|hell|pausiert|gestoppt|offen|zu|geschlossen|geöffnet|leiser|lauter)\b",
    # "Ich habe das Licht eingeschaltet", "Hab die Stehlampe ausgemacht"
    r"\b(?:hab|habe|hab's|habs|hab ich|habe ich)\b.{0,40}?\b(?:eingeschaltet|ausgeschaltet|angeschaltet|"
    r"abgeschaltet|angemacht|ausgemacht|pausiert|gestoppt|gestartet|geöffnet|geschlossen|aufgedreht|"
    r"abgedreht|gedimmt)\b",
    # "Das Licht brennt jetzt", "Die Musik läuft jetzt"
    r"\b(?:brennt|leuchtet|läuft|spielt)\s+(?:jetzt|nun)\b",
    # "Ich schalte das Licht im Wohnzimmer an", "Mache ich aus"
    r"\b(?:ich\s+(?:schalte|mache|mach|drehe|dreh|stelle|stell)|(?:schalte|mache|mach|drehe|dreh|stelle|stell)"
    r"\s+ich)\b[^.!?]{0,40}\b(?:an|aus|ein|ab|auf|zu|leiser|lauter)\W*$",
    # "Erledigt."
    r"^\W*erledigt\b",
]
_CLAIM = re.compile("|".join(_CLAIMS), re.IGNORECASE)
# Pebbo is a robot that neither eats nor drinks. "Ich trink ihn auch so" in an answer about the
# person's coffee is the model mixing itself up with the person (decision 99).
_EATS = re.compile(
    r"\b(?:ich\s+(?:trink|trinke|ess|esse)|(?:trink|trinke|esse)\s+ich)\b"
    r"(?![^.!?]{0,12}\b(?:nichts|nie|kein\w*)\b)",
    re.IGNORECASE,
)
# "Mach ich!", "Wird erledigt", and a bare "Gern!" or "Alles klar!", with which Pebbo answers a request.
_PROMISE = re.compile(
    r"\b(?:mach|mache|erledige|erledig)(?:['’]?s)?\s+ich\b|\bwird\s+(?:gemacht|erledigt)\b|"
    r"^\W*(?:(?:ja|sehr|alles|aber|klar|okay)\W+)*(?:gern|gerne|klar)\W*$",
    re.IGNORECASE,
)
_TAG = re.compile(r"[\[(<*][^\])>*]*[\])>*]")
_SPACES = re.compile(r"\s+")
# A clause that was handed over ahead of the rest of its sentence ends like this.
_CLAUSE_END = re.compile(r"(?:[,:]|\s[–—-])\s*$")


def claims_action(sentence: str) -> bool:
    """Whether a sentence claims that Pebbo remembered, forgot or planned something."""
    return bool(_CLAIM.search(sentence))


def promises(answer: str) -> bool:
    """Whether an answer as the model wrote it promises to do what the person asked for."""
    return bool(_PROMISE.search(_TAG.sub(" ", answer)))


def claims_to_eat(sentence: str) -> bool:
    """Whether Pebbo says it eats or drinks something, which a robot does not."""
    return bool(_EATS.search(sentence))


def _normal(text: str) -> str:
    return _SPACES.sub(" ", text).strip().lower()


class HonestSpeech:
    """A text transform for speech synthesis that drops sentences claiming actions.

    It also drops sentences in which Pebbo eats or drinks, as if it were the person.

    Sentences the system speaks itself are registered with :meth:`allow` and always pass.
    """

    def __init__(self, remembered: int = 20) -> None:
        self._allowed: deque[str] = deque(maxlen=remembered)
        self._claims_allowed = False
        # The first clause of the sentence being spoken, and whether it was dropped.
        self._clause = ("", False)

    def allow_claims(self, allowed: bool) -> None:
        """Whether the next answer may confirm actions, because the system really carried them out.

        Called before each answer, so a clause of an interrupted answer is forgotten too.
        """
        # A confirmation for an earlier appointment cannot authorise a new turn.
        self._allowed = deque(
            (s for s in self._allowed if not _calendar_claim(s)), maxlen=self._allowed.maxlen
        )
        self._claims_allowed = allowed
        self._clause = ("", False)

    def allow(self, text: str) -> None:
        self._allowed.append(_normal(text))

    def is_allowed(self, sentence: str) -> bool:
        normal = _normal(sentence)
        return bool(normal) and any(normal in allowed for allowed in self._allowed)

    def filter(self, sentence: str) -> str:
        """What may be said of a whole ``sentence``: all of it or nothing."""
        if self.is_allowed(sentence):
            return sentence
        return "" if self._claims(sentence) else sentence

    def speak(self, text: str) -> str:
        """What may be spoken of ``text``, as it is handed to speech synthesis piece by piece.

        ``text`` is a sentence, the first clause of one, or the rest after that clause. The
        rest is judged together with its clause.
        """
        if self.is_allowed(text):
            return text
        (clause, dropped), self._clause = self._clause, ("", False)
        whole = f"{clause} {text}" if clause else text
        drop = dropped or self._claims(whole)
        if _CLAUSE_END.search(text):
            self._clause = (whole, drop)
        return "" if drop else text

    def _claims(self, text: str) -> bool:
        return (
            _calendar_claim(text) or claims_to_eat(text) or (claims_action(text) and not self._claims_allowed)
        )

    async def transform(self, text: str, _text_type: object) -> str:
        """Pipecat text transform, applied to each piece right before it is spoken."""
        return self.speak(text)
