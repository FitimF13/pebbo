"""Whether a sentence asks Pebbo to forget what the person said (decisions 101 and 111).

This decides which quotes from conversations Pebbo keeps using, whether the action agent chose a tool
or not (:func:`gives_up_quotes`, used by ``pebbo.voice.summary``). It never starts or chooses an action:
that is up to the action agent (``pebbo.voice.actions``). Once the ``forget`` tool is chosen, it asks
:func:`read_request` whether the sentence itself gives a reason to delete that fact, and
``pebbo.voice.sentences`` asks that :class:`Request` whether an earlier sentence may be meant instead.

"Lösch die Erinnerung" and "Lösch das wieder" use the same verb, so what matters is what is to be
forgotten or deleted. A reminder, a light or an entry of a list is an ordinary request. Anything
else counts as something the person told Pebbo, also when it stays unclear what is meant: losing a
quote does little harm, using one the person wanted forgotten does.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import lru_cache
from itertools import dropwhile, pairwise, takewhile
from typing import Literal, NamedTuple

from pebbo.numbers import NUMBER

# How strongly a verb points to a memory. "streichen" (to paint, to spread) and "remove" need an
# object that can be something Pebbo was told.
_Verb = Literal["forget", "delete", "remove"]


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


# "8:30", "12.5." and "-5" are one word, or half of the time would be another clause.
_TOKEN = re.compile(
    r"(?<!\S)[+\-−–]\d+(?:[.,:/'-]\d+)*|\d+(?:[.,:/'-]\d+)+(?![^\W_])|[^\W_]+(?:['-][^\W_]+)*|[.,!?;:]"
)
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
        "too then called named set saying instead first immediately right as if when before after until "
        "while clock every next monday tuesday wednesday thursday friday saturday sunday morning evening"
    )
)
_LIST = re.compile(
    r"\b(?:(?:von|aus|auf|from|off) (?:der|dem|meiner|meinem|unserer|unserem|the|my|our)|vom|im|am)"
    r" (?:\w+ )?(?:\w*listen?|\w*zettel|kalender|playlist|warteschlange|calendar|queue|list)\b"
)
# After a noun one of these begins a sentence or ends one: "the alarm Tom set", "the music call the dentist".
_SENTENCE_FOLLOWS = _words("the my your our his her their a an set called named saying")
_NOBODY = re.compile(r"nobody|none|no|not|\w+n't")
# These stand for something named before, unlike "das" and "es".
_REFERRING = _words("sie ihn die den them")
_PRONOUNS = _words("das es dies dieses that this it those")
_AFTER_PRONOUN = _PREPOSITIONS | _words("was wo what i ich we wir thing alles ganz")
# The conversation itself is what was told. "Das Gespräch mit Tom am Montag" is an appointment.
_CONVERSATION = re.compile(
    r"(?P<which>\w+) (?:(?:ganze|ganzen|gesamte|whole|entire) )?(?:gespräch|unterhaltung|chat|conversation)"
    r"(?: (?:über|about)\b.*| ganz"
    r"| (?:von |from )?(?:vorhin|eben|gerade|heute|gestern|earlier|before|today|yesterday))?"
)
# "Strike that" and "scrap my plans" stay out: only what was said here is surely meant.
_STRIKE = re.compile(
    r"\b(?:strike|scrap)(?= (?:(?:this|that|the|our|my) (?:(?:whole|entire) )?(?:conversation|chat)"
    r"|(?:what|everything|all) (?:that )?i (?:\w+ )?(?:said|told))\b)"
)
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
    r"|(?:did|do|does|if|when|had|have|don't|didn't|because|that) you|dare"
    # "Tom will forget it", "my mother might even forget it"
    r"|(?<!you )(?!you\b)\S+ (?:will|would|might|may|must|can|could|should)(?: (?!you\b)\w+)?"
    r"|(?<!you )(?:can|could|will|would|should) (?!you\b)\w+)$"
)
# In front of a bare "forget" a third person is always a plural: "my kids", "Tom and Anna", "most people".
_DETERMINER = r"(?:my|your|our|his|her|their|the|these|those|some|many|most|all|both|even|\w+(?= of )|\w+'s)"
_PLURAL = r"(?:\w*[^\Ws]s|people|children|men|women)"
_SEVERAL_PEOPLE = (
    rf"(?:(?:{_DETERMINER} (?:of )?)*(?:(?<= )\w+ )?(?!(?:is|was|has|does|needs|works)\b){_PLURAL}"
    rf"|\w+ (?:people|children|men|women)|(?:{_DETERMINER} (?:\w+ )?)?\w+ and (?:{_DETERMINER} )?\w+)"
)
_THEY_FORGET = re.compile(
    r"(?:^|\b(?:when|if|because|that|since|while|but|or|why|how|do|did|(?:i|we) (?:think|know|guess)) "
    r"|^(?:every|some|most|in|on|at) (?:\w+ ){1,2})"
    rf"{_SEVERAL_PEOPLE}(?: (?:in|at|from|on|with|of)(?: \w+){{1,3}})?(?: \w+ly)?$"
)
# "My parents are old and forget things", "we watch TV and forget the time"
_THEY_ALSO_FORGET = re.compile(rf"^(?:i|we|they|{_SEVERAL_PEOPLE})\b(?!.*\byou\b).* (?:and|or|but)$")
_WHAT_I_SAID = re.compile(r"(?:(?:everything|all|what|that) )*i (?:\w+ )?(?:said|told)\b")
_SOMEONE_WILL = re.compile(
    r"\b(?:wird|werden|will|wollen|kann|können|könnte\w*|muss|müssen|darf|dürfen|soll|sollen|sollte\w*|würde\w*)\b"
)
# What follows "Das bitte vergessen" without a comma. Anything else is who forgets it: "Das vergessen viele".
_AFTER_REQUEST = _words("mach mache schalt schalte stell stelle sag sage dreh spiel stopp kannst könntest")
_ASKED_TO = re.compile(
    r"(?:\byou (?:need |have |ought |are )?to|(?:^|\byou )try to)$|\b(?:ca|wo|could)n't you$"
)
# "Vergiss es, das mach ich selbst" tells what the speaker will do, "..., ich weiss es selbst nicht" does not.
_MYSELF = re.compile(
    r"(?:es|it) (?:[,.!] )?(?:(?:das|that) )?(?:(?:mach|kann|schaff|erledig)\w* )?(?:ich|i'll|i) "
    r"(?!(?:hab|hatt|wuss|weiss|have|had|war|was|bin|am|know|knew)\w*\b|don't know\b)"
    r"[^.!?;:]*\b(?:selbst|selber|myself)\b"
)

_NEVER = _words("nicht nie niemals")
_NOTHING = re.compile(r"nichts|kein\w*|nothing|none")
# In front of an English verb: "don't", "you must not", "I don't want you to".
_DO_NOT = re.compile(r"(?:n't|\bnot|\bnever|\bcannot)(?: \w+){0,3}$")
_NOT_WANTED = re.compile(r"(?:n't|\bnot|\bnever) (?:want|like|need|ask|asking) you to$")
_LEST = re.compile(r"\bnicht (?:vergesse|vergesst|vergisst|löschst|lösche)\b")
_NOT_POLITE = _words("du nicht nie niemals nichts")
_PLEASE_NOT = re.compile(r"\bbitte (?:ja |mal |doch )?nicht\b", re.IGNORECASE)
_KEEPING = _words(
    "merken speichern abspeichern aufschreiben notieren behalten weitersagen weitererzählen verraten"
)
_NOT_NEGATED = _KEEPING | _words("wahr so wichtig nötig schlimm relevant")
_KEEP = _words("merk merke speicher speichere notier notiere schreib schreibe behalt behalte")
_AFTER_NOT_KEEPING = _words("auf ab mehr erst weiter davon wahr")
_OTHERS_CAN = re.compile(
    r"\b(?:kann|konnte|könnte|können|konnten|muss|musste|müssen|wollen|dürfen|sollen|brauche|warum|wieso|weshalb)\b"
)
_FOR_SOMEONE = re.compile(r"(?<!von )(?<!über )(?<!mit )(?<!bei )\b(?:mir|mich|sich|uns|euch)\b")
_WISH = re.compile(
    r"\bich (?:will|möchte|mag|hätte) (?:gern )?(?P<no>nicht )?(?:gern )?(?:, )?dass du (?P<what>[^.!?;:]*?)"
    r"\b(?:(?P<forget>vergisst|löschst)|merkst|speicherst|aufschreibst|notierst|weisst|behältst)\b"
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
_TELL_ON = re.compile(r"(?:n't|\bnot|\bnever|\bto)(?: ever)? (?:share|repeat)\b")
# What someone may, should or has to, in every person: "darf", "dürfen", "musst", "müssen".
_MODAL = r"(?:darf\w*|dürf\w*|soll\w*|muss\w*|müss\w*|brauch\w*)"
# "das geht niemanden etwas an", "sag das niemandem". The gaps are limited, so a long text cannot make the
# search slow.
_SECRET = re.compile(
    r"\bbehalt\w*\b[^.!?;:]{0,80}\bfür dich\b|\bfür dich (?:behalten|behältst)\b"
    r"|\bich (?:will|möchte) (?:das|es) (?:nicht|nie) (?:speichern|gespeichert)\b"
    r"|\bgeh(?:t|en)\b[^.,!?;:]{0,80}\b(?:niemand\w*|kein(?:en|em)|\w+ nichts)\b[^.,!?;:]{0,80}\ban\b"
    r"|\b(?:none of [\w']+|(?:nobody|no one)(?: else)?'s) business\b"
    r"|\b(?<!ich )(?:sag|sag's|sags|sage|erzähl|erzähl's|erzähle|verrat|verrate)\b(?! mir\b)"
    r"(?:[^.,!?;:]{0,80}\b(?:niemande[mn]|keinem|nicht weiter|nichts davon)\b"
    r"|(?: (?:das|es|davon|dies))*(?: mit(?: \w+){1,3})? niemand\b)"
    r"|\b(?:darf|soll|sollte|muss)\b[^.!?;:]{0,80}\b(?:niemand|keiner)\b[^.!?;:]{0,80}\b(?:wissen|erfahren|hören)\b"
    r"|\b(?:keep|leave)\b[^.!?;:]{0,80}\bto yourself\b"
    r"|(?:^|[.,!?;:] |\b(?:and|but|you should|you must|can you|could you) )"
    r"(?:don't|never|not) tell (?!me\b|you\b)\w+"
    r"|(?<!i )(?<!i'll )\btell (?:nobody|no one)\b|\boff the record\b"
    r"|\b(?:nobody|no one) (?:else )?(?:should|must|may|can) (?:ever )?(?:know|hear|find out)\b"
)
_PASS_ON = re.compile(
    r"\b(?:nicht|niemande[mn]|keinem) (?:(?:das|davon|es) )?"
    r"(?:weitersagen|weitererzählen|verraten|sagen|erzählen)\b"
)
# One of these words protects what was said, however the sentence goes on. That costs a few quotes at most.
_SECRET_WORD = re.compile(
    r"\b(?:unter uns|between (?:us|you and me|the two of us)|geheim(?:e[mnrs]?|nis\w*|sache|(?:zu)?halten)?"
    r"|privat(?:e[mnrs]?|sache)?|secrets?)\b"
)
# Words for what was said, or that say what something is. Up to one of them a clause is about a thing.
_SAID = (
    r"(?:das|es|dies|alles|was|sache|gespräch|unterhaltung|that|this|it|everything|what|als|as"
    r"|ist|sind|is|are|soll\w*|bleib\w*|should|stay\w*)\b"
)
_THING = rf"^(?:(?!{_SAID})\S+ )*"
# The exceptions: these clearly describe something. Whatever is not listed is taken for a secret.
_DESCRIBED = re.compile(
    # Who or what is below us, but not "Behalt die Sache mit den Nachbarn unter uns".
    rf"^(?:(?!{_SAID}|(?:be)?halt|lass)\S+ )*(?:nachbarn|familie|leute|wohnung) unter uns\b(?! (?:be)?halten)"
    r"|\bunter uns (?:wohn|leb)\w*|^(?:\S+ ){0,2}(?:wohn|leb)\w* unter uns\b"
    r"|\b(?:difference|distance|wall|fence) between us\b"
    # "Meine private Nummer ist neu", "Play the song Secret Garden".
    rf"|{_THING}(?:(?:mein|dein|sein|ihr|unser)\w*|die|der|de[mn]|the|my|your|his|her|our|their)"
    r" (?:private|geheime)[mnrs]? \w+"
    rf"|^(?:play|spiel\w*)(?: (?!{_SAID})\S+)*"
    # "Mein Bruder macht das privat", "Ist das geheim?".
    r"|\b(?:macht|trifft|treffen)(?: \S+){0,2} privat$"
    r"|^(?:what's|(?:(?:was|what) )?(?:ist|sind|war|waren|is|are|was|were))"
    rf" (?:das|die|der|es|that|this|the|it)(?: (?!{_SAID})\S+)* (?:geheim|privat|private|geheimnis|secret)\b"
)
_CLAUSE_ENDS = re.compile(r" ?[.,!?;:] ?| (?:und|and(?! me\b)|aber|but|dass|weil|because) ")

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
    r"\b(?:das|die sache) (?:mit|was)\b|\b(?:that|the) thing (?:about|with)\b|\bthat (?:about|with|thing)\b"
    r"|\b(?:was ich|what i)\b"
)
_COURTESY = _words(
    "nein nee nö no nope danke thanks thank you gut good super yes genau merci bis später tschüss bye mir dir"
)
_KEEP_IT = re.compile(
    r"^(?:(?:behalte?|keep)\b"
    r"|(?:lass|leave) (?!(?:uns|mich|me|us)\b)(?!.*\b(?:weg|raus|out|sein|fallen|verschwinden)\b))"
)
_GONE = re.compile(r"\b(?:weg|raus|gone)\b")
# "ich war schon beim Zahnarzt" explains a request. With one of these words it may be one itself.
_MAY_ASK = re.compile(
    r"\b(?:nicht|kein\w*|nie|weg|raus|will|möchte|hätte|want|like|not|no|never|gone|away|anymore|soll|kann|should|can|stimmt|falsch|gelogen|wrong)\b|n't\b"
)
# "das mit dem Kaffee ..." and then "soll weg" or "stimmt nicht".
_WANTED_GONE = re.compile(r"\b(?:soll|sollte|muss|kann|should|must|has to|can)\b.*\b(?:weg|raus|gone)\b")
_WRONG = re.compile(r"\b(?:falsch|gelogen|wrong|a lie)\b")
_RIGHT = re.compile(r"\b(?:stimmt|wahr|true|right)\b")
_ENGLISH_MODAL = r"(?:(?:should|must|may|need)(?:n't)?|needs|ha(?:s|ve) to)"
# Who may know something: a wish about the quotes, not one to delete a fact.
# "merk dir das" is not among them: that asks Pebbo to know something.
_KNOWS = re.compile(
    r"\b(?:know\w*|kenn\w*|hear\w*|find out|remember\w*|save\w*|store\w*|wiss\w*|weisst?|erfähr\w*|erfahren"
    r"|hör(?:en?|s?t)|\w*speicher(?:n|s?t)|merk(?:en|s?t))\b"
    # "dass Tom das nicht wissen darf"
    rf"(?: {_MODAL}\b)?"
)
# That someone wants or allows it. "Tom weiss nicht, wo ..." only tells what is.
_WANTING = r"\b(?:will|wollen|möchten?|mag|hätten?|want|like)\b"
_WANTS_KNOWN = re.compile(
    rf"{_WANTING}.*\bdass (?!(?:ich|wir|man)\b)|\b(?:want|like)\b(?! to\b)"
    rf"|\b(?:{_MODAL}|{_ENGLISH_MODAL})\b"
)
# "Ich darf das nicht wissen", "I don't need to know" are about the speaker.
_I_MAY = re.compile(
    rf"\b(?:ich|wir|man|i|we) (?:(?:don't|never) )?(?:{_MODAL}|{_ENGLISH_MODAL})\b"
    rf"|\b{_MODAL} (?:ich|wir|man)\b"
)
# "Kein Hörspiel hören", "keine Musik von Leon hören", unlike "nichts von der Lampe hören".
_PLAYED = re.compile(r"\bhör(?:spiel|buch|büch)|\b(?:kein(?:en?)?|any|no) (?!one\b)\w+")
_OF_IT = re.compile(r"\b(?:davon|von|vom|about|of)\b")
# Where the reason starts when nobody wrote a comma: "Cancel the reminder because I ...".
_SUBJECT = re.compile(r"(?:ich|wir|er)|(?:i|we|he|she|they)(?:'\w+)?")
_BECAUSE = _words("because since as cause weil denn")
_PARTICLES = _words("an aus ab ein auf zu off on")
_SUBORDINATE = _words("dass ob wenn weil warum wieso wann")
_CAN_YOU = re.compile(r"(?:kannst|könntest|willst|würdest) du|(?:can|could|will|would) you")
# How many places are tried for that, so a long text cannot make the check slow.
_PLACES = 6
# The parts of "I no longer ..." that say nothing about the subject. Everything else must be in the fact.
_NO_LONGER = re.compile(r"\bmehr\b|\banymore\b|\bany more$|\bno longer\b")
# Not "keiner": "spielt keiner mehr Tennis" is about other people.
_NO = re.compile(r"nicht|kein(?:e|en|em|es)?|not|no")
_DENYING = _words("nichts nothing nie niemals never niemand niemanden niemandem keiner nobody none")
_CORRECTING = _words("ich wir i we dass that mehr anymore any more longer") | _ARTICLES
_WE = _words("ich wir i we")
_HAVE_OR_BE = {
    **dict.fromkeys(_words("habe hab haben hat have has"), "have"),
    **dict.fromkeys(_words("bin ist sind am is are"), "be"),
    **dict.fromkeys(_words("werde werden wird"), "become"),
    **{"mögen": "mag", "waren": "war", "were": "was"},
}
_AUXILIARY = _words("have be can kann will möchte muss must darf soll")
_SHORT_FORMS = (("n't", " not"), ("'m", " am"), ("'re", " are"))
_SEVERAL = re.compile(r"\b(?:und|sowie|oder|and|or)\b|,(?!\d| (?:aber|sondern|but)\b)")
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
# What turns a statement into its opposite: the whole of it, or only what follows.
_WHOLLY = frozenset(["nicht", "not", "weder", "neither"])  # and _DENYING
_WITHOUT = frozenset(["ohne", "without"])
_WITH = frozenset(["mit", "with"])
_NOT_WITHOUT = re.compile(r"\b(?:nicht|nie|niemals|not|never) (?:ohne|without)\b")
_NOT_WITH = re.compile(r"\b(?:nicht|not) (?:mit|with)\b|\bmit kein\w*|\bwith no\b")
_NOT_ONLY = re.compile(r"\b(?:nicht nur|not only|not just)\b")
_PART = re.compile(rf"(?:{NUMBER.pattern})|[^\W\d_]\w*|[,;.!?]")
_PART_ENDS = frozenset([*",;.!?", "aber", "but", "sondern"])
# "das mit dem Kaffee": what follows is the topic, not what was said to be there.
_TOPIC = re.compile(r"\b(?:das|sachen?|that|things?) (?:mit|with|about)\b")
# "dass ich dir von meinem Kaffee erzählt habe" says what was told, and nothing about the coffee.
_TELLS = _words("gesagt erzählt said told")
_PERFECT = re.compile(r"\bge\w+(?:t|en) (?:habe|haben|hat)\b")
# Words that two sentences can share without being about the same thing.
_FUNCTION_WORDS = (
    _FILLERS | _AND | _PREPOSITIONS | _ARTICLES | _TELLING | _NEVER | _PRONOUNS | _OWN
    | _words(
        "er sie ihn ihm ihr mir mich dir dich uns du ist sind war hat habe hab haben kein keine keinen "
        "nichts kann gern gerne am liebsten sehr viel mehr noch nur schon immer "
        "heute morgen gestern letzte letzten zuletzt gesagt he she his her you me is are was were has "
        "have had do does don't not no can very much more still only always "
        "today tomorrow yesterday said last mag mögen möchte will like likes love loves want"
    )
)  # fmt: skip
_ENDINGS = frozenset(["", *["e", "en", "er", "es", "em", "et", "est", "st", "t", "n", "s"]])
_ENDING = re.compile(r"(?:en|er|es|em|st|e|t|n|s)$")
# "Hund" and "Hunden", but not "Müll" and "Müller".
_NOUN_ENDINGS = _ENDINGS & _words("e en es n s") | {""}
_THEIRS = _words("sein seine seinen seinem seiner ihr ihre ihren ihrem ihrer his her their")
_ONE = _words("ein eine einen einem einer eines a an")
_MERGED = _words("am im beim vom zum zur")  # with an article in it
_SPEAKER = _words("ich wir mich mir uns sich i we me us myself")
# What a statement may say although the stored fact does not. All other words count.
_UNSAID = (
    _SPEAKER | _ONE | _FILLERS - _PREPOSITIONS | _GENITIVE - _words("deiner deines seiner ihrer dieser")
    | _ARTICLES - _words("alle alles all dein deine deinen your")
    | _words("dass unserem")
)  # fmt: skip


_SENTENCE_ENDS = re.compile(r" [.!?;:](?: |$)")
# How a German verb changes: "nehme, nimmt", "lese, liest", "fahre, fährt". An "h" in front of a
# consonant and the second of two equal letters are not heard.
_I_FOR_E = re.compile(r"ie(?=[hs])|i(?!e)")
_VERB_ENDING = re.compile(r"en?$|(?<=[lr])n$")
_IES, _ES = re.compile(r"(?<=\w\w)ies$"), re.compile(r"(ch|sh|[sxzo])es$")
_SILENT = re.compile(r"h(?=[^aeiouy])|(.)(?=\1)")


# The point in "am 12. Mai" ends no sentence. In "Ich komme am 12. Vergiss das." it does.
_DAY = re.compile(r"\b((?:am|vom|zum|beim|bis|der|den|dem) \d{1,2})\.(?= ([^\W\d_]+))")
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
    text = _DAY.sub(lambda day: day[1] if day[2] not in _FUNCTION_WORDS | _ASKING else day[0], text)
    text = _BY_NO_MEANS.sub("nicht", _NOTHING_BUT.sub(" ", text))
    text = _STRIKE.sub("remove", re.sub(r"\bget rid of\b", "remove", text))
    text = re.sub(r"\bmind (forget|delet|remov)(?:t?ing)\b", lambda m: _MIND[m[1]], text)
    tokens: list[str] = []
    first, polite = "", False  # How this clause starts, and whether it says "bitte".
    joining = False
    for found in _TOKEN.findall(text):
        if found in _INFINITIVES and polite and first in ("meine", "unsere", "unser"):
            # "Meine Adresse bitte vergessen" is a request, "Meine Eltern vergessen" is not.
            tokens += ["kannst", "du"]
        if found in _ENDS or found == "," or found in _AND or found in _INFINITIVES:
            first, polite = "", False
        else:
            first = first or ("" if found in _FILLERS else found)
            polite = found == "bitte" or (polite and found not in _NOT_POLITE)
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


@lru_cache(maxsize=1024)
def _thing(word: str) -> tuple[bool, bool, bool]:
    """Whether a word is an English thing, a German one, an entry. Kept, because a clause is read often."""
    patterns = (_ENGLISH_THING, _GERMAN_THING, _ENTRY)
    english, german, entry = (pattern.fullmatch(word) is not None for pattern in patterns)
    return english, german, entry


def _is_thing(words: Sequence[str], verb: _Verb) -> bool:
    """Whether these words name a reminder, a device or an entry, not something that was told."""
    for index, word in enumerate(words):
        english, in_german, is_entry = _thing(word)
        entry = verb != "forget" and (
            is_entry or (word in ("entry", "entries") and words[index - 1] == "calendar")
        )
        if not (english or entry or in_german):
            continue
        before, after = words[:index], words[index + 1 :]
        if any(w in _TELLING for w in before):
            return False
        # "an" is a preposition in German and an article in "set an alarm".
        article = before[-1:] == ["an"] and (english or word in ("appointment", "event"))
        if _follows_preposition(before) and not article:
            continue
        german = in_german and not _is_english(before)
        if english and not german and _is_compound(word, after):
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


def _is_compound(thing: str, after: Sequence[str]) -> bool:
    """Whether an English thing only describes what follows: "my light allergy", "my music teacher's number".

    A plural never does, and "reminder" and "timer" hardly ever. Speech recognition leaves out commas, so it
    is no compound either if a sentence follows: "delete the alarm nobody needs", "... Tom set".
    """
    if thing.startswith(("reminder", "timer")) or (thing.endswith("s") and thing != "tvs"):
        return False
    end = next((i for i, word in enumerate(after) if word in _AFTER_THING | _ENDS or word == ","), len(after))
    if not end or any(word in _FINITE | _TELLING or _NOBODY.fullmatch(word) for word in after[:end]):
        return False
    return not (after[end : end + 1] and after[end] in _SENTENCE_FOLLOWS)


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
    talk = _CONVERSATION.fullmatch(" ".join(words))
    if talk is not None and talk["which"] in _ARTICLES:
        return True
    if words[0] in _PRONOUNS:
        return len(words) == 1 or words[1] in _AFTER_PRONOUN
    if _TOLD_THING.match(" ".join(words[:3])):  # "die Sache mit Tom"
        return True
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
        lead = " ".join(_lead(before))
        if _NOT_WANTED.search(lead):
            return None
        if _NOT_ASKED.search(lead) and not _ASKED_TO.search(lead):
            return None if _DO_NOT.search(lead) else False
        if _is_about_others(_lead(before), after):
            return False
        if parts[0] and _NOTHING.fullmatch(parts[0][0]):
            return None
        if parts[0][:1] == ["to"]:
            return False
        if parts[0][:1] == ["about"]:
            parts[0] = parts[0][1:]
    elif (before and before[-1] in _GERMAN_SUBJECTS) or (after and after[0] in _GERMAN_SUBJECTS - {"sie"}):
        return False
    elif words[index] == "vergesst" and "ihr" in [*before, *after[:1]]:
        return False  # "Ihr vergesst immer alles"
    elif _is_negated(parts[0]):
        return None
    if verb == "forget" and _MYSELF.match(" ".join(after)):
        return False
    if len(parts[0]) == 1 and parts[0][0] in _REFERRING and verb != "forget":
        return _refers_to_told(before)
    return _means_memory(parts, verb)


def _lead(before: Sequence[str]) -> Sequence[str]:
    """What stands in front of a verb in the same clause."""
    start = max((i + 1 for i, word in enumerate(before) if word in _ENDS or word == ","), default=0)
    return before[start:]


def _is_about_others(lead: Sequence[str], after: Sequence[str]) -> bool:
    """Whether "forget" tells what some people do: "my kids forget everything", "Tom and Anna forget"."""
    lead = list(dropwhile(lambda word: word in _COURTESY | _AND, lead))
    starts = [0]
    if lead and lead[0] in _ASKING | _NOISE:
        # "turn off the light my kids forget it", not "turn off my lights forget it"
        ends = range(2, min(len(lead), 2 * _PLACES))
        starts = [i for i in ends if _is_spared(lead[:i], None, False) and not _is_thing(lead[i:], "delete")]
    # After "and" the same people go on, unless it is about what was said.
    goes_on = not _WHAT_I_SAID.match(" ".join(after))
    texts = [" ".join(lead[start:]) for start in starts]
    return any(_THEY_FORGET.search(text) or (goes_on and _THEY_ALSO_FORGET.search(text)) for text in texts)


def _refers_to_told(before: Sequence[str]) -> bool:
    """What "lösch sie" means, as far as the sentence says: "Meine Adresse, lösch sie wieder".

    After "Soll ich die Erinnerung löschen?" it is the reminder. Only the action agent sees that.
    """
    return any(_is_told(part) or _is_item(part) for part in _clauses(before))


def _infinitive(words: Sequence[str], index: int, verb: _Verb, please_not: bool = False) -> bool | None:
    """Like :func:`_imperative` for "Kannst du das wieder vergessen?" and "Das bitte vergessen!"."""
    if index + 1 < len(words) and _HAVE_AFTER.fullmatch(words[index + 1]):
        return False
    words, index = words[max(0, index - _REACH) :], min(index, _REACH)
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
    told = clause.split()
    inside = next((i for i, word in enumerate(told) if word in _SUBORDINATE), None)
    if inside is not None and not any(w in _FINITE or re.fullmatch(_HAVE, w) for w in told[inside:]):
        return False  # "Es nervt, dass meine Eltern das vergessen"
    if lead is None:
        if not _is_plain_infinitive(sentence, words[index + 1 : index + 2], verb):
            return False
        return _means_memory(_parts(sentence.split()), verb)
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


def _is_plain_infinitive(before: str, after: Sequence[str], verb: _Verb) -> bool:
    """Whether "Das bitte vergessen!" asks for it. "Das vergessen viele" and "Meine Eltern vergessen" tell.

    The infinitive of a request ends its clause. "Meine ..." could still be who forgets, so there
    "bitte" has to say that it is a request, see :func:`_tokens`.
    """
    first = before.split()[:1]
    if not first or first[0] not in (_PRONOUNS | _OWN) - {"was", "what"}:
        return False
    if _ASKS_FIRST.search(before) or _SOMEONE_WILL.search(before):
        return False
    if first[0] in ("meine", "unsere", "unser") and verb != "delete":
        return False
    if not after or after[0] in _ENDS | _AND | {","} | _AFTER_REQUEST:
        return True
    return first[0] in _PRONOUNS | {"alles"} and after[0] in _TELLING - _words("ich wir i we")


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


def _asks_for_secrecy(text: str) -> bool:
    """ "Behalt das für dich" gives up the quotes. It does not ask to delete a fact."""
    if _SECRET.search(text) or (_DO_NOT_KEEP.search(text) and _TELL_ON.search(text)):
        return True
    if any(_SECRET_WORD.search(_DESCRIBED.sub(" ", clause)) for clause in _CLAUSE_ENDS.split(text)):
        return True
    return _PASS_ON.search(text) is not None and not (
        _FOR_SOMEONE.search(text) or re.search(r"\b(?:ich|wir|er)\b", text)
    )


def _asks_to_delete(words: Sequence[str], please_not: bool = False) -> bool:
    """Whether these words ask Pebbo not to know something any more: "vergiss das", "merk dir das nicht"."""
    text = " ".join(words)
    return (
        (_DO_NOT_KEEP.search(text) is not None and not _TELL_ON.search(text))
        or _wishes(text) is True
        or _asks_not_to_keep(words)
        or True in _verbs(words, please_not)
    )


class _Statement(NamedTuple):
    """Something said as a whole. A fact that says it begins with one of the words ``first``: the verb after
    "ich", otherwise whom or what it is about. Without any, that is not known."""

    text: str
    first: tuple[str, ...]


class _Topic(NamedTuple):
    """What "das mit ..." names, each word with whether it stands without an article, as names do.

    In "meine Angst vor Hunden" the core is "Angst", in "den Geburtstag meiner Schwester" "Geburtstag".
    """

    core: tuple[tuple[str, bool], ...]
    aside: tuple[tuple[str, bool], ...]


@dataclass(frozen=True)
class Request:
    """What a sentence says about forgetting and deleting.

    The action agent picks the ``forget`` tool and a fact, and can be wrong about both. So a fact is only
    deleted if the sentence itself gives a reason to: it asks to forget (:attr:`asks`), or it says that
    this fact has stopped being true (:meth:`corrects`). Whatever else it says deletes nothing.
    """

    # It asks to forget something the person told Pebbo: "vergiss das", "das mit dem Kaffee soll weg".
    asks: bool
    # It asks for that, or to keep something secret. Then no quote is used any more, see
    # :func:`gives_up_quotes`.
    gives_up_quotes: bool
    # Something is explicitly not to be forgotten or deleted: "Vergiss nicht, dass ...".
    keeps: bool
    # Nothing but a request about a reminder, a device or an entry of a list.
    everyday: bool
    # Whether something is said besides that is no plain explanation, so it is worth asking.
    unclear: bool
    # Whether it asks to forget everything.
    everything: bool
    # Whether it says what is to be forgotten. "Vergiss das" and "Forget what I said" do not.
    names_topic: bool
    # The content words of what is to be forgotten, or of what was said with "Vergiss das".
    topic: frozenset[str]
    # The content words that are only in what is to be kept, in an ordinary request or in its reason.
    spared: frozenset[str]
    # Whether it excludes something: "..., aber nicht ...".
    excludes: bool
    # What it says next to "Vergiss das", clause by clause: "Ich trinke Kaffee. Vergiss das." Next to a
    # whole statement that is to be forgotten there is nothing here: "..., ich wohne jetzt in Basel" holds.
    statements: tuple[str, ...]
    # The only thing it says besides requests. That may be a correction.
    statement: str
    # Whether what is to be forgotten is itself negated: "Vergiss, dass ich keinen Kaffee mag".
    negated: bool
    # What is to be forgotten, clause by clause, and whether the clause is a whole statement ("dass ich
    # Kaffee trinke") or only names a topic ("das mit dem Kaffee").
    claims: tuple[tuple[str, bool], ...]
    # The statements that are to be forgotten, or what was said with "Vergiss das". "dass ich Hunde und Katzen
    # mag" is three: about both, about dogs and about cats.
    complete: tuple[_Statement, ...]
    # What is only named, clause by clause.
    topics: tuple[_Topic, ...]

    def allows_deleting(self, what: str) -> bool:
        """Whether a fact that the agent describes as ``what`` may be deleted after this sentence.

        The stored fact is checked after that, see :meth:`permits`.
        """
        if not self.asks:
            return _NO_LONGER.search(self.statement) is not None
        named = content_words(what)
        return not _shared(named, self.spared) or bool(_shared(named, self.topic))

    def permits(self, fact: str) -> bool:
        """Whether the sentence is a reason to delete this stored fact, however the agent came to it."""
        return self.asks or self.corrects(fact)

    def corrects(self, fact: str) -> bool:
        """Whether the sentence says that a fact is no longer true: "Ich trinke keinen Kaffee mehr"."""
        return _is_no_longer(self.statement, fact)

    def covers(self, fact: str) -> frozenset[str]:
        """The words of a stored fact that the sentence names outside of what it spares."""
        words = content_words(fact)
        if self.states(fact):
            return frozenset(words)
        said = subject_words(" ".join(statement.text for statement in self.complete))
        return _shared(words, said) | (words & content_words(" ".join(self._named(fact))))

    def _named(self, fact: str) -> set[str]:
        """The words of a stored fact that a topic names, if it names what the topic is about."""
        found: set[str] = set()
        known = _said(fact)
        for topic in self.topics:
            core, aside = (
                {there for there in known if any(_names(word, there, bare) for word, bare in words)}
                for words in topic
            )
            found |= core | aside if core else set()
        return found

    def states(self, fact: str) -> bool:
        """Whether what was said as a whole is this fact, not only a word of it.

        "Ich habe Angst vor dem Zahnarzt. Vergiss das." is about "Hat Angst vor dem Zahnarzt", "Ich war
        beim Zahnarzt. Vergiss das." is not.
        """
        return self.corrects(fact) or _is_meant(self.complete, fact)

    def means(self, fact: str) -> bool:
        """Whether the sentence itself leads to this fact. A bare "Vergiss das" does not."""
        return self.everything or self.states(fact) or (self.names_topic and bool(self.covers(fact)))

    def contradicts(self, fact: str) -> bool:
        """Whether what is to be forgotten says the opposite of a stored fact (decision 167).

        "Vergiss, dass ich Kaffee mit Zucker trinke" is not about "Trinkt Kaffee ohne Zucker", although
        it shares all its words. If the sentence says several things, the one closest to the fact counts.
        """
        if self.corrects(fact):
            return False
        claims = [_opposed(text, fact, whole=whole) for text, whole in self.claims]
        others = [_opposed(text, fact, whole=True) for text in self.statements]
        # What is only said besides can speak for the fact, but not against it.
        closest = max(claims + [other for other in others if not other[1]], default=(0, False))
        return closest[1]

    def resembles(self, fact: str) -> bool:
        """Whether a topic only has something to do with a stored fact: "das mit Martina", "Martin"."""
        texts = (*(text for text, _whole in self.claims), *self.statements)
        return self.names_topic and not self.covers(fact) and any(_is_like(text, fact) for text in texts)

    def differs(self, fact: str) -> bool:
        """Whether something is to be forgotten that has to do with a stored fact, but is not that fact, or
        only one of several things in it (decision 167, see :func:`_is_meant`)."""
        if self.everything or self.states(fact):
            return False
        if named := self._named(fact):
            # All of "Adresse ist Seeweg 1, 3000 Bern" is about the address.
            about, *value = " ".join(_said(fact)).split(" be ")
            single = len(value) == 1 and named.issuperset(
                word for word in re.findall(r"\w\w+", about) if content_words(word)
            )
            return not single and _lists_more(fact, named)
        return any(_is_like(statement.text, fact) for statement in self.complete)

    @property
    def is_bare(self) -> bool:
        """Whether it only says "das": "Vergiss das", "Ich habe einen Hund. Vergiss das."."""
        return not (self.names_topic or any(whole for _text, whole in self.claims))

    def names_rather(self, lost: str, fact: str) -> bool:
        """Whether it may name what the sentence ``lost`` was about, and not ``fact``.

        "Fussballtraining" is a word of "Mein Fussballtraining ist am Dienstag". "Spielt Fussball" only
        shares a part of it. If both only do, nobody can tell. What ``lost`` itself asked to forget is no
        fact that could be meant.
        """
        request = read_request(lost)
        words = content_words(lost) - (request.topic if request.asks else frozenset())
        known = content_words(fact)
        for word in self.topic:
            here, there = _closeness(word, known), _closeness(word, words)
            if there and here <= there and here < 2:
                return True
        # "Vergiss, dass ich keinen Kaffee trinke" does not name "Trinkt Kaffee".
        denied = _is_negative(_tokens(lost)) and not _is_negative(_tokens(fact))
        return bool(words) and self.negated and denied

    def protects(self, fact: str) -> bool:
        """Whether a stored fact must stay, whatever words the agent used for it.

        It is about a reminder that is cancelled or about what is to be kept, or the sentence only
        says what to keep ("alles ausser meiner Adresse"), so nothing tells whether this is it.
        """
        if self.corrects(fact):
            return False
        return bool(_shared(content_words(fact), self.spared)) or (self.excludes and not self.topic)


# A tool that is called without a sentence, by a test or after an approval, was asked for by its caller.
_NOTHING_SAID = Request(
    asks=True,
    gives_up_quotes=True,
    keeps=False,
    everyday=False,
    unclear=False,
    everything=True,
    names_topic=False,
    topic=frozenset(),
    spared=frozenset(),
    excludes=False,
    statements=(),
    statement="",
    negated=False,
    claims=(),
    complete=(),
    topics=(),
)


def gives_up_quotes(text: str) -> bool:
    """Whether a sentence is a reason to use none of the person's quotes any more.

    The same rule with and without the ``forget`` tool. Only a turn without any words says nothing here,
    while a tool that is called without a sentence was asked for by its caller.
    """
    return bool(text.strip()) and read_request(text).gives_up_quotes


def read_request(text: str) -> Request:
    """Tell apart, clause by clause, what is to be forgotten and what is not."""
    if not text:
        return _NOTHING_SAID
    words = _tokens(text)
    joined = " ".join(words)
    clauses = _separate(_requests(joined))
    whole = _asks_to_delete(words, _PLEASE_NOT.search(text) is not None)
    secret = _asks_for_secrecy(joined)
    given_up = whole or secret or _may_not_be_known(clauses)

    # On its own a clause may look like a request: "my parents are old and | forget things".
    # And "vergiss es" on its own is one, but not in "Vergiss es, ich mach das selbst".
    others = not whole and (
        _MYSELF.search(joined) is not None
        or any(
            word in _ENGLISH
            and _is_about_others(_lead(words[max(0, i - _REACH) : i]), words[i + 1 : i + _REACH])
            for i, word in enumerate(words)
        )
    )
    forgets = whole or (not others and any(True in _verbs(clause) for clause in clauses))

    def verbs(clause: Sequence[str]) -> set[bool | None]:
        return _verbs(clause) - {True} if others else _verbs(clause)

    keeps = (
        None in _verbs(words, _PLEASE_NOT.search(text) is not None)
        or _wishes(joined) is None
        or _LEST.search(joined) is not None
    )
    spared: set[str] = set()
    asked, asking, excludes, ordinary = False, False, False, False
    previous: bool | None = None
    before = 0  # How many other clauses come before the first of these:
    wanted: list[list[str]] = []  # The clauses that ask to forget.
    elsewhere: list[list[str]] = []  # "mach das Licht aus", as another request.
    besides: list[list[str]] = []
    for clause in clauses:
        said_so = " ".join(clause)
        kept = _KEEP_IT.search(said_so) is not None and not _asks_for_secrecy(said_so)
        # "Keep that, if you can, private" is no "keep that".
        keeps = keeps or (kept and not secret)
        kept = kept or _is_left_out(clause) or (_is_exception(clause) and (forgets or bool(previous)))
        is_spared = kept or _is_spared(clause, previous, forgets)
        # "Lösch die Erinnerung und das mit dem Kaffee": the second is to be deleted as well.
        listed = forgets and ordinary and _is_noun_phrase(clause) and None not in verbs(clause)
        is_spared = is_spared and (kept or not listed)
        ordinary = is_spared and not kept and None not in verbs(clause)
        excludes = excludes or kept or None in verbs(clause)
        asking = True in verbs(clause) or (asking and _goes_on(clause))
        if is_spared:
            spared |= subject_words(" ".join(clause))
            if not _NOISE.isdisjoint(content_words(clause[0])):
                elsewhere.append(clause)
        else:
            before = len(besides) if asking and not wanted else before
            (wanted if asking else besides).append(clause)
        asked = asked or (is_spared and not kept)
        previous = is_spared
    question = "?" in words
    sentences = _SENTENCE_ENDS.split(joined)
    wish, last = False, ""
    for index, clause in enumerate(besides):
        # "Ich habe Angst vor Hunden | Katzen. Vergiss das."
        here, begun_with = " ".join(clause), last if index < before and not wish else ""
        goes_on = begun_with != "" and any(begun_with in s and here in s for s in sentences)
        last = here
        # "Merk dir nicht, dass ich Tennis spiele": what goes on with a wish belongs to it.
        wish = (
            (wish and clause[0] in ("dass", "that", "was", "what"))
            or (forgets and not goes_on and _is_noun_phrase(clause))
            or (not others and _asks_to_delete(clause))
            or (not question and _is_taken_back(clause, asked))
        )
        if wish:
            wanted.append(clause)
    if asked and not _wishes(joined):
        # "Lösch die Erinnerung, mein Bruder ...": as a whole that may look like a list of two objects.
        whole = False
    if whole and not wanted:
        # "Ich will, dass du meine Adresse vergisst": only the clauses together ask for it.
        wanted = [clause for clause in besides if not _explains(clause)]
    rest = [clause for clause in besides if clause not in wanted]
    asks = whole or bool(wanted)
    names_topic = any(map(_names_topic, wanted))
    claims = [_claim(clause) for clause in wanted]
    if not names_topic:
        # "Dass ich in Bern wohne, kannst du vergessen"
        claims += [_claim(clause) for clause in rest if clause[0] in ("dass", "that")]
    whole_claims = {claim for claim, is_whole in claims if is_whole}
    told = [clause for clause in clauses if clause not in elsewhere]
    spoken = _statements(told, whole_claims, sentences)
    besides_it = {" ".join(clause) for clause in rest}
    claims += [(part, True) for parts, *_ in spoken for part in parts[1:] if part in besides_it]
    # "Vergiss das mit dem Kaffee und dass ich ...", but not "..., weil ich umgezogen bin".
    first = next((i for i, clause in enumerate(clauses) if _claim(clause)[0] in whole_claims), len(clauses))
    named = [
        clause
        for i, clause in enumerate(clauses)
        if clause in wanted
        and not _claim(clause)[1]
        and (i < first or True in _verbs(clause) or _TOLD_THING.search(" ".join(clause)))
    ]
    if not (names_topic or whole_claims or asked):
        # "Ich habe einen Hund und eine Katze. Vergiss das."
        begun = [next((c for c in rest if " ".join(c) in s), None) for s in sentences]
        spoken = _statements(told, {" ".join(clause) for clause in begun if clause}, sentences)
    complete = tuple(said for parts in spoken[:_REACH] for said in _complete(*parts))[:_REACH]
    topic = {word for clause in wanted for word in subject_words(" ".join(clause))}
    said = {word for clause in rest for word in subject_words(" ".join(clause))}
    if asked or excludes:
        spared |= said
    else:
        # Nothing else is asked for, so it can only be about that: "Ich trinke Kaffee. Vergiss das."
        topic = topic or said
    everything = _EVERYTHING.search(" ".join(" ".join(clause) for clause in wanted)) is not None
    # A question, a condition or a second statement leaves open what is still true.
    certain = len(rest) == 1 and not (question or keeps or excludes)
    return Request(
        asks=asks,
        gives_up_quotes=asks or given_up,
        keeps=keeps,
        everyday=asked and not (besides or asks or given_up or keeps),
        unclear=not (asked or keeps) or any(not _explains(clause) for clause in rest),
        everything=everything,
        names_topic=names_topic,
        topic=frozenset(topic),
        spared=frozenset(spared - topic),
        excludes=excludes,
        statements=() if asked or whole_claims else tuple(" ".join(clause) for clause in rest),
        statement=" ".join(rest[0]) if certain else "",
        negated=any(map(_is_negative, wanted)),
        claims=tuple(claims),
        complete=complete,
        topics=tuple(_topics(named)),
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
            if found and len(part) > 1 and part[0] in _BECAUSE and _is_spared(found[-1], None, False):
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
        if _is_spared(clause[:index], None, False) and None not in _verbs(clause[:index]):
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
    index = next((index for index in places if _is_spared(clause[:index], None, False)), 0)
    index += bool(index) and clause[index] in _PARTICLES
    return index if index < len(clause) else 0


def _shared(words: Iterable[str], others: Iterable[str]) -> frozenset[str]:
    """The ``words`` that are also in ``others``, see :func:`_same`."""
    others = tuple(others)
    return frozenset(word for word in words if any(_same(word, other) for other in others))


def _closeness(word: str, others: Iterable[str]) -> int:
    """2 if ``word`` is one of ``others``, 1 if it only belongs together with one, 0 if it does not."""
    others = tuple(others)
    if any(_inflected(word, other) for other in others):
        return 2
    return int(any(_same(word, other) for other in others))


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


def _names(said: str, stored: str, bare: bool) -> bool:
    """Whether a topic names a word of a fact: the same one, or one that is a part of the other, such as
    "Fussball" and "Fussballtraining". Without an article it may be a name: "Simon" is not "Simone"."""
    if _same_word(said, stored) or (not bare and _inflected(said, stored, _NOUN_ENDINGS)):
        return True
    shorter, longer = sorted((said, stored), key=len)
    return len(shorter) >= 5 and shorter in longer and len(longer) - len(shorter) >= 3


def _topics(clauses: Sequence[list[str]]) -> list[_Topic]:
    """What each clause names. The core ends in front of the next preposition, article or possessive."""
    found: list[_Topic] = []
    determiner, goes_on = "", False
    for clause in clauses:
        words = _named_in(clause)
        core: list[tuple[str, bool]] = []
        aside: list[tuple[str, bool]] = []
        # "meine Angst vor Hunden | Katzen", but not "meine Adresse in Bern | meine Telefonnummer"
        ended = goes_on and words == clause and words[0] != determiner and not _verbs(clause)
        bare = True
        for word in words:
            if word in _PREPOSITIONS | _ARTICLES | _GENITIVE:
                ended = ended or bool(core)
                bare = word in _PREPOSITIONS - _MERGED
                determiner = determiner if core or aside or bare else word
            elif subject_words(word):
                whose = word.endswith("'s")
                (aside if ended or whose else core).append((word.removesuffix("'s"), bare and not whose))
        goes_on = ended
        if core or (aside and not found):
            found.append(_Topic(tuple(core or aside), tuple(aside)))
        elif aside:
            found[-1] = _Topic(found[-1].core, found[-1].aside + tuple(aside))
    return found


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


def _is_taken_back(clause: list[str], asked: bool) -> bool:
    """ "das mit dem Kaffee soll weg" and "what I said about coffee is wrong", not "der Hund muss raus".

    Next to an ordinary request, that something is wrong may only be the reason for it.
    """
    clause = list(dropwhile(lambda word: word in _COURTESY, clause))
    text = " ".join(clause)
    if not (_TOLD_THING.match(text) or (clause[:1] == ["das"] and clause[1:2] and clause[1] in _ABOUT)):
        return False
    if _WANTED_GONE.search(text):
        return not _is_negative(clause)
    return not asked and bool(_RIGHT.search(text) if _is_negative(clause) else _WRONG.search(text))


def _is_negative(words: Sequence[str]) -> bool:
    return any(_NO.fullmatch(word) or word in _DENYING or word.endswith("n't") for word in words)


def _may_not_be_known(clauses: list[list[str]]) -> bool:
    """Whether it is about who may know something: "Tom darf das nicht wissen"."""
    sentences: list[list[str]] = []
    for clause in clauses:
        # "Ich will nicht, | dass jemand davon weiss" is one wish.
        if sentences and clause[0] in ("dass", "that") and re.search(_WANTING, " ".join(sentences[-1])):
            sentences[-1] += clause
        else:
            sentences.append(list(clause))
    return any(_may_not_know(" ".join(sentence)) for sentence in sentences)


def _may_not_know(text: str) -> bool:
    """ "Tom darf nichts davon wissen", "I don't want anyone to know", not "Tom weiss nicht, wo ..."."""
    text = _I_MAY.sub(" ", text)
    start = 0
    for known in _KNOWS.finditer(text):
        wish, start = text[start : known.end()], known.end()
        # What the kids should not hear is the music, and no secret. In English it comes after the verb.
        sound = text[known.start() :] if known.group().startswith("hear") else wish
        about = _OF_IT.search(sound)
        heard = known.group().startswith(("hör", "hear")) and (
            any(any(_thing(word)[:2]) for word in sound[: about.start() if about else None].split())
            or (_PLAYED.search(sound) is not None and about is None)
        )
        if _is_negative(wish.split()) and _WANTS_KNOWN.search(wish) and not heard:
            return True
    return False


def _is_no_longer(statement: str, fact: str) -> bool:
    """Whether a clause says that a fact has stopped being true: "ich trinke keinen Kaffee mehr".

    Every word of it must be in the fact. Whoever drinks no coffee any more does not drink it with sugar
    either. But "heute", "muss" or a name that the fact does not have makes it about something else. And
    it must name what the fact is about, not only its verb: "ich spiele nicht mehr" is not about tennis, and
    "ich habe keine Angst mehr" does not say of what.
    """
    said, stored = _plain_words(statement), _plain_words(fact)
    if not _NO_LONGER.search(statement) or not any(map(_NO.fullmatch, said)):
        return False
    # "Trinke ich keinen Kaffee mehr" is a question, also when nobody wrote the question mark.
    if not stored or any(map(_NO.fullmatch, stored)) or (said[1:2] and said[1] in _WE):
        return False
    mine = any(word in _WE for word in said)
    said = [word for word in said if word not in _CORRECTING and not _NO.fullmatch(word)]
    # Facts start with their verb: "Mag Kaffee". Without it "kein Kaffee mehr" may be about the shopping.
    if not any(_inflected(word, stored[0]) for word in said):
        return False
    others = [word for word in stored[1:] if word not in _ARTICLES | _PREPOSITIONS]
    others = [word for word in others if content_words(word)] or others
    named = [any(_inflected(word, other) for word in said) for other in others]
    # After "is", "has" or "can" the next word is still no more than a verb: "Is working on a novel".
    if others and not (all(named) if stored[0] in _AUXILIARY else any(named)):
        return False
    if (_SEVERAL.search(fact.lower()) or not mine) and not _says_all(statement, fact):
        return False
    return all(any(_inflected(word, other) for other in stored) for word in said)


def _claim(clause: list[str]) -> tuple[str, bool]:
    """What a clause that asks to forget says about it, and whether that is a whole statement."""
    for index, word in enumerate(clause):
        rest = clause[index + 1 :]
        said = " ".join(rest)
        if word == "dass":
            # "Ich will, dass du meine Adresse vergisst"
            return said, _TELLS.isdisjoint(rest) and rest[:1] != ["du"]
        if not rest or word not in ("that", "forget", "remember"):
            continue
        # "forget my sister is called Lea" and "forget Tom likes tea", not "forget what she is called"
        after = _after_forget(clause)
        subject = _SUBJECT.fullmatch(rest[0]) is not None or bool(after and not _is_noun_phrase(after))
        if subject or (word == "that" and (rest[0] in _OWN or (len(rest) > 2 and rest[0] not in _ABOUT))):
            # "forget that I ...", "forget I ...", "forget that Tom likes tea", not "that thing about ..."
            return said, _TOLD_THING.search(f"{word} {said}") is None and _TELLS.isdisjoint(rest)
    return _TOPIC.sub(" ", " ".join(clause), count=1), False


def _after_forget(clause: Sequence[str]) -> list[str]:
    """What comes right after "forget" or "don't remember", unless that is "about", "that" or "what"."""
    index = next((i for i, word in enumerate(clause) if word in ("forget", "remember")), len(clause))
    rest = list(clause[index + 1 :])
    if not rest or rest[0] in _PRONOUNS | _TELLING | _ABOUT | _REFERRING | {"everything", "all"}:
        return []
    return [] if _TOLD_THING.search(" ".join(rest)) or rest[-1] in _NOISE else rest


def _statements(
    clauses: Sequence[list[str]], claims: Collection[str], sentences: Sequence[str]
) -> list[tuple[list[str], bool, bool]]:
    """Each whole statement with the clauses that go on with it in the same sentence, whether those may be
    statements of their own, and whether its verb comes last.

    "dass ich Hunde | Katzen mag" may be two. "dass mein Bruder | der in Bern wohnt | krank ist" is one.
    """
    found: list[tuple[list[str], bool, bool]] = []
    for clause in clauses:
        text = " ".join(clause)
        claim = _claim(clause)[0]
        if claim in claims:
            found.append(([claim], "dass" in clause, "dass" in clause))
            continue
        if not found or True in _verbs(clause) or _TOLD_THING.search(text):
            continue
        parts, apart, last = found[-1]
        # "weil ich umgezogen bin" and "ich wohne jetzt in Basel" are not what is to be forgotten.
        if any(map(_SUBJECT.fullmatch, clause)) or not any(parts[0] in s and text in s for s in sentences):
            continue
        parts.append(text)
        found[-1] = parts, apart and not _goes_on(clause), last
    return found


def _complete(parts: Sequence[str], apart: bool, last: bool) -> list[_Statement]:
    """The statements in a sentence with several parts. All of it together always is one.

    A part is one of its own only if it surely stands alone. "Katzen" in "Angst vor Hunden und Katzen habe"
    does not, and in "dass Tom und Anna in Bern wohnen" nothing is said about Tom alone before the end.
    """
    whole = " ".join(parts)
    begin, said = whole.split()[0], _said(whole)
    if begin.split("'")[0] in _WE:
        found = [_Statement(whole, tuple(said[-1:] if last else said[:1]))]
    elif begin in _ARTICLES and not last and _FINITE.isdisjoint(whole.split()):
        return [_Statement(whole, ())]  # "forget my alarm code"
    else:
        about = [word for word in said if word not in _FUNCTION_WORDS]
        return [_Statement(whole, (*said[:1], *about[:1]))]
    if not apart or len(parts) == 1:
        return found
    run: list[list[str]] = []
    for part in parts:
        run.append(part.split())
        end = run[-1][-1]
        if end not in _FINITE and end not in _HAVE_OR_BE and part is not parts[-1]:
            continue
        # The verb at the end belongs to all of them: "Kaffee und Tee trinke", "gern Sport getrieben habe".
        verb = run[-1][-2:] if _PERFECT.search(part) else run[-1][-1:]
        if len({_PREPOSITIONS.isdisjoint(words) for words in run}) == 1:
            texts = [*(" ".join(words + verb) for words in run[:-1]), part]
            found += [_Statement(text, (_HAVE_OR_BE.get(end, end),)) for text in texts]
        run = []
    return found


def _is_meant(statements: Iterable[_Statement], fact: str) -> bool:
    """Whether one of the statements is a stored fact, or all of them together (decision 167).

    Every word of it is in the fact. The fact begins with the same verb, or with the same person or thing.
    And what only the fact says is no more than a detail, such as "mit Zucker" for "Trinkt Kaffee mit
    Zucker": no other thing in a list, no other number than "ein" and no "nicht".
    """
    stored = _said(fact)
    named: set[str] = set()
    for text, first in statements:
        said = set(_said(text))
        if not (said and stored) or _opposed(text, fact, whole=True)[1]:
            continue
        begins = not first or any(_same_word(word, stored[0]) for word in first)
        # "dass ich am 12. Mai Geburtstag habe" is "Geburtstag ist am 12. Mai".
        if not begins and first[0] in ("have", "be") and stored[1:2] == ["be"]:
            begins = any(_same_word(word, stored[0]) for word in said)
            said -= {"have", "be"}
        there = {word for word in stored if any(_same_word(other, word) for other in said)}
        if ("have" in stored[:1] or "be" in stored[:2]) and _SEVERAL.search(fact.lower()) is None:
            # "Hat" and "ist" say nothing on their own.
            telling = (w for w in stored[1:] if w != "be" and w not in _FUNCTION_WORDS | _THEIRS)
            begins = begins and next((w for w in telling if not NUMBER.fullmatch(w)), stored[0]) in there
        one = _ONE.isdisjoint(_parts_of(text)) or not _ONE.isdisjoint(_parts_of(fact))
        if begins and one and all(any(_same_word(word, other) for other in stored) for word in said):
            named |= there
    return bool(named) and not _lists_more(fact, named)


def _lists_more(fact: str, named: Collection[str]) -> bool:
    """Whether a fact lists several things, and one of them is not named."""
    begin, *more = _SEVERAL.split(fact.lower(), maxsplit=1)
    # "Trinkt Tee und Kaffee" begins with a verb, "Tee und Kaffee" does not.
    words = _said(fact)[len(_said(begin)) > 1 :]
    return bool(more) and any(word not in named for word in words if word not in _FUNCTION_WORDS)


def _opposed(claim: str, fact: str, *, whole: bool) -> tuple[int, bool]:
    """How many words a claim shares with a stored fact, and whether it says the opposite of it.

    It does if a shared word is denied in only one of them, or if they give different numbers. Which
    words mean the opposite of each other ("mag" and "hasst") is not known.
    """
    said, stored = _parts_of(claim), _parts_of(fact)
    signs, known = _signs(said, whole=whole), _signs(stored, whole=True)
    shared = [(a, b) for a in signs for b in known if _sounds_like(a, b)]
    # A fact starts with its verb. "Trinkt keinen Kaffee" and "trinkt nie Kaffee" deny the same.
    beyond = [(a, b) for a, b in shared if b != stored[0]] or shared
    opposite = any(signs[a] and signs[a].isdisjoint(known[b]) for a, b in beyond)
    return len({b for _a, b in beyond}), opposite or (bool(shared) and _other_numbers(said, stored))


def _parts_of(text: str) -> list[str]:
    """The words, numbers and commas of a text, with one form for each way to deny something."""
    text = text.lower().replace("’", "'").replace("ß", "ss").replace("cannot", "can not")
    for short, full in _SHORT_FORMS:
        text = text.replace(short, full)
    text = _NOT_ONLY.sub(" ", _NOT_WITH.sub("ohne", _NOT_WITHOUT.sub("mit", text)))
    return _PART.findall(text)[:_REACH]


def _signs(words: Sequence[str], *, whole: bool) -> dict[str, set[bool]]:
    """For each word that carries meaning, whether it is said to hold. Of a topic only "mit" and "ohne"
    say so, otherwise its words have no sign."""
    signs: dict[str, set[bool]] = {}
    start = 0
    for end in [*(i for i, word in enumerate(words) if word in _PART_ENDS), len(words)]:
        part, start = words[start:end], end + 1
        denied = _denied(part) if whole else frozenset()
        without: bool | None = None
        filled = False  # Whether something came after "ohne" yet.
        for index, word in enumerate(part):
            if word in _WITHOUT | _WITH:
                # "mit dem Hund" may go on with "das mit der Katze und", "mit Zucker" does not.
                bare = part[index + 1 : index + 2] and part[index + 1] not in _FUNCTION_WORDS
                without, filled = (word in _WITHOUT if bare or word in _WITHOUT else None), False
            elif word in _FUNCTION_WORDS and word not in _FILLERS:
                if word not in _AND and (filled or word in _PREPOSITIONS):
                    without = None
            elif word[-1:].isalpha():
                filled = True
                sign = signs.setdefault(word, set())
                if whole or without is not None:
                    sign.add((index in denied) == bool(without))
    return signs


def _denied(part: Sequence[str]) -> frozenset[int]:
    """The places in a part of a sentence that a "nicht" or "kein" reaches."""
    found: set[int] = set()
    for index, word in enumerate(part):
        if word in _WHOLLY | _DENYING:
            after = any(other not in _FUNCTION_WORDS for other in part[index + 1 :])
            joined = [i + 1 for i, other in enumerate(part[:index]) if other in _AND]
            # "Mag Hunde und Katzen nicht" is about both, "Trinkt Tee und nie Kaffee" is not.
            found.update(range(joined[-1] if joined and after else 0, len(part)))
        elif _NO.fullmatch(word):
            found.update(range(index, len(part)))
    return frozenset(found)


def _other_numbers(said: Sequence[str], stored: Sequence[str]) -> bool:
    """Whether a claim gives another number than a fact. One without a number does not.

    Numbers are compared as they are written (decision 148). "neun Uhr" is none, but where the other
    side has a number in front of the same word, nobody can tell that it means the same.
    """
    given, known = _counted(said), _counted(stored)
    for number, unit in given if known else []:
        there = [other for same, other in known if same == number]
        # "um 8 Uhr 2 Tabletten" is not "um 2 Uhr 8 Tabletten".
        if not there or (unit and all(other and not _inflected(unit, other) for other in there)):
            return True
    return _counts_in_words(said, known) or _counts_in_words(stored, given)


def _counted(words: Sequence[str]) -> list[tuple[str, str]]:
    """The numbers, each with the word right after it, or "" if that carries no meaning."""
    return [
        (word, "" if after in _FUNCTION_WORDS or not after[-1:].isalpha() else after)
        for word, after in zip(words, [*words[1:], ""], strict=True)
        if NUMBER.fullmatch(word)
    ]


def _counts_in_words(words: Sequence[str], counted: Sequence[tuple[str, str]]) -> bool:
    """Whether one of the things that the other side counts has a word in front of it here."""
    return any(
        unit and _inflected(word, unit) and before[-1:].isalpha() and before not in _FUNCTION_WORDS
        for before, word in pairwise(words)
        for _number, unit in counted
    )


def _said(text: str) -> list[str]:
    """All words and numbers of a statement or a fact, except for :data:`_UNSAID`."""
    words = [_HAVE_OR_BE.get(word, word) for word in _parts_of(text)]
    words = ["not" if _NO.fullmatch(word) or word in _NEVER | {"never"} else word for word in words]
    words = ["ohne" if word in _WITHOUT else word for word in words]
    return [word for word in words if word[-1:].isalnum() and word not in _UNSAID]


def _is_like(text: str, fact: str) -> bool:
    """Whether two texts have a word in common, or one that is similar."""
    return bool(_shared(content_words(text), content_words(fact))) or any(
        _sounds_like(word, other) or _same_word(word, other)
        for word in _said(text)
        for other in _said(fact)
        if word not in _FUNCTION_WORDS | {"have", "be"} and other[-1:].isalpha()
    )


def _same_word(said: str, stored: str) -> bool:
    """Whether it is the same word. Only verbs may have any ending. Otherwise "Hunde" and "Hunden" or "dog"
    and "dogs" are the same, but not "Simon" and "Simone", "Julia" and "Julian" or "Luca" and "Lucas"."""
    if said == stored or not (said[-1:].isalpha() and stored[-1:].isalpha()):
        return said == stored
    shorter, longer = sorted((_ES.sub(r"\1", _IES.sub("y", word)) for word in (said, stored)), key=len)
    ending = longer.removeprefix(shorter)
    return (
        shorter == longer
        or (ending == "n" and shorter.endswith(("e", "l", "r")))
        or (ending == "s" and len(shorter) > 2 and not shorter.endswith(("a", "i", "o", "u")))
        or _same_verb(said, stored)
    )


def _same_verb(said: str, stored: str) -> bool:
    """Whether they are the present tense of one German verb: "trinke" and "trinkt", "esse" and "isst".

    By the few ways in which it changes its vowel, so "lebe" is not "liebt" and no verb needs a list.
    """
    stem = _VERB_ENDING.sub("", re.sub(r"(?<=[^aeiouäöühlr])le$", "el", said))
    if stem == said or not stored.endswith("t"):
        return False
    changed = _I_FOR_E.sub("e", stored.replace("ä", "a").replace("ö", "o"))
    return stored in (f"{stem}t", f"{stem}et") or (
        changed != stored and _SILENT.sub("", changed) == _SILENT.sub("", f"{stem}t")
    )


def _sounds_like(first: str, second: str) -> bool:
    """Whether two words are the same, inflected or as speech recognition may mishear them."""
    if _inflected(first, second) or _same(first, second):
        return True
    return min(len(first), len(second)) >= 5 and SequenceMatcher(None, first, second, False).ratio() >= 0.85


def _plain_words(text: str) -> list[str]:
    """The words, with "I'm" and "don't" written out and one form for "have" and for "be"."""
    text = text.lower().replace("’", "'").replace("ß", "ss")
    for short, full in _SHORT_FORMS:
        text = text.replace(short, full)
    words = re.sub(r"\b(?:do|does) not\b", "not", text)
    return [_HAVE_OR_BE.get(word, word) for word in _WORD.findall(words)]


def _inflected(first: str, second: str, endings: Collection[str] = _ENDINGS) -> bool:
    """Whether two words only differ in their ending. "Tennis" and "Tischtennis" do not."""
    stem = sum(1 for _ in takewhile(lambda pair: pair[0] == pair[1], zip(first, second, strict=False)))
    return first == second or (stem >= 3 and first[stem:] in endings and second[stem:] in endings)


def _names_topic(clause: list[str]) -> bool:
    """Whether a request says what it is about: "das mit dem Kaffee", not "das", "it" or "what I said"."""
    return bool(subject_words(" ".join(_named_in(clause))) - content_words(" ".join(_FINITE)))


def _named_in(clause: list[str]) -> list[str]:
    """The part of a request that says what it is about.

    After a pronoun only a word like "mit" or "about" adds something. "Vergiss das komplett" stays bare.
    """
    start = next(
        (i for i, word in enumerate(clause) if word in _PRONOUNS | _REFERRING - _ARTICLES | {"was", "what"}),
        None,
    )
    if start is None:
        return clause
    words = clause[start + 1 :]
    if clause[start] == "that" and words and (_ASKS_FIRST.match(words[0]) or words[0] in _OWN):
        return words
    return words[next((i for i, word in enumerate(words) if word in _ABOUT), len(words)) :]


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
            after = " ".join(words[index + 1 : index + 2])
            # "das mit der Katze und mit dem Hund" names two things.
            again = after in _ABOUT and _TOPIC.search(" ".join(clauses[-1])) is not None
            if after and (after not in _PREPOSITIONS or again):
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
