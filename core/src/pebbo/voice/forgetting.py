"""Whether a sentence asks Pebbo to forget what the person said (decisions 101 and 111).

This decides which quotes from conversations Pebbo keeps using. It never starts or chooses an
action: that is up to the action agent (``pebbo.voice.actions``). Only the ``forget`` tool, once
chosen, asks :func:`read_request` whether the sentence speaks against deleting a fact.

"Lösch die Erinnerung" and "Lösch das wieder" use the same verb, so what matters is what is to be
forgotten or deleted. A reminder, a light or an entry of a list is an ordinary request. Anything
else counts as something the person told Pebbo, also when it stays unclear what is meant: losing a
quote does little harm, using one the person wanted forgotten does.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from itertools import takewhile
from typing import Literal

# How strongly a verb points to a memory. "streichen" (to paint, to spread) and "remove" need an
# object that can be something Pebbo was told.
_Verb = Literal["forget", "delete", "remove"]


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


_TOKEN = re.compile(r"[^\W_]+(?:['-][^\W_]+)*|[.,!?;:]")
_ENDS = frozenset(".!?;:")
_FILLERS = _words(
    "äh ähm öh öhm ehm hm hmm also mal bitte doch einfach halt eben ja naja ach oh okay ok hey pebbo jetzt "
    "wieder gleich sofort lieber besser auch dann schnell endlich kurz gar überhaupt bloss um uh uhm well so "
    "please just kindly actually now"
)
_AND = _words("und oder sowie aber and or but")
_PREPOSITIONS = _words(
    "mit von vom über an am im in auf aus für bei beim zu zum zur um wegen nach vor ohne unter neben with "
    "about from of on at for to by near without under gegen gegenüber zwischen durch seit während trotz "
    "statt hinter against between through since into behind"
)
_ARTICLES = _words(
    "der die das den dem des ein eine einen diese diesen dieses diese dies alle alles mein meine meinen "
    "meinem meiner dein deine deinen unser unsere unseren the a an this that these those all my your our"
)
# "die Farbe der Lampe" is about the colour. What is to be deleted never has one of these articles.
_GENITIVE = _words("der dem des meiner meines deiner deines unserer unseres seiner ihrer einer eines dieser")
_ENGLISH_ARTICLES = _words("the my your our his her their this that these those a an")
# After these words a sentence tells something. "dass ich das Licht mag" is not about a light.
_TELLING = _words(
    "dass was ob wo wer wie wenn weil ich wir what how who when where why whether i we i'm i've"
)
_GERMAN_THING = re.compile(
    r"\w*erinnerung(?:en)?|\w*timers?|\w*weckers?|\w*alarme?s?|\w*routinen?"
    r"|\w*(?<!pf)(?<!sch)licht(?:er|ern|s|es)?|\w*(?<!sch)lampen?|\w*leuchten?|kerzen?|musik|lied(?:er)?|songs?"
    r"|\w*zettel|playlists?|radio|heizung|fernseher|(?:einkaufs|aufgaben|pack|to-?do-?)?listen?"
)
_ENGLISH_THING = re.compile(
    r"reminders?|timers?|alarms?|routines?|lights?|lamps?|bulbs?|candles?|music|songs?|playlists?|radio|heating"
    r"|tv|lists?"
)
# Deleting an appointment is a request about the calendar. Forgetting one may be about what was said.
_ENTRY = re.compile(
    r"\w*termin(?:e|en|s)?|kalendereintr(?:ag|ags|äge|ägen)|besprechung(?:en)?|verabredung(?:en)?"
    r"|appointments?|meetings?|events?"
)
# "my light allergy" is not a light: in English the thing must not describe another noun.
_AFTER_THING = (
    _PREPOSITIONS
    | _ENGLISH_ARTICLES
    | _words(
        "that which i we you he she they it it's i'll i'm because since tomorrow today tonight off again "
        "too then called named set saying instead first immediately right as if when before after until while"
    )
)
_LIST = re.compile(
    r"\b(?:(?:von|aus|auf|from|off) (?:der|dem|meiner|meinem|unserer|unserem|the|my|our)|vom|im|am)"
    r" (?:\w+ )?(?:\w*listen?|\w*zettel|kalender|playlist|warteschlange|calendar|queue|list)\b"
)
_ANY_LIST = re.compile(
    r"\b(?:die|der|den|dem|meine\w?|unsere\w?|the|my|our) (?:\w+ )?(?:\w*listen?|\w*zettel|list)\b"
)
# These stand for something named before, unlike "das" and "es".
_REFERRING = _words("sie ihn die den them")
_PRONOUNS = _words("das es dies dieses that this it those")
_AFTER_PRONOUN = _PREPOSITIONS | _words("was wo what i ich we wir thing")
_OWN = _words("mein meine meinen meinem my alles everything was what")

_YOU_CAN = re.compile(
    r"\b(?:kannst|könntest|sollst|solltest|musst|darfst|willst|würdest|magst) du\b"
    r"|\bdu (?:kannst|könntest|sollst|solltest|musst|darfst)\b"
)
_CONTRACTED = _words("it let that what there here he she who how where mach geht gib ist")
# How many words around a verb count, so a long text cannot make the check slow.
_REACH = 80
_IMPERATIVES: dict[str, _Verb] = {
    "vergiss": "forget", "vergesst": "forget", "lösch": "delete", "lösche": "delete", "streich": "remove",
    "streiche": "remove", "entfern": "remove", "entferne": "remove", "forget": "forget",
    "delete": "delete", "erase": "delete", "remove": "remove",
}  # fmt: skip
_INFINITIVES: dict[str, _Verb] = {
    "vergessen": "forget",
    "löschen": "delete",
    "streichen": "remove",
    "entfernen": "remove",
}
_MIND = {"forget": "forget", "delet": "delete", "remov": "remove"}
_ENGLISH = frozenset(["forget", "delete", "erase", "remove"])
_GERMAN_SUBJECTS = _words("ich er sie wir man")
# "Ich habe ... vergessen" tells something. "was ich gesagt habe" in front of the verb does not.
_HAVE = r"(?:hab|habe|hast|hat|haben|hatte|hatten|hätte)"
_FORGOTTEN = re.compile(rf"(?<!t )(?<!en )\b{_HAVE}\b|\b(?:ich|er|sie|wir|du) {_HAVE}\b")
_HAVE_AFTER = re.compile(rf"{_HAVE}|worden|wurde|wird|werden|ist")
# What comes before an English verb when it is no request: "I forget", "don't forget", "to forget".
_NOT_ASKED = re.compile(
    r"(?:^|\s)(?:i|we|he|she|they|people|who|me|him|her|us|them|not|never|ever|always|often|sometimes|to"
    r"|(?:i|we|he|she|they|people|who)(?: \w+)|\w+n't|(?:i|we|he|she|they)'\w+|cannot"
    r"|(?:did|do|does|if|when|had|have|don't|didn't|because|that) you|dare)$"
)
_ASKED_TO = re.compile(
    r"(?:\byou (?:need |have |ought |are )?to|(?:^|\byou )try to)$|\b(?:ca|wo|could)n't you$"
)
_MYSELF = re.compile(r"(?:es|it) (?:, )?(?:ich|i'll|i) .*\b(?:selbst|selber|myself)\b")

_NEVER = _words("nicht nie niemals")
_NOTHING = re.compile(r"nichts|kein\w*|nothing|none")
# In front of an English verb: "don't", "you must not", "I don't want you to".
_DO_NOT = re.compile(r"(?:n't|\bnot|\bnever|\bcannot)(?: \w+){0,3}$")
_NOT_WANTED = re.compile(r"(?:n't|\bnot|\bnever) (?:want|like|need|ask|asking) you to$")
_LEST = re.compile(r"\bnicht (?:vergesse|vergesst|vergisst|löschst|lösche)\b")
_PLEASE_NOT = re.compile(r"\bbitte (?:ja |mal |doch )?nicht\b", re.IGNORECASE)
_KEEPING = _words(
    "merken speichern abspeichern aufschreiben notieren behalten weitersagen weitererzählen verraten"
)
_NOT_NEGATED = _KEEPING | _words("wahr so wichtig nötig schlimm relevant")
_KEEP = _words("merk merke speicher speichere notier notiere schreib schreibe behalt behalte")
_AFTER_NOT_KEEPING = _words("auf ab mehr erst weiter davon wahr")
_OTHERS_CAN = re.compile(
    r"\b(?:kann|konnte|könnte|können|konnten|muss|musste|müssen|brauche|warum|wieso|weshalb)\b"
)
_FOR_SOMEONE = re.compile(r"(?<!von )(?<!über )(?<!mit )(?<!bei )\b(?:mir|mich|sich|uns|euch)\b")
_WISH = re.compile(
    r"\bich (?:will|möchte|mag|hätte) (?:gern )?(?P<no>nicht )?(?:gern )?(?:, )?dass du (?P<what>[^.!?;:]*?)"
    r"\b(?:(?P<forget>vergisst|löschst)|merkst|speicherst|aufschreibst|notierst|weisst)\b"
)

_TOLD = r"(?:that|this|it|any of (?:that|this|it)|what|anything|my|me)"
_DO_NOT_KEEP = re.compile(
    r"(?:^|[.,!?;:] |\b(?:and|but|then|no|can you|could you|you should|you must"
    r"|(?:rather|prefer|prefer if) you) )"
    r"(?:don't|didn't|never|not|no need to|you (?:shouldn't|mustn't|needn't|don't (?:have|need) to))"
    rf"(?: ever)? (?:remember {_TOLD}\b(?! to\b)"
    r"|(?:save|store|record|write|note|log|memorize|memorise|share|repeat) (?:any of )?"
    r"(?:(?:that|this|it|anything)(?= ?(?:$|[.,!?;:]|down|anywhere|anymore|about|with|to)\b|$| [.,!?;:])"
    r"|what\b|my\b|me(?= ?(?:$|[.,!?;:])))|keep (?:that|this|it)(?= ?(?:$|[.,!?;:])))"
    r"|\bi don't want you to (?:remember|know|save|store|keep|record)\b"
)
# The gaps are limited, so a long text cannot make the search slow.
_SECRET = re.compile(
    r"\bbehalt\w*\b[^.!?;:]{0,80}\bfür dich\b|\bfür dich (?:behalten|behältst)\b"
    # Something between us, not the neighbours below us.
    r"|\b(?:bleib\w*|behalt\w*|nur|ganz|(?:das|es) (?:ist|war|sei))\b[^.!?;:]{0,80}\bunter uns\b"
    r"(?! (?:wohn|leb)\w*)"
    r"|(?:^|[.,!?;:] )unter uns(?: gesagt\b| ?$| [.,!?;:])"
    r"|\b(?<!ich )(?:sag|sag's|sags|sage|erzähl|erzähl's|erzähle|verrat|verrate)\b(?! mir\b)"
    r"(?:[^.,!?;:]{0,80}\b(?:niemande[mn]|keinem|nicht weiter|nichts davon)\b"
    r"|(?: (?:das|es|davon|dies))* niemand\b)"
    r"|\b(?:darf|soll|sollte|muss)\b[^.!?;:]{0,80}\b(?:niemand|keiner)\b[^.!?;:]{0,80}\b(?:wissen|erfahren|hören)\b"
    r"|\b(?:keep|leave) (?:that|this|it|what\b[^.!?;:]{0,80}|everything\b[^.!?;:]{0,80}) "
    r"(?:to yourself|between (?:us|you and me))\b"
    r"|\b(?:that|this|it)(?:'s| is| stays| was| remains)?(?: \w+)? between (?:us|you and me|the two of us)\b"
    r"|(?:^|[.,!?;:] )(?:strictly )?between (?:us|you and me) ?(?:$|[.,!?;:])"
    r"|(?:^|[.,!?;:] |\b(?:and|but|you should|you must|can you|could you) )"
    r"(?:don't|never|not) tell (?!me\b|you\b)\w+"
    r"|(?<!i )(?<!i'll )\btell (?:nobody|no one)\b|\boff the record\b"
    r"|\b(?:nobody|no one) (?:else )?(?:should|must|may|can) (?:ever )?(?:know|hear|find out)\b"
)
_PASS_ON = re.compile(
    r"\b(?:nicht|niemande[mn]|keinem) (?:(?:das|davon|es) )?"
    r"(?:weitersagen|weitererzählen|verraten|sagen|erzählen)\b"
)

_REQUEST = re.compile(
    r"^(?:(?:nein|no|und|and|danke|thanks|gut|good) (?:, )?)*(?:(?:kannst|könntest|würdest|willst) du"
    r"|du kannst|(?:can|could|would|will) you|you can)?\b.*"
    r"\b(?:lösch\w*|streich\w*|vergiss|vergessen|mach|mache|machen|schalt\w*|dreh\w*|stell|stelle"
    r"|stellen|dimm\w*|stopp\w*|beende\w*|pausier\w*|sag|sage|absagen|brich|abbrechen|stornier\w*"
    r"|ausschalten|anschalten|einschalten|ausmachen|anmachen|spiel|spiele|forget|delete|erase|remove|cancel|turn|switch|set"
    r"|dim|stop|pause|play)\b"
)
_SWITCH = re.compile(
    r"\b(?:mach|mache|machen|schalt|schalte|dreh|drehe|stell|stelle|sag|sage|brich)\b.*"
    r" (?:an|aus|ein|ab|auf|zu|leiser|lauter|heller|dunkler|wärmer|kälter)$"
    r"|\b(?:an|aus|ein|ab)(?:machen|schalten|stellen|drehen)$|\b(?:absagen|abbrechen|stornieren)$"
    r"|\b(?:turn|switch)\b.* (?:on|off|up|down)\b|\b(?:turn|switch) (?:on|off|up|down)\b"
    r"|\bcancel (?!(?:that|this|it|everything|what)\b)"
    r"|\berinnere? mich (?!nicht\b)|\bremind me\b"
)
_NOT_NEEDED = re.compile(
    r"\bbrauch\w* (?:ich|wir)\b.*\bnicht\b|\b(?:ich|wir) brauch\w*\b.*\bnicht\b"
    r"|\b(?:i|we) (?:don't|no longer) need\b"
)
_TOLD_THING = re.compile(
    r"\b(?:das|die sache|that|the thing) (?:mit|was|about|with|thing)\b|\b(?:was ich|what i)\b"
)
_COURTESY = _words(
    "nein nee nö no nope danke thanks thank you gut good super yes genau merci bis später tschüss bye mir dir"
)
_KEEP_IT = re.compile(
    r"^(?:(?:behalte?|keep)\b(?!.*\b(?:für dich|unter uns|yourself|between)\b)"
    r"|(?:lass|leave) (?!(?:uns|mich|me|us)\b)(?!.*\b(?:weg|raus|out|sein|fallen|verschwinden)\b))"
)
_GONE = re.compile(r"\b(?:weg|raus|gone)\b")
# "ich war schon beim Zahnarzt" explains a request. With one of these words it may be one itself.
_MAY_ASK = re.compile(
    r"\b(?:nicht|kein\w*|nie|weg|raus|will|möchte|hätte|want|like|not|no|never|gone|away|anymore|soll|kann|should|can|stimmt|falsch|gelogen|wrong)\b|n't\b"
)
_WRONG = re.compile(r"\b(?:stimmt|falsch|gelogen|wrong|true)\b")
_TO_PEBBO = _words("du dir dich you your dass")
# Who may know something. Such a wish next to a reminder is no reason for cancelling it.
_WHO_KNOWS = re.compile(
    r"\b(?:know\w*|hear\w*|find out|remember\w*|save\w*|store\w*|wiss\w*|weiss|erfähr\w*|erfahren|hör\w*"
    r"|\w*speicher\w*|merk\w*|privat\w*|secret|geheim\w*)\b"
)
_WANTED_GONE = re.compile(r"\b(?:soll|sollte|muss|should|must|has to)\b.*\b(?:weg|raus|gone)\b")
# Where the reason starts when nobody wrote a comma: "Cancel the reminder because I ...".
_SUBJECT = re.compile(r"(?:ich|wir|er)|(?:i|we|he|she|they)(?:'\w+)?")
_BECAUSE = _words("because since as cause weil denn")
_PARTICLES = _words("an aus ab ein auf zu off on")
_CAN_YOU = re.compile(r"(?:kannst|könntest|willst|würdest) du|(?:can|could|will|would) you")
# How many places are tried for that, so a long text cannot make the check slow.
_PLACES = 6
# The parts of "I no longer ..." that say nothing about the subject. Everything else must be in the fact.
_NO_LONGER = re.compile(r"\bmehr\b|\banymore\b|\bany more$|\bno longer\b")
_NO = re.compile(r"nicht|kein\w*|not|no")
_CORRECTING = _words("ich wir i we dass that mehr anymore any more longer") | _ARTICLES
_HAVE_OR_BE = {
    **dict.fromkeys(_words("habe hab haben hat have has"), "have"),
    **dict.fromkeys(_words("bin ist sind am is are"), "be"),
}
_SHORT_FORMS = (("n't", " not"), ("'m", " am"), ("'re", " are"))
_SEVERAL = re.compile(r"\b(?:und|oder|and|or)\b|,")
# "das mit ...", "what I said about ...": only after one of these a pronoun gets a subject.
_ABOUT = _words("mit über von vom wegen zu zum zur bei beim about with of on regarding concerning")
_EVERYTHING = re.compile(
    r"\b(?:alles|everything)(?: (?:was du|(?:that )?you know))?(?: (?:über|von|about) (?:mich|mir|me))?"
    r"(?: (?:weisst|löschen|vergessen))?$"
)
_EXCEPT = _words("ausser except nicht not")
# With one of these a phrase is a sentence of its own: "..., das reicht".
_FINITE = _words(
    "ist sind war waren stimmt reicht genügt passt geht kommt kommen macht machen hat haben habe brauche "
    "braucht bin wird werden soll kann muss darf will steht läuft nervt schläft klar gut egal is are was "
    "were has have can will should must works does do needs"
)
_ASKS_FIRST = re.compile(r"\b(?:ich|wir|i|we|er|he|she|they)\b")

_WORD = re.compile(r"\w+")
# Words that two sentences can share without being about the same thing.
_FUNCTION_WORDS = (
    _FILLERS | _AND | _PREPOSITIONS | _ARTICLES | _TELLING | _NEVER | _PRONOUNS | _OWN
    | _words(
        "er sie ihn ihm ihr mir mich dir dich uns du ist sind war hat habe hab haben kein keine keinen "
        "nichts mag mögen möchte will kann gern gerne am liebsten sehr viel mehr noch nur schon immer "
        "heute morgen gestern letzte letzten zuletzt gesagt he she his her you me is are was were has "
        "have had do does don't not no like likes love loves want can very much more still only always "
        "today tomorrow yesterday said last"
    )
)  # fmt: skip
_ENDINGS = frozenset(["", *["e", "en", "er", "es", "em", "et", "est", "st", "t", "n", "s"]])
_ENDING = re.compile(r"(?:en|er|es|em|st|e|t|n|s)$")


_BY_NO_MEANS = re.compile(r"\bauf (?:gar )?keinen fall\b|\bunter keinen umständen\b|\bkeinesfalls\b")
_NOTHING_BUT = re.compile(r"\bnichts (?:ausser|bis auf)\b|\bnothing (?:except|but)\b")
_AGAIN = {"vergessen": "vergiss", "löschen": "lösch", "streichen": "streich", "entfernen": "entfern"}
_ASKING = frozenset(_IMPERATIVES) | frozenset(_INFINITIVES)


# Verbs that say what to do or that something was said. A fact that shares one is not about the same.
_NOISE = frozenset(
    _ENDING.sub("", word) if len(word) > 4 else word
    for word in _ASKING
    | _words(
        "mach mache machen macht schalt schalte stell stelle sag sage nimm nehmen kannst könntest würdest "
        "willst sollst solltest musst darfst can could would should turn switch take cancel tell told thing "
        "erzählt vorhin eben gerade earlier before weg raus sache danke ausser except"
    )
)


def _tokens(text: str) -> list[str]:
    """The words and punctuation marks, lower case and without filler words."""
    text = text.lower().replace("’", "'").replace("ß", "ss").replace("…", " ").replace("loesch", "lösch")
    text = re.sub(r"\bdo not\b|\bunder no circumstances\b", "don't", re.sub(r"\.{2,}", " ", text))
    text = _BY_NO_MEANS.sub("nicht", _NOTHING_BUT.sub(" ", text))
    text = re.sub(r"\bmind (forget|delet|remov)(?:t?ing)\b", lambda m: _MIND[m[1]], text)
    tokens: list[str] = []
    joining = False
    for found in _TOKEN.findall(text):
        # "um" is a filler in English and "at" in "den Wecker um acht".
        if found in _FILLERS and (found != "um" or not tokens or not tokens[-1][-1].isalnum()):
            # "Kannst du, äh, das": the commas belong to the filler.
            joining = joining or (bool(tokens) and tokens[-1] == ",")
            continue
        if joining and found == ",":
            tokens.pop()
            joining = False
            continue
        joining = False
        if found == "sondern":
            # "Lösch nicht die Erinnerung, sondern meine Adresse" asks for the address.
            verb = next((_AGAIN.get(word, word) for word in reversed(tokens) if word in _ASKING), None)
            if verb is not None:
                tokens += [".", verb]
                continue
        if found in ",.!?;:" and (not tokens or tokens[-1] == found):
            continue
        tokens.append(found)
    return _join_entries(tokens)


def _join_entries(tokens: list[str]) -> list[str]:
    """Take "Brot, Milch und Käse von der Einkaufsliste" as one object."""
    found = _LIST.search(" ".join(tokens))
    if found is None:
        return tokens
    joined = list(tokens)
    index = len(" ".join(tokens)[: found.start()].split()) - 1
    entry = 0
    stops = _ASKING | {"du", "you"}
    while index >= 0 and joined[index] not in stops and joined[index] not in _ENDS:
        if joined[index] == "," or joined[index] in _AND:
            del joined[index]
            entry = 0
        else:
            entry += 1
            other = _OWN | _PREPOSITIONS | _FINITE
            if entry > 3 or joined[index] in other:
                return tokens
        index -= 1
    return joined


def _is_english(before: Sequence[str]) -> bool:
    return any(word in _ENGLISH_ARTICLES or word in _ENGLISH or word.endswith("'s") for word in before)


def _is_thing(words: Sequence[str], verb: _Verb) -> bool:
    """Whether these words name a reminder, a device or an entry, not something that was told."""
    for index, word in enumerate(words):
        english = _ENGLISH_THING.fullmatch(word)
        entry = verb != "forget" and (
            _ENTRY.fullmatch(word) or (word in ("entry", "entries") and words[index - 1] == "calendar")
        )
        if not (english or entry or _GERMAN_THING.fullmatch(word)):
            continue
        before, after = words[:index], words[index + 1 :]
        if any(w in _TELLING for w in before):
            return False
        # "an" is a preposition in German and an article in "set an alarm".
        article = before[-1:] == ["an"] and (english or word in ("appointment", "event"))
        if _follows_preposition(before) and not article:
            continue
        german = _GERMAN_THING.fullmatch(word) and not _is_english(before)
        if english and not german and _is_compound(after):
            continue
        if word.startswith("erinnerung") and (
            any(w.startswith("dein") for w in before)
            or (
                after[:1] and after[0] in ("an", "über", "von") and after[1:2] in (["mich"], ["mir"], ["uns"])
            )
        ):
            continue
        return True
    return False


def _is_compound(after: Sequence[str]) -> bool:
    """Whether an English thing only describes what follows: "my light allergy", "the alarm code".

    Not when a sentence follows without a comma: "delete the reminder nobody should know".
    """
    end = next((i for i, word in enumerate(after) if word in _AFTER_THING | _ENDS or word == ","), len(after))
    return 0 < end <= 2 and not any(word in _FINITE | _TELLING for word in after[:end])


def _follows_preposition(before: Sequence[str]) -> bool:
    """ "das mit der Lampe" is what was said about it. In "im Flur das Licht" it is the light."""
    for index in range(len(before) - 1, max(-1, len(before) - 4), -1):
        if before[index] in _PREPOSITIONS:
            return True
        if before[index] in _ARTICLES:
            return index > 0 and (before[index] in _GENITIVE or before[index - 1] in _PREPOSITIONS)
    return False


def _is_told(words: Sequence[str]) -> bool:
    """Whether these words clearly mean something the person told Pebbo: "das", "was ich ...", "meine ..."."""
    if not words or _is_thing(words, "delete"):
        return False
    if words[0] in _PRONOUNS:
        return len(words) == 1 or words[1] in _AFTER_PRONOUN
    return words[0] in _OWN


def _is_item(words: Sequence[str], after_and: bool = True) -> bool:
    """Whether these words go on with a list of what is to be deleted: "die Adresse von Tom".

    After a comma another sentence may follow instead: "Lösch die Erinnerung, das reicht".
    """
    if not words or _is_thing(words, "delete"):
        return False
    first, rest = words[0], words[1:]
    if first in ("was", "what"):
        return rest[:1] in (["ich"], ["i"], ["we"], ["wir"])
    if any(
        word in _FINITE or word in _GERMAN_SUBJECTS or word == "i"
        for word in words[: 1 if "was" in words else None]
    ):
        return False
    if first in _PRONOUNS and (not rest or rest[0] in _AFTER_PRONOUN):
        return after_and or bool(rest)
    if first in ("alles", "everything"):
        return not rest or rest[0] in _AFTER_PRONOUN or rest[0] in ("andere", "else")
    if first in ("der", "die", "den", "the") and rest and (rest[0] in _PREPOSITIONS or rest[0] == "one"):
        return False  # "den Wecker um sieben und den um acht"
    if first in _ARTICLES:
        # "das Fenster schliessen" is something to do.
        to_do = len(words) == 3 and words[2].endswith("en") and not words[1].endswith(("e", "en"))
        return bool(rest) and not to_do and (after_and or first not in _PRONOUNS)
    # "Toms Adresse", "Tom's address"
    owner = first.endswith("s") and len(first) > 3 and first not in _IMPERATIVES and first not in _COURTESY
    contraction = first.endswith("'s") and first[:-2] in _CONTRACTED
    return (
        after_and
        and owner
        and not contraction
        and bool(rest)
        and ("'" in first or not rest[1:] or rest[1] in _PREPOSITIONS)
    )


def _parts(words: Sequence[str]) -> list[list[str]]:
    """What a verb is about: its first object, and further ones that are not a reminder or a device."""
    clauses: list[tuple[bool, list[str]]] = [(True, [])]
    for word in words:
        if word == "," and len(clauses) == 1 and not clauses[0][1]:
            continue
        if word in _ENDS:
            break
        if word == "," or word in _AND:
            clauses.append((word != ",", []))
        else:
            clauses[-1][1].append(word)
    first = clauses[0][1]
    listed = _LIST.search(" ".join(first)) is not None
    parts = [first]
    for after_and, clause in clauses[1:]:
        if (_is_told(clause) and after_and) or (not listed and _is_item(clause, after_and)):
            parts.append(clause)
        elif not (after_and or not clause or _is_thing(clause, "delete") or _goes_on(clause)):
            break
    return parts


def _means_memory(parts: Sequence[Sequence[str]], verb: _Verb) -> bool:
    """Whether what is to be forgotten or deleted is something Pebbo was told."""
    first = parts[0]
    if any(_is_told(part) or verb != "remove" for part in parts[1:]):
        return True
    if verb == "forget":
        return not _is_thing(first, verb)
    if not first or _LIST.search(" ".join(first)):
        return False
    return _is_told(first) if verb == "remove" else not _is_thing(first, verb)


def _is_negated(words: Sequence[str]) -> bool:
    """Whether "vergiss ..." goes on with a "nicht" that belongs to it."""
    index = next((i for i, word in enumerate(words) if word in _NEVER), None)
    if words and _NOTHING.fullmatch(words[0]):
        index = 0
    if index is None or (words[index + 1 : index + 2] and words[index + 1] in _NOT_NEGATED):
        return False
    # Without punctuation another sentence may follow: "vergiss das mit dem Kaffee das stimmt nicht".
    return not any(word in ("das", "es", "ich", "er", "sie", "wir", "du") for word in words[1:index])


def _imperative(words: Sequence[str], index: int, verb: _Verb) -> bool | None:
    """Whether "vergiss ..." asks to forget something the person told. ``None`` if it says not to."""
    before, after = words[max(0, index - _REACH) : index], words[index + 1 : index + 1 + _REACH]
    parts = _parts(after)
    if words[index] in _ENGLISH:
        start = max((i + 1 for i, word in enumerate(before) if word in _ENDS or word == ","), default=0)
        lead = " ".join(before[start:])
        if _NOT_WANTED.search(lead):
            return None
        if _NOT_ASKED.search(lead) and not _ASKED_TO.search(lead):
            return None if _DO_NOT.search(lead) else False
        if parts[0] and _NOTHING.fullmatch(parts[0][0]):
            return None
        if parts[0][:1] == ["to"]:
            return False
        if parts[0][:1] == ["about"]:
            parts[0] = parts[0][1:]
    elif (before and before[-1] in _GERMAN_SUBJECTS) or (after and after[0] in _GERMAN_SUBJECTS - {"sie"}):
        return False
    elif _is_negated(parts[0]):
        return None
    if verb == "forget" and _MYSELF.match(" ".join(after)):
        return False
    if len(parts[0]) == 1 and parts[0][0] in _REFERRING and verb != "forget":
        return _refers_to_told(before)
    return _means_memory(parts, verb)


def _refers_to_told(before: Sequence[str]) -> bool:
    """What "lösch sie" means, as far as the sentence says: "Meine Adresse, lösch sie wieder".

    After "Soll ich die Erinnerung löschen?" it is the reminder. Only the action agent sees that.
    """
    return any(_is_told(part) or _is_item(part) for part in _clauses(before))


def _infinitive(words: Sequence[str], index: int, verb: _Verb, please_not: bool = False) -> bool | None:
    """Like :func:`_imperative` for "Kannst du das wieder vergessen?" and "Das bitte vergessen!"."""
    if index + 1 < len(words) and _HAVE_AFTER.fullmatch(words[index + 1]):
        return False
    start = max((i + 1 for i, word in enumerate(words[:index]) if word in _ENDS), default=0)
    sentence = " ".join(words[start:index])
    lead = _last(_YOU_CAN, sentence)
    if lead is None and start and words[start - 1] == "?":
        # "Kannst du das, was ich gesagt habe? Also das mit dem Kaffee, wieder vergessen?"
        earlier = max((i + 1 for i, word in enumerate(words[: start - 1]) if word in _ENDS), default=0)
        if not any(word in _GERMAN_SUBJECTS for word in words[start:index]):
            sentence = " ".join(words[earlier:index])
            lead = _last(_YOU_CAN, sentence)
    clause = sentence.rsplit(",", 1)[-1].strip()
    if _FORGOTTEN.search(clause):
        return False
    if clause.endswith(" zu") or clause == "zu":
        if clause.endswith("nicht zu"):
            return None
        if not re.search(r"\bversuch\w*|\bich dich\b", sentence):
            return False
        lead = None
        clause = clause.removesuffix("zu").strip()
        return _means_memory(_parts(clause.split()), verb)
    if _is_told_not_to(clause, sentence):
        # "Kannst du das nicht vergessen?" asks for it, "Du darfst das nicht vergessen" does not.
        asks = lead is not None and lead.group() in ("kannst du", "könntest du", "willst du", "würdest du")
        ends = index + 1 == len(words) or words[index + 1] in _ENDS
        if not (asks and ends and not please_not and re.search(r"\b(?:es|das) nicht$|\bnicht \w+", clause)):
            return None
        sentence = re.sub(r"\bnicht ?(?!.*\bnicht\b)", "", sentence).strip()
    if lead is None:
        first = sentence.split()[:1]
        plain = first and (first[0] in _PRONOUNS or first[0] in _OWN) and not _ASKS_FIRST.search(sentence)
        return bool(plain) and _means_memory(_parts(sentence.split()), verb)
    between = sentence[lead.end() :].replace("?", ",").split()
    named = [part for part in _split(sentence[: lead.start()].split()) if part]
    fronted = [word for part in named for word in part]
    if not between:
        if any(_is_told(part) or (verb != "remove" and _is_item(part)) for part in named):
            return True
        if len(named) > 1 and any(_is_thing(part, verb) for part in named):
            return False
        # "Das mit dem Kaffee kannst du vergessen" and "Kannst du vergessen, was ich gesagt habe?"
        return _means_memory([fronted] if fronted else _parts(words[index + 1 :]), verb)
    if len(between) == 1 and between[0] in _REFERRING and verb != "forget":
        return _refers_to_told(words[:index])
    # What belongs to the verb stands right before it: "das Licht ausmachen und die Erinnerung löschen".
    parts: list[list[str]] = []
    for part in filter(None, _split(between)):
        if parts and part[0] in _PREPOSITIONS:
            parts[-1] += part  # "das Licht in der Küche und im Flur löschen"
        else:
            parts.append(part)
    if any(_is_told(part) or (verb != "remove" and _is_item(part)) for part in parts[:-1]):
        return True
    return _means_memory([_without_person(parts[-1])] if parts else [[]], verb)


def _is_told_not_to(clause: str, sentence: str) -> bool:
    """Whether a "nicht", "nichts" or "keine" belongs to the verb at the end of the clause."""
    lead = _last(_YOU_CAN, clause)
    fronted = (clause[: lead.start()] if lead else "").split()
    parts = [part for part in _split((clause[lead.end() :] if lead else clause).split()) if part]
    if fronted and (_NOTHING.fullmatch(fronted[0]) or fronted[0] in _NEVER):
        return True
    if len(parts) > 1 and parts[-2][-1].endswith("en"):
        parts = parts[-1:]  # "Du sollst nicht streiten und das vergessen"
    for part in parts:
        for index, word in enumerate(part):
            if (word in _NEVER or _NOTHING.fullmatch(word)) and not any(w in _TELLING for w in part[:index]):
                return True
    return False


def _without_person(words: list[str]) -> list[str]:
    return words[1:] if len(words) > 1 and words[0] in ("mir", "uns") else words


def _split(words: Sequence[str]) -> list[list[str]]:
    parts: list[list[str]] = [[]]
    for word in words:
        if word == "," or word in _AND:
            parts.append([])
        else:
            parts[-1].append(word)
    return parts


def _clauses(words: Sequence[str]) -> list[list[str]]:
    return _split(["," if word in _ENDS else word for word in words])


def _last(pattern: re.Pattern[str], text: str) -> re.Match[str] | None:
    return next(reversed(list(pattern.finditer(text))), None)


def _asks_not_to_keep(words: Sequence[str]) -> bool:
    """ "Merk dir das nicht", "Das musst du nicht aufschreiben", not "Ich kann mir das nicht merken"."""
    for part in _clauses(words):
        clause = " ".join(part)
        others = "du" not in part and (
            _OTHERS_CAN.search(clause) is not None
            or any(word in ("ich", "wir", "man", "er") for word in part)
        )
        for index, word in enumerate(part):
            if (
                word in _KEEPING
                and any(w in _NEVER or w == "nichts" for w in part[max(0, index - 3) : index])
                and not (others or _FOR_SOMEONE.search(clause) or re.search(r"\b(?:warum|wieso)\b", clause))
            ):
                return True
            if word not in _KEEP or part[max(0, index - 1) : index] == ["ich"] or "ich" in part[index:]:
                continue
            rest = part[index + 1 :]
            if word.startswith("schreib") and "auf" not in rest:
                continue
            no = next((i for i, w in enumerate(rest) if w in _NEVER or w == "nichts"), None)
            if no is None or any(w in _TELLING for w in rest[:no]):
                continue
            if rest[no] == "nichts" or not rest[no + 1 :] or rest[no + 1] in _AFTER_NOT_KEEPING:
                return True
    return False


def _wishes(text: str) -> bool | None:
    """Like :func:`_imperative` for "Ich will, dass du das vergisst" and "..., dass du das nicht merkst"."""
    found: bool | None = False
    for wish in _WISH.finditer(text):
        what = wish["what"].split()
        negated = bool(wish["no"]) != any(word in ("nicht", "nichts") for word in what)
        if wish["forget"]:
            verb: _Verb = "forget" if wish["forget"] == "vergisst" else "delete"
            if negated:
                found = None
            elif _means_memory(_parts(what), verb):
                return True
        elif negated:
            return True
    return found


def _verbs(words: Sequence[str], please_not: bool = False) -> set[bool | None]:
    """What each "vergiss", "lösch" or "forget" in these words says, see :func:`_imperative`."""
    found: set[bool | None] = set()
    for index, word in enumerate(words):
        if word in _IMPERATIVES:
            found.add(_imperative(words, index, _IMPERATIVES[word]))
        elif word in _INFINITIVES:
            found.add(_infinitive(words, index, _INFINITIVES[word], please_not))
    return found


def asks_to_forget(text: str) -> bool:
    """Whether a sentence asks Pebbo, in a common German or English wording, not to keep something."""
    words = _tokens(text)
    joined = " ".join(words)
    if _SECRET.search(joined) or _DO_NOT_KEEP.search(joined) or _wishes(joined) or _asks_not_to_keep(words):
        return True
    if _PASS_ON.search(joined) and not (
        _FOR_SOMEONE.search(joined) or re.search(r"\b(?:ich|wir|er)\b", joined)
    ):
        return True
    return True in _verbs(words, _PLEASE_NOT.search(text) is not None)


@dataclass(frozen=True)
class Request:
    """What a sentence says about forgetting and deleting."""

    # Something the person told Pebbo is to be forgotten.
    forgets: bool
    # Something is explicitly not to be forgotten or deleted: "Vergiss nicht, dass ...".
    keeps: bool
    # Nothing but a request about a reminder, a device or an entry of a list.
    everyday: bool
    # The content words that are only in such a request, or only in what is to be kept.
    spared: frozenset[str]
    # The content words of everything else. In a request to forget they say what it is about.
    topic: frozenset[str]
    # Whether the sentence also asks for something else, or excludes something: "..., aber nicht ...".
    mixed: bool
    # Whether it excludes something.
    excludes: bool
    # Whether anything but an explanation comes with that.
    open: bool
    # Whether it says what is to be forgotten. "Vergiss das" and "Forget what I said" do not.
    names_topic: bool
    # Whether there is a request about a reminder, a device or a list. Then what else is said may only
    # be the reason for it.
    asks_everyday: bool
    # Whether next to it something is clearly to be forgotten: "... und vergiss das", "das soll weg".
    explicit: bool
    # What the sentence says besides, clause by clause: "Ich trinke Kaffee. Vergiss das."
    statements: tuple[str, ...]
    # The content words of what may only be the reason.
    reasons: frozenset[str]
    # Whether what else is said is clearly only a reason, so quotes stay in use.
    harmless: bool
    # Whether it is about who may know something.
    private: bool

    def allows_deleting(self, what: str) -> bool:
        """Whether a fact described by ``what`` may be deleted after this sentence.

        The action agent decides that something is to be forgotten, in any wording. This only
        stops it where the sentence speaks against it: "Sag die Erinnerung an den Zahnarzt ab" is
        no reason to delete that someone is afraid of the dentist. The fact itself is checked after
        that, see :meth:`permits`.
        """
        named = content_words(what)
        if self.explicit or (self.forgets and not self.asks_everyday):
            return not _shared(named, self.spared) or bool(_shared(named, self.topic))
        if self.keeps or self.everyday:
            return False
        if self.asks_everyday:
            return any(map(_NO_LONGER.search, self.statements))
        return not self.mixed or (self.open and bool(named) and not _shared(named, self.spared))

    def permits(self, fact: str) -> bool:
        """Whether this stored fact may be deleted at all, however the agent or "das" came to it.

        Next to an ordinary request, only a request to forget or a lasting correction of the fact is a
        reason to. "Sag den Termin ab, ich spiele heute kein Tennis" is neither.
        """
        return not self.asks_everyday or self.explicit or self.corrects(fact)

    def corrects(self, fact: str) -> bool:
        """Whether the sentence says, next to an ordinary request, that a fact is no longer true."""
        return self.asks_everyday and any(_is_no_longer(statement, fact) for statement in self.statements)

    def covers(self, fact: str) -> frozenset[str]:
        """The words of a stored fact that the sentence names outside of what it spares."""
        words = content_words(fact)
        return frozenset(words) if self.states(fact) else _shared(words, self.topic)

    def states(self, fact: str) -> bool:
        """Whether one clause says all of a stored fact, not only a word of it.

        "Ich habe Angst vor dem Zahnarzt. Vergiss das." is about "Hat Angst vor dem Zahnarzt", "Ich war
        beim Zahnarzt. Vergiss das." is not. Next to an ordinary request only a correction counts.
        """
        if self.asks_everyday:
            return self.corrects(fact)
        return any(_says_all(statement, fact) for statement in self.statements)

    def means(self, fact: str) -> bool:
        """Whether the sentence itself leaves room for this fact. A bare "Vergiss das" does not."""
        return self.names_topic or self.states(fact)

    def protects(self, fact: str) -> bool:
        """Whether a stored fact must stay, whatever words the agent used for it.

        It is about a reminder that is cancelled or about what is to be kept, or the sentence only
        says what to keep ("alles ausser meiner Adresse"), so nothing tells whether this is it.
        """
        if self.corrects(fact):
            return False
        return bool(_shared(content_words(fact), self.spared | self.reasons)) or (
            self.excludes and not self.topic
        )

    def is_about_something_else(self, what: str) -> bool:
        """Whether it is clear that nothing the person told is meant, so quotes stay in use as well."""
        if self.forgets:
            return False
        if self.explicit:
            return not self.allows_deleting(what)
        if self.keeps or self.everyday or self.harmless:
            return True
        return self.mixed and (
            not self.open or (not self.private and bool(_shared(content_words(what), self.spared)))
        )


def read_request(text: str) -> Request:
    """Tell apart, clause by clause, what is to be forgotten and what is not."""
    words = _tokens(text)
    joined = " ".join(words)
    clauses = _separate(_requests(joined))
    forgets = asks_to_forget(text) or any(True in _verbs(clause) for clause in clauses)
    keeps = (
        None in _verbs(words, _PLEASE_NOT.search(text) is not None)
        or _wishes(joined) is None
        or _LEST.search(joined) is not None
    )
    spared: set[str] = set()
    asking = False
    asked, excludes, ordinary, sure = False, False, False, True
    previous: bool | None = None
    wanted: list[list[str]] = []  # The clauses that ask to forget.
    besides: list[list[str]] = []
    for clause in clauses:
        text = " ".join(clause)
        kept = _KEEP_IT.search(text) is not None
        keeps = keeps or kept
        kept = kept or _is_left_out(clause) or (_is_exception(clause) and (forgets or bool(previous)))
        is_spared = kept or _is_spared(clause, previous, forgets)
        # "Lösch die Erinnerung und das mit dem Kaffee": the second is to be deleted as well.
        listed = forgets and ordinary and _is_noun_phrase(clause) and None not in _verbs(clause)
        is_spared = is_spared and (kept or not listed)
        ordinary = is_spared and not kept and None not in _verbs(clause)
        excludes = excludes or kept or None in _verbs(clause)
        asking = True in _verbs(clause) or (asking and _goes_on(clause))
        order = not (is_spared or asking) and _is_order(clause)
        sure = sure and not order
        if is_spared or order:
            spared |= subject_words(text)
        else:
            (wanted if asking else besides).append(clause)
        asked = asked or order or (is_spared and not kept)
        previous = is_spared
    everyday = asked and sure and not (wanted or besides or forgets or keeps)
    if asked:
        # Whatever is no request of its own may be the reason for the ordinary one.
        own: list[list[str]] = []
        wish = False
        for clause in besides:
            # "Merk dir nicht, dass ich Tennis spiele": what goes on with a wish belongs to it.
            wish = (
                (wish and clause[0] in ("dass", "that", "was", "what"))
                or _wants_gone(clause)
                or (forgets and _is_noun_phrase(clause))
                or _is_wish(clause)
            )
            if wish:
                own.append(clause)
        rest = [clause for clause in besides if clause not in own]
        # "Behalt das für dich" gives up the quotes. It does not ask to delete a fact.
        secret = _SECRET.search(joined) or _PASS_ON.search(joined)
        explicit = bool(wanted or own) or (_wishes(joined) is True and not secret)
        about = told_by = wanted + own
        # A question, a condition or a second statement leaves open what is still true.
        statements = rest if len(rest) == 1 and "?" not in words and not (keeps or excludes) else []
    else:
        rest = [clause for clause in besides if _explains(clause)]
        explicit = False
        told_by = wanted + [clause for clause in besides if clause not in rest]
        # "Vergiss das und meine Adresse": the address belongs to it, a sentence after it does not.
        about = wanted + [clause for clause in besides if not wanted or _is_noun_phrase(clause)]
        statements = [clause for clause in besides if not (excludes and clause in rest)]
    topic = {word for clause in told_by for word in subject_words(" ".join(clause))}
    reasons = {word for clause in rest for word in subject_words(" ".join(clause))}
    if not (asked or excludes):
        # Nothing else is asked for, so it can only be about that: "Ich trinke Kaffee. Vergiss das."
        topic, reasons = topic or reasons, set()
    return Request(
        forgets,
        keeps,
        everyday,
        spared=frozenset(spared - topic),
        topic=frozenset(topic),
        mixed=asked or excludes,
        excludes=excludes,
        open=bool(wanted) or any(not _explains(clause) for clause in besides),
        names_topic=any(map(_names_topic, about))
        or _EVERYTHING.search(" ".join(" ".join(clause) for clause in about)) is not None,
        asks_everyday=asked,
        explicit=explicit,
        statements=tuple(" ".join(clause) for clause in statements),
        reasons=frozenset(reasons - topic),
        harmless=asked and all(map(_is_plain_reason, rest)),
        private=any(_WHO_KNOWS.search(" ".join(clause)) for clause in rest),
    )


def _separate(clauses: list[list[str]]) -> list[list[str]]:
    """Take an ordinary request and what is said with it apart where no comma does.

    "Cancel the reminder because I ...", "lösch die erinnerung ich muss ...", and the other way round.
    """
    found: list[list[str]] = []
    for clause in clauses:
        index = _boundary(clause)
        parts = [clause[:index], clause[index:]] if index else [clause]
        for part in parts:
            if found and len(part) > 1 and part[0] in _BECAUSE and _is_ordinary(found[-1]):
                part = part[1:]
            found.append(part)
    return found


def _boundary(clause: list[str]) -> int:
    """Where a second statement starts in a clause, or 0."""
    if len(clause) > _REACH:
        return 0
    subjects = [i for i, word in enumerate(clause) if i and _SUBJECT.fullmatch(word)][:_PLACES]
    verbs = [
        i
        for i, word in enumerate(clause)
        if i and word in _IMPERATIVES and not _NOT_ASKED.search(" ".join(clause[:i]))
    ][:_PLACES]
    for index in sorted(subjects + verbs):
        if _is_ordinary(clause[:index]) and None not in _verbs(clause[:index]):
            return index - 1 if clause[index - 1] in _BECAUSE and index > 1 else index
    whole = _verbs(clause)
    if True not in whole and _is_spared(clause, None, False):
        return 0
    for index in range(len(clause) - 2, max(0, len(clause) - 2 - 4 * _PLACES), -1):
        if _is_spared(clause[index:], None, False) and None not in _verbs(clause[index:]):
            while index and clause[index - 1] in _ARTICLES:
                index -= 1
            if _CAN_YOU.fullmatch(" ".join(clause[max(0, index - 2) : index])):
                index -= 2
            # "Kannst du das mit dem Termin vergessen" is one request, not two.
            return index if True not in whole or True in _verbs(clause[:index]) else 0
    if whole & {True, None}:
        return 0
    # "lösch die erinnerung niemand soll ...": no word tells where it starts, but there is a request.
    places = range(2, min(len(clause), 2 * _PLACES))
    index = next((index for index in places if _is_ordinary(clause[:index])), 0)
    index += bool(index) and clause[index] in _PARTICLES
    return index if index < len(clause) else 0


def _shared(words: Iterable[str], others: Iterable[str]) -> frozenset[str]:
    """The ``words`` that are also in ``others``, see :func:`_same`."""
    others = tuple(others)
    return frozenset(word for word in words if any(_same(word, other) for other in others))


def _same(first: str, second: str) -> bool:
    """Whether two words belong together, like "cat" and "cats", "Kaffee" and "Kaffeevorliebe" or
    "Allergie" and "allergisch"."""
    if first.removesuffix("s") == second.removesuffix("s"):
        return True
    shorter = min(len(first), len(second))
    if shorter < 5:
        return False
    if first in second or second in first:
        return True
    return shorter >= 7 and SequenceMatcher(None, first, second, False).find_longest_match().size >= 7


def _is_exception(clause: list[str]) -> bool:
    """ "ausser meiner Adresse" and "nicht die Adresse", but not "nicht wahr" and "nicht mehr in Bern"."""
    clause = clause[1:] if clause[0] in ("nur", "only") and clause[1:] else clause
    return clause[0] in _EXCEPT and not (clause[1:2] and clause[1] in _NOT_NEGATED | {"mehr"})


def _explains(clause: list[str]) -> bool:
    """Whether a clause only says why: "ich war schon beim Zahnarzt", "die Nudeln sind fertig"."""
    text = " ".join(clause)
    tells = _ASKS_FIRST.search(text) is not None or any(word in _FINITE for word in clause)
    return tells and not (_MAY_ASK.search(text) or _TOLD_THING.search(text))


def _is_noun_phrase(clause: list[str]) -> bool:
    """ "meine Adresse in Bern", "was ich gesagt habe", not "meine Mutter fährt mich zum Zahnarzt"."""
    if len(clause) > 2 and _CAN_YOU.fullmatch(" ".join(clause[:2])):
        clause = clause[2:]
    if len(clause) > 1 and clause[-1] in _INFINITIVES:
        clause = clause[:-1]
    if not (_is_told(clause) or _is_item(clause)):
        return False
    text = " ".join(clause)
    if _TOLD_THING.search(text) or clause[0] in ("alles", "everything"):
        return True
    ends = _PREPOSITIONS | _GENITIVE
    head = next((i for i, word in enumerate(clause) if i and word in ends), len(clause))
    tells = _ASKS_FIRST.search(text) is not None or any(word in _FINITE for word in clause)
    # Any more words before "von" or "in" may be a sentence. "Tom's phone number" is none.
    return not tells and head <= (3 if clause[0].endswith("'s") else 2)


def _wants_gone(clause: list[str]) -> bool:
    """ "das mit dem Kaffee soll weg", "meine Adresse muss raus", not "der Schmerz ist weg"."""
    text = " ".join(clause)
    return _WANTED_GONE.search(text) is not None or (
        _GONE.search(text) is not None and (_TOLD_THING.search(text) is not None or _is_told(clause))
    )


def _is_wish(clause: list[str]) -> bool:
    """Whether a clause on its own asks to forget: "merk dir das nicht"."""
    text = " ".join(clause)
    return asks_to_forget(text) and not (_SECRET.search(text) or _PASS_ON.search(text))


def _is_plain_reason(clause: list[str]) -> bool:
    """Whether a clause next to an ordinary request is clearly no wish about what Pebbo knows."""
    text = " ".join(clause)
    if _WHO_KNOWS.search(text):
        return False
    return _explains(clause) or not (
        any(word in _TO_PEBBO for word in clause)
        or _is_told(clause)
        or _WRONG.search(text)
        or not any(_SUBJECT.fullmatch(word) for word in clause)
    )


def _is_no_longer(statement: str, fact: str) -> bool:
    """Whether a clause says that a fact has stopped being true: "ich trinke keinen Kaffee mehr".

    Every word of it must be in the fact. Whoever drinks no coffee any more does not drink it with sugar
    either. But "heute", "muss" or a name that the fact does not have makes it about something else.
    """
    said, stored = _plain_words(statement), _plain_words(fact)
    if not _NO_LONGER.search(statement) or not any(map(_NO.fullmatch, said)):
        return False
    said = [word for word in said if word not in _CORRECTING and not _NO.fullmatch(word)]
    if not stored or any(map(_NO.fullmatch, stored)) or not content_words(" ".join(said)):
        return False
    # Facts start with their verb: "Mag Kaffee". Without it "kein Kaffee mehr" may be about the shopping.
    if not any(_inflected(word, stored[0]) for word in said):
        return False
    if _SEVERAL.search(fact.lower()) and not _says_all(statement, fact):
        return False
    return all(any(_inflected(word, other) for other in stored) for word in said)


def _plain_words(text: str) -> list[str]:
    """The words, with "I'm" and "don't" written out and one form for "have" and for "be"."""
    text = text.lower().replace("’", "'").replace("ß", "ss")
    for short, full in _SHORT_FORMS:
        text = text.replace(short, full)
    words = re.sub(r"\b(?:do|does) not\b", "not", text)
    return [_HAVE_OR_BE.get(word, word) for word in _WORD.findall(words)]


def _inflected(first: str, second: str) -> bool:
    """Whether two words only differ in their ending. "Tennis" and "Tischtennis" do not."""
    stem = sum(1 for _ in takewhile(lambda pair: pair[0] == pair[1], zip(first, second, strict=False)))
    return first == second or (stem >= 3 and first[stem:] in _ENDINGS and second[stem:] in _ENDINGS)


def _names_topic(clause: list[str]) -> bool:
    """Whether a request says what it is about: "das mit dem Kaffee", not "das", "it" or "what I said".

    After a pronoun only a word like "mit" or "about" adds something. "Vergiss das komplett" stays bare.
    """
    words = clause
    start = next(
        (i for i, word in enumerate(words) if word in _PRONOUNS | _REFERRING - _ARTICLES | {"was", "what"}),
        None,
    )
    if start is not None:
        words = words[start + 1 :]
        if not (clause[start] == "that" and words and (_ASKS_FIRST.match(words[0]) or words[0] in _OWN)):
            about = next((i for i, word in enumerate(words) if word in _ABOUT), len(words))
            words = words[about:]
    return bool(subject_words(" ".join(words)) - content_words(" ".join(_FINITE)))


def _says_all(statement: str, fact: str) -> bool:
    """Whether a clause has every word that makes up a fact, and not only a noun they share."""
    words = content_words(fact)
    if not words or len(_shared(words, content_words(statement))) < len(words):
        return False
    rest = {word for word in _WORD.findall(fact.lower()) if word not in _ARTICLES | _PREPOSITIONS}
    return len(words) > 1 or (len(rest) > 1 and len(_shared(rest, _WORD.findall(statement))) == len(rest))


def _is_left_out(clause: list[str]) -> bool:
    """ "..., aber die Adresse nicht" """
    if (clause[-1] not in _NEVER and clause[-1] != "not") or _asks_not_to_keep(clause):
        return False
    return not any(word in _FINITE or word in _ASKING or _ASKS_FIRST.fullmatch(word) for word in clause)


def _requests(text: str) -> list[list[str]]:
    """The clauses of a sentence, without "nein" and "danke". "im Flur und in der Küche" stays together."""
    words = re.sub(r"\bbis auf\b", "ausser", text).split()
    clauses: list[list[str]] = [[]]
    for index, word in enumerate(words):
        if word in ("ausser", "except"):
            clauses.append(["ausser"])
        elif word in _ENDS or word == ",":
            clauses.append([])
        elif word in _AND:
            if words[index + 1 : index + 2] and words[index + 1] not in _PREPOSITIONS:
                clauses.append([])
        else:
            clauses[-1].append(word)
    for index in range(len(clauses) - 1, 0, -1):
        if clauses[index] in (["nicht"], ["not"]):  # "die Adresse aber nicht"
            clauses[index - 1] += clauses.pop(index)
    return [clause for clause in clauses if not all(word in _COURTESY for word in clause)]


def _is_spared(clause: list[str], previous: bool | None, forgets: bool) -> bool:
    """Whether a clause is about a reminder or a device, or about what is not to be forgotten.

    ``previous`` says the same of the clause before, which this one may go on with.
    """
    text = " ".join(clause)
    verbs = _verbs(clause)
    if None in verbs:
        return True
    if True in verbs:
        return False
    if _GONE.search(text):
        return _is_thing(clause, "delete")
    if _is_about_list(clause):
        return True
    if previous is not None and not verbs and _goes_on(clause):
        return previous
    if previous and not forgets and _is_item(clause) and not _is_told(clause):
        return True  # "in the kitchen and the hallway"
    thing = _is_thing(clause, "delete") or _LIST.search(text) is not None
    if _NOT_NEEDED.search(text):
        return thing
    if _TOLD_THING.search(text) or _ASKS_FIRST.search(text):
        return False
    if _SWITCH.search(text) or (
        thing and (verbs or _REQUEST.search(text) or _YOU_CAN.search(text) or previous)
    ):
        return True
    # "..., du kannst sie löschen" after a reminder
    return bool(verbs) and previous is True and any(word in _REFERRING for word in clause)


def _is_order(clause: list[str]) -> bool:
    """Whether a clause asks for something with a reminder, a list or a device, with whatever verb.

    "Verschieb den Termin", "put milk on the shopping list". It could also tell something ("Leon spielt
    Musik"), so this only decides that a reason given with it deletes nothing.
    """
    if clause[0] in _ARTICLES | _OWN | _PRONOUNS or any(
        word in _FINITE or _NO.fullmatch(word) or _SUBJECT.fullmatch(word) for word in clause
    ):
        return False
    text = " ".join(clause)
    named = _is_thing(clause[1:], "delete") or _ANY_LIST.search(text) is not None
    return named and not (_verbs(clause) & {True, None} or _TOLD_THING.search(text))


def _is_ordinary(clause: list[str]) -> bool:
    return bool(clause) and (_is_spared(clause, None, False) or _is_order(clause))


def _is_about_list(clause: Sequence[str]) -> bool:
    """ "Nimm die Milch vom Einkaufszettel", with any verb in front, but not "Meine Adresse steht auf ..."."""
    return (
        _LIST.search(" ".join(clause)) is not None
        and clause[0] not in _ARTICLES | _OWN | _PRONOUNS
        and not any(word in _FINITE or _ASKS_FIRST.fullmatch(word) for word in clause)
    )


def _goes_on(clause: Sequence[str]) -> bool:
    """Whether a clause belongs to the one before: "dass ich ...", "die ich dir ...", "im Flur"."""
    first, second = clause[0], clause[1] if len(clause) > 1 else ""
    return (
        first in _PREPOSITIONS
        or first in _TELLING - _words("ich wir i we i'm i've")
        or first == "that"
        or (
            first in ("der", "die", "das", "den")
            and (second in _PREPOSITIONS or second in ("ich", "du", "wir"))
        )
    )


def is_everyday_request(text: str) -> bool:
    """Whether a sentence only asks for something with a reminder, a device or an entry of a list."""
    return read_request(text).everyday


def content_words(text: str) -> set[str]:
    """The words that say what a sentence is about, without their usual endings."""
    words = (word for word in _WORD.findall(text.lower().replace("ß", "ss")) if word not in _FUNCTION_WORDS)
    return {_ENDING.sub("", word) if len(word) > 4 else word for word in words}


def subject_words(text: str) -> set[str]:
    """The :func:`content_words` without those that only ask for something: "gerade", "vergiss"."""
    return content_words(text) - _NOISE


def is_outdated(quote: str, old: str, new: str) -> bool:
    """Whether a quote repeats what a fact said before it was corrected from ``old`` to ``new``.

    It does if it names what the correction took away ("Bern", when it is Basel now), or if it is
    about the same things ("Kaffee" and "Zucker", when only "mit" became "ohne").
    """
    said, before = content_words(quote), content_words(old)
    return bool(said & (before - content_words(new))) or (
        bool(before) and len(said & before) >= min(2, len(before))
    )
