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

# Something was cancelled or deleted. Only the tool that did it says so, with the entry's name and
# time, so the model's own confirmation is dropped, also when an action did run.
_GONE = r"(?:abgesagt|storniert|gestrichen|gelöscht|entfernt)\b"
_GONE_EN = r"(?:cancelled|canceled|deleted|removed|called\s+off)\b"
# "..., dass du abgesagt hast" is about somebody else.
_NOT_PEBBO = r"(?!\s+(?:zu|hast|hat|habt|haben|hatte|hatten|hattest|wird|werden)\b)"
# Within one sentence, also past the dot of "am 13. Januar", but not into what someone else did.
_WITHIN = r"(?:(?!\b(?:du|er|wir|hast|hat|dass|wann|ob|wenn|falls)\b)(?:[^.!?]|(?<=\d)\.)){0,60}?"
_WITHIN_EN = r"(?:,?\s+(?!(?:you|they|he|she|we|be|if|when)\b)[\w'’]+){0,3},?\s+"
_AGREEING = (
    r"^\W*(?:(?:ok|okay|alles\s+klar|klar|ja|gut|gern|gerne|erledigt|sure|done|yes|of\s+course|all\s+right)"
    r"\W+)*"
)
_CANCELLATIONS = [
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        # "Ich habe das Training abgesagt", "Hab ich storniert"
        rf"\bhab(?:e|['’]?s)?\b{_WITHIN}\b{_GONE}{_NOT_PEBBO}",
        # "Das Training ist jetzt abgesagt", "wurde gestrichen"
        rf"\b(?:ist|sind|wurde|wurden)\b{_WITHIN}\b{_GONE}{_NOT_PEBBO}",
        rf"\btermine?\b{_WITHIN}\b{_GONE}{_NOT_PEBBO}",
        # "Training abgesagt."
        rf"{_AGREEING}(?:(?!(?:du|er|sie|wir|ihr|hast|hat|habt|haben|wird|werden)\b)[\w«»\"'’-]+\s+){{1,5}}"
        rf"{_GONE}(?=\W*$)",
        # "Training cancelled."
        rf"{_AGREEING}(?:(?!(?:you|he|she|they|we|who|someone|somebody|everyone|everybody)\b)"
        rf"[\w«»\"'’-]+\s+){{1,4}}{_GONE_EN}(?=\W*$)",
        # "Abgesagt!", "Sure, deleted."
        rf"{_AGREEING}(?:{_GONE}|{_GONE_EN})(?=\s*(?:[.!,;:…–—]|$))",
        rf"\bi(?:['’]ve|\s+have)?(?:\s+(?:just|now|already|also|successfully|gone\s+ahead\s+and)){{0,3}}\s+{_GONE_EN}",
        rf"(?:\b(?:is|are|was|were|has\s+been|have\s+been)|\b\w+['’]s(?:\s+been)?)\b{_WITHIN_EN}{_GONE_EN}",
        rf"\b(?:appointments?|events?)\b{_WITHIN_EN}{_GONE_EN}",
    )
]
_COMFORT = re.compile(
    r"\bkein\w*\s+(?:sorgen?|problem|stress|panik|thema|ding)\b|\bno\s+(?:problem|worries|worry|stress)\b"
    r"|\bdon['’]t\s+worry\b|\bnicht\s+nur\b|\bnot\s+only\b",
    re.IGNORECASE,
)
_NOT_DONE = re.compile(
    r"\b(?:nicht|nichts|nie|niemals|niemand|kein\w*|not|never|no|none|nothing)\b|n['’]t\b"
    # Said of a case, not of what happened.
    r"|\b(?:wenn|falls|ob|sobald|solange|bevor|if|when|whether|unless|once|before)\b",
    re.IGNORECASE,
)
_CLAUSES = re.compile(r"[,;:]\s|\s[–—-]\s")
_ASKS = re.compile(
    r"\W*(?:(?:und|oder|also|aber|and|or|so|but)\s+)?(?:ist|sind|wurden?|habe?|hat|hast|soll\w*|is|are|was|were|has|"
    r"have|did|do|does|should|wann|warum|wieso|wer|wie|welche\w*|why|when|who|what|which|how)\b",
    re.IGNORECASE,
)
_TAG_QUESTION = re.compile(
    r"\W*(?:oder(?:\s+(?:nicht|doch))?|richtig|nicht\s+wahr|stimmt['’]?s?|gell|ja|right|correct|"
    r"(?:is|has|was)n['’]t\s+it)\W*",
    re.IGNORECASE,
)


def claims_cancellation(sentence: str) -> bool:
    """Whether a sentence says that something was cancelled or deleted, and neither asks nor denies it."""
    text = _COMFORT.sub("", sentence)
    return any(_states(text, match) for pattern in _CANCELLATIONS for match in pattern.finditer(text))


def _states(text: str, match: re.Match[str]) -> bool:
    # A "nicht" or "keine" in another clause does not take it back.
    before = [clause.end() for clause in _CLAUSES.finditer(text, 0, match.start())]
    said = text[before[-1] if before else 0 : match.end()]
    if _NOT_DONE.search(said):
        return False
    question, asked, _rest = text[match.end() :].partition("?")
    if not asked:
        return True
    # "Es ist abgesagt, brauchst du noch etwas?" says it. "Es ist abgesagt, oder?" does not.
    another = _CLAUSES.search(question)
    return (
        another is not None
        and _ASKS.match(said) is None
        and _TAG_QUESTION.fullmatch(question[another.end() :]) is None
    )


_CLAIMS = [
    # "Ich hab's mir gemerkt", "Habe ich notiert"
    r"\b(?:hab|habe|hab's|habs|hab ich|habe ich)\b.{0,30}?"
    r"\b(?:gemerkt|notiert|gespeichert|abgespeichert|vergessen|eingetragen|eingeplant|vermerkt)\b",
    # "Ich merke mir das", "merk ich mir", "Das merke ich mir"
    r"\b(?:ich\s+merke?(?:['’]?s)?\s+(?:mir|es|das|dir)|merke?\s+ich\s+mir)\b",
    # "Alles gemerkt!", "ich notier's mir", "notiere ich"
    r"\balles\s+(?:klar,?\s+)?(?:gemerkt|notiert|gespeichert)\b",
    r"\bnotier(?:e|'|’)?s?\s+(?:ich\s+)?(?:mir|es|das)\b|\bnotiere\s+ich\b",
    # "Gemerkt!", "Notiert.", "Erledigt, gespeichert."
    r"^\W*(?:gemerkt|notiert|gespeichert|vermerkt|eingetragen)\b",
    # "Ist notiert", "ist gespeichert"
    r"\b(?:ist|sind|wurde|wurden)\s+(?:jetzt\s+|nun\s+)?(?:gemerkt|notiert|gespeichert|vergessen|eingetragen)\b",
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
    return bool(_CLAIM.search(sentence)) or claims_cancellation(sentence)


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
        # The confirmation of an earlier cancellation cannot authorise a new turn. A reminder that
        # is still to be said stays, whatever its text is about.
        self._allowed = deque(
            (s for s in self._allowed if "termin gelöscht:" not in s), maxlen=self._allowed.maxlen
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
            claims_cancellation(text)
            or claims_to_eat(text)
            or (claims_action(text) and not self._claims_allowed)
        )

    async def transform(self, text: str, _text_type: object) -> str:
        """Pipecat text transform, applied to each piece right before it is spoken."""
        return self.speak(text)
