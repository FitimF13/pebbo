"""Keep Pebbo from claiming actions it did not carry out.

The conversation model has no tools. Remembering, forgetting and reminders are decided and
carried out separately (see ``pebbo.voice.actions``), and the system confirms them with
fixed sentences. Small models still sometimes say "Ich hab's mir gemerkt" on their own,
also to guests for whom nothing is stored. Such sentences are not spoken. When the system did
carry out an action, the answer may confirm it. Sentences the system speaks itself, such as
due reminders, are registered here and always pass.
"""

from __future__ import annotations

import re
from collections import deque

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
_SPACES = re.compile(r"\s+")


def claims_action(sentence: str) -> bool:
    """Whether a sentence claims that Pebbo remembered, forgot or planned something."""
    return bool(_CLAIM.search(sentence))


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

    def allow_claims(self, allowed: bool) -> None:
        """Whether the next answer may confirm actions, because the system really carried them out."""
        self._claims_allowed = allowed

    def allow(self, text: str) -> None:
        self._allowed.append(_normal(text))

    def is_allowed(self, sentence: str) -> bool:
        normal = _normal(sentence)
        return bool(normal) and any(normal in allowed for allowed in self._allowed)

    def filter(self, sentence: str) -> str:
        if self.is_allowed(sentence):
            return sentence
        if claims_to_eat(sentence) or (claims_action(sentence) and not self._claims_allowed):
            return ""
        return sentence

    async def transform(self, text: str, _text_type: object) -> str:
        """Pipecat text transform, applied to each sentence right before it is spoken."""
        return self.filter(text)
