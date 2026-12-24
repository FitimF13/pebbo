"""Whether a sentence asks Pebbo to forget what the person said (decisions 101 and 111).

This only decides which quotes from conversations Pebbo keeps using. It never starts, stops or
chooses an action: that is up to the action agent (``pebbo.voice.actions``).

"Lösch die Erinnerung" and "Lösch das wieder" use the same verb, so what matters is what is to be
forgotten or deleted. A reminder, a light or an entry of a list is an ordinary request. Anything
else counts as something the person told Pebbo, also when it stays unclear what is meant: losing a
quote does little harm, using one the person wanted forgotten does.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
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
    "wieder gleich sofort lieber besser auch dann schnell endlich kurz gar überhaupt um uh uhm well so "
    "please just kindly actually now"
)
_AND = _words("und oder sowie aber and or but")
_PREPOSITIONS = _words(
    "mit von vom über an am im in auf aus für bei beim zu zum zur um wegen nach vor ohne unter neben with "
    "about from of on at for to by near without under"
)
_ARTICLES = _words(
    "der die das den dem des ein eine einen diese diesen dieses diese dies alle alles mein meine meinen "
    "meinem meiner dein deine deinen unser unsere unseren the a an this that these those all my your our"
)
# After these words a sentence tells something. "dass ich das Licht mag" is not about a light.
_TELLING = _words(
    "dass was ob wo wer wie wenn weil ich wir what how who when where why whether i we i'm i've"
)
_GERMAN_THING = re.compile(
    r"\w*erinnerung(?:en)?|\w*timers?|\w*weckers?|\w*alarme?s?|\w*routinen?"
    r"|\w*(?<!pf)(?<!sch)licht(?:er|ern|s|es)?|\w*(?<!sch)lampen?|\w*leuchten?|kerzen?|musik|lied(?:er)?|songs?"
    r"|playlists?|radio|heizung|fernseher|(?:einkaufs|aufgaben|pack|to-?do-?)?listen?"
)
_ENGLISH_THING = re.compile(
    r"reminders?|timers?|alarms?|routines?|lights?|lamps?|bulbs?|candles?|music|songs?|playlists?|radio|heating"
    r"|tv|lists?"
)
# Deleting an appointment is a request about the calendar. Forgetting one may be about what was said.
_ENTRY = re.compile(r"\w*termine?s?|kalendereinträge?|besprechung|appointments?|meetings?|events?")
# "my light allergy" is not a light: in English the thing must not describe another noun.
_AFTER_THING = _PREPOSITIONS | _words(
    "that which i we you it it's i'll i'm because since tomorrow today tonight off again too then"
)
_LIST = re.compile(
    r"\b(?:von|aus|auf|from|off)\s+(?:der|dem|meiner|meinem|unserer|the|my|our)\s+(?:\w+\s+)?"
    r"(?:\w*listen?|kalender|playlist|warteschlange|calendar|queue|list)\b"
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
_IMPERATIVES: dict[str, _Verb] = {
    "vergiss": "forget", "vergesst": "forget", "lösch": "delete", "lösche": "delete", "streich": "remove",
    "streiche": "remove", "forget": "forget", "delete": "delete", "erase": "delete", "remove": "remove",
}  # fmt: skip
_INFINITIVES: dict[str, _Verb] = {"vergessen": "forget", "löschen": "delete", "streichen": "remove"}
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
    r"|(?:did|do|does|if|when|had|have|don't|didn't|because|that) you)$"
)
_ASKED_TO = re.compile(
    r"(?:\byou (?:need |have |ought |are )?to|(?:^|\byou )try to)$|\b(?:ca|wo|could)n't you$"
)
_MYSELF = re.compile(r"(?:es|it) (?:, )?(?:ich|i'll|i) .*\b(?:selbst|selber|myself)\b")

_NEVER = _words("nicht nie niemals")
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
_QUESTION_END = re.compile(r"(?:es|das) nicht$")

_REQUEST = re.compile(
    r"^(?:(?:nein|no|und|and|danke|thanks|gut|good) (?:, )?)*(?:(?:kannst|könntest|würdest|willst) du"
    r"|du kannst|(?:can|could|would|will) you|you can)?\b.*"
    r"\b(?:lösch\w*|streich\w*|vergiss|vergessen|mach|mache|machen|schalt\w*|dreh\w*|stell|stelle"
    r"|stellen|dimm\w*|stopp\w*|beende\w*|pausier\w*|sag|sage|absagen|brich|abbrechen|stornier\w*|ausschalten|anschalten"
    r"|einschalten|ausmachen|anmachen|spiel|spiele|forget|delete|erase|remove|cancel|turn|switch"
    r"|dim|stop|pause|play)\b"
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
        "today tomorrow yesterday said"
    )
)  # fmt: skip
_ENDING = re.compile(r"(?:en|er|es|em|st|e|t|n|s)$")


def _tokens(text: str) -> list[str]:
    """The words and punctuation marks, lower case and without filler words."""
    text = text.lower().replace("’", "'").replace("ß", "ss").replace("…", " ").replace("loesch", "lösch")
    text = re.sub(r"\bdo not\b", "don't", re.sub(r"\.{2,}", " ", text))
    text = re.sub(r"\bmind (forget|delet|remov)(?:t?ing)\b", lambda m: _MIND[m[1]], text)
    tokens: list[str] = []
    joining = False
    for found in _TOKEN.findall(text):
        if found in _FILLERS:
            # "Kannst du, äh, das": the commas belong to the filler.
            joining = joining or (bool(tokens) and tokens[-1] == ",")
            continue
        if joining and found == ",":
            tokens.pop()
            joining = False
            continue
        joining = False
        if found in ",.!?;:" and (not tokens or tokens[-1] == found):
            continue
        tokens.append(found)
    return tokens


def _is_thing(words: Sequence[str], verb: _Verb) -> bool:
    """Whether these words name a reminder, a device or an entry, not something that was told."""
    for index, word in enumerate(words):
        english = _ENGLISH_THING.fullmatch(word)
        entry = verb != "forget" and _ENTRY.fullmatch(word)
        if not (english or entry or _GERMAN_THING.fullmatch(word)):
            continue
        before, after = words[:index], words[index + 1 :]
        if any(w in _TELLING for w in before):
            return False
        if _follows_preposition(before):
            continue
        if english and not _GERMAN_THING.fullmatch(word) and after and after[0] not in _AFTER_THING | _ENDS:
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


def _follows_preposition(before: Sequence[str]) -> bool:
    """ "das mit der Lampe" is what was said about it. In "im Flur das Licht" it is the light."""
    for index in range(len(before) - 1, max(-1, len(before) - 4), -1):
        if before[index] in _PREPOSITIONS:
            return True
        if before[index] in _ARTICLES:
            return index > 0 and before[index - 1] in _PREPOSITIONS
    return False


def _is_told(words: Sequence[str]) -> bool:
    """Whether these words clearly mean something the person told Pebbo: "das", "was ich ...", "meine ..."."""
    if not words or _is_thing(words, "delete"):
        return False
    if words[0] in _PRONOUNS:
        return len(words) == 1 or words[1] in _AFTER_PRONOUN
    return words[0] in _OWN


def _parts(words: Sequence[str]) -> list[list[str]]:
    """The words up to the end of the clause, split at "und"."""
    parts: list[list[str]] = [[]]
    for word in words:
        if word == "," and parts == [[]]:
            continue
        if word == "," or word in _ENDS:
            break
        if word in _AND:
            parts.append([])
        else:
            parts[-1].append(word)
    return parts


def _means_memory(parts: Sequence[Sequence[str]], verb: _Verb) -> bool:
    """Whether what is to be forgotten or deleted is something Pebbo was told."""
    if any(_is_told(part) for part in parts[1:]):
        return True
    first = parts[0]
    if verb == "forget":
        return not _is_thing(first, verb)
    if not first or _LIST.search(" ".join(first)):
        return False
    return _is_told(first) if verb == "remove" else not _is_thing(first, verb)


def _is_negated(words: Sequence[str]) -> bool:
    """Whether "vergiss ..." goes on with a "nicht" that belongs to it."""
    index = next((i for i, word in enumerate(words) if word in _NEVER), None)
    if index is None or (words[index + 1 : index + 2] and words[index + 1] in _NOT_NEGATED):
        return False
    # Without punctuation another sentence may follow: "vergiss das mit dem Kaffee das stimmt nicht".
    return not any(word in ("das", "es", "ich", "er", "sie", "wir", "du") for word in words[1:index])


def _imperative(words: Sequence[str], index: int, verb: _Verb) -> bool:
    before, after = words[:index], words[index + 1 :]
    parts = _parts(after)
    if words[index] in _ENGLISH:
        start = max((i + 1 for i, word in enumerate(before) if word in _ENDS or word == ","), default=0)
        lead = " ".join(before[start:])
        if _NOT_ASKED.search(lead) and not _ASKED_TO.search(lead):
            return False
        if parts[0][:1] == ["to"]:
            return False
        if parts[0][:1] == ["about"]:
            parts[0] = parts[0][1:]
    elif (
        (before and before[-1] in _GERMAN_SUBJECTS)
        or (after and after[0] in _GERMAN_SUBJECTS - {"sie"})
        or _is_negated(parts[0])
    ):
        return False
    if verb == "forget" and _MYSELF.match(" ".join(after)):
        return False
    if len(parts[0]) == 1 and parts[0][0] in _REFERRING and verb != "forget":
        return _refers_to_told(before)
    return _means_memory(parts, verb)


def _refers_to_told(before: Sequence[str]) -> bool:
    """What "lösch sie" means, as far as the sentence says: "Meine Adresse, lösch sie wieder".

    After "Soll ich die Erinnerung löschen?" it is the reminder. Only the action agent sees that.
    """
    return any(_is_told(part) for part in _split(["," if word in _ENDS else word for word in before]))


def _infinitive(words: Sequence[str], index: int, verb: _Verb) -> bool:
    """ "Kannst du das wieder vergessen?" and "Das bitte vergessen!"."""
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
        if clause.endswith("nicht zu") or not re.search(r"\bversuch\w*|\bich dich\b", sentence):
            return False
        lead = None
        clause = clause.removesuffix("zu").strip()
        return _means_memory(_parts(clause.split()), verb)
    if clause.split()[-1:] and clause.split()[-1] in _NEVER:
        # "Kannst du das nicht vergessen?" asks for it, "Du darfst das nicht vergessen" does not.
        asks = lead is not None and lead.group() in ("kannst du", "könntest du", "willst du", "würdest du")
        ends = index + 1 == len(words) or words[index + 1] in _ENDS
        if not (asks and ends and _QUESTION_END.search(clause)):
            return False
        sentence = sentence.removesuffix("nicht").strip()
    if lead is None:
        first = sentence.split()[:1]
        plain = first and (first[0] in _PRONOUNS or first[0] in _OWN) and not _ASKS_FIRST.search(sentence)
        return bool(plain) and _means_memory(_parts(sentence.split()), verb)
    between = sentence[lead.end() :].replace("?", ",").split()
    fronted = sentence[: lead.start()].replace(",", " ").split()
    if not between:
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
    if any(_is_told(part) for part in parts[:-1]):
        return True
    return _means_memory([_without_person(parts[-1])] if parts else [[]], verb)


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


def _last(pattern: re.Pattern[str], text: str) -> re.Match[str] | None:
    return next(reversed(list(pattern.finditer(text))), None)


def _asks_not_to_keep(words: Sequence[str]) -> bool:
    """ "Merk dir das nicht", "Das musst du nicht aufschreiben", not "Ich kann mir das nicht merken"."""
    for part in _split(["," if word in _ENDS else word for word in words]):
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


def _wishes(text: str) -> bool:
    """ "Ich will nicht, dass du dir das merkst" and "Ich möchte, dass du das vergisst"."""
    for wish in _WISH.finditer(text):
        what = wish["what"].split()
        negated = bool(wish["no"]) != any(word in ("nicht", "nichts") for word in what)
        if wish["forget"]:
            verb: _Verb = "forget" if wish["forget"] == "vergisst" else "delete"
            if not negated and _means_memory(_parts(what), verb):
                return True
        elif negated:
            return True
    return False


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
    return any(
        (word in _IMPERATIVES and _imperative(words, index, _IMPERATIVES[word]))
        or (word in _INFINITIVES and _infinitive(words, index, _INFINITIVES[word]))
        for index, word in enumerate(words)
    )


def is_everyday_request(text: str) -> bool:
    """Whether a sentence only asks for something with a reminder, a device or an entry of a list."""
    words = _tokens(text)
    joined = re.sub(r"\b(turn|switch) (?:on|off|out)\b", r"\1", " ".join(words))
    if asks_to_forget(text) or _ASKS_FIRST.search(joined) or not _REQUEST.search(joined):
        return False
    return bool(_LIST.search(joined)) or any(_is_thing(part, "delete") for part in _split(joined.split()))


def content_words(text: str) -> set[str]:
    """The words that say what a sentence is about, without their usual endings."""
    words = (word for word in _WORD.findall(text.lower().replace("ß", "ss")) if word not in _FUNCTION_WORDS)
    return {_ENDING.sub("", word) if len(word) > 4 else word for word in words}


def is_outdated(quote: str, old: str, new: str) -> bool:
    """Whether a quote repeats what a fact said before it was corrected from ``old`` to ``new``.

    It does if it names what the correction took away ("Bern", when it is Basel now), or if it is
    about the same things ("Kaffee" and "Zucker", when only "mit" became "ohne").
    """
    said, before = content_words(quote), content_words(old)
    return bool(said & (before - content_words(new))) or (
        bool(before) and len(said & before) >= min(2, len(before))
    )
