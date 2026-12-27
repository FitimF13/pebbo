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
from functools import partial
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
    rf"(?:yes|ja)[, ]+(?:(?:delete|forget|lösch(?:e)?|vergiss) {_IT}[, ]+)?{_NO_LONGER}"
    r"(?:[,. ]+(?:danke|thanks|thank you|pebbo|bitte|please))*[.! ]*"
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
    plain = _APOSTROPHES.sub("'", text).lower().replace("dont ", "don't ").replace("weiß", "weiss")
    plain = re.sub(r"\b(mach|tu|lösch|speicher|vergiss|brich|stopp)'?s\b", r"\1 es", plain)
    return re.sub(r"\b([ap])\.\s?m\b\.?", r"\1m", plain)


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
    r"|as long as|provided|solange|sofern|vorausgesetzt|when|once|until|sobald|let me think|überleg\w*"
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
    r"^(?:mache?(?: (?:das|es|mal|nur|so|ruhig))*$|tu (?:das|es)$|ich stimme zu|i agree"
    r"|na klar|selbstverständlich|logisch|korrekt"
    r"|go ahead|do (?:it|that)|sounds good|of course|passt|einverstanden|stimmt|natürlich"
    r"|unbedingt|absolutely|definitely|certainly|exactly|right|in ordnung|richtig|alles klar|das passt"
    r"|so ist es gut|sicher|looks good|that's right|correct|fine|that works|go for it|great|das wäre super"
    r"|that would be great|(?:auf|in) (?:jeden fall|alle fälle)|for sure|please do|du darfst|you (?:may|can)"
    r"|(?:that's|that is|it's|it is) (?:needed|necessary)|das ist (?:nötig|notwendig))\b"
)
# What may stand beside a yes without saying anything else. Any other word could be a wish, a
# condition or a new subject, so then Pebbo asks once more.
_BESIDE_A_YES = _YES | _words(
    "danke dankeschön merci bitte please pebbo hey ach oh ah na naja also well doch mal einfach dann halt "
    "eben ganz so just then really actually wirklich eigentlich natürlich sicher absolutely definitely "
    "certainly unbedingt course ahead thanks thank you much a lot vielen dank das es die den dem sie ihn "
    "you der it that this them the is ist wäre would be i ich du wir we i'm am bin that's it's agree stimme "
    "zu mach mache machen macht tu tun do does go for works work sounds klingt looks sieht good great "
    "fine nice nett toll one right correct richtig passt stimmt alles in ordnung einverstanden sure "
    "needed necessary nötig notwendig exactly und and darfst kannst may can will möchte want like los as "
    "by all means genauso of to me finde gefällt mir korrekt selbstverständlich logisch"
)
# "Okay, is that right" and "Okay, was ist das" ask something, also without a question mark.
_ASKS_BACK = re.compile(
    r"\b(?:am i|bin ich|(?:is|ist|was|are|sind|wäre|would) (?:it|that|this|das|es|sie|er|the|die|der)"
    r"|(?:do|did|can|may|could|should|kann|könnte|darf|soll|sollte) (?:i|ich|we|wir)"
    r"|(?:do|did|will|would|can|could|are|were) (?:you|pebbo)"
    # "Ja, darfst du" and "Ja, kannst du machen" agree, "Okay, darfst du das löschen" asks.
    r"|(?:darfst|kannst|sollst|musst|machst) du (?:es|das|sie|ihn|die|den|mir|mich|wirklich|eigentlich)"
    r"|(?:hast|bist|wirst|willst|könntest|würdest|meinst|möchtest) du"
    r"|(?:does|did|will|has|can|could|wird|hat|geht|kann|darf|soll|muss|könnte)"
    r" (?:it|that|this|the|my|das|es|sie|die|der|den|er|ihn|dieser?|meine?|deine?)"
    # "So passt das" agrees, "Passt das so" asks.
    r"|(?<!\bso )(?:stimmt|passt|klingt|gefällt|klappt|reicht|gilt|bleibt) (?:das|es|sie|er|die|dir)"
    r"|(?:lösche?|speichere?|vergesse?|gebe?) ich|mache? ich (?:das|es|damit|sie)|what|was|wie|how)\b"
)
_BEFORE_RIGHT = _YES | _words(
    "that's it's is ist all so ganz sounds looks quite exactly absolutely just finde klingt völlig"
)
_MEANS_YES = re.compile(
    r"\b(?:what i want|was ich (?:will|möchte|wollte)|auf (?:jeden fall|alle fälle)|in jedem fall"
    r"|so ist (?:es|das)|wie (?:besprochen|gesagt|vorgelesen|vorgeschlagen|du (?:es )?(?:sagst|gesagt hast))"
    r"|as (?:discussed|you said|planned|suggested))\b"
)
_ACTION_WORDS = {
    "save": _words(
        "save saved approve approved speicher speichere speichern gespeichert freigeben gib frei routine"
    ),
    "delete": _words(
        "delete remove lösch lösche löschen weg damit kann cancel brich ab abbrechen routine für immer "
        "forever endgültig"
    ),
    "forget": _words(
        "forget delete remove vergiss vergessen lösch lösche löschen weg damit kann eintrag "
        "entry gedächtnis memory für immer forever endgültig"
    ),
    "remind": _words("remind me about erinnere erinner mich daran dran to of let know sag gib mir bescheid"),
}
_ORDERS = {
    "save": _words("save approve speicher speichere speichern freigeben gib"),
    "delete": _words("delete remove lösch lösche löschen weg"),
    "forget": _words("forget delete remove vergiss vergessen lösch lösche löschen weg"),
}
_TIMES = _words(
    "heute today tonight morgen tomorrow übermorgen früh morgens morning mittag mittags noon midday "
    "nachmittag nachmittags afternoon abend abends evening nacht nachts night mitternacht midnight "
    "montag dienstag mittwoch donnerstag freitag samstag sonntag wochenende monday tuesday wednesday "
    "thursday friday saturday sunday weekend minute minuten minutes stunde stunden hour hours "
    "tag tagen day days woche wochen week weeks bald soon halb half viertel quarter"
)
_BESIDE_A_TIME = _YES | _words(
    "bitte please pebbo danke thanks dann then doch mal also well oh ach einfach just gleich wäre would "
    "be passt super fine works das that it es for für um at uhr am pm o'clock in on an im vor nach past "
    "to einer einem eine ein an a next nächste nächsten nächster this diesen dieser lieber rather instead "
    "stattdessen besser better gegen around about"
)
_CANCEL_ROUTINE = re.compile(r"cancel (?:it|the routine)|brich (?:sie|die routine) ab")


_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50} | {
    "zwanzig": 20,
    "dreissig": 30,
    "vierzig": 40,
    "fünfzig": 50,
}


_MORE_NUMBERS = _TENS | {
    word: number
    for number, both in enumerate(
        [
            "thirteen dreizehn",
            "fourteen vierzehn",
            "fifteen fünfzehn",
            "sixteen sechzehn",
            "seventeen siebzehn",
            "eighteen achtzehn",
            "nineteen neunzehn",
        ],
        13,
    )
    for word in both.split()
}


def spoken_number(word: str) -> int | None:
    from pebbo.routines.wording import number_word

    word = word.replace("ß", "ss")
    if word in _MORE_NUMBERS:
        return _MORE_NUMBERS[word]
    if compound := re.fullmatch(rf"(\w+)und({'|'.join(_TENS)})", word):
        ones = spoken_number(compound[1])
        return None if ones is None else ones + _TENS[compound[2]]
    number = str(number_word(word))
    return int(number) if number.isdecimal() else None


def confirms(text: str, action: Literal["save", "delete", "forget", "remind"], asked: str = "") -> bool:
    """A model's yes needs a clear yes, no objection, and nothing beside it that says something else.

    The person may repeat what Pebbo ``asked``. A sentence with any other content is no yes, however
    it is worded: "Okay, I want to keep it", "Right now I want a joke", "Delete the timer".
    """
    plain = _plain(text)
    words = _NOT_A_WORD.sub(" ", _FILLER_SOUND.sub(" ", plain)).split()
    answer = " ".join(w for w in words if w not in {"pebbo", "please", "bitte"})
    first, _, rest = answer.partition(" ")
    request = rest if first in _YES else answer
    if (
        action == "delete"
        and "?" not in plain
        and (_CANCEL_ROUTINE.fullmatch(request) or (first in ("ja", "yes") and rest == "abbrechen"))
    ):
        return True
    if not words or holds_back(text, saving=action in ("save", "remind")):
        return False
    if action in ("delete", "forget") and _DELETE_WITH_REASON.fullmatch(plain):
        return True
    if action == "forget" and answer in ("vergiss es", "forget it"):
        return True
    # "No changes" agrees to what is saved, not to what goes away.
    if action in ("delete", "forget") and re.search(r"änderung|change|\b(?:keep|behalt|bleib|stay)", plain):
        return False
    timed = action == "remind" and names_a_time(plain)
    own = _ACTION_WORDS[action]
    if not (
        timed
        or first in _YES
        or _AGREE.match(answer)
        or (_STILL_A_YES.fullmatch(answer) and not re.search(r"sorge|worr|schlecht|bad", answer))
        or words == ["please", "do"]
        or (action != "remind" and first in _ORDERS[action])
    ):
        return False
    repeated = set(re.findall(r"[^\W\d][\w']*", _plain(asked)))
    known = _BESIDE_A_YES | own | repeated | {"um", "uhr", "at", "am", "pm", "o'clock"}
    rest = plain
    if action != "remind":
        rest = plain = _in_digits(plain)
        # Read times first: "um" is a filler sound too, and "one" or "ein" stand beside many a yes.
        for said, hour, minute, half in _clock_times(plain):
            if not _read_out(hour, minute, half, asked):
                return False
            rest = rest.replace(said, " ", 1)
    rest = _MEANS_YES.sub(" ", _STILL_A_YES.sub(" ", _FILLER_SOUND.sub(" ", rest)))
    beside = _NOT_A_WORD.sub(" ", rest).split()
    # "You can delete it, right" asks, "That's right" does not.
    told = [w for w in answer.split() if w not in {"danke", "thanks", "hey"}] or words
    seeks_a_yes = (
        len(told) > 1
        and told[-1] in ("right", "correct", "richtig", "korrekt")
        and told[-2] not in _BEFORE_RIGHT
    ) or (told[0] in ("you", "du") and told[-1] in _YES)
    # "Ja, und" has more to come.
    unfinished = any(
        word in ("und", "and") for word in (*beside[-1:], *[w for w in beside if w not in _YES][:1])
    )
    # "Gib sie frei" approves, "Gib mir die Routine" does not.
    if "gib" in words and not {"frei", "bescheid"} & set(words):
        return False
    if unfinished or seeks_a_yes or _ASKS_BACK.search(" ".join(rest.split())):
        return False
    if action == "remind":
        if any(word in _TIMES or spoken_number(word) is not None for word in beside if word != "one"):
            return names_a_time(plain)
        return all(word in known for word in beside)
    numbers = [n for word in beside if word not in known and (n := spoken_number(word)) is not None]
    # Another time than the one Pebbo read out is a change and no yes.
    return all(word in known or spoken_number(word) is not None for word in beside) and (
        not numbers or _same_numbers(numbers, asked)
    )


_CLOCK_TIME = re.compile(
    r"(?:\b(?P<at>um|at)\s+)?\b(?P<hour>\d{1,2}|[^\W\d]+)(?:[:.](?P<minute>\d{2}))?"
    r"(?:\s*(?P<clock>uhr|o'clock)\b)?(?:\s+(?P<spoken>\d{2}|[^\W\d]+)\b)?(?:\s*(?P<half>[ap])\.?m\b\.?)?"
)


_HOUR = r"(?P<hour>\d{1,2}|[^\W\d]+)(?: uhr| o'clock)?(?: ?(?P<half>[ap])m)?"
_PARTS_OF_AN_HOUR = (
    (re.compile(rf"\b(?:half(?: past)? {_HOUR})\b"), 0, 30),
    (re.compile(rf"\b(?:halb {_HOUR})\b"), -1, 30),
    (re.compile(rf"\b(?:(?:a )?quarter past|viertel nach) {_HOUR}\b"), 0, 15),
    (re.compile(rf"\b(?:(?:a )?quarter to|viertel vor|drei ?viertel) {_HOUR}\b"), -1, 45),
)
_MINUTES_BESIDE = re.compile(
    r"\b(?P<minutes>\d{1,2}|[^\W\d]+)(?: minutes?| minuten?)? (?P<side>past|to|nach|vor)"
    rf" {_HOUR}\b"
)
_TENS_AND_ONE = re.compile(
    r"\b(twenty|thirty|forty|fifty)[ -](one|two|three|four|five|six|seven|eight|nine)\b"
)
_OH_MINUTES = re.compile(r"(?<=\w) (?:oh|o|null|zero) (one|two|three|four|five|six|seven|eight|nine)\b")


def _in_digits(text: str) -> str:
    """The sentence with times of several words as one: "half past seven" and "halb acht" as "um 7:30"."""
    text = _TENS_AND_ONE.sub(lambda m: str(_TENS[m[1]] + (spoken_number(m[2]) or 0)), text)
    text = _OH_MINUTES.sub(lambda m: f" 0{spoken_number(m[1])}", text)

    def clock(match: re.Match[str], shift: int, minute: int) -> str:
        hour = spoken_number(match["hour"])
        if hour is None or not 0 <= hour <= 24:
            return match[0]
        half = match["half"] or ""
        if half and shift and hour == 12:
            # "A quarter to twelve pm" is before noon.
            half = "a" if half == "p" else "p"
        end = f" {half}m" if half else ""
        return f"um {(hour + shift) % 24 or (12 if hour == 1 else 0)}:{minute:02d}{end}"

    def beside(match: re.Match[str]) -> str:
        minutes = spoken_number(match["minutes"])
        if minutes is None or not 0 < minutes < 60:
            return match[0]
        later = match["side"] in ("past", "nach")
        return clock(match, 0 if later else -1, minutes if later else 60 - minutes)

    for pattern, shift, minute in _PARTS_OF_AN_HOUR:
        text = pattern.sub(partial(clock, shift=shift, minute=minute), text)
    return re.sub(r"\b(?:um|at) um ", "um ", _MINUTES_BESIDE.sub(beside, text))


def _clock_times(text: str) -> list[tuple[str, int, int, str]]:
    """What the sentence says as a time of day: the words, the hour, the minute and am or pm."""
    found, start = [], 0
    while match := _CLOCK_TIME.search(text, start):
        hour, spoken = spoken_number(match["hour"]), match["spoken"]
        half = match["half"] or ""
        minute = spoken_number(spoken) if spoken else None
        if not half and (short := re.fullmatch(r"([ap])m", spoken or "")):
            half, minute = short[1], None
        end = match.end()
        if spoken and minute is None and not (half and match["half"] is None):
            # The next word belongs to the rest of the sentence.
            end, half = match.start("spoken"), ""
        if hour is not None and (match["at"] or match["minute"] or match["clock"] or half):
            minutes = int(match["minute"]) if match["minute"] else minute or 0
            found.append((text[match.start() : end], hour, minutes, half))
            start = end
        else:
            start = match.end("hour")
    return found


def _read_out(hour: int, minute: int, half: str, asked: str) -> bool:
    """Whether Pebbo read out exactly this time. Without am or pm, four may also be sixteen.

    A time in a name or in what Pebbo is to say is not when something happens.
    """
    unquoted = re.sub(r"«[^»]*»", " ", asked)
    times = {(int(h), int(m)) for h, m in re.findall(r"\b(\d{1,2}):(\d{2})\b", unquoted)}
    if half:
        return (hour % 12 + (12 if half == "p" else 0), minute) in times
    return (hour, minute) in times or (0 < hour <= 12 and ((hour + 12) % 24, minute) in times)


def _same_numbers(numbers: list[int], asked: str) -> bool:
    """Whether numbers beside a yes, such as "seven thirty", are the time or the numbers Pebbo read out."""
    others = {int(digits) for digits in re.findall(r"(?<![:\d])\d+(?![:\d])", asked)}
    if all(number in others for number in numbers):
        return True
    return len(numbers) <= 2 and _read_out(numbers[0], numbers[1] if len(numbers) == 2 else 0, "", asked)


def names_a_time(text: str) -> bool:
    """Whether an answer is a time and nothing else: "Morgen um sieben", "In five minutes, please"."""
    words = re.findall(r"\d{1,2}(?::\d{2})?|[^\W\d][\w']*", _FILLER_SOUND.sub(" ", _plain(text)))
    if re.match(r"\s*(?:um|at) ", _plain(text)):
        words = words if words[:1] in (["um"], ["at"]) else ["um", *words]
    named = [w for w in words if w in _TIMES or w[0].isdigit() or spoken_number(w) is not None]
    return bool(named) and all(w in named or w in _BESIDE_A_TIME for w in words)


_DISCARD = re.compile(
    r"(?:(?:please|bitte) )?(?:discard|cancel|delete|drop|verwirf|verwerfen|abbrechen|brich|lösch(?:e|en)?"
    r"|weg damit)(?: (?:it|that|this|them|das|es|sie|ihn|the|den|die|draft|entwurf|routine|wieder|ab|please"
    r"|bitte))*"
)


def asks_to_discard(text: str) -> bool:
    """A draft stays open through doubts, questions and requests about something else."""
    if declines_outright(text):
        return True
    plain = _plain(text)
    return "?" not in plain and bool(_DISCARD.fullmatch(" ".join(_NOT_A_WORD.sub(" ", plain).split())))


_OFFERS = re.compile(
    r"\b(?:erinner\w*|remind\w*|let you know|tell you|wake you|bescheid|meld\w*|weck\w*)\b", re.IGNORECASE
)
_ASKS_WHICH = re.compile(r"\b(?:wann|woran|was|wie viel|when|what)\b", re.IGNORECASE)
_ASKS_WHETHER = re.compile(
    r"\b(?:soll|sollte|shall|should|darf|can|may|möchtest|willst|magst|want|do you|would)\b", re.I
)
_REMINDER_REQUEST = re.compile(
    r"^(?:(?:no|nein|please|bitte|pebbo|ja|yes|okay|ok)[, ]+)*(?:remind me|erinnere? mich"
    r"|(?:set|add|make) (?:me )?(?:a )?reminder|(?:stelle?|mache?|lege?) .*erinnerung"
    r"|sag mir .*bescheid|let me know)\b"
)
_POLITE_REQUEST = re.compile(
    r"^(?:(?:no|nein|please|bitte|pebbo)[, ]+)*(?:can|could|would|will|kannst|könntest|würdest) (?:you|du)"
    r" (?:please |bitte )?(?=(?:remind me|(?:set|add|make) (?:me )?(?:a )?reminder|let me know)\b"
    r"|mich .*erinnern\b|(?:mir )?.*erinnerung \w+\b|mir .*bescheid \w+\b)"
)


def accepts_reminder(previous: str, text: str) -> bool:
    """An offer of Pebbo's needs a yes, a time or a request. An answer to "When?" stands for itself."""
    # The point of "12. Mai" ends no sentence.
    said = re.sub(r"\b([ap])\.\s?m\.", r"\1m", previous)
    asked = [re.split(r"(?<!\d)[.!]\s+(?=[^\Wa-zäöü])", part)[-1] for part in said.split("?")[:-1]]
    question = next((part for part in asked if _OFFERS.search(part)), None)
    if question is None:
        return True
    plain = _plain(text)
    asked_politely = _POLITE_REQUEST.match(plain)
    if asked_politely or _REMINDER_REQUEST.match(plain):
        if re.search(
            r"\bremind me(?: again| once more| please)*,? (?:what|how|why|whether|where|when|which|who)\b"
            r"|\b(?:erinnere? mich|erinnern)(?: daran| noch ?mals?| bitte)*,?"
            r" (?:was|wie|warum|ob|wo|wann|welche\w*|wer)\b",
            plain,
        ):
            # "Can you remind me how to use the oven?" asks Pebbo something.
            return False
        if asked_politely:
            plain = plain[asked_politely.end() :].strip().removesuffix("?")
        # A new request may replace a time that Pebbo offered.
        plain = re.sub(r"^(?:no|nein)[, ]+|\b(?:instead|lieber|stattdessen|later|später)\b", " ", plain)
        return not holds_back(plain, saving=True)
    which, whether, offer = (
        _ASKS_WHICH.search(question),
        _ASKS_WHETHER.search(question),
        _OFFERS.search(question),
    )
    # "When shall I remind you?" asks for a detail, "Want me to remind you what to bring?" offers.
    if which and offer and which.start() < offer.start() and (not whether or which.start() < whether.start()):
        # "Lieber morgen" names a time and refuses nothing.
        chosen = re.sub(r"^(?:lieber|rather)\b|\b(?:instead|stattdessen)\b", " ", plain)
        return not declines(text) and not holds_back(chosen, saving=True)
    chosen = re.sub(r"^(?:lieber|rather)\b|\b(?:instead|stattdessen)\b", " ", plain)
    return confirms(chosen, "remind", question)


# "Aus", "ab" and "off" stop something only at the end of an order: "ab jetzt" and "goes off in five" do not.
_STOP = re.compile(
    r"\b(?:cancel|stopp?(?:e|en)?|delete|remove|abbrechen|brich|lösch(?:e|en)?|beende(?:n)?|kill"
    r"|clear|dismiss|(?:aus|ab)(?:machen|schalten|stellen)"
    r"|end(?= (?:the|my|this|that|all|both|it)\b)|(?:turn|switch|shut) off|weg mit"
    r"|schalte?(?= [^.,;!?]* ab\b)|(?:aus|weg)(?= jetzt\b)"
    r"|(?:aus|ab|weg|off)(?=(?: (?:bitte|wieder|mal|danke|please|thanks|for me|now|too|as well|auch))*"
    r"\s*(?:[^\w\s]|$)))\b"
)
_ASKS_ABOUT = re.compile(
    r"\b(?:wie|how|erklär\w*|explain|sag mir|mir sagen|tell me|myself|selbst|selber"
    r"|ich (?:kann|könnte)|i (?:can|could)|why|warum|wieso|should i|soll ich|whether|ob|check|prüf\w*"
    r"|schau\w*|went|gegangen|timer (?:is|was|ist|war) (?:already |schon )?(?:off|aus|weg|over|vorbei))\b"
    # What is to happen later is no order for now: "Remind me at noon to stop the timer".
    r"|\b(?:remind\w*|erinner\w*|wake|weck\w*|before|bevor|tomorrow|morgen|noon|midnight|mittags?"
    r"|mitternacht|from now|zu (?:stoppen|löschen|beenden)"
    r"|in (?:\w+[ -]){1,3}(?:minutes?|minuten?|seconds?|sekunden?|hours?|stunden?)"
    r"|(?:at|um) (?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|eins?|zwei|drei|vier"
    r"|fünf|sechs|sieben|acht|neun|zehn|elf|zwölf))\b"
    r"|^(?:did|does|do you|has|have|is|was|are|when|which|where|hast|hat|ist|sind|läuft|geht|wurde|war|wann"
    r"|wo"
    # A timer that starts, runs or ends by itself is not to be stopped.
    r"|(?:set|start|add|make) (?:me )?(?:a|an|another|one)\b"
    r"|(?:stelle?|mache?|starte?) (?:mir )?(?:noch )?(?:ein|einen)\b"
    r"|(?:\w+ ){0,3}\w*timers? (?:läuft|laufen|lief|geht|goes|go|will|ends|endet)\b"
    r"|can i|could i|may i|shall|will(?! you)|kann|könnte|darf|dürfte)\b"
)
_TIMER_NOT_NEEDED = re.compile(
    r"(?:ich brauche? (?:den|meinen|diesen) \w*timer nicht mehr"
    r"|(?:den|meinen|diesen) \w*timer brauche? ich nicht mehr"
    r"|i (?:don't|do not) need (?:the|my|that) (?:\w+ )?timer any ?more)"
)


_PICKS = re.compile(
    r"alle|all|beiden?|both|(?:erst|zweit|dritt|letzt|kürzer|länger|kürzest|längst|kurz|lang|mittler)e[nrsm]?|middle"
    r"|first|second|third|last|short|long|shorter|longer|shortest|longest|minutes?|minuten?|seconds?|sekunden?"
    r"|hours?|\w*stunden?"
)
_BESIDE_A_CHOICE = _YES | _words(
    "den die das der dem the one ones timer timers mit über von for with of them and und nur only just dann "
    "then doch mal also well danke thanks half halbe halben quarter a an ein eine einen einer "
    "ich i mean meine nehme nimm take ähm äh hm uh number nummer too auch as noch now jetzt sofort gleich "
    "instead stattdessen lieber please bitte pebbo"
)
# What belongs to a word such as "off" or "ab": "Turn the first one off", "Kannst du den zweiten abbrechen".
_BESIDE_A_STOP = _BESIDE_A_CHOICE | _words(
    "turn switch shut mach mache schalt schalte stell stelle can could would will you kannst könntest du "
    "i want to ich möchte bitte please pebbo"
)


def picks_all(text: str) -> bool:
    """Whether an answer to "Which timer?" is nothing but "All of them" or "Beide, bitte"."""
    words = _NOT_A_WORD.sub(" ", _plain(text)).split()
    if any(re.fullmatch(r"erste[nr]?|letzte[nr]?|first|last", w) for w in words):
        # "Die ersten beiden" can be fewer than all.
        return False
    return any(w in ("alle", "all", "beide", "beiden", "both") for w in words) and all(
        _PICKS.fullmatch(w)
        or w in _BESIDE_A_CHOICE
        or w in ("pebbo", "please", "bitte")
        or spoken_number(w) is not None
        for w in words
    )


_ALL_OF_THEM = re.compile(
    r"\b(?:all|alle|both|beide|(?<!ersten )(?<!letzten )beiden|every|jeden|sämtliche)"
    r"(?: (?:of|the|my|our|these|those|die|meine|unsere"
    r"|running|active|laufenden|aktiven|two|three|four|five|zwei|drei|vier|fünf|\d))* \w*timers?\b"
    r"|\b\w*timer (?:alle|beide)\b|\b(?:all|both) of (?:them|these|those)\b"
    r"|\b(?:them|sie) (?:all|alle|both|beide)\b|^\s*die beiden\s*$|^\s*(?:all|alle|both|beide|alle beide)\s*$"
)


_STARTS_TALKING = re.compile(
    r"^(?:(?:okay|ok|yes|yeah|ja|no|nein|so|well|also|and|und|now|hm+|oh|ah|na|danke"
    r"|thanks|thank you)\b[,.! ]+)+"
)


def cancels_all(text: str, *, choosing: bool) -> bool:
    """Whether the words that stop something say "all": "Show all timers and stop this one" does not."""
    return (choosing and picks_all(text)) or any(
        _STOP.search(part) and _ALL_OF_THEM.search(" ".join(_STOP.sub(" ", part).split()))
        for part in _CLAUSE_END.split(re.sub(r"\b(?:pebbo|please|bitte)\b,?", " ", _plain(text)))
    )


def _only_a_choice(text: str) -> bool:
    """Whether a text says nothing but which timer: "Den ersten", "Turn the first one off"."""
    words = _NOT_A_WORD.sub(" ", _STOP.sub(" ", text)).split()
    beside = _BESIDE_A_STOP if _STOP.search(text) else _BESIDE_A_CHOICE
    picked = [w for w in words if _PICKS.fullmatch(w) or (w not in beside and spoken_number(w) is not None)]
    return bool(picked) and all(w in picked or w in beside for w in words)


def _names_a_timer(text: str) -> bool:
    """Whether a part is only a timer with what belongs to it: "the ten-minute timer I just set"."""
    words = " ".join(re.sub(r"\b(?:please|bitte|pebbo)\b", " ", _NOT_A_WORD.sub(" ", text)).split())
    return bool(
        re.match(rf"(?:(?:also|auch|then|dann) )*{_WHICH_TIMERS} ", words) and _STOPS_A_TIMER.fullmatch(words)
    )


_LEFT_ALONE = re.compile(
    r"\s*(?:(?:then|dann|just|only|nur|doch) )*(?:not|nicht)\b(?! (?:just|only|nur|bloss)\b)(?P<a>.+)"
    r"|(?P<b>.+)\b(?:nicht|not)\s*"
    # "Stopp nicht den ersten, sondern den zweiten"
    rf"|\s*(?:(?:then|dann) )?(?P<stop>{_STOP.pattern}) (?:not|nicht)\b(?P<c>.+)"
)


def choice_and_excluded(text: str) -> tuple[str, str]:
    """ "The first one" and "the second one" for "The first one, not the second one"."""
    plain = _plain(text)
    marks = [mark[0].strip() for mark in _CLAUSE_END.finditer(plain)]
    parts = _CLAUSE_END.split(plain)
    kept, excluded, stop, after = [], [], "", 0
    for i, part in enumerate(parts):
        said = _LEFT_ALONE.fullmatch(re.sub(r"\b(?:please|bitte)\b", " ", part).strip())
        rest = (said["a"] or said["b"] or said["c"]) if said else ""
        if not said or not (_only_a_choice(rest) or _names_a_timer(rest)):
            kept.append(i)
            continue
        excluded.append(rest.strip())
        if said["stop"]:
            if not any(mark in ("sondern", "but") for mark in marks[i : i + 2]):
                return text, ""
            stop, after = said["stop"] + " ", i
    if len(kept) == len(parts) or not any(_STOP.search(parts[i]) or _only_a_choice(parts[i]) for i in kept):
        return text, ""
    if stop:
        chosen = next(
            (i for i in kept if i > after and (_only_a_choice(parts[i]) or _names_a_timer(parts[i]))), None
        )
        if chosen is None:
            return text, ""
        parts[chosen] = f" {stop}{parts[chosen].strip()} "
    return _joined(text, parts, kept), " and ".join(excluded)


# What people say around an answer: "I think the first one", "Den ersten brauche ich nicht mehr".
_AROUND_A_CHOICE = re.compile(
    r"\b(?:ich (?:glaube|denke|würde sagen|nehme|hätte gerne?|möchte|will)"
    r"|(?:glaube|denke|würde) ich(?: sagen)?"
    r"|vielleicht|wahrscheinlich|am besten|eher|wenn(?:'s| es) geht|wenn möglich|brauche? ich nicht mehr"
    r"|k(?:ann|önnen) weg|natürlich|na|einfach|halt|ach|oh|hm+|von (?:denen|den beiden)|of (?:them|those)"
    r"|i (?:think|guess)|i(?:'d| would) (?:say|like(?: to)?)|maybe|perhaps|probably|let's(?: go with| take)?"
    r"|would be (?:good|great|fine)|it's|it is|that(?:'s| is| would be)|(?:can|could) go|get rid of"
    r"|if (?:you can|possible)|(?:can|could|would) you|for me)\b"
)


_ALL_EXCEPT = re.compile(
    r"\b(?:all|alle|every|jeden|sämtliche)\b(?P<of>(?: [\w-]+){0,6}?)\s*,?\s*"
    r"\b(?P<mark>except(?: for)?|but|apart from|other than|without|auss?er|außer|bis auf|ohne)\b"
    r"(?P<spared>.+)"
)
_OF_ALL_TIMERS = re.compile(
    r"(?: (?:\w*timers?|ones?|of|them|the|my|our|these|those|that|are|is|die|der|meine|meiner"
    r"|unsere|diese|dieser|running|active|laufen|laufenden|aktiven|off|ab|aus|weg|now|jetzt|abbrechen|stoppen|löschen|beenden"
    r"|two|three|four|five|zwei|drei|vier|fünf|\d))*"
)
# "Alle, den ersten lass laufen" and "Cancel all timers and keep the first one"
_KEPT = re.compile(
    r"\s*(?:(?:then|dann|just|only|nur|doch) )*(?:"
    r"(?:keep|leave|let|lasse?|behalte?) (?P<a>.+?)"
    r"(?: (?:running|run|going|on|alone|an|laufen|weiterlaufen|stehen|in ruhe))?"
    r"|(?P<b>.+?) (?:lasse?|behalte?)(?: (?:laufen|weiterlaufen|stehen|an|in ruhe))?"
    r"|(?P<c>.+?) (?:soll|sollen|darf|dürfen|kann|können|muss|müssen|should|can|may|must|has to|have to)"
    r"(?: noch| still)? (?:laufen|weiterlaufen|bleiben|stay|run|keep running|keep going|continue|go on)"
    r"|(?P<d>.+?) brauche? ich noch|i still need (?P<e>.+)"
    rf"|(?:don't|do not) (?:{_STOP.pattern}) (?P<f>.+))\s*"
)


def is_a_timer(text: str) -> bool:
    return _only_a_choice(text) or _names_a_timer(text)


def _or_as_and(match: re.Match[str]) -> str:
    return re.sub(r"\b(?:or|oder)\b", "and", match[0])


_TIME_WORDS = (
    r"evening|morning|afternoon|night|noon|end|while|bit|moment|future|minutes?|seconds?|hours?|weekend"
    r"|abend|morgen|nachmittag|vormittag|mittag|nacht|früh|ende|weile|zukunft|minuten?|sekunden?|stunden?"
    r"|wochenende|tomorrow|tonight|today|later|soon|später|bald|heute|(?:mon|tues|wednes|thurs|fri|satur|sun)day"
    r"|(?:mon|diens|donners|frei|sams|sonn)tag|mittwoch"
)
# "Alle, weder den ersten noch den letzten": something about a timer that nothing above has read.
_LIMITS = re.compile(
    r"\b(?:(?:not|nicht)\b(?! (?:just|only|nur|bloss)\b)"
    r"|(?:except|auss?er|außer|keep|leave|let|lasse?|behalte?"
    r"|weder|neither|nor|only|nur|need|brauche?|soll|sollen|should|without|ohne|don't)\b)"
)
_A_PLACE = r"(?:first|second|third|last|middle|(?:erst|zweit|dritt|letzt|mittler)e[nrsm]?)"
_ONE_TIMER = re.compile(
    rf"timer\b|\bones?\b|\b{_A_PLACE}\b|\b(?:minutes?|minuten?|seconds?|sekunden?|hours?|stunden?)\b"
    r"|\b(?:the|my|den|der|dem|die|das|meinen?) "
    r"(?:short|long|small|bigg?|kurz|kürz|lang|läng|klein|gross|grösse|groß|größe)(?:e?(?:r|st))?(?:e[nrsm]?)?\b"
)
# "The ten stays", "den mit zehn behalte ich"
_A_NUMBER = re.compile(r"(?:^\s*|\b(?:the|my|den|der|dem|die|das|meinen?|mit|with|über|for) )(?=(\w+)\b)")
_STAYS = re.compile(
    r"\b(?:keep(?:s|ing)?|leave|stays?|remains?|continues?"
    r"|behalte?n?|bleib(?:t|en)?|lass(?:e|en|t)?|weiter\w*)\b"
)
# "Turn on the second light", "remind me in five minutes" and "set a new timer" say nothing about the others.
_ANOTHER_ORDER = re.compile(
    r"\s*(?:(?:then|dann|also|auch|please|bitte) )*(?:"
    r"(?:set|start|make|stelle?|starte?|mache?) (?:me |mir )?(?:a|an|another|one|noch|einen?|neuen?)\b"
    r"(?!.*\b(?:off|aus|ab|not|nicht)\b).*"
    r"|(?:remind|erinnere?|wake|wecke?|tell|sage?|show|zeige?)\b(?!.*timer).*"
    r"|(?:turn|switch|shut|play|open|close|dim|lock|start|mache?|schalte?|spiele?|öffne|schliesse?|dimme?|starte?)\b"
    rf"(?!.*(?:timer|\bones?\b|\b{_A_PLACE}\s*(?:$|\b(?:on|off|an|aus|ab|again|wieder)\b))).*)"
)
_NOT_NEEDED = re.compile(
    r"\b(?:nicht mehr|brauche?n? (?:sie|die|alle|ich|wir)(?: alle)? nicht"
    r"|(?:don't|do not) need|no longer need|any ?more)\b"
)
# "Den für die Nudeln", "the others": a timer that is told apart by something else.
_THAT_ONE = re.compile(
    r"\b(?:den|der|dem|die|das|the) (?:für|von|mit|aus|in|ander\w*|rest|übrig\w*|others?|for|with|from)\b"
    r"|\b(?:others?|anderen?|rest)\b"
)
_STILL = re.compile(
    r"\b(?:noch|still|needed|needs|muss|müssen|must|darf|dürfen|may|wichtig|important|kein\w*|never|nie"
    r"|laufen|läuft|runs?|running|braucht|longer|länger|abgesehen|skip|spare|apart|aside"
    # "They can go" is no exception.
    r"|(?:kann|können|can)(?! (?:you|weg|go|aus|ab|off|alle|all)\b))\b"
)
# "Make an exception for the first one", "schalte den anderen nicht aus"
_NOT_THIS = re.compile(r"\b(?:exceptions?|ausnahmen?|except|auss?er|außer|not|nicht|don't|kein\w*)\b")
# "I have to go" says why.
_ABOUT_ONESELF = re.compile(
    r"\s*(?:denn |weil |because )?"
    r"(?:(?:ich|wir) (?:muss|müssen|soll|sollen|sollte|kann|können|gehe?n?|bin|sind)"
    r"|(?:i|we) (?:must|have to|need to|should|can|am|are))\b"
)
_LEAVES_A_DEVICE = re.compile(
    r"\s*\b(?:keep|leave|lasse?)(?: (?:the|my|all|das|die|den|alle|mein\w*))?(?: [\w-]+)? "
    r"\w*(?:lights?|lamps?|licht(?:er)?|lampen?|music|musik|radio|tv|television|fernseher|heating|heizung"
    r"|fan|doors?|tür(?:en)?|windows?|fenster|blinds|rollläden|rollos?)"
    r"(?: (?:on|off|open|closed|running|playing|alone|an|aus|offen|zu|laufen))?(?: (?:please|bitte))?\s*"
)


def says_all(text: str) -> bool:
    """Whether a part of an answer is nothing but "all of them"."""
    return any(picks_all(part) for part in _CLAUSE_END.split(_plain(text)))


def leaves_some_open(text: str) -> bool:
    """Whether another part beside "all timers" is about one of them, so that it may be left running.

    It does not matter how that is said: "the first one stays", "den ersten behalte ich".
    """
    plain = _plain(text)
    marks = ["", *(mark[0].strip() for mark in _CLAUSE_END.finditer(plain))]
    for mark, part in zip(marks, _CLAUSE_END.split(plain), strict=True):
        if cancels_all(part, choosing=True) or _LEAVES_A_DEVICE.fullmatch(part):
            continue
        # "Mach noch den ersten fertig"
        spares = _NOT_THIS.search(part) or _THAT_ONE.search(part) or _STAYS.search(part)
        spares = spares or re.search(rf"\b{_A_PLACE} (?:fertig|zu ende|finish)", part)
        if _ANOTHER_ORDER.fullmatch(part) and not spares:
            continue
        # "Die Timer nerven" is about all of them.
        part = re.sub(r"\b((?:die|meine|unsere|diese) \w*timer)\b", r"\1s", part)
        if _ONE_TIMER.search(part) or _STAYS.search(part) or _THAT_ONE.search(part):
            return True
        # "Die Nudeln brauche ich noch" names no timer and still means one.
        said = any(word not in _FILLERS for word in _NOT_A_WORD.sub(" ", part).split())
        limited = (
            _LIMITS.search(part)
            or _NOT_THIS.search(part)
            or (_STILL.search(part) and not _ABOUT_ONESELF.match(part))
        )
        if ((mark in ("but", "aber") and said) or limited) and not _NOT_NEEDED.search(part):
            return True
        if any(spoken_number(number[1]) is not None for number in _A_NUMBER.finditer(part)):
            return True
    return False


def all_but(text: str) -> tuple[str, str]:
    """ "Cancel all timers" and "the first one" for "Cancel all timers except the first one".

    What another request leaves out goes: "turn off all the lights except the second one". Without an
    exception the second text is empty.
    """
    rest = " ".join(re.sub(r"\b(?:please|bitte|pebbo)\b", " ", _plain(text)).split())
    # "Except the first or the second"
    rest = re.sub(r"(\b(?:except|auss?er|außer|bis auf|but|apart from)\b.*)", _or_as_and, rest)
    changed, first = False, ""
    for match in reversed([*_ALL_EXCEPT.finditer(rest)]):
        of_timers = _OF_ALL_TIMERS.fullmatch(match["of"]) is not None
        if not of_timers and re.search(r"timers?\b|\b(?:and|und)\b", match["of"]):
            continue  # Not read, so it is left for :func:`leaves_some_open`.
        # The timers or things left out, up to the next request.
        end, spared = 0, ""
        for mark in [*_CLAUSE_END.finditer(match["spared"]), None]:
            part = match["spared"][end : mark.start() if mark else None].strip()
            timer = is_a_timer(part)
            if end and part and (not timer or _STOP.match(part) or (not of_timers and "timer" in part)):
                break
            sure = of_timers and "timer" in match["of"] and match["mark"] not in ("but", "without", "ohne")
            if not end and not timer and not sure:
                break
            spared += f" and {part}" if spared and part else part
            end = mark.end() if mark else len(match["spared"])
        if not spared:
            continue
        # "Stell alle Timer ausser dem ersten ab" ends with the word that stops.
        stop = re.search(r"\b(?:ab|aus|weg|off|abbrechen|stoppen|löschen|beenden)$", spared)
        said = rest[: match.start("mark")].rstrip(" ,") + (f" {stop[0]}" if stop else "")
        more = match["spared"][end:].strip()
        said += f". {more}" if more else ""
        rest, changed = said, True
        if of_timers:
            first = spared
            break
    parts = _CLAUSE_END.split(rest)
    marks = [mark[0].strip() for mark in _CLAUSE_END.finditer(rest)]
    left = [""] * len(parts)
    for i in range(len(parts)):
        # "Keep the first and the last running"
        together = 1
        while i + together < len(parts) and marks[i + together - 1] in ("and", "und"):
            together += 1
        for end in range(i + together, i, -1):
            part = " and ".join(part.strip() for part in parts[i:end])
            found = None if left[i] else _KEPT.fullmatch(part) or _LEFT_ALONE.fullmatch(part)
            names = [name for name in found.groupdict().values() if name] if found else []
            chosen = next(
                (
                    name
                    for name in names
                    if all(is_a_timer(one) and not _STOP.search(one) for one in name.split(" and "))
                ),
                "",
            )
            # "Not the first one, but all of them" leaves none alone.
            instead = any(mark in ("sondern", "but") for mark in marks[end - 1 : end + 1]) and picks_all(
                " ".join(parts[end : end + 2])
            )
            if chosen and not instead and not picks_all(chosen):
                left[i:end] = [chosen, *["-"] * (end - i - 1)]
                break
    if not any(left):
        return (rest if changed else text), first
    kept = [i for i, name in enumerate(left) if not name]
    return _joined(rest, parts, kept), " and ".join(name for name in [first, *left] if name.strip("-"))


_UNSURE = re.compile(r"\b(?:maybe|perhaps|probably|vielleicht|wahrscheinlich|eventuell|might)\b")


def bare_choice(text: str) -> str:
    """An answer without the words around it, or as it is if it says anything else."""
    # "Maybe cancel the second timer" and "The second one?" think aloud.
    unsure = "?" in text or (_STOP.search(_plain(text)) and _UNSURE.search(_plain(text)))
    if unsure and not _ASKED_POLITELY.search(_plain(text)):
        return text
    plain = re.sub(r"\bi (?:don't|do not) need (.+?) any ?more\b", r" \1 ", _plain(text))
    # "The first one, that's all" ends the request and names no more timers.
    plain = re.sub(r"(?<=\w)[,.;]? that(?:'s| is) all\W*$", "", plain)
    bare = " ".join(_AROUND_A_CHOICE.sub(" ", plain).split())
    # A comma can part two timers, so only one at the edge goes.
    bare = bare.strip(" ,.;!?")
    return bare if _only_a_choice(bare) else text


def corrected_choice(text: str) -> str:
    """ "The first, no, the second" as "the second", and every other answer as it is."""
    *before, last = re.split(r"\b(?:nein|no|sondern|but|i mean|ich meine|actually)\b", _plain(text))
    first = re.sub(r"\b(?:not|nicht)\b", " ", " ".join(before))
    # "Don't cancel it, I mean the second one" is no choice of the second.
    choice = _only_a_choice(last) and (not _NOT_A_WORD.sub(" ", first).split() or _only_a_choice(first))
    return last if choice else text


# "… and the second light"
_OF_SOMETHING_ELSE = re.compile(
    r"\s*(?:(?:the|my|our|that|this|den|der|die|das|dem|meine[nrm]?|unsere[nrm]?|diese[nrms]?) )?"
    r"(?:first|second|third|last|(?:erst|zweit|dritt|letzt)e[nrs]?|two|three|zwei|drei|[23])"
    r" (?!one\b|\w*timers?\b|minute|bitte|please|and|und|too|auch|off|aus|ab|two|three|zwei|drei|beiden)"
    r"[a-zäöüß]+(?: (?:off|aus|ab|on|an))?\s*$"
)
_OPENS_A_STOP = r"\b(?:turn|switch|shut|mache?|schalte?|stelle?)\b"


def _joined(text: str, parts: list[str], chosen: list[int]) -> str:
    """These parts as one sentence. A comma stays: "the first, the ten-minute one" may be one timer."""
    marks = [mark[0].strip() for mark in _CLAUSE_END.finditer(_plain(text))]
    said = ""
    for n, i in enumerate(chosen):
        if n:
            said += ", " if chosen[n - 1] == i - 1 and marks[i - 1] == "," else " and "
        said += parts[i]
    return said


def what_stops(text: str) -> str:
    """The part of a request that says which timer stops, without anything else it asks for."""
    parts = _CLAUSE_END.split(_plain(text))
    stops = [i for i, part in enumerate(parts) if _STOP.search(part)]
    named, others, of_timers = [], [], True
    for i, part in enumerate(parts):
        if not _NOT_A_WORD.sub(" ", part).split():
            continue
        # "The lights are still on. Turn them all off" is about the lights.
        if re.search(r"\b(?:them|sie)\b", part) and _STOP.search(part) and not of_timers:
            others.append(i)
            continue
        # "Lights one and two" and "the first and the second light" are no timers either.
        bare = (
            not of_timers and spoken_number(re.sub(r" (?:off|aus|ab|on|an)$", "", part.strip())) is not None
        )
        shares_a_noun = i + 1 < len(parts) and _OF_SOMETHING_ELSE.match(parts[i + 1])
        if bare or (shares_a_noun and not re.search(r"timers?\b|\bones?\s*$", part)):
            others.append(i)
            of_timers = False
            continue
        chosen = is_a_timer(part)
        # "The timers are annoying, cancel them all"
        of_timers = chosen or re.search(r"\btimers?\b", part) is not None
        if chosen:
            named.append(i)
    if not stops:
        return _joined(text, parts, named) or text
    # "Cancel the first timer and switch off the second light" stops only one timer.
    stopping = [i for i in stops if i in named or re.search(r"\b\w*timers?\b", parts[i])]
    if stopping:
        # "Turn the first and the second off" ends with the word that stops.
        first = stopping[0]
        while first > 0 and re.search(r"\b(?:aus|ab|weg|off)\b", parts[first]):
            if re.search(_OPENS_A_STOP, parts[first]) or not _only_a_choice(_STOP.sub(" ", parts[first])):
                break
            first -= 1
            opened = re.sub(_OPENS_A_STOP, " ", parts[first], count=1)
            if not _only_a_choice(opened):
                break
            stopping.insert(0, first)
            if opened != parts[first]:
                break
    else:
        # "The ten-minute timer is annoying, cancel it" points back.
        stopping = [i for i in range(stops[-1]) if re.search(r"\b\w*timers?\b", parts[i])]
    # "Cancel the timer, the first one" adds to it. "The second one, and turn the light off" is an answer.
    meant = sorted({*stopping, *named} - {*others}) or [i for i in stops if i not in others]
    return _joined(text, parts, meant)


# What stands beside "stop", "off" or "ab" in an order, and nothing else. So "remind me at noon to stop the
# timer" or "she said stop the timer" is none, however it is worded.
_BEFORE_IT = (
    r"(?:(?:okay|ok|yes|yeah|ja|no|nein|hey|now|jetzt|then|dann|so|well|also|and|und|oh|ach|just|doch|mal"
    r"|kurz|sofort|gleich|einfach|noch|erst|first|quickly|schnell|actually|eigentlich|endlich|finally|turn|switch|shut|mach|mache|schalt|schalte"
    r"|stell|stelle|can you|could you|would you|will you|you can|you may|you could|kannst du|könntest du"
    r"|würdest du|mir|uns|du kannst|du darfst|i want(?: you)? to"
    r"|i would like(?: you)? to|i'd like(?: you)? to"
    r"|i need(?: you)? to|we can|wir können|can we|können wir|i wanna"
    r"|ich möchte|ich will|ich würde gern|let's|lass uns|let us) )*"
)
_AFTER_IT = (
    r"(?: (?:now|jetzt|wieder|mal|doch|danke|thanks|thank you|sofort|gleich|right away|immediately|again"
    r"|for me|für mich|ab|einfach|kannst du|könntest du|für immer|completely|ganz|running|that's running"
    r"|that is running|der (?:noch |gerade )?läuft|die (?:noch |gerade )?laufen|as well|too|auch|then|dann"
    r"|already|endlich"
    r"|(?:that )?i(?: just)? (?:set|started)))*"
)
_WHICH_TIMERS = (
    r"(?:the|my|our|that|this|those|these|den|der|die|das|meinen|meine|unseren|unsere|diesen|diese|all|alle"
    r"|both|beide|every|jeden|sämtliche|of|other|anderen|andere|only|just|nur)"
)
_STOPS_A_TIMER = re.compile(
    rf"{_BEFORE_IT}(?:(?:{_WHICH_TIMERS} )+(?:\w+ ){{0,4}}|(?:(?!{_WHICH_TIMERS} )\w+ ){{0,2}})\w*timers?"
    r"(?: (?:(?:for|für|mit|über|von|with|of|named|called|namens)(?: \w+){1,4}?"
    # "In the living room" is a place, "in a bit" and "in the evening" are not.
    rf"|(?:(?:in|on) (?:the|my|our)|(?:in|auf) (?:der|dem|meiner|meinem|unserer|unserem)|im)"
    rf"(?! (?:\w+ )?(?:{_TIME_WORDS})\b) \w+(?: \w+)?))?"
    rf"{_AFTER_IT}"
)
_STOPS_THEM = re.compile(
    rf"{_BEFORE_IT}(?:ihn|it|that|them(?: all| both)?|(?:all|both) of them|sie (?:alle|beide)){_AFTER_IT}"
)


_ASKED_POLITELY = re.compile(
    r"\b((?:(?:can|could|would|will) (?:you|we)|(?:kannst|könntest|würdest) du|können wir)\b[^.!?]*)\?"
)


# "In five minutes, stop the timer" is not for now either.
_ONLY_A_TIME = re.compile(
    # "The second" is a place among the timers.
    r"\s*(?!(?:\w+ )*the second\s*$)(?:(?:okay|ok|and|und|then|dann) )*"
    # "Heute um sechs" and "tomorrow at six in the evening" have several parts.
    r"(?:(?:in (?:\w+[ -]){1,3}(?:minutes?|minuten?|seconds?|sekunden?|hours?|stunden?)"
    r"|(?:\w+[ -]){1,3}(?:minutes?|minuten?|seconds?|sekunden?|hours?|stunden?)"
    r" (?:from now|later|ab jetzt|von jetzt an)"
    r"|(?:at|um|after|nach) [\w']+(?: [\w']+){0,2}"
    r"|(?:(?:in|on|this|next|am|im|in der|in the|a|einer?|the"
    r"|heute|today|tomorrow|morgen|diesen|diese|nächste\w*) )*"
    rf"(?:tonight|tomorrow|heute|{_TIME_WORDS}))\s*){{1,4}}"
)


def _is_for_later(text: str) -> bool:
    """Whether a time such as "On Monday" belongs to what stops a timer, and not to another request."""
    if re.search(r"\bas soon as\b", text):
        return True
    # Each part with what stands before it: a comma, "and", or the end of a sentence.
    parts, before, end = [], "", 0
    for mark in [*_CLAUSE_END.finditer(text), None]:
        part = text[end : mark.start() if mark else len(text)]
        words = _NOT_A_WORD.sub(" ", part).split()
        # "Tonight" alone says when, and "today" is also now.
        when = words not in ([], ["today"], ["heute"]) and _ONLY_A_TIME.fullmatch(part)
        if when or any(word not in _FILLERS for word in words):
            parts.append((part, before.strip()))
            before = ""
        if mark:
            before, end = before + mark[0], mark.end()
    for i, (part, _before) in enumerate(parts):
        if not _ONLY_A_TIME.fullmatch(part):
            continue
        # "On Monday and Tuesday" is one time.
        following = next((other for other in parts[i + 1 :] if not _ONLY_A_TIME.fullmatch(other[0])), None)
        if following is None or re.search(r"[.;!?\n]", following[1]):
            return True
        # "Stop the timer, in five minutes, and turn on the light" says when the timer stops.
        then = re.search(r"and|und", following[1]) or re.match(r"\s*(?:then|dann|danach)\b", following[0])
        if i > 0 and _STOP.search(parts[i - 1][0]) and then:
            return True
        # "On Monday, stop the timer", but not "Stop the timer. On Monday, remind me to call".
        if _STOP.search(following[0]):
            return True
    return False


# "Erinnere mich um zwölf, stopp den Timer" and "Add to my list: stop the timer" are for later as well.
_ONLY_QUOTED = re.compile(
    r"(?:\b(?:remind|erinner\w*)\b[^.!?]*[,:](?!\s*(?:and|und)\b)|\w:"
    # "Add milk to my list, then stop the timer" asks for two things.
    r"|\b(?:schreib\w*|notier\w*|write|add|note)\b[^.!?]*[,:](?!\s*(?:and|und|then|dann|danach)\b))"
    rf"\s*(?:\w+ ){{0,6}}{_STOP.pattern}"
)


# "Stop the timer. What time is it?" asks for two things, and the second says nothing about the first.
_ANOTHER_REQUEST = re.compile(
    r"(?:^|[.!?;,]\s*|\s(?:and|und)\s+)(?:(?:and|und|then|dann|please|bitte) )*"
    r"(?:what|how|where|who|wie|was|wo|wer|tell me|show me|sag mir|zeig mir)\b[^.!?]*[.!?]?"
)
_ABOUT_THE_FIRST = re.compile(
    r"\b(?:\w*timers?|it|ihn|you|du|i|ich|if|whether|when|ob|wenn|falls|wann|not|nicht|no|nein)\b"
)


def _without_another_request(text: str) -> str:
    def kept(match: re.Match[str]) -> str:
        # The "it" in "What time is it?" stands for nothing.
        said = re.sub(r"\b(time|day|date|late|cold|warm|hot|weather) is it\b", r"\1", match[0])
        if _ABOUT_THE_FIRST.search(said) or _STOP.search(said):
            return match[0]
        # "Tell me a joke and the second one" holds a choice.
        return ". ".join(["", *filter(_only_a_choice, _CLAUSE_END.split(said)), ""])

    return _ANOTHER_REQUEST.sub(kept, text)


# "Wait, stop the timer" is an order for now, "Wait ten minutes, then stop the timer" is not.
_WAIT_A_MOMENT = re.compile(
    r"^(?:warte?(?: mal| kurz| einen moment)?|wait(?: a (?:minute|second|sec|moment))?"
    r"|moment(?: mal)?|hold on)"
    rf"(?:\s+(?={_STOP.pattern})"
    r"|\s*[,.!]+\s*(?!(?:bis|until|till|for|noch|erst|dann|then|and then|und dann)\b)"
    r"(?!(?:\w+[ -]){1,3}(?:minutes?|minuten?|seconds?|sekunden?|hours?|stunden?)\b)(?=\w))"
)
_NEEDED_NO_MORE = re.compile(
    r"[,.;]?\s*\b(?:(?:denn|weil|because|and|und) )?"
    r"(?:ich brauche? (?:ihn|sie|den|die|das) nicht(?: mehr)?|(?:den|die|das) brauche? ich nicht(?: mehr)?"
    r"|i (?:(?:don't|do not) need (?:it|them|that|those)(?: any ?more)?"
    r"|no longer need (?:it|them|that|those)))"
    r"\s*$"
)


def asks_to_cancel_timer(
    text: str, *, choosing: bool, everything: bool, talking_of_timers: bool = False
) -> bool:
    """A request names the timer and what to do, or answers the question of which to stop.

    "Turn it off" means a timer only if the sentence itself or Pebbo's last reply was about one.
    """
    plain = " ".join(re.sub(r"\b(?:hey|pebbo|please|bitte)\b", " ", _plain(text)).split()).strip(" ,.!")
    # "Um, the first one", but not "Um zehn".
    plain = re.sub(r"^(?:um|uhm|uh)\s*[,.…]+\s*", "", plain)
    plain = re.sub(r"(\d):(\d)", r"\1 \2", _without_another_request(plain)).strip(" ,.!")
    # "Stop the timer, okay?" is an order.
    plain = re.sub(r"[, ]+(?:okay|ok|ja|yeah|alright)\s*\?$", "", plain)
    parts = _CLAUSE_END.split(plain)
    stopping = [part for part in parts if _STOP.search(part)]
    # "Tell me a joke, and the second one, please" is an answer beside a question.
    choices = [part for part in parts if choosing and (_only_a_choice(part) or _names_a_timer(part))]
    if any(
        _ASKS_ABOUT.search(_STARTS_TALKING.sub("", part.strip())) for part in stopping or choices or parts
    ):
        return False
    if _is_for_later(plain) or _ONLY_QUOTED.search(plain):
        return False
    if _STOP.search(plain):
        # "Wait, stop the timer" and "Stop the timer, I don't need it any more"
        plain = _WAIT_A_MOMENT.sub("", plain)
        # "… and leave the light on" holds nothing back.
        plain = re.sub(rf"[,.;]?(?: ?\b(?:and|but|und|aber))?{_LEAVES_A_DEVICE.pattern}$", "", plain)
        plain = _NEEDED_NO_MORE.sub("", plain)
    # "The pasta is done, can you stop the timer?" is an order, although it ends with a question mark.
    plain = _ASKED_POLITELY.sub(lambda m: f"{m[1]}. " if _STOP.search(m[1]) else m[0], plain)
    if everything and not cancels_all(what_stops(plain), choosing=choosing):
        return False
    if not everything and _TIMER_NOT_NEEDED.fullmatch(_STARTS_TALKING.sub("", plain).strip(" ,.!")):
        return True
    plain = re.sub(r"\b(?:only|nur) (?=the |den )", "", plain)
    # "No, stop the timer" corrects something else and refuses nothing here.
    without_no = re.sub(r"^(?:no|nein|nope)\b[, ]+(?=\w)", "", _STOP.sub(" ", plain))
    if holds_back(without_no if _STOP.search(plain) else plain, saving=True):
        return False
    # "It" is what was named last: "The timer is fine. The light is too bright. Turn it off."
    pointing = talking_of_timers
    for part in _CLAUSE_END.split(plain):
        words = " ".join(_STOP.sub(" ", part).split())
        if not _STOP.search(part):
            if any(word not in _FILLERS | {"nein", "no"} for word in _NOT_A_WORD.sub(" ", part).split()):
                pointing = re.search(r"\b\w*timers?\b", part) is not None
            continue
        words = " ".join(_NOT_A_WORD.sub(" ", words).split())
        if _STOPS_A_TIMER.fullmatch(words) or (pointing and _STOPS_THEM.fullmatch(words)):
            return True
    # "Cancel the first one and switch off the light"
    answers = _CLAUSE_END.split(what_stops(plain))
    return choosing and any(_only_a_choice(part) or _names_a_timer(part) for part in answers)
