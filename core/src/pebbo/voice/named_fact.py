"""Whether a sentence names one stored fact in full, so Pebbo may forget it without asking (decision 167).

A deleted fact is gone, and shared words never tell for sure which one is meant. So this knows nothing
about similar words. It only finds the same words in the same order, with none left over on either side:
"Vergiss, dass ich Kaffee trinke" and "Ich trinke keinen Kaffee mehr" both name "Trinkt Kaffee". Articles,
"ich" and "mein" may be missing, and the verb after "ich" has another ending. A number, a name, a small word
or a comma that differs makes it another statement, and Pebbo asks.

"Ich trinke Kaffee. Vergiss das." names it as well, but "das" can mean something else. So that only tells
which fact to ask about.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence

from pebbo.voice.forgetting import content_words

# A word with the article in front of it, or "".
_Word = tuple[str, str]

_REQUEST = r"(?:vergiss|lösche?|forget|delete|erase)(?: (?:bitte|mal|wieder|please|again))*"
_FORGET_THAT = re.compile(
    rf"(?:(?:bitte|please),? )?{_REQUEST}[,:]?(?P<that> dass| that)? (?P<said>[^?]+)"
    r"|(?:kannst|könntest) du (?:bitte )?vergessen,?(?P<then> dass) (?P<what>[^?]+)\?"
)
_THEN_FORGET_IT = re.compile(
    rf"(?P<said>[^?]+?)[.!;,] (?:(?:bitte|please),? )?{_REQUEST}"
    r" (?:das|es|that|it)(?: (?:bitte|wieder|please|again))*"
)
_NO_LONGER = (
    re.compile(r"(?P<before>.+?) kein(?:e|en|em|er)? (?P<after>.+) mehr"),
    re.compile(r"(?P<before>.+?) nicht(?P<after>.*) mehr"),
    # "Ich trinke nicht mehr Kaffee" may be about how much.
    re.compile(
        r"(?P<before>.+?) nicht mehr (?P<after>(?:in|im|an|am|auf|bei|beim|mit|für|gegen|von|zu|zum|zur) .+)"
    ),
    re.compile(r"(?P<before>.+?)(?: do| does)? not (?P<after>.+) any ?more"),
    re.compile(r"(?P<before>.+?) no longer (?P<after>.+)"),
)
# A clause without a mark that could begin another one, a question or a quote.
_CLAUSE = r"[^,.;:!?«»„“”\"]+"
_INSTEAD = (
    (
        re.compile(rf"ich (?P<verb>\w+) nicht mehr (?P<old>{_CLAUSE}),? sondern (?P<new>{_CLAUSE})[.!]?"),
        "ich {} nicht mehr {}",
    ),
    (
        re.compile(
            rf"i do not (?P<verb>\w+) (?P<old>{_CLAUSE}) any ?more,? (?:but )?i (?P=verb) "
            rf"(?P<new>{_CLAUSE})[.!]?"
        ),
        "i do not {} {} any more",
    ),
)
# A point also ends "13.", "z. B." and "Dr.". It ends a sentence only after a longer word and before a
# capital letter. Otherwise what follows is the same sentence.
_SENTENCE_END = re.compile(
    r"(?<=[!?])\s+|(?<=[^\W\d_]{4}\.)(?<!\b(?i:prof|sept|evtl|inkl)\.)(?<!\b(?i:approx)\.)\s+(?=[A-ZÄÖÜ])"
)
_CLAUSE_END = re.compile(r"[,;:.!–—]+(?:\s+|$)|\s+-\s+|\b(?:und|aber|während|and|but|while)\b")
_WORD = re.compile(r"\w+")
_QUOTE = re.compile(r"[«»‹›„“”‚\"]")
_NOT = re.compile(r"\b(?:nicht|kein\w*|nie|statt|anstatt|not|no|never|instead)\b")
# Where a sentence goes on with what holds instead, or with what no longer does.
_NEXT_PART = re.compile(r"[,;:.]\s|\b(?:sondern|aber|but|ich|i)\b|(?=\b(?:statt|anstatt|instead)\b)")
_WITH = re.compile(r"\b(?:mit|ohne|with|without)\b")
_ASKS_TO_FORGET = re.compile(
    rf"\b{_REQUEST}\b(?:[,:]? (?:dass?|es|that|it|about)\b[^,.;!?]*)?", re.IGNORECASE
)
# Words before a statement that change nothing in it, and among them those that begin a correction and
# those after which "ich" follows its verb.
_SINCE = re.compile(r"jetzt|nun|heute|mittlerweile|inzwischen|neuerdings")
_CORRECTS = re.compile(r"(?:nein|nee|nö|doch|no|nope|actually)\b")
_LEADS_IN = re.compile(
    rf"{_SINCE.pattern}|{_CORRECTS.pattern}|ja|also|übrigens|und|aber|sondern|eigentlich|lieber|okay|ok"
    r"|merke?|dir|bitte|dass|hey|hallo|pebbo|oh|ach|sorry|entschuldigung"
    r"|yes|well|now|and|but|that|so|remember|please|note"
)
# "Korrigiere das bitte, ich ..." and "That's wrong, I ..." say no more than "Nein, ich ...". They are not
# part of the statement, so their "nicht" denies nothing. "Das stimmt nicht, dass ich ..." is another thing:
# there the rest is what is wrong, as in "It's not true I ...". So only German goes without a mark.
_SAYS_WRONG = re.compile(
    r"^(?:(?:nein|no|hey|hallo|pebbo|oh|ach|sorry|entschuldigung)[,.!]? )*"
    r"(?:(?:bitte |please )?(?:korrigiere?|ändere?|ändre|berichtige?|correct|change|fix|update)"
    r" (?:das|es|that|it)(?: (?:bitte|mal|doch|noch|please))*:?"
    r"|(?:das|es) stimmt(?: (?:so|jetzt|leider|aber|doch))* nicht(?: (?:mehr|ganz))*"
    r"|das ist(?: (?:so|jetzt|leider|aber|doch))* (?:falsch|veraltet|nicht (?:mehr )?(?:richtig|wahr))"
    r"|(?:that|it)(?:'s| is) (?:wrong|outdated|(?:not|no longer) (?:right|true|correct)(?: any ?more)?))"
    r"(?=(?:(?:,|(?<=:)| [-–—]) (?!(?:das|wenn|if|ob|whether|weil|because|was|what|wie|how)\b)| (?=ich\b))"
    r"(?!(?:(?!(?:ich|i)\b)\w+[, ]+)*(?:dass|that)\b))",
    re.IGNORECASE,
)
# Without a mark after it, the name can also be who the sentence is about: "Pebbo raucht nicht mehr".
_CALLS_PEBBO = re.compile(
    rf"^(?:(?:hey|hallo|okay|ok),? )?pebbo(?:[,:.!] | (?=(?:(?:bitte|please),? )?{_REQUEST}\b|(?:ich|i)\b))"
)
# Subjects that a part without a statement of its own can have.
_SUBJECT = re.compile(r"ich|er|sie|wir|ihr|du|man|i|he|she|they|we|you")
# "Ich wohne auch in Basel" speaks for both. "Also, ich wohne ..." only leads in, "Also, I live ..." does not.
_AS_WELL = re.compile(
    r"\b(?:auch|also|ebenfalls|ausserdem|außerdem|zudem|manchmal|too|as well|besides|sometimes)\b"
)
_BEFORE_VERB = ("now", "do", "does", "not", "never")
# What may stand with a word of the fact before "ich": "In Basel wohne ich". Not "wo" or "welchen".
_SMALL = re.compile(r"in|im|am|an|um|bei|auf|mit|ohne|den|dem|der|die|das|meine?[nmr]?")
_OTHER_CLAUSE = re.compile(r"\b(?:wenn|falls|ob|if|whether|vielleicht|maybe|perhaps|sagt|sagte|says|said)\b")
_STRONG = {
    "esse": "isst",
    "fahre": "fährt",
    "lese": "liest",
    "laufe": "läuft",
    "nehme": "nimmt",
    "schlafe": "schläft",
    "sehe": "sieht",
    "spreche": "spricht",
    "trage": "trägt",
    "treffe": "trifft",
}
_DENIED = re.compile(r"\b(?:nicht|kein\w*|mehr|not|no|more)\b")
_ARTICLE = re.compile(r"d(?:er|ie|as|en|em|es)|ein(?:e[nmrs]?)?|the|an?")
_MINE = re.compile(r"mein(?:e[nmrs]?)?|my")
_IRREGULAR = {"habe": "hat", "hab": "hat", "bin": "ist", "have": "has", "am": "is"}


def says_exactly(sentence: str, fact: str) -> bool:
    """Whether the sentence names this fact in full as what is to be forgotten or no longer true."""
    said, verb_last = _statement(_to_pebbo(sentence))
    words, stored = _words(said), _words(_plain(fact))
    if not words or not stored:
        return False
    if words[0][1] in ("ich", "i") and len(words) > 1:
        words = words[1:]
        if verb_last:  # "dass ich Kaffee trinke"
            words = [words[-1], *words[:-1]]
        return stored[0][1] in _third_person(words[0][1]) and _same(words[1:], stored[1:])
    if verb_last:  # "dass Simone Tee trinkt", but not "dass Simone trinkt Tee": that may be a misheard "das".
        places = range(1, max(2, len(words) - 1))
        return any(_same([*words[:i], words[-1], *words[i:-1]], stored) for i in places)
    return _same(words, stored)


def says_instead(sentence: str, old: str, new: str) -> bool:
    """Whether the speaker says of themselves, and says nothing else, that ``new`` holds now and ``old``
    no longer does: "Ich wohne nicht mehr in Bern, sondern in Basel". Not in a question or a quote."""
    text = " ".join(sentence.lower().replace("’", "'").replace("don't", "do not").split())
    for pattern, no_longer in _INSTEAD:
        if found := pattern.fullmatch(text):
            before, after = (no_longer.format(found["verb"], found[name]) for name in ("old", "new"))
            return says_exactly(before, old) and says_exactly(after, new)
    return False


def says_of_themselves(text: str, new: str, old: str, others: Iterable[str] = ()) -> bool:
    """Whether the speaker plainly says of themselves that ``new`` holds: "Ich wohne jetzt in Basel",
    "Mein Geburtstag ist am 13. Mai", or short for it, "Nein, ohne Zucker". Only then may it take the place
    of ``old`` (decision 176).

    Every sentence that shares a word with one of the two has to be such a statement, and nothing may be a
    quote or end in a question. A question, somebody else, a wish, a condition and whatever this does not
    know are doubt. ``others`` are further facts the same words led to.
    """
    text, new, old = (
        " ".join(said.replace("’", "'").replace("n't", " not").split()) for said in (text, new, old)
    )
    if _QUOTE.search(text) or text.endswith("?"):
        return False
    facts, fresh = content_words(new) | content_words(old), content_words(new) - content_words(old)
    stale = content_words(old) - content_words(new) if fresh else set()
    known = facts.union(*map(content_words, others))
    elsewhere = known - facts
    # What Pebbo is asked to forget is no statement.
    sentences = [
        _SAYS_WRONG.sub("nein", sentence) for sentence in _SENTENCE_END.split(_ASKS_TO_FORGET.sub("", text))
    ]
    about = [sentence for sentence in sentences if content_words(sentence) & facts]
    said = " ".join(about).lower()
    # "mit" and "ohne" are no content words, but can be all that changed.
    was, now = _with_or_without(old) - _with_or_without(new), _with_or_without(new) - _with_or_without(old)
    # So can "nicht" or "never": "Ich rauche nicht" is no reason to remember "Raucht".
    denies = _denies(new)
    if denies != _denies(old) and denies != _denies(said):
        return False
    for part in _NEXT_PART.split(said):
        denied, words = _denies(part), content_words(part)
        if was and now and not denied and was | now <= _with_or_without(part):
            return False  # "Ich trinke Kaffee mit Zucker Alex ohne Zucker"
        if words & elsewhere and not words & fresh:
            continue  # "I drink plain coffee now, but tea with sugar", and the tea is another fact.
        # "Ich wohne nicht in Basel", "Ich wohne in Bern und Alex in Basel"
        if (words & stale and not denied) or (
            denied and not denies and (words & fresh or now & _with_or_without(part))
        ):
            return False
    own = [_own_statement(sentence, new, facts, known) for sentence in about]
    stated = " ".join(own)
    return all(own) and fresh <= content_words(stated) and now <= _with_or_without(stated)


def _denies(text: str) -> bool:
    return _NOT.search(text.lower()) is not None


def _with_or_without(text: str) -> set[str]:
    return set(_WITH.findall(text.lower()))


def _own_statement(sentence: str, new: str, facts: set[str], known: set[str]) -> str:
    """What of the sentence the speaker says of themselves. Empty if it is in doubt that they do."""
    if "?" in sentence:
        return ""
    text = sentence.lower().replace("'m", " am").replace("'ve", " have")
    # "Does not like dogs", "Never eats meat"
    verb = next((word for word in _WORD.findall(new.lower()) if word not in _BEFORE_VERB), "")
    own, stated = _CORRECTS.match(text) is not None, ""
    before: list[str] = []  # Words that lead in and end with a comma: "Also, I live in Basel".
    for clause in _CLAUSE_END.split(text):
        words = _WORD.findall(clause)
        start = next((i for i, word in enumerate(words) if not _LEADS_IN.fullmatch(word)), len(words))
        lead, rest = words[:start], words[start:]
        before = [*before, *lead]
        if _AS_WELL.search(" ".join(rest)) or ("also" in before and rest[:1] in (["i"], ["my"])):
            return ""
        if rest:
            before = []
        named = content_words(" ".join(rest))
        if _is_own(lead, rest, verb, known):
            own = True
        elif verb in rest or any(map(_SUBJECT.fullmatch, rest)) or named - known:
            return ""
        elif named - facts:
            continue  # "Alex in Basel", and Alex is in another fact.
        stated += f" {clause}"
    return stated if own else ""


def _is_own(lead: Sequence[str], rest: Sequence[str], verb: str, known: set[str]) -> bool:
    """Whether a clause says something of "ich" with the verb of the fact, or of a "mein" thing in it."""

    def says(word: str) -> bool:
        return verb in _third_person(word) or _STRONG.get(word) == verb

    if len(rest) < 2 or _OTHER_CLAUSE.search(" ".join(rest)):
        return False
    if _MINE.fullmatch(rest[0]):
        return content_words(rest[1]) <= known and bool(content_words(rest[1]))
    if rest[0] in ("ich", "i"):
        spoken = [word for word in rest[1:] if word not in _BEFORE_VERB]
        # "Ich wohne in Basel", and after "dass" the verb comes last.
        return bool(spoken) and (says(spoken[0]) or ("dass" in lead and says(spoken[-1])))
    # "Jetzt wohne ich in Basel", "Kaffee trinke ich ohne Zucker", but "Wohne ich in Basel" asks.
    before = [*lead, *rest][: [*lead, *rest].index("ich")] if "ich" in rest else []
    if len(before) < 2 or not says(before[-1]):
        return False
    if _SINCE.fullmatch(before[-2]) or before[0] in ("seit", "ab"):
        return True
    first = [word for word in before[:-1] if not _LEADS_IN.fullmatch(word) and not _SMALL.fullmatch(word)]
    return bool(first) and all(content_words(word) and content_words(word) <= known for word in first)


def refers_back(sentence: str) -> bool:
    """Whether the request itself says "das", "den" or "it", which may mean something said before.

    "Vergiss das, ich trinke Kaffee" often comes without its comma from speech recognition. So any article
    right after the request counts, also where it belongs to a noun. Then Pebbo asks once too often.
    """
    text = _to_pebbo(sentence)
    if _THEN_FORGET_IT.fullmatch(text):
        return True
    found = _FORGET_THAT.fullmatch(text)
    if found is None or not found["said"] or found["that"]:
        return False
    first = found["said"].split()[0]
    return bool(_ARTICLE.fullmatch(first) or _MINE.fullmatch(first))


def _plain(text: str) -> str:
    return " ".join(text.lower().replace("’", "'").split()).rstrip(".! ")


def _to_pebbo(sentence: str) -> str:
    return _CALLS_PEBBO.sub("", _plain(sentence))


def _statement(text: str) -> tuple[str, bool]:
    """What is to be forgotten, and whether its verb comes last. Empty if the sentence says neither."""
    if found := _THEN_FORGET_IT.fullmatch(text):
        return found["said"], False
    if found := _FORGET_THAT.fullmatch(text):
        said = (found["said"] or found["what"]).strip('«»„“”"')
        return said, "dass" in (found["that"] or found["then"] or "")
    text = text.replace("n't", " not").replace("'m", " am")
    for pattern in _NO_LONGER:
        if "?" not in text and (found := pattern.fullmatch(text)):
            said = f"{found['before']} {found['after']}".strip()
            return ("" if _DENIED.search(said) else said), False
    return "", False


def _words(text: str) -> list[_Word]:
    words: list[_Word] = []
    article = ""
    for word in text.split():
        if _MINE.fullmatch(word):
            continue
        if _ARTICLE.fullmatch(word) and not article:
            article = word
            continue
        words.append((article, word))
        article = ""
    return [*words, ("", article)] if article else words


def _same(words: Sequence[_Word], others: Sequence[_Word]) -> bool:
    """Whether the words are the same ones. "Der See" and "die See" are not, "See" can be both."""
    return len(words) == len(others) and all(
        word == other and (article == its or not (article and its))
        for (article, word), (its, other) in zip(words, others, strict=True)
    )


def _third_person(verb: str) -> set[str]:
    """How a fact can begin if someone said this verb after "ich" or "I"."""
    forms = {verb, _IRREGULAR.get(verb, verb), verb + "s", verb + "es"}
    if verb.endswith("e"):
        forms |= {verb[:-1] + "t", verb[:-1] + "et"}
    if verb.endswith("y"):
        forms.add(verb[:-1] + "ies")
    return forms
