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
from collections.abc import Sequence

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
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_DENIED = re.compile(r"\b(?:nicht|kein\w*|mehr|not|no|more)\b")
_ARTICLE = re.compile(r"d(?:er|ie|as|en|em|es)|ein(?:e[nmrs]?)?|the|an?")
_MINE = re.compile(r"mein(?:e[nmrs]?)?|my")
_IRREGULAR = {"habe": "hat", "hab": "hat", "bin": "ist", "have": "has", "am": "is"}


def says_exactly(sentence: str, fact: str) -> bool:
    """Whether the sentence names this fact in full as what is to be forgotten or no longer true."""
    said, verb_last = _statement(_plain(sentence))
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


def asks_whether(text: str, fact: str) -> bool:
    """Whether the speaker only asks about ``fact``: "Wohne ich jetzt in Basel?" No other sentence of theirs
    has as many of its words as the question. A polite request with a question mark counts as well."""
    said: dict[bool, int] = {True: 0, False: -1}
    for sentence in _SENTENCE_END.split(text):
        if words := content_words(sentence):
            asks = "?" in sentence
            said[asks] = max(said[asks], len(words & content_words(fact)))
    return "?" in text and said[True] > said[False]


def refers_back(sentence: str) -> bool:
    """Whether the request itself says "das", "den" or "it", which may mean something said before.

    "Vergiss das, ich trinke Kaffee" often comes without its comma from speech recognition. So any article
    right after the request counts, also where it belongs to a noun. Then Pebbo asks once too often.
    """
    text = _plain(sentence)
    if _THEN_FORGET_IT.fullmatch(text):
        return True
    found = _FORGET_THAT.fullmatch(text)
    if found is None or not found["said"] or found["that"]:
        return False
    first = found["said"].split()[0]
    return bool(_ARTICLE.fullmatch(first) or _MINE.fullmatch(first))


def _plain(text: str) -> str:
    return " ".join(text.lower().replace("’", "'").split()).rstrip(".! ")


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
