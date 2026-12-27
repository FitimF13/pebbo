"""Whether a sentence says no, in both languages (decision 192).

The action agent and the second look are models, and both can take "Yeah no" for a yes at the same time.
So a no is also read here, by rule. This only ever stops something: it never starts, chooses or agrees to
anything.

:func:`declines` is for every action. It is true only if the sentence says nothing but no, however politely.
"No, turn on the light" asks for something, so it is left to the models. :func:`holds_back` is for a yes
that saves or deletes something for good. There a single word of doubt is enough, because Pebbo then
simply asks once more.
"""

from __future__ import annotations

import re
from typing import Literal

_APOSTROPHES = re.compile(r"[’‘`´]")
_CLAUSE_END = re.compile(r"[.,;:!?…\n]+|\s[-–—]+\s|\b(?:aber|but|und|and|sondern|weil|denn|because)\b")
_NOT_A_WORD = re.compile(r"[^\w' ]+")
# Read these before stripping "so", "sure" and "sicher" as fillers.
_THINK_NOT = re.compile(r"\bi (?:don't|do not) think so\b")
_FILLER_SOUND = re.compile(r"\b(?:hm+|ähm?|uhm?|um)\b")
_CHANGED_MIND = r"(?:i(?:'ve| have)? changed my mind|ich hab(?:e)?(?:'s| es)? mir anders überlegt)"
_OBJECTION = (
    r"(?:(?:i )?(?:decline|refuse|reject)|i(?:'ll| will) pass|no thanks|i(?:'d| would) rather not"
    r"|(?:ich )?(?:verzichte|passe)|lieber nicht|lass(?:e)? (?:es|das))"
)
_HESITATION = re.compile(
    r"\b(?:maybe|perhaps|vielleicht|wait|warte|moment|hold on|(?:i(?:'m| am) )?not sure"
    r"|(?:(?:ich )?bin mir )?nicht sicher|are you sure|bist du sicher|(?:i(?:'m| am) )?unsure"
    r"|(?:ich bin (?:mir )?)?unsicher|i disagree|ich lehne (?:das )?ab)\b"
)

# Whole phrases that say nothing for or against, removed before the single words below.
_POLITE = re.compile(
    r"\b(?:thank you(?: (?:so|very) much)?|thanks (?:a lot|so much|for (?:asking|offering))|thanks|of course"
    r"|(?:vielen|besten|herzlichen|lieben) dank|danke (?:schön|sehr|der nachfrage|fürs? \w+)|tut mir leid"
    r"|i(?:'m| am) (?:good|fine|sorry|okay|ok|all set)|i (?:think|guess)"
    r"|ich (?:glaube|denke)(?! (?:selbst|selber|schon|daran))"
    r"|(?:it|that)(?:'s| is) (?:fine|okay|ok|all|it|kind of you)|das (?:war'?s|ist alles|wär'?s|ist nett)"
    r"|(?:schon|alles) gut|passt schon|right now|at the moment|for now|im (?:moment|augenblick)"
    r"|fürs erste|good ?bye|gute nacht|good night|auf wiedersehen)\b"
)


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


_YES = _words(
    "ja jaja jawohl jep jo jup klar okay ok gern gerne gut genau schön yes yeah yep yup sure alright perfect "
    "perfekt super prima"
)
# When someone puts it off, what Pebbo proposed is not thrown away.
_NOT_YET = _words(
    "jetzt heute gerade momentan noch erst erstmal now today tonight yet vielleicht maybe perhaps"
)
_FILLERS = (
    _YES
    | _NOT_YET
    | _words(
        "danke dankeschön merci bitte please pebbo hey hallo hi ach oh ah äh ähm öh hm hmm mhm um uh uhm "
        "well also na naja doch lieber besser mal einfach eigentlich wirklich dann halt eben ganz gar rather "
        "better sicher natürlich absolutely definitely certainly actually really then just so sorry wait "
        "warte moment tschüss ciao bye"
    )
)
_IT = r"(?:das|es|die|den|sie|ihn|dies|so ?was|that|it|this|one|them|any)"
_NO_LONGER = (
    rf"(?:ich (?:brauche?|will|möchte|benutze?|nutze?) {_IT} nicht mehr"
    rf"|i (?:(?:don't|do not) (?:need|want|use) {_IT} any ?more|no longer (?:need|want|use) {_IT}))"
)
_DELETE_WITH_REASON = re.compile(
    rf"(?:yes|ja)[, ]+(?:(?:delete|forget|lösch(?:e)?|vergiss) {_IT}[, ]+)?{_NO_LONGER}[.! ]*"
)
# What only Pebbo's tools make. "I don't like dogs" and "I don't need milk" say something else.
_THING = (
    r"(?:erinnerung(?:en)?|timer|wecker|termine?|routinen?|licht|musik|liste|notiz(?:en)?"
    r"|reminders?|alarms?|appointments?|routines?|lights?|music|list|notes?)"
)
_LATER = r"(?:(?:ein )?andermal|ein anderes mal|später|later|morgen vielleicht|(?:another|some other) time)"
_NO = (
    r"nein|nee|nö|ne|nicht|no|nope|nah|nay|not|never|nie|niemals|keinesfalls|keineswegs|never ?mind"
    rf"|{_LATER}"
    rf"|{_CHANGED_MIND}|{_OBJECTION}|i (?:don't|do not|won't|wouldn't)|ich (?:will|möchte) nicht"
    r"|(?:auf|in) keinen fall|unter keinen umständen|kein (?:bedarf|interesse)|nicht (?:nötig|notwendig)"
    rf"|(?:{_IT} )?(?:ist|wäre|muss|braucht'?s?) (?:{_IT} )?nicht(?: (?:nötig|notwendig|sein))?"
    rf"|(?:{_IT} )?(?:will|möchte|mag|brauche?|wollte) ich (?:{_IT} )?nicht"
    rf"|ich (?:will|möchte|mag|brauche?|wollte) (?:{_IT} )?nicht"
    rf"|ich (?:will|möchte|brauche?) keine?n? {_THING}"
    rf"|lass(?:e|en)?(?: (?:{_IT}|wir|gut|sein|bleiben|stecken))*"
    r"|no (?:need|way)|under no circumstances|not (?:necessary|needed|interested|at all|for me)"
    r"|(?:that|it)(?:'s not| is not| isn't| won't be) (?:necessary|needed)"
    rf"|i (?:don't|do not|didn't) (?:want|need)(?: {_IT}| to| you to| (?:an?|any|the|that) {_THING})?"
    r"|i (?:don't|do not) like (?:that|it|this)"
    r"|i(?:'d| would)(?: prefer)? not(?: to)?|(?:leave|skip|drop) it|(?:don't|do not) bother"
)
# "Don't turn it on", "Mach das Licht nicht an". "Nicht so hell" and "Don't let me forget" want something.
_DO_NOT = (
    r"(?:don't|do not|don't you)"
    r"(?! (?:you )?(?:forget|let|miss|worry|mind|stop|hesitate|remember|keep)\b)"
    r"(?!.* (?:until|till|unless|before|after|too|so|only|just|if|at|in)\b)(?: \w+){0,6}"
    r"|(?:mach|schalt|stell|erinner|notier|setz|schreib|tu|schliess|schließ|öffne|dreh|trag|leg|starte?|spiel)e?"
    r"(?! nur\b)(?: \w+){0,5} nicht(?: (?:an|aus|auf|ab|zu|ein|hoch|runter|her|weiter))?"
)
# Not to keep something: a no to every tool but the one that forgets.
_NOT_KEPT = (
    r"(?:don't|do not) (?:remember|keep|save|store)(?: \w+){0,3}"
    r"|(?:merke?|speicher(?:e)?|behalte?)(?: \w+){0,4} nicht|vergiss es|forget (?:it|about it)"
)
# Why they do not need it: "I'll remember it myself".
_OWN_REASON = re.compile(
    r"(?:ich|wir|i|we|i'll|i'm|i've|we'll|we've)\b.*\b(?:selbst|selber|schon|bereits|allein|myself|ourselves"
    r"|already|on my own)\b.*|(?:das )?(?:mache?|schaffe?|weiss|kann) ich (?:schon|selbst|selber|allein)"
)
_REFUSAL = re.compile(rf"(?:{_NO}|{_DO_NOT})(?: (?:{_NO}|{_DO_NOT}))*")
_REFUSAL_OR_NOT_KEPT = re.compile(rf"(?:{_NO}|{_DO_NOT}|{_NOT_KEPT})(?: (?:{_NO}|{_DO_NOT}|{_NOT_KEPT}))*")


def _plain(text: str) -> str:
    return _APOSTROPHES.sub("'", text).lower().replace("dont ", "don't ").replace("weiß", "weiss")


def _clauses(text: str) -> list[str]:
    """What the clauses of a sentence say besides politeness, a yes and words without a meaning."""
    said = []
    for clause in _CLAUSE_END.split(_THINK_NOT.sub("no", _plain(text))):
        words = _POLITE.sub(" ", _NOT_A_WORD.sub(" ", clause))
        rest = [word for word in _HESITATION.sub(" ", words).split() if word not in _FILLERS]
        if not rest and _HESITATION.search(words):
            rest = ["no"]
        said.append(" ".join(rest))
    return [clause for clause in said if clause]


def declines(text: str, *, to_forget: bool = False) -> bool:
    """Whether a sentence only says no: "No, thanks", "Yeah no", "Sure, but not now", "Mach das nicht".

    With ``to_forget``, "Don't remember that" and "Forget it" are no refusal, because they ask for just that.
    """
    refusal = _REFUSAL if to_forget else _REFUSAL_OR_NOT_KEPT
    plain = _plain(text)
    if re.fullmatch(_NO_LONGER + r"[.! ]*", plain):
        return True
    clauses = _clauses(text)
    if not clauses and _FILLER_SOUND.search(plain):
        return set(re.findall(r"\w+", plain)).isdisjoint(_YES)
    refused = [clause for clause in clauses if refusal.fullmatch(clause)]
    return bool(refused) and all(c in refused or _OWN_REASON.fullmatch(c) for c in clauses)


def declines_outright(text: str) -> bool:
    """Whether a sentence that :func:`declines` leaves nothing open: no yes in it, and no "not yet"."""
    plain = _plain(text)
    words = set(re.findall(r"[\w']+", _POLITE.sub(" ", plain)))
    later = re.search(rf"\b{_LATER}\b", plain)
    unsure = _HESITATION.search(plain) or _FILLER_SOUND.search(plain) or re.search(_NO_LONGER, plain)
    return declines(text) and not later and not unsure and words.isdisjoint(_YES | _NOT_YET)


# These hold a "no" and mean a yes.
_STILL_A_YES = re.compile(
    r"\b(?:kein problem|no (?:problem|worries|objections?|doubt|changes?)|keine (?:sorge|einwände|frage"
    r"|änderung(?:en)?)|warum (?:auch )?nicht|wieso nicht|why not|nichts (?:dagegen|einzuwenden)"
    r"|nicht schlecht|not bad|don't worry|wouldn't mind|don't mind|nothing against(?: it| that)?"
    r"|(?:aber|but) (?:ja|gern|gerne|klar|sicher|natürlich|yes|sure|of course|certainly))\b"
)
_DOUBT = re.compile(
    r"\b(?:nicht|nichts|nein|nee|nö|ne|kein\w*|nie|niemals|no|nope|nah|not|never|nothing|none|without|ohne"
    r"|cannot|später|later|andermal|other time|another time"
    r"|warte?|wait|moment|stopp?|halt|hold on|aber|but|ausser|außer|except|unless"
    r"|falls|if|wenn|only|nur|erst|vielleicht|maybe|perhaps|lieber|rather|instead|stattdessen|sondern"
    r"|as long as|provided|solange|sofern|vorausgesetzt|when|let me think|überleg\w*"
    rf"|abbrechen|cancel|yet|{_CHANGED_MIND}|{_OBJECTION})\b|n't\b|\?"
)


def holds_back(text: str, *, saving: bool = False) -> bool:
    """Whether a yes comes with any no, doubt or condition: "Yeah no", "Sure, but not now", "Ja, ausser
    am Montag". A yes like that saves nothing for good."""
    plain = _plain(text)
    # "Yes, I don't need it any more" can confirm a deletion, never a save or approval.
    if not saving and _DELETE_WITH_REASON.fullmatch(plain):
        return False
    # A wrong fact is a reason to forget it, but nobody saves what is wrong.
    if saving and re.search(r"\b(?:falsch|wrong|incorrect)\b", plain):
        return True
    return bool(_HESITATION.search(plain) or _DOUBT.search(_STILL_A_YES.sub(" ", plain)))


# Only the answer to an open question needs a positive sign. An ordinary request
# such as "No, remind me at noon instead" stands on its own.
_AGREE = re.compile(
    r"^(?:mach(?:e)? das$|tu das$|go ahead|do (?:it|that)|sounds good|of course|passt"
    r"|einverstanden|stimmt|natürlich|unbedingt|absolutely|definitely|certainly|exactly|right"
    r"|in ordnung|richtig|alles klar|das passt|so ist es gut|mach$|sicher|looks good|that's right"
    r"|correct|fine|that works|go for it|great|das wäre super|that would be great"
    r"|(?:that's|that is|it's|it is) (?:needed|necessary)|das ist (?:nötig|notwendig))\b"
)
_SAVE = re.compile(
    r"^(?:save|approve|speichere?|speichern|freigeben|gib (?:sie|das) frei|du darfst sie speichern)\b"
)
_DELETE = re.compile(r"^(?:delete|remove|lösch(?:e|en)?|weg damit)\b")
_CANCEL_ROUTINE = re.compile(r"cancel (?:it|the routine)|brich (?:sie|die routine) ab")
_TIME_REPLY = re.compile(
    r"(?:(?:please|bitte|lieber) )?(?:(?:um|at) (?:\d{1,2}(?::\d{2})?|eins?|zwei|drei|vier|fünf|sechs"
    r"|sieben|acht|neun|zehn|elf|zwölf|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)"
    r"(?: uhr| am| pm)?|morgen|tomorrow|heute abend|tonight)(?: bitte| please| instead)?[.! ]*"
)


def confirms(text: str, action: Literal["save", "delete", "forget", "remind"]) -> bool:
    """A model's yes needs both an affirmative answer and no objection to this action."""
    plain = _plain(text)
    words = _NOT_A_WORD.sub(" ", _FILLER_SOUND.sub(" ", plain)).split()
    answer = " ".join(w for w in words if w not in {"pebbo", "please", "bitte"})
    if action == "remind" and _TIME_REPLY.fullmatch(plain):
        return True
    first, _, rest = answer.partition(" ")
    request = rest if first in _YES else answer
    if (
        action == "delete"
        and "?" not in plain
        and (_CANCEL_ROUTINE.fullmatch(request) or (first in _YES and rest == "abbrechen"))
    ):
        return True
    if not answer or holds_back(text, saving=action in ("save", "remind")):
        return False
    if action == "forget" and answer in ("vergiss es", "forget it"):
        return True
    if action in ("save", "remind") and _DELETE.match(request):
        return False
    if action in ("delete", "forget") and (_SAVE.match(request) or re.match(r"(?:keep|behalte?)\b", request)):
        return False
    if first in _YES or _AGREE.match(answer) or _STILL_A_YES.fullmatch(answer) or words == ["please", "do"]:
        return True
    if action == "save":
        return bool(_SAVE.match(answer))
    if action in ("delete", "forget"):
        return bool(_DELETE.match(answer))
    return False


def asks_to_discard(text: str) -> bool:
    """A draft stays open through doubts and questions, even if the model chose discard."""
    if declines_outright(text):
        return True
    plain = _plain(text).strip(" .!")
    request = re.match(
        r"^(?:please |bitte )?(?:discard|cancel|delete|verwirf|abbrechen|lösch(?:e|en)?|weg damit)\b", plain
    )
    return bool(request and not holds_back(plain[request.end() :], saving=True))


def accepts_reminder(previous: str, text: str) -> bool:
    """A time can answer a question even when Pebbo never used the word 'reminder'."""
    if not re.search(
        r"\b(?:erinner\w*|remind\w*|let you know|tell you|wake you|bescheid|meld\w*|weck\w*)\b[^?]*\?",
        previous,
        re.I,
    ):
        return True
    plain = _plain(text)
    if re.match(
        r"^(?:(?:no|nein|please|bitte|pebbo)[, ]+)*(?:remind me|erinnere? mich"
        r"|(?:set|add|make) (?:a )?reminder|(?:stelle?|mache?|lege?) .*erinnerung"
        r"|sag mir .*bescheid|let me know)\b",
        plain,
    ):
        # A new request may replace a time that Pebbo offered.
        plain = re.sub(r"^(?:no|nein)[, ]+|\b(?:instead|lieber|stattdessen|later|später)\b", " ", plain)
        return not holds_back(plain, saving=True)
    if re.search(r"\b(?:wann|woran|was|um wie viel uhr|when|what)\b[^?]*\?", previous, re.I):
        # "Lieber morgen" names a time and refuses nothing.
        chosen = re.sub(r"^(?:lieber|rather)\b|\b(?:instead|stattdessen)\b", " ", plain)
        return not declines(text) and not holds_back(chosen, saving=True)
    return confirms(text, "remind")


_STOP = re.compile(
    r"\b(?:cancel|stopp?(?:e|en)?|delete|remove|abbrechen|brich|lösch(?:e|en)?|beende(?:n)?|aus|ab|weg|off|kill|end)\b"
)
_ASKS_ABOUT = re.compile(
    r"\b(?:wie|how|erklär\w*|explain|sag mir|mir sagen|tell me|myself|selbst|selber"
    r"|ich (?:kann|könnte)|i (?:can|could)|why|warum|wieso|should i|soll ich)\b"
)
_TIMER_NOT_NEEDED = re.compile(
    r"(?:ich brauche? (?:den|meinen|diesen) \w*timer nicht mehr"
    r"|i (?:don't|do not) need (?:the|my|that) (?:\w+ )?timer any ?more)"
)


def asks_to_cancel_timer(text: str, *, choosing: bool, everything: bool) -> bool:
    """A request names the timer and what to do, or answers the question of which to stop."""
    plain = re.sub(r"\b(?:hey|pebbo|please|bitte)\b", " ", _plain(text)).strip(" ,.!")
    if _ASKS_ABOUT.search(plain):
        return False
    if re.match(r"(?:can you|could you|would you|kannst du|könntest du|würdest du)\b", plain):
        plain = plain.removesuffix("?")
    if everything and not re.search(r"\b(?:alle|all|beide|both)\b", plain):
        return False
    if not everything and _TIMER_NOT_NEEDED.fullmatch(plain):
        return True
    plain = re.sub(r"\b(?:only|nur) (?=the |den )", "", plain)
    if holds_back(_STOP.sub(" ", plain), saving=True):
        return False
    for part in _CLAUSE_END.split(plain):
        if _STOP.search(part) and re.search(r"\b\w*timers?\b|\b(?:ihn|it|that)\s*$", _STOP.sub(" ", part)):
            return True
    if not choosing or _STOP.search(plain):
        return False
    return bool(
        re.search(
            r"\b(?:alle|all|beide|both|erst\w*|zweit\w*|dritt\w*|letzt\w*|kürzer\w*|länger\w*|kürzest\w*|längst\w*"
            r"|first|second|third|last|shorter|longer|shortest|longest|minutes?|minuten?|seconds?|sekunden?|hours?|stunden?)\b",
            plain,
        )
    )
