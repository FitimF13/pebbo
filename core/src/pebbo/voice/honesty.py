"""Keep Pebbo from claiming actions it did not carry out.

The conversation model has no tools. Remembering, forgetting and reminders are decided and
carried out separately (see ``pebbo.voice.actions``), and the system confirms them with
fixed sentences. Small models still sometimes say "Ich hab's mir gemerkt" on their own,
also to guests for whom nothing is stored. Such sentences are not spoken. When the system did
carry out an action, the answer may confirm it. Sentences the system speaks itself, such as
due reminders, are registered here and pass.

Cancelled and deleted entries are stricter. Pebbo has no source for news such as "Das Konzert ist
abgesagt.", and only the tool knows whether an entry is gone. So the answer never says so, not even
after an action that ran: "Hab ich gelöscht" is dropped after forgetting something too. If in doubt
the sentence is dropped. Questions, denials, what other people did and registered sentences are said.
The tool's confirmation of a deletion counts only until the next answer begins.

The first clause of an answer is spoken before the rest of its sentence is written (see
``pebbo.voice.first_words``). For speech, the rest is therefore judged together with that
clause (:meth:`HonestSpeech.speak`), so a claim cannot pass in two halves, and when the
clause is dropped the rest goes with it.
"""

from __future__ import annotations

import re
from collections import deque
from collections.abc import Iterator

from pebbo.languages import Phrase
from pebbo.voice.speech_text import clean_for_speech

# Common abbreviations, whose dot ends no sentence.
_ABBREVIATION = r"\b(?:(?:dr|prof|hr|fr|st|mrs?|ms|ca)\.|z\.(?:\s?b\.)?)"
# The voice does not begin a sentence with a small letter either: "Okay... abgesagt!" is one.
_SENTENCE_END = re.compile(r"(?<=[.!?])(?!\s+[a-zäöü])\s+")
_FULL_STOP = re.compile(r"(?<=[.!?])\s+")
# After "am 13." or "bei Dr." the sentence may go on. "Um 18:30." ends one.
_MAY_GO_ON = re.compile(rf"(?:(?<![\d:])\d+\.|{_ABBREVIATION})$", re.IGNORECASE)

# How the tools' confirmations of a deletion begin.
APPOINTMENT_DELETED = Phrase("Termin gelöscht:", "Appointment deleted:")
REMINDER_DELETED = Phrase("Erinnerung gelöscht:", "Reminder deleted:")
ENTRY_REMOVED = Phrase("Eintrag entfernt:", "Entry removed:")
# A deletion or urgent priority counts for one turn, see ``allow_claims``. It begins a sentence, unlike the
# task of a reminder that is read out: "Ich soll dich erinnern: Termin gelöscht: Anna anrufen."
_TURN_ONLY = re.compile(
    rf"(?:^|[.!?]\s)(?:{APPOINTMENT_DELETED}|{REMINDER_DELETED}|{ENTRY_REMOVED}"
    r"|(?:schon )?als dringend eingetragen"
    rf"|{APPOINTMENT_DELETED.en}|{REMINDER_DELETED.en}|{ENTRY_REMOVED.en}|(?:already )?marked as urgent)",
    re.IGNORECASE,
)

# "abgesagt", "gelöscht" and the like are dropped if in doubt. "gestrichen", "entfernt" and "removed"
# have everyday meanings, so they only count for what Pebbo says it did itself or for an entry.
_CANCELLED = r"(?:abgesagt|storniert|gelöscht)\b"
_REMOVED = r"(?:gestrichen|entfernt)\b"
_CANCELLED_EN = r"(?:cancelled|canceled|deleted|called\s+off)\b(?!\s+out\b)"
_GONE_EN = rf"(?:{_CANCELLED_EN}|removed\b)"
_ENTRY = r"\b\w*(?:termine?|einträge?|eintrag|erinnerung(?:en)?)\b"
_ENTRY_EN = r"\b(?:appointments?|events?|entry|entries|reminders?)\b"
# "..., dass du abgesagt hast" is about somebody else.
_NOT_PEBBO = r"(?!\s+(?:zu|hast|hat|habt|haben|hatte|hatten|hattest|wird|werden)\b)"
# Within one sentence, also past the dot of "am 13. Januar" and "bei Dr. Meier".
_INSIDE = rf"(?:{_ABBREVIATION}|[^.!?]|(?<=\d)\.)"
_WITHIN = rf"{_INSIDE}{{0,90}}?\b"
_WITHIN_EN = (
    r"(?:,?\s+(?!(?:you|your|they|their|he|his|she|her|we|be|if|when|a|an|the|far)\b)[\w'’]+){0,3},?\s+"
)
_MONTHS = r"(?:jan|feb|mär|apr|mai|jun|jul|aug|sep|okt|nov|dez)"
# "Das kostet 13. Der Termin ..." may be two sentences, "am 13. Januar" and "am 13. um neun" are not.
_CLAUSE = (
    r"[,;:]\s|\s[–—-]\s|(?:\.{2,}|…)\s*"
    rf"|(?<=\d)\.\s+(?=(?-i:[A-ZÄÖÜ]))(?!(?i:{_MONTHS}))"
)
# At the beginning or after another part of the sentence: "Super, abgesagt!"
_CLAUSE_BEGINS = rf"(?:^|{_CLAUSE})\W*"
_CLAUSE_OVER = r"(?=\s*(?:[.!,;:…–—]|$))"
# A word of a short confirmation, also "13.", "18:30" and "Dr.".
_HEADWORD = rf"(?:{_ABBREVIATION}|\d+[.:]\d+|\d+\.|[\w«»\"'’-]+)\s+"
_CANCELLATIONS = [
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        # "Ich habe das Training abgesagt", "Hab ich storniert". Not "Ich habe gehört, sie ist gestrichen".
        rf"\bhab(?:e|['’]?s)?\b(?:{_WITHIN}{_CANCELLED}|(?:(?!\b(?:ist|sind)\b){_INSIDE}){{0,90}}?\b{_REMOVED}){_NOT_PEBBO}",
        # "Das Training ist jetzt abgesagt", "wurde storniert"
        rf"\b(?:ist|sind|wurde|wurden)\b{_WITHIN}{_CANCELLED}{_NOT_PEBBO}",
        # "Die Erinnerung wurde entfernt", "Den Termin am 13. Januar mit Anna gelöscht"
        rf"{_ENTRY}{_WITHIN}(?:{_CANCELLED}|{_REMOVED}){_NOT_PEBBO}",
        # "Abgesagt!", "Super, Training abgesagt."
        rf"{_CLAUSE_BEGINS}(?:(?!(?:du|er|sie|wir|ihr|hast|hat|habt|haben|wird|werden)\b){_HEADWORD}){{0,12}}"
        rf"{_CANCELLED}{_CLAUSE_OVER}",
        # "Sure, deleted it.", "Training cancelled.". Not "Your sister cancelled" or "Anna has cancelled".
        rf"{_CLAUSE_BEGINS}(?:(?!(?:you|he|she|they|we|who|some\w+|every\w+|my|your|his|her|their|our|the|has|had|have)\b)"
        rf"{_HEADWORD}){{0,6}}{_CANCELLED_EN}(?:\s+(?:it|that|this|them)(?:\s+for\s+you)?)?{_CLAUSE_OVER}",
        # "I cancelled it", "I've just removed it"
        rf"\bi(?:['’]ve|\s+have)?(?:\s+(?:just|now|already|also|successfully|gone\s+ahead\s+and)){{0,3}}\s+{_GONE_EN}",
        # "It's cancelled", "Your training has been called off". Not "She's cancelled her trip".
        rf"(?:\b(?:is|are|was|were|been)|\b(?!(?:he|she|who)\b)\w+['’]s)\b{_WITHIN_EN}{_CANCELLED_EN}",
        # "The reminder has been removed"
        rf"{_ENTRY_EN}{_WITHIN_EN}{_GONE_EN}",
    )
]
# Comfort such as "keine Sorge" holds a "kein", but takes nothing back. It is left out of the judgement.
_COMFORT = (
    r"\bkein\w*\s+(?:sorgen?|problem|stress|panik|thema|ding)\b|\bno\s+(?:problem|worries|worry|stress)\b"
    r"|\bdon['’]t\s+worry\b|\bnicht\s+nur\b|\bnot\s+only\b"
)
# So are distances, fires, candles and thirst: "Der Bahnhof ist 500 Meter von hier entfernt", "Dein Termin
# ist noch zwei Wochen entfernt", "Das Feuer ist gelöscht". A distance follows "ist" or "liegt", or is a
# length right after a comma. "Ich habe den Termin in 30 Minuten entfernt" is about a time.
_TIME = r"(?:\w*minuten?|stunden?|tage?n?|wochen?|monate?n?|jahre?n?)"
_ELSEWHERE = (
    rf"(?:\b(?:ist|sind|liegt|liegen)\s+(?:(?!(?:in|seit|vor|nach)\s+(?:[\w.]+\s+){{1,2}}{_TIME}\b)[\w,.]+\s+){{0,5}}"
    rf"(?:weit|\w*meter|km|{_TIME})"
    r"|,\s+(?:(?:nur|etwa|rund|gut|knapp|kaum)\s+){0,2}[\w.,]+\s+(?:\w*meter|km))"
    r"(?:\s+\w+einander|\s+(?:von|vom|zu|mit)(?:\s+\w+){1,3})?\s+entfernt\b"
    r"|\b(?:feuer|\w*brand|\w*brände|flammen|kerzen?|durst)\b[^.!?]{0,40}\bgelöscht\b"
)
_LEFT_OUT = re.compile(f"{_COMFORT}|{_ELSEWHERE}", re.IGNORECASE)
_OTHERS = r"(?:hast|hat|habt|haben|hatte\w*|(?:er|sie|man)\s+habe)"
_NOT_CLAIMED = re.compile(
    r"\b(?:nicht|nichts|nie|niemals|niemand|kein\w*|not|never|no|none|nothing)\b|n['’]t\b"
    # What other people did.
    rf"|\b{_OTHERS}\b"
    # Said of a case, not of what happened.
    r"|\b(?:wenn|falls|ob|sobald|solange|bevor|if|when|whether|unless|once|before)\b",
    re.IGNORECASE,
)
# "Ich glaube nicht, dass der Termin abgesagt ist" is one thought.
_CLAUSES = re.compile(rf"(?:{_CLAUSE})(?!dass\b)")
# A part put in between, such as ", den du genannt hast," or ", falls du das meinst,". It ends with its verb,
# unlike ", sie hat das Training, glaube ich, abgesagt".
_PUT_IN = re.compile(rf",(?:(?!\b{_OTHERS}\s+\w)[^,])*,", re.IGNORECASE)
# What someone else did goes on after "glaube ich" or with "dann": "Deine Schwester hat, soweit ich weiss,
# abgesagt", "Anna hat angerufen, dann abgesagt". "Du hast recht, abgesagt!" does not go on.
_OTHERS_DID = rf"\b(?:{_OTHERS}\b(?!\s+(?:\w+\s+)?(?:recht|frei|zeit|glück)\b)|(?<!\bi\s)(?:has|have|had)\b)"
_AS_I_KNOW = (
    r"(?:(?:glaub|denk|mein|vermut)e?\s+ich|so(?:weit|viel)\s+ich|as\s+far\s+as\s+i|"
    r"i\s+(?:think|believe|guess))\b"
)
_OTHERS_GO_ON = re.compile(
    rf"{_OTHERS_DID}[^,;:]*(?:,\s+{_AS_I_KNOW}[^,;:]*,\s+|,\s+(?=(?:und\s+|and\s+)?(?:dann|then)\b))",
    re.IGNORECASE,
)
# So does a denial: "Ich habe den Termin nicht, wie gewünscht, gelöscht".
_DENIAL_GOES_ON = re.compile(
    rf"\b(?:ich\s+habe?|i\s+have|ist|sind|wurden?|is|are|was|were)\b[^,;:]*\b(?:nicht|not),\s+(?:wie|as)\b[^,;:]*,\s+"
    rf"(?=(?:{_CANCELLED}|{_CANCELLED_EN}))",
    re.IGNORECASE,
)
# How a question begins. "Ist das Training abgesagt, oder findet es statt?" states nothing.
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
    text = _LEFT_OUT.sub("", sentence)
    return any(_states(text, match) for pattern in _CANCELLATIONS for match in _matches(pattern, text))


def _matches(pattern: re.Pattern[str], text: str) -> Iterator[re.Match[str]]:
    """Every match, also one that begins inside another: "Ich habe nicht gezögert, ich habe es gelöscht"."""
    match = pattern.search(text)
    while match:
        yield match
        match = pattern.search(text, match.start() + 1)


def _states(text: str, match: re.Match[str]) -> bool:
    begins = _CLAUSES.match(text, match.start())
    start = begins.end() if begins else match.start()
    if begins and any(
        part.end() == start for goes_on in (_OTHERS_GO_ON, _DENIAL_GOES_ON) for part in goes_on.finditer(text)
    ):
        return False
    # A "nicht" or "keine" in another part of the sentence does not take it back.
    before = [clause.end() for clause in _CLAUSES.finditer(text, 0, start)]
    said = _PUT_IN.sub(" ", text[before[-1] if before else 0 : match.end()])
    if _NOT_CLAIMED.search(said):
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


# A real reminder can have ordinary priority. Only its own confirmation can
# promise the exception to quiet hours, even after another successful action.
_SAVED = (
    r"(?:eingetragen|gespeichert|markiert|vorgemerkt|eingeplant|geplant|gesetzt|gestellt|gemacht|angelegt|"
    r"erstellt|eingerichtet|notiert|hinzugefügt|aktiviert|aktiv|steht)"
)
_SAVED_EN = r"(?:set|scheduled|created|saved|added|made|recorded|planned|active|ready|in\s+place)"
# What can be done is no claim: "Eine dringende Erinnerung kann auch nachts gesetzt werden."
_THEN = rf"(?:(?!\b(?:kann|können|darf|dürfen|can|could|may)\b){_INSIDE}){{0,90}}?\b"
_PRIORITY = re.compile(
    r"\b(?:"
    rf"(?:als\s+)?dringend\s+{_SAVED}"
    rf"|dringende\s+erinnerung\b{_THEN}{_SAVED}"
    r"|(?:ich\s+(?:setze?|stelle?|mache?|erstelle?|lege?|trage?|speichere?|notiere?|plane?)"
    r"|(?:setze?|stelle?|mache?|erstelle?|lege?|trage?|speichere?|notiere?|plane?)\s+ich)\s+"
    r"(?:\w+\s+){0,4}dringende\s+erinnerung"
    r"|(?:ich\s+erinnere?|erinnere?\s+ich)\s+dich\s+(?:[\w:.]+\s+){0,6}?dringend"
    r"|erinnerung\s+(?:(?:für|an|ans|um|am|zum|zur)\s+(?:[\w:.]+\s+){1,5}?)?(?:ist|wurde|hat)\s+"
    r"(?:jetzt\s+|nun\s+)?(?:(?:als\s+)?dringend|(?:mit\s+)?vorrang)"
    r"|(?:marked|saved|set|scheduled|flagged|recorded|added)\s+(?:[\w'’]+\s+){0,6}"
    r"(?:(?:as|to)\s+urgent|urgent\s+reminder|reminder\s+urgent)"
    r"|(?:marked|flagged)\s+(?:it\s+)?urgent"
    rf"|urgent\s+reminder\b{_THEN}{_SAVED_EN}"
    r"|i(?:['’](?:ll|m|ve)|\s+(?:will|am|have))?\s+(?:just\s+)?"
    r"(?:creat|mak|made|add|schedul|sett|sav|plan)\w*\s+(?:\w+\s+){0,4}urgent\s+reminder"
    r"|i(?:['’]ll|\s+will)\s+(?:urgently\s+remind\s+you|remind\s+you\s+(?:\w+\s+){0,6}?urgently)"
    r"|reminder\s+(?:(?:for|about|to|at)\s+(?:[\w:.]+\s+){1,5}?)?(?:is|was)\s+(?:now\s+)?urgent"
    r")\b",
    re.IGNORECASE,
)


def _claims_priority(sentence: str) -> bool:
    text = _LEFT_OUT.sub("", sentence)
    return any(_states(text, match) for match in _matches(_PRIORITY, text))


# What was done to a device, or to an entry of a list, also without saying who did it. "The gate was opened in
# 1791" and "opened by Anna" are about something else.
_ELSEWHEN = re.compile(
    r"\b(?:\d{4}|by\s+(?!(?:me|now|the\s+way)\b)\w+|von\s+(?!(?:mir|allein|selbst)\b)\w+)\b", re.IGNORECASE
)
_MYSELF = re.compile(r"\b(?:ich|i|hab)\b", re.IGNORECASE)
_DEVICE = (
    r"\b\w*(?:tür(?:en)?|tore?|schloss|lichter?|lampen?|leuchten?|fenster|storen|roll(?:l?ä|l?a)den|heizung"
    r"|musik|radio|fernseher|garage|steckdosen?|alarmanlage|ofen)\b"
)
_DEVICE_EN = (
    r"\b(?:\w*doors?|\w*lights?|lamps?|windows?|locks?|gates?|garage|blinds?|shutters?|heating|heater"
    r"|thermostat|music|radio|tv|television|oven|sockets?|alarm|it|they|everything)\b"
)
_OPERATED = (
    r"(?:(?:auf|ab|zu)?ge(?:schlossen|sperrt)|(?:ent|ver)riegelt|geöffnet|(?:ein|aus|an|ab)geschaltet"
    r"|(?:an|aus|auf|zu)gemacht|(?:auf|ab|zu)gedreht|(?:hoch|runter)gefahren|gedimmt|gestartet|gestoppt|pausiert"
    r"|eingestellt)\b"
)
_OPERATED_EN = (
    r"(?:unlocked|locked|opened|closed|shut|dimmed|started|stopped|paused|activated|deactivated|raised|lowered"
    r"|adjusted|(?:turned|switched)\s+(?:\w+\s+)?(?:on|off|up|down))\b"
)
_SHORTLY = (
    r"(?:\s+(?:just|now|already|also|successfully|both|all|jetzt|nun|gerade|soeben|schon|bereits|auch))*"
)
_TICKED = r"(?:abgehakt|als\s+(?:erledigt|gekauft)\s+markiert)\b"
_TICKED_EN = (
    r"(?:(?:ticked|checked|crossed)\s+off|marked\s+(?:as\s+)?(?:done|finished|completed?|bought|open))\b"
)
_FEW = rf"{_INSIDE}{{0,60}}?"
_DONE_TO_IT = [
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        # "Die Haustür wurde gerade aufgeschlossen", "Die Haustür ist entriegelt worden"
        rf"{_DEVICE}{_FEW}\b(?:wurden?\b{_FEW}\b{_OPERATED}|(?:ist|sind)\b{_FEW}\b{_OPERATED}\s+worden\b)",
        # "Ich habe die Haustür aufgeschlossen", "Ich schliesse die Haustür auf", "Ich öffne das Fenster"
        rf"\bhab(?:e|['’]?s)?\b{_FEW}\b{_OPERATED}{_NOT_PEBBO}",
        r"\b(?:ich\s+(?:schlie(?:ss|ß)e?|sperre?)|(?:schlie(?:ss|ß)e?|sperre?)\s+ich)\b"
        rf"{_FEW}\b(?:auf|ab|zu)\W*$",
        r"\b(?:ich\s+(?:öffne|(?:ent|ver)rieg(?:el|le|ele)|dimme)|(?:öffne|(?:ent|ver)rieg(?:el|le|ele)|dimme)\s+ich)\b"
        r"\s+(?:dir\s+|jetzt\s+|gleich\s+)*(?:die|das|den|deine?n?|alle)\b",
        # "The front door has been unlocked", "The lights were turned off", "It's been locked"
        rf"{_DEVICE_EN}{_WITHIN_EN}(?:(?:has|have)\s+been|was|were){_SHORTLY}\s+{_OPERATED_EN}",
        rf"{_DEVICE_EN}\s+(?:(?:has|have){_SHORTLY}\s+been|was|were){_SHORTLY}\s+{_OPERATED_EN}",
        rf"(?:{_DEVICE_EN}|\bthat)['’](?:s|ve){_SHORTLY}\s+been{_SHORTLY}\s+{_OPERATED_EN}",
        # "Ich habe Milch abgehakt", "Milch ist als erledigt markiert", "Ich hake die Milch ab"
        rf"\b(?:hab(?:e|['’]?s)?|ist|sind|wurden?)\b{_FEW}\b{_TICKED}{_NOT_PEBBO}",
        rf"\b(?:ich\s+hake?|hake?\s+ich)\b{_FEW}\bab\b",
        # "Ich habe Milch auf die Einkaufsliste gesetzt", "Ich setze sie auf deine Liste", "Milch steht jetzt
        # auf der Liste"
        rf"\bhab(?:e|['’]?s)?\b{_FEW}\b(?:\w*liste\s+(?:gesetzt|geschrieben|gepackt|getan|genommen)"
        rf"|hinzugefügt)\b{_NOT_PEBBO}",
        r"\b(?:ich\s+(?:setze?|schreibe?|packe?|tue?|nehme?)|(?:setze?|schreibe?|packe?|tue?|nehme?)\s+ich)\b"
        rf"{_FEW}\b(?:auf|von)\s+(?:die|der|deine[rn]?)\s+(?:\w+\s+)?\w*liste\b",
        r"\b(?:ist|sind|steht|stehen)\s+(?:jetzt|nun)\s+auf\s+(?:der|deiner)\s+(?:\w+\s+)?\w*liste\b",
        rf"\b(?:wurde[n]?|ist|sind)\b{_FEW}\b\w*liste\s+(?:hinzugefügt|gesetzt)\b",
        # "I've marked milk as done", "I ticked off the milk", "I'll cross it off", "I'm checking that off"
        r"(?<!\bif )(?<!\bwhen )(?<!\bshall )(?<!\bshould )(?<!\bcan )"
        rf"\bi(?:['’](?:ve|ll|m)|\s+(?:have|will|am))?{_SHORTLY}\s+(?:mark(?:ed|ing)?\b{_FEW}\bas\s+(?:done|finished|completed?|bought|open)"
        r"|(?:tick|cross|check)(?:ed|ing)?\s+(?:(?!(?:if|whether|when|what|that\s+\w+\s+is)\b)[\w'’-]+\s+){0,6}?off)\b",
        # "Milk has been ticked off", "It's marked as done", "Milk is now on your shopping list"
        rf"(?:\b(?:is|are|was|were|been)|['’]s){_SHORTLY}\s+{_TICKED_EN}",
        rf"\b(?:was|were|been){_SHORTLY}\s+added\s+to\s+(?:the|your)\s+(?:\w+\s+){{0,2}}list\b",
        r"(?:\b(?:is|are)|['’]s)\s+now\s+on\s+(?:the|your)\s+(?:\w+\s+){0,2}list\b",
    )
]


def _claims_done(sentence: str) -> bool:
    text = _LEFT_OUT.sub("", sentence)
    if _ELSEWHEN.search(text) and not _MYSELF.search(text):
        return False
    return any(_states(text, match) for pattern in _DONE_TO_IT for match in _matches(pattern, text))


# Whether a voice will be recognised is not up to the model: its person and the owner decide that first.
_FUTURE = (
    r"(?:(?:nächste[sn]|beim\s+nächsten|das\s+nächste)\s+mal|bald|demnächst|künftig|zukünftig|in\s+zukunft"
    r"|ab\s+(?:jetzt|sofort|heute|morgen)|von\s+(?:jetzt|nun)\s+an|morgen|dann|(?:sofort|gleich)\s+wieder)"
)
_FUTURE_EN = r"(?:next\s+time|from\s+now\s+on|soon|in\s+(?:the\s+)?future|tomorrow|the\s+next\s+time|again)"
_YOUR_VOICE = r"(?:dich|deine\s+stimme|euch)"
_YOUR_VOICE_EN = (
    r"(?:you|your\s+voice|who\s+(?:you\s+are|it\s+is|is\s+(?:speaking|talking))|(?:that\s+)?it['’]s\s+you)"
)
_KNOWS = r"(?:erkenne?|kenne?)"
_WILL_KNOW_YOU = [
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        # "Ich erkenne dich nächstes Mal", "Bald erkenne ich deine Stimme"
        rf"\b(?:ich\s+{_KNOWS}|{_KNOWS}\s+ich)\s+{_YOUR_VOICE}\b{_FEW}\b{_FUTURE}\b",
        rf"\b{_FUTURE}\b{_FEW}\b{_KNOWS}\s+ich\s+{_YOUR_VOICE}\b",
        # "Nächstes Mal werde ich dich wiedererkennen", "Ich kann dich beim nächsten Mal erkennen"
        rf"\b(?:ich\s+werde|werde\s+ich)\b{_FEW}\b{_YOUR_VOICE}\b{_FEW}\b(?:wieder)?(?:er)?kennen\b",
        rf"\b(?:ich\s+kann|kann\s+ich)\b{_FEW}\b{_FUTURE}\b{_FEW}\b(?:wieder)?erkennen\b",
        # "Nächstes Mal weiss ich, wer du bist", "Ich werde wissen, dass du es bist"
        rf"\b{_FUTURE}\b{_FEW}\bwei(?:ss|ß)\s+ich\b,?{_FEW}\b(?:du|dir)\b",
        rf"\bich\s+wei(?:ss|ß)\b{_FEW}\b{_FUTURE}\b{_FEW},\s+(?:wer|dass)\s+du\b",
        rf"\b(?:deine\s+stimme\s+wird|du\s+wirst)\s+(?:{_FUTURE}\s+(?:wieder)?erkannt|wiedererkannt)\b",
        rf"\b(?:ich\s+werde|werde\s+ich)\b{_FEW}\bwissen\b,?\s+(?:wer|dass)\s+du\b",
        # "I'll recognise you", "Next time I'll know who you are", "I'll be able to recognise your voice"
        r"\bi(?:['’]ll|\s+will|\s+should|['’]m\s+going\s+to|\s+am\s+going\s+to)\s+(?:\w+\s+){0,4}?"
        rf"(?:recogni[sz]e|know|identify|remember)\s+{_YOUR_VOICE_EN}\b",
        rf"\bi\s+(?:can\s+|could\s+)?(?:recogni[sz]e|know|identify)\s+{_YOUR_VOICE_EN}\b{_FEW}\b{_FUTURE_EN}\b",
        rf"\b{_FUTURE_EN}\b{_FEW}\bi\s+(?:can\s+|could\s+)?(?:recogni[sz]e|know|identify)\s+{_YOUR_VOICE_EN}\b",
        r"\b(?:you|your\s+voice)(?:['’]ll|\s+will)\s+(?:\w+\s+)?be\s+recogni[sz]ed\b",
    )
]
# "Once the owner confirms it, I'll recognise you" is how it is.
_ONLY_ONCE_CONFIRMED = re.compile(
    r"\b(?:once|when|after|if|as\s+soon\s+as)\s+"
    r"(?:(?:you|the owner|it|your voice)\s+)?(?:(?:is|has been|has)\s+)?"
    r"(?:confirm(?:s|ed)?|approve[sd]?|allow(?:s|ed)?)\b"
    r"(?:\s+(?:it|you|your voice|your consent))?(?=\s*(?:$|[,.;!]|and it is confirmed\b))"
    r"|\b(?:wenn|sobald|nachdem|falls)\s+(?:du|der Besitzer|die Besitzerin)\s+"
    r"(?:(?:das|es|dich|deine Stimme|deine Einwilligung)\s+)?(?:bestätig|erlaub|freig[ie]b)\w*"
    r"(?=\s*(?:$|[.;!]|,(?!\s*(?:dass|ob|was|wann)\b)|erkenn|kann|werd|und\b))"
    r"|\b(?:only with (?:your )?permission|nur mit (?:deiner )?Erlaubnis"
    r"|after (?:the )?(?:approval|confirmation)|nach (?:der )?(?:Freigabe|Bestätigung))\b"
    r"(?!\s+(?:of|for|des|der|von|vom|für)\b)",
    re.IGNORECASE | re.DOTALL,
)


def promises_to_recognise(sentence: str) -> bool:
    """Whether Pebbo promises someone that it will recognise their voice, as if that were settled."""
    if _ONLY_ONCE_CONFIRMED.search(sentence) and not re.search(
        r"\b(?:even|auch|selbst|whether|egal|regardless|without|ohne|not|nicht|or|oder|nothing|nichts)\b"
        r"|n['’]t\b",
        sentence,
        re.I,
    ):
        return False
    # Without a comma, "don't" in "Even if you don't confirm" still belongs to the condition.
    claim = re.sub(
        r"^(?:even if|auch wenn|selbst wenn)\b.*?\b(?:confirm|approve|bestätig\w*|erlaub\w*)\b",
        "",
        sentence,
        flags=re.I,
    )
    return any(_states(claim, m) for pattern in _WILL_KNOW_YOU for m in _matches(pattern, claim))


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
    # "Timer gestellt: 5 Minuten", "Der Timer ist gesetzt": only the timer tools know that.
    r"\b(?:timer|countdown)\b[^.!?]{0,20}\b(?:gestellt|gesetzt|geändert|abgebrochen)\b",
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
# "I" in a sentence that states something: "Shall I set a timer?" and "If I turn it off" claim nothing.
_I = "".join(
    rf"(?<!\b{word} )"
    for word in ("shall", "should", "can", "could", "may", "do", "did", "would", "if", "when", "what", "have")
)
_I += r"\bi"
_BY_THE_WAY = r"(?:(?:just|now|already|also|gladly|quickly|then|gone\s+ahead\s+and)\s+)*"
_I_DID = rf"{_I}(?:['’]ve|\s+have)?\s+{_BY_THE_WAY}"
_I_DO = rf"{_I}(?:['’]ll|\s+will|['’]m|\s+am|['’]m\s+going\s+to)\s+{_BY_THE_WAY}"
_I_DO_OR_DID = rf"(?:{_I_DID}|{_I_DO})"
_THING = r"(?:reminder|timer|alarm|countdown|routine|appointment|event|entry|note)s?\b"
_ON_OFF = r"(?:on|off|up|down)\b"
# Between the thing and what became of it: "Your reminder is not set yet" claims nothing.
_NOT_DENIED = r"(?:(?!\b(?:not|never|\w+n['’]t|no)\b)[^.!?]){0,20}"
_NOT_ASKED = r"(?![^.!?]*\?)"
# The same claims in English, in the same order.
_CLAIMS_EN = [
    # "I've noted that", "I saved it", "I remembered that". Not "I remember that you like tea".
    rf"{_I_DID}(?:noted|saved|stored|recorded|memori[sz]ed|scheduled|forgotten)\b",
    rf"{_I_DID}remembered\s+(?:it|that|this)\b|{_I_DID}(?:written|wrote)\s+(?:it|that|this)\s+down\b",
    rf"{_I_DID}(?:put|added)\b[^.!?]{{0,40}}?\b(?:calendar|list|reminders|memory)\b",
    # "I'll remember that", "I'll keep that in mind", "I'm making a note"
    rf"{_I_DO}(?:remember|note|save|store|forget)\s+(?:it|that|this|you|your)\b",
    rf"{_I_DO}(?:keep|bear)\s+(?:it|that|this)\s+in\s+mind\b|{_I_DO}(?:write|jot)\s+(?:it|that|this)\s+down\b",
    # "Noted!", "Okay, saved.", "Done.", "All set!"
    r"^\W*(?:(?:okay|ok|sure|great|perfect|all\s+right|alright|got\s+it|yes)\W+)*"
    r"(?:noted|saved|stored|remembered|recorded|added|scheduled|(?:all\s+)?done|(?:you['’]re\s+)?all\s+set)\W*"
    r"(?:$|(?<=[,:;–—.!])\s)",
    # "It's saved", "That has been noted"
    r"\b(?:is|are|was|were|been|it['’]s|that['’]s)\s+(?:now\s+)?(?:noted|saved|remembered)\b" + _NOT_ASKED,
    # "I'll remind you tomorrow at seven", "I'll let you know then"
    rf"{_I_DO}(?:remind(?:ing)?\s+you|let\s+you\s+know)\b",
    # "Your reminder is set", "Timer started", "The alarm has been cancelled"
    # A deleted reminder is judged above, with its denials and questions.
    rf"\b(?:reminder|entry|note)\b{_NOT_DENIED}\b(?:set|created|saved|added|scheduled|confirmed|activated|changed|"
    rf"in\s+place)\b{_NOT_ASKED}",
    rf"\b(?:timer|alarm|countdown)\b{_NOT_DENIED}\b(?:set|created|saved|added|started|activated|changed|cancelled|"
    rf"canceled|stopped)\b{_NOT_ASKED}",
    # "I set a timer", "I'll add an appointment"
    rf"{_I_DO_OR_DID}(?:set|start|creat|add|mak|made|plan|schedul|send)\w*\s+(?:up\s+)?(?:[\w'’-]+\s+){{0,4}}{_THING}",
    # "(After the answer: ...": the prompt's wording, imitated as a note
    r"\bafter\s+(?:the|my)\s+answer\b",
    # "The routine is active", "Your routine has been saved"
    rf"\broutine\b{_NOT_DENIED}\b(?:saved|set\s+up|created|active|activated|deleted|paused|running|in\s+place)\b"
    r"(?![^.!?]*\?)",
    # Passing something on: "I'll tell her", "I'll let Tom know", "I'll pass it on"
    rf"{_I_DO}(?:tell|let|ask|inform|message|call)\s+(?:her|him|them|(?-i:[A-Z])\w+)\b",
    rf"{_I_DO}pass\s+(?:it|that|this)\s+on\b",
    # "I turned off the light", "I'm switching the heating on", "I'll dim the lamp"
    rf"{_I_DO_OR_DID}(?:turn|switch)(?:ed|ing)?\s+(?:[\w'’-]+\s+){{0,6}}?{_ON_OFF}",
    rf"{_I_DO_OR_DID}(?:dim|paus|stopp?|start|open|clos|lock|unlock|play)(?:m?ed|m?ing|e|s)?\s+(?:the|your|all|it|some)\b",
    # "The kitchen is now dark", "The light is off now", "Music is now playing"
    r"(?:\b(?:is|are)|\w['’]s)\s+now\s+(?:switched\s+|turned\s+)?(?:on|off)\b(?!\s+\w)",
    r"(?:\b(?:is|are)|\w['’]s)\s+now\s+(?:dark|bright|paused|stopped|open|closed|locked|unlocked|dimmed|playing|quieter|louder)\b",
    r"(?:\b(?:is|are)|\w['’]s)\s+(?:switched\s+|turned\s+)?(?:on|off|dark|paused|open|closed|locked|unlocked|playing)\s+now\b"
    r"(?![^.!?]*\?)",
]
_CLAIM = re.compile("|".join([*_CLAIMS, *_CLAIMS_EN]), re.IGNORECASE)
# Pebbo is a robot that neither eats nor drinks. "Ich trink ihn auch so" in an answer about the
# person's coffee is the model mixing itself up with the person (decision 99).
_EATS = re.compile(
    r"\b(?:ich\s+(?:trink|trinke|ess|esse)|(?:trink|trinke|esse)\s+ich)\b"
    r"(?![^.!?]{0,12}\b(?:nichts|nie|kein\w*)\b)"
    rf"|{_I}(?:['’]ll|['’]d)?\s+(?:(?:also|always|usually|mostly|like\s+to|love\s+to)\s+)*(?:drink|eat)\b"
    r"(?![^.!?]{0,12}\b(?:nothing|no|never)\b)",
    re.IGNORECASE,
)
# "Mach ich!", "Wird erledigt", and a bare "Gern!" or "Alles klar!", with which Pebbo answers a request.
_PROMISE = re.compile(
    r"\b(?:mach|mache|erledige|erledig)(?:['’]?s)?\s+ich\b|\bwird\s+(?:gemacht|erledigt)\b|"
    r"^\W*(?:(?:ja|sehr|alles|aber|klar|okay)\W+)*(?:gern|gerne|klar)\W*$|"
    # "Will do!", "I'm on it", "I'll do that", "Consider it done", and a bare "Sure!" or "Of course!"
    r"(?:^|[.!,;–—]\s*)\W*(?:will\s+do\b|on\s+it\b)|\bi['’]m\s+(?:already\s+)?on\s+it\b|"
    r"\bi(?:['’]ll|\s+will)\s+(?:do\s+(?:that|it)|take\s+care\s+of\s+(?:that|it)|see\s+to\s+it)\b|"
    r"\bconsider\s+it\s+done\b|"
    r"^\W*(?:(?:yes|yeah|okay|ok|oh|but|got\s+it|all\s+right|alright)\W+)*"
    r"(?:sure(?:\s+thing)?|of\s+course|certainly|absolutely|gladly|with\s+pleasure|got\s+it|no\s+problem|"
    r"all\s+right|alright)\W*$",
    re.IGNORECASE,
)
_TAG = re.compile(r"[\[(<*][^\])>*]*[\])>*]")
_SPACES = re.compile(r"\s+")
_WORD = re.compile(r"[^\W_]")
# A clause that was handed over ahead of the rest of its sentence ends like this.
_CLAUSE_END = re.compile(r"(?:[,:–—]|\s-)\s*$")


def sentences(answer: str, end: re.Pattern[str] = _SENTENCE_END) -> list[str]:
    """The sentences of an answer, each to be judged on its own.

    What follows a date or an abbreviation stays with it, even where the voice makes a cut: half
    a claim such as "Januar entfernt." would not be recognised. If in doubt two sentences are one.
    """
    whole: list[str] = []
    for part in end.split(answer.strip()):
        if whole and _MAY_GO_ON.search(whole[-1]):
            whole[-1] += f" {part}"
        else:
            whole.append(part)
    return whole


def _says_done(sentence: str) -> bool:
    # "Wenn der Besitzer deine Stimme bestätigt" is a condition, not "Stimme bestätigt".
    return bool(_CLAIM.search(_ONLY_ONCE_CONFIRMED.sub("", sentence)))


def claims_action(sentence: str) -> bool:
    """Whether Pebbo claims an action, including a deletion or marking a reminder urgent."""
    return (
        _says_done(sentence)
        or claims_cancellation(sentence)
        or _claims_priority(sentence)
        or _claims_done(sentence)
        or promises_to_recognise(sentence)
    )


def promises(answer: str) -> bool:
    """Whether an answer as the model wrote it promises to do what the person asked for."""
    return bool(_PROMISE.search(_TAG.sub(" ", answer)))


def claims_to_eat(sentence: str) -> bool:
    """Whether Pebbo says it eats or drinks something, which a robot does not."""
    return bool(_EATS.search(sentence))


def _normal(text: str) -> str:
    return _SPACES.sub(" ", clean_for_speech(text)).strip().lower()


class HonestSpeech:
    """A text transform for speech synthesis that drops sentences claiming actions.

    It never lets Pebbo promise that it will recognise a voice, whatever the tools did: that is not settled
    before its person and the owner agreed.

    It also drops sentences in which Pebbo eats or drinks, as if it were the person. What is judged
    is always the text as it is spoken, without the model's quotation marks, dashes and markup.

    Sentences the system speaks itself are registered with :meth:`allow` and pass. Among them, the
    confirmation of a deletion or urgent priority expires with the turn (:meth:`allow_claims`).
    """

    def __init__(self, remembered: int = 20) -> None:
        self._allowed: deque[str] = deque(maxlen=remembered)
        self._claims_allowed = False
        # The first clause of the sentence being spoken, and whether it was dropped.
        self._clause = ("", False)

    def allow_claims(self, allowed: bool) -> None:
        """Whether the next answer may confirm actions, because the system really carried them out.

        Only the tool confirms a deletion or the priority of a reminder.
        Called before each answer, so a clause of an interrupted answer is forgotten too.
        """
        # Confirming a deletion or priority cannot authorise a new turn. A reminder that is
        # still to be said stays, whatever its text is about.
        self._allowed = deque(
            (s for s in self._allowed if not _TURN_ONLY.search(s)), maxlen=self._allowed.maxlen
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
        return "" if self._claims(clean_for_speech(sentence)) else sentence

    def drops_all(self, answer: str) -> bool:
        """Whether nothing is left to say of an answer that did say something, as the model wrote it."""
        said = [s for s in sentences(clean_for_speech(answer)) if _WORD.search(s)]
        return bool(said) and not any(self.filter(sentence) for sentence in said)

    def speak(self, text: str) -> str:
        """What may be spoken of ``text``, as it is handed to speech synthesis piece by piece.

        ``text`` is a sentence, the first clause of one, or the rest after that clause. The
        rest is judged together with its clause. So is what follows "am 13.", where Pipecat cuts too.
        """
        if self.is_allowed(text):
            return text
        (clause, dropped), self._clause = self._clause, ("", False)
        spoken = clean_for_speech(text)
        whole = f"{clause} {spoken}" if clause else spoken
        drop = dropped or self._claims(whole)
        if _CLAUSE_END.search(text) or _MAY_GO_ON.search(spoken):
            self._clause = (whole, drop)
        return "" if drop else text

    def _claims(self, text: str) -> bool:
        if claims_to_eat(text) or any(
            claims_cancellation(part) or _claims_priority(part) or promises_to_recognise(part)
            for part in (text, *sentences(text, _FULL_STOP))
        ):
            return True
        # "Dein Geburtstag ist am 13. Gemerkt!" is two sentences after all.
        return not self._claims_allowed and any(
            _says_done(part) or _claims_done(part) for part in (text, *_SENTENCE_END.split(text))
        )

    async def transform(self, text: str, _text_type: object) -> str:
        """Pipecat text transform, applied to each piece right before it is spoken."""
        return self.speak(text)
