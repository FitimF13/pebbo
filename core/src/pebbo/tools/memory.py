"""Tools for what Pebbo knows about people: remembering, forgetting and introductions."""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Any

from loguru import logger

from pebbo.store import Memory, MemoryChanged, Person, Store
from pebbo.tools.registry import Tool, ToolContext, ToolRegistry, ToolResult, passive, speaker, text_argument
from pebbo.voice.forgetting import Request, content_words, read_request, subject_words
from pebbo.voice.summary import withdraw_outdated

# How alike two facts must be to count as the same (0 to 1).
SAME_FACT = 0.92
# A stored fact this alike, starting with the same word, is the same topic and gets updated.
SAME_TOPIC = 0.8
# Said when the action agent wanted to forget something that nobody asked for.
NOTHING_FORGOTTEN = "Aus deinem Gedächtnis habe ich nichts gelöscht."
# Added when the person did ask, but it is not sure enough that this fact was meant.
ONE_AT_A_TIME = "Sag mir bitte in einem eigenen Satz, was ich vergessen soll."
# Added when an earlier sentence may be meant that was not stored (yet), so the same words do not help.
ASK_FIRST = "Frag mich, was ich über dich weiss, und sag mir dann mit diesen Worten, was ich vergessen soll."
_WORD = re.compile(r"[\wäöüß]+", re.IGNORECASE)
_MEMORY_SUBJECT = re.compile(
    r"^\s*(?:die person|der nutzer|die nutzerin|der benutzer|die benutzerin|der user|die userin)\s+",
    re.IGNORECASE,
)
_NAME = re.compile(r"[^\W\d_]+(?:-[^\W\d_]+)?")
_LAST = {"", "das", "zuletzt", "letzte", "das letzte", "das gerade", "eben"}
# How people introduce themselves. Without such words a name is about someone else.
_SELF_INTRODUCTION = re.compile(
    r"\b(?:ich\s+bin|ich\s+heisse|ich\s+heiße|mein\s+name\s+ist|hier\s+ist|hier\s+spricht|bin's|bins"
    r"|nenn\s+mich|i\s+am|i'm|my\s+name\s+is|this\s+is)\b",
    re.IGNORECASE,
)


def similarity(first: str, second: str) -> float:
    """How alike two short texts are, ignoring case and punctuation."""

    def words(text: str) -> str:
        return " ".join(_WORD.findall(text.lower()))

    return SequenceMatcher(None, words(first), words(second)).ratio()


def overlap(text: str, query: str) -> int:
    """How many words two texts share."""
    return len(set(_WORD.findall(text.lower())) & set(_WORD.findall(query.lower())))


def memory_text(text: str) -> str:
    """Store facts without a subject: "Mag Tee" instead of "Die Person mag Tee"."""
    # Pebbo writes Swiss Standard German, speech recognition sometimes writes "ß".
    fact = _MEMORY_SUBJECT.sub("", text.replace("ß", "ss")).strip().rstrip(".")
    return fact[:1].upper() + fact[1:] if fact else text.strip()


def known_facts(store: Store, person_id: int) -> list[str]:
    return [m.text for m in store.facts(person_id)]


def introduces_self(utterance: str, name: str) -> bool:
    """Whether a sentence introduces its speaker ("Ich bin Sara", "Sara hier"), not someone else.

    The name must be in the sentence: for "Weisst du, wer ich bin?" the agent made one up.
    """
    words = _WORD.findall(utterance.lower())
    named = [i for i, word in enumerate(words) if similarity(word, name) >= SAME_TOPIC]
    if not named:
        return False
    return bool(_SELF_INTRODUCTION.search(utterance)) or any(
        i + 1 < len(words) and words[i + 1] == "hier" for i in named
    )


def clean_name(text: str) -> str:
    match = _NAME.search(text)
    if not match:
        return ""
    return "-".join(part[:1].upper() + part[1:].lower() for part in match.group(0).split("-"))


async def remember(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    person = speaker(context)
    fact = memory_text(text_argument(arguments, "text"))
    if not fact:
        return ToolResult(ok=False, outcome="empty")
    store = context.store
    facts = store.facts(person.id)
    known = next((m for m in facts if similarity(m.text, fact) >= SAME_FACT), None)
    quiet = passive(arguments)
    if known is not None:
        # Pebbo's answer already shows that it knows. Saying "I know" again sounds odd.
        context.sentence.note(known)
        return ToolResult(outcome="known")
    old = text_argument(arguments, "replaces")
    replaced = _replaced(facts, old, fact)
    view = context.facts_in_view()
    if view is not None:
        # What the decision knew to stand, and what the conversation removed itself since.
        seen, gone = view
        named = _named([*seen, *gone], old, fact)
        if named is not None and named in gone:
            if replaced is not None and replaced not in seen:
                # The same words now find a fact of someone else.
                return ToolResult(ok=False, outcome="changed")
            # Only a name leads from a fact the conversation replaced to what took its place,
            # exactly as the conversation stored it. A fact it only forgot has no successor.
            replaced = context.successor(named)
            if replaced is not None and replaced not in facts:
                return ToolResult(ok=False, outcome="changed")
        else:
            # The model often leaves out "replaces". Then only a fact that stands can be meant.
            meant = named or _variant(seen, fact)
            if meant != replaced:
                # Someone else stored, edited or deleted it during the wait, or its number was reused.
                return ToolResult(ok=False, outcome="changed")
            # A fact the conversation replaced is out of the question, and decision 51 holds for
            # what stands. One it forgot still counts: if the new fact is closest to that one, it
            # is about it ("Vergiss den Honig, ich trinke Kaffee mit Milch"), and no similar fact
            # is replaced in its place.
            forgotten = [m for m in gone if context.successor(m) is None]
            if named is None and _variant([*seen, *forgotten], fact) in forgotten:
                replaced = None
    try:
        # The control centre may remove the person at any moment, and their number may be given away.
        memory = store.add_memory(
            person.id,
            "fact",
            fact,
            source="learned" if quiet else "said",
            epoch=person.voice_epoch,
            replaces=replaced,
        )
        context.note_change(stored=memory, removed=replaced)
        if replaced is not None:
            if context.turn is not None:
                context.turn.corrected.append((replaced.text, fact))
            # An old quote must not bring back what was just corrected.
            among = context.sentence.quotes
            withdraw_outdated(store, person.id, replaced.text, fact, among=among, epoch=person.voice_epoch)
    except MemoryChanged:
        return ToolResult(ok=False, outcome="changed")
    except LookupError:
        return ToolResult(ok=False, outcome="revoked")
    if replaced is not None:
        return ToolResult(
            f"Alles klar, geändert: {fact}.", outcome="stored", data={"text": fact, "replaced": replaced.text}
        )
    return ToolResult(
        "" if quiet else f"Hab ich mir gemerkt: {memory.text}.", outcome="stored", data={"text": fact}
    )


def _replaced(facts: list[Memory], old: str, new: str) -> Memory | None:
    """The stored fact that a changed fact replaces.

    Either the agent names it, or the new fact is a variant of a stored one about the same
    thing ("Trinkt Kaffee mit Zucker" and "Trinkt Kaffee ohne Zucker"), which small models
    often do not mark as a change.
    """
    return _named(facts, old, new) or _variant(facts, new)


def _named(facts: list[Memory], old: str, new: str) -> Memory | None:
    """The fact the agent names as replaced, if the new fact is about the same thing."""
    named = max(facts, key=lambda m: similarity(m.text, old), default=None) if old else None
    if named is not None and similarity(named.text, old) >= 0.6 and overlap(named.text, new) > 0:
        return named
    return None


def _variant(facts: list[Memory], new: str) -> Memory | None:
    """The fact a new fact is the closest variant of (decision 51). Of two equally close, the first."""
    first = _WORD.findall(new.lower())[:1]
    variants = [
        m
        for m in facts
        if similarity(m.text, new) >= SAME_TOPIC and _WORD.findall(m.text.lower())[:1] == first
    ]
    return max(variants, key=lambda m: similarity(m.text, new), default=None)


def _to_delete(request: Request, what: str, facts: list[Memory], last: Memory | None = None) -> Memory | None:
    """The stored fact that ``what`` means, or ``last`` if it is still stored as it was, if the
    sentence allows deleting exactly that one.

    The agent sees all facts and may name the wrong one, or more than was asked for. So the fact
    itself is held against the sentence: if the sentence says what is to be forgotten, the fact must
    be about that, and about nothing that belongs to another request or is to be kept.
    """
    facts = [m for m in facts if request.permits(m.text)]
    about = [m for m in facts if request.covers(m.text)]
    named_in_sentence = request.names_topic and not request.everything
    candidates = about if about or named_in_sentence else facts
    if last is not None:
        best = last if last in candidates else None
    else:
        named = subject_words(what)
        candidates = [
            m for m in candidates if content_words(m.text) & named or similarity(m.text, what) >= SAME_FACT
        ]
        best = max(
            candidates,
            key=lambda m: (len(content_words(m.text) & named), similarity(m.text, what)),
            default=None,
        )
    if best is None:
        return None
    covered = request.covers(best.text)
    if request.protects(best.text) or any(covered < request.covers(m.text) for m in about):
        return None
    return best


def _withdraw_quotes(context: ToolContext, person: Person) -> None:
    """A quote from a conversation could still hold what is to be forgotten, in any wording.

    A decision that outlasts its conversation leaves the quotes of the next ones alone.
    """
    context.store.withdraw_summaries(person.id, context.sentence.quotes, epoch=person.voice_epoch)
    if context.turn is not None:
        context.turn.forgets = True


def _nothing_forgotten(what: str, *more: str) -> ToolResult:
    return ToolResult(" ".join([NOTHING_FORGOTTEN, *more]), ok=False, outcome="missing", data={"what": what})


async def forget(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    person = speaker(context)
    what = text_argument(arguments, "what")
    store = context.store
    request = read_request(context.utterance)
    try:
        if request.gives_up_quotes:
            _withdraw_quotes(context, person)
        if not request.allows_deleting(what):
            # The agent took "Sag die Erinnerung ab" or "Danke" for this tool. A deleted fact is gone, so
            # the sentence itself has the last word.
            unclear = request.asks or request.unclear
            return _nothing_forgotten(what, *([ONE_AT_A_TIME] if unclear else []))
        # A newer fact may also match the words. Only what this decision was made about counts. A
        # fact someone else changed since stays in view, so that no other one is taken in its place.
        view = context.facts_in_view()
        facts = view[0] if view is not None else store.facts(person.id)
        last, certain = context.last_stored()
        bare = what.lower() in _LAST or not subject_words(what)
        if bare:
            # Without a memory before it there is nothing "das gerade" could mean, whatever facts contain.
            target = _to_delete(request, what, facts, last) if last is not None else None
        else:
            target = _to_delete(request, what, facts)
            if target is not None and not request.means(target.text):
                # The sentence only says "das". The agent may have picked any fact for it.
                certain = certain and target == last
            else:
                certain = target is None or not context.sentence.may_mean_newer(person.id, target, request)
        if target is None or not certain:
            if target is not None and request.means(target.text):
                return _nothing_forgotten(what, ASK_FIRST)
            if not certain or any(bare or content_words(m.text) & subject_words(what) for m in facts):
                return _nothing_forgotten(what, ONE_AT_A_TIME)
            return ToolResult("Dazu hatte ich nichts gespeichert.", ok=False, outcome="missing")
        if not store.forget_memory(target, epoch=person.voice_epoch):
            return ToolResult("Der Eintrag hat sich inzwischen geändert.", ok=False, outcome="changed")
        _withdraw_quotes(context, person)
    except LookupError:
        return ToolResult(ok=False, outcome="revoked")
    # A following remember may correct the very fact that was just removed. Only a deletion of
    # the conversation's own changes what a decision takes for known.
    context.note_change(removed=target)
    return ToolResult(f"Okay, vergessen: {target.text}.", outcome="deleted", data={"text": target.text})


def claim_voice(context: ToolContext, name: str) -> ToolResult:
    """Link the voice of this turn to the name once the person or the owner confirms it."""
    state = context.state
    store = context.store
    try:
        claim = store.add_voice_claim(name, context.voice, revision=context.people_revision)
    except LookupError:
        return _repeat_introduction(name)
    name = claim.claimed_name
    state.claimed_names.add(name)
    logger.info("Voice claim {} created", claim.id)
    if claim.person_id is None:
        return ToolResult(
            f"{name}, dich gibt es bei mir noch nicht. Im Kontrollzentrum kann man dich hinzufügen, "
            "dann erkenne ich dich.",
            outcome="claimed",
        )
    return ToolResult(
        f"Bestätige deine Stimme bitte einmal im Kontrollzentrum, {name}, dann erkenne ich dich.",
        outcome="claimed",
    )


def _repeat_introduction(name: str) -> ToolResult:
    return ToolResult(
        f"Sag mir bitte noch einmal in einem ganzen Satz, dass du {name} bist, damit ich mir "
        "deine Stimme merken kann.",
        outcome="waiting",
    )


async def introduce(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    state = context.state
    name = clean_name(text_argument(arguments, "name"))
    # "Gast" is how the action agent sees an unknown voice, not a name.
    if state is None or context.person is not None or not name or name.lower() in ("pebbo", "gast"):
        return ToolResult(outcome="ignored")
    if not context.same_turn():
        # Someone has spoken since, or the conversation ended. Whose name this is is not sure any more.
        return ToolResult(outcome="ignored")
    # The action agent sometimes takes a guest who talks about Sara for Sara introducing herself.
    if context.utterance and not introduces_self(context.utterance, name):
        logger.info("A name was mentioned, but nobody introduced themselves")
        return ToolResult(outcome="ignored")
    heard = name
    known = context.store.find_similar_person(heard)
    name = known.name if known else heard
    if name in state.claimed_names:
        return ToolResult(outcome="pending")
    if context.voice is None or context.people_revision is None:
        # The name does not wait for the next sentence, which may be someone else's.
        logger.info("Introduction heard, but the voice was too short, mixed or not sure")
        return _repeat_introduction(name)
    return claim_voice(context, heard)


def register_memory_tools(registry: ToolRegistry) -> None:
    registry.register(
        Tool(
            name="remember",
            description=(
                "Merkt sich dauerhaft etwas über die sprechende Person: wenn sie darum bittet, oder wenn sie "
                "nebenbei etwas Dauerhaftes über sich erzählt (Vorlieben, Abneigungen, Familie, Freunde, "
                "Haustiere, Arbeit, Hobbys, Gewohnheiten, Geburtstage, Allergien, grössere Pläne). Nicht "
                "für Smalltalk, Stimmungen des Moments oder schon Bekanntes. Wenn sich etwas Bekanntes "
                "geändert hat, gib den alten Eintrag als replaces an."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "text": {
                        "type": "string",
                        "description": "Kurz und ohne Subjekt, z. B. 'Mag Kaffee ohne Zucker'",
                    },
                    "explicit": {
                        "type": "boolean",
                        "description": "true, wenn die Person ausdrücklich ums Merken gebeten hat",
                    },
                    "replaces": {
                        "type": "string",
                        "description": "Der bisherige Eintrag, der nicht mehr stimmt, sonst leer",
                    },
                },
                "required": ["text", "explicit"],
            },
            run=remember,
        )
    )
    registry.register(
        Tool(
            name="forget",
            description=(
                "Löscht etwas Gemerktes der sprechenden Person: wenn sie das möchte, oder wenn ein "
                "bekannter Eintrag nicht mehr stimmt."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "what": {
                        "type": "string",
                        "description": "Der Eintrag, der gelöscht werden soll, oder 'zuletzt'",
                    }
                },
                "required": ["what"],
            },
            run=forget,
        )
    )
    registry.register(
        Tool(
            name="introduce",
            description=(
                "Wenn eine noch unbekannte Stimme sagt, wie sie heisst, zum Beispiel 'ich bin Sara' oder "
                "'hier ist Tom'. Pebbo lernt dann die Stimme, nach einer Bestätigung im Kontrollzentrum."
            ),
            parameters={
                "type": "object",
                "properties": {"name": {"type": "string", "description": "Der Vorname"}},
                "required": ["name"],
            },
            run=introduce,
            permission="everyone",
        )
    )
