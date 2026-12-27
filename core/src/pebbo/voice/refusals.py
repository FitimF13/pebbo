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

_APOSTROPHES = re.compile(r"[’‘`´]")
_CLAUSE_END = re.compile(r"[.,;:!?…\n]+|\s[-–—]+\s|\b(?:aber|but|und|and|sondern|weil|denn|because)\b")
_NOT_A_WORD = re.compile(r"[^\w' ]+")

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
# What only Pebbo's tools make. "I don't like dogs" and "I don't need milk" say something else.
_THING = (
    r"(?:erinnerung(?:en)?|timer|wecker|termine?|routinen?|licht|musik|liste|notiz(?:en)?"
    r"|reminders?|alarms?|appointments?|routines?|lights?|music|list|notes?)"
)
_LATER = r"(?:(?:ein )?andermal|ein anderes mal|später|later|morgen vielleicht|(?:another|some other) time)"
_NO = (
    r"nein|nee|nö|ne|nicht|no|nope|nah|nay|not|never|nie|niemals|keinesfalls|keineswegs|never ?mind"
    rf"|{_LATER}"
    r"|(?:auf|in) keinen fall|unter keinen umständen|kein (?:bedarf|interesse)|nicht (?:nötig|notwendig)"
    rf"|(?:{_IT} )?(?:ist|wäre|muss|braucht'?s?) (?:{_IT} )?nicht(?: (?:nötig|notwendig|sein))?"
    rf"|(?:{_IT} )?(?:will|möchte|mag|brauche?|wollte) ich (?:{_IT} )?nicht"
    rf"|ich (?:will|möchte|mag|brauche?|wollte) (?:{_IT} )?nicht"
    rf"|ich (?:will|möchte|brauche?) keine?n? {_THING}"
    rf"|lass(?:e|en)?(?: (?:{_IT}|wir|gut|sein|bleiben|stecken))*"
    r"|no (?:need|way)|under no circumstances|not (?:necessary|needed|interested|at all|for me)"
    r"|(?:that|it)(?:'s| is| won't be) (?:not )?(?:necessary|needed)"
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
    for clause in _CLAUSE_END.split(_plain(text)):
        words = _POLITE.sub(" ", _NOT_A_WORD.sub(" ", clause)).split()
        said.append(" ".join(word for word in words if word not in _FILLERS))
    return [clause for clause in said if clause]


def declines(text: str, *, to_forget: bool = False) -> bool:
    """Whether a sentence only says no: "No, thanks", "Yeah no", "Sure, but not now", "Mach das nicht".

    With ``to_forget``, "Don't remember that" and "Forget it" are no refusal, because they ask for just that.
    """
    refusal = _REFUSAL if to_forget else _REFUSAL_OR_NOT_KEPT
    clauses = _clauses(text)
    refused = [clause for clause in clauses if refusal.fullmatch(clause)]
    return bool(refused) and all(c in refused or _OWN_REASON.fullmatch(c) for c in clauses)


def declines_outright(text: str) -> bool:
    """Whether a sentence that :func:`declines` leaves nothing open: no yes in it, and no "not yet"."""
    words = set(re.findall(r"[\w']+", _POLITE.sub(" ", _plain(text))))
    later = re.search(rf"\b{_LATER}\b", _plain(text))
    return declines(text) and not later and words.isdisjoint(_YES | _NOT_YET)


# These hold a "no" and mean a yes, or say why something can go.
_STILL_A_YES = re.compile(
    r"\b(?:kein problem|no (?:problem|worries|objections?|doubt|changes?)|keine (?:sorge|einwände|frage"
    r"|änderung(?:en)?)|warum (?:auch )?nicht|wieso nicht|why not|nichts (?:dagegen|einzuwenden)"
    r"|nicht schlecht|not bad|don't worry|wouldn't mind|don't mind|nothing against(?: it| that)?"
    r"|(?:aber|but) (?:ja|gern|gerne|klar|sicher|natürlich|yes|sure|of course|certainly)"
    r"|(?:brauche?|will|möchte|benutze?|nutze?) (?:ich )?(?:\w+ ){0,2}nicht mehr"
    r"|(?:don't|do not|no longer) (?:need|want|use) (?:\w+ ){0,3}?any ?more|no longer (?:need|want|use))\b"
)
_DOUBT = re.compile(
    r"\b(?:nicht|nichts|nein|nee|nö|ne|kein\w*|nie|niemals|no|nope|nah|not|never|nothing|none|without|ohne"
    r"|cannot|später|later|andermal|other time|another time"
    r"|warte?|wait|moment|stopp?|halt|hold on|aber|but|ausser|außer|except|unless"
    r"|falls|if|wenn|only|nur|erst|vielleicht|maybe|perhaps|lieber|rather|instead|stattdessen|sondern"
    r"|abbrechen|cancel|yet)\b|n't\b"
)


def holds_back(text: str) -> bool:
    """Whether a yes comes with any no, doubt or condition: "Yeah no", "Sure, but not now", "Ja, ausser
    am Montag". A yes like that saves nothing for good."""
    return _DOUBT.search(_STILL_A_YES.sub(" ", _plain(text))) is not None
