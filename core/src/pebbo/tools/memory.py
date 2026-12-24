"""Tools for what Pebbo knows about people: remembering, forgetting and introductions."""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Any, NamedTuple

from loguru import logger

from pebbo.store import Memory, MemoryChanged, Store
from pebbo.tools.corrections import only_numbers_differ, same_numbers, same_text
from pebbo.tools.registry import (
    TOOL_CHANGED,
    Tool,
    ToolContext,
    ToolRegistry,
    ToolResult,
    passive,
    speaker,
    text_argument,
)

# How alike two facts must be to count as the same (0 to 1).
SAME_FACT = 0.92
# A stored fact this alike, starting with the same word, is the same topic and gets updated.
SAME_TOPIC = 0.8
# Said when something changed but no stored fact could be taken for the one that no longer holds.
UNCLEAR_OLD_FACT = (
    "Welcher bisherige Eintrag damit nicht mehr stimmt, war mir nicht klar. Geändert habe ich keinen."
)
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


def same_fact(first: str, second: str) -> bool:
    """Whether two facts are the same text, both written the way Pebbo stores a fact.

    The control centre stores a text as it was typed, with a subject or full stops that the tool
    leaves out. Comparing both the same way lets the words of a stored fact name that fact.
    """
    return same_text(memory_text(first), memory_text(second))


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
    # Every fact, not only those a prompt shows: the fact that is meant may be older than these.
    facts = store.all_facts(person.id)
    settled = settle(facts, fact, memory_text(text_argument(arguments, "replaces")))
    quiet = passive(arguments)
    if settled.known:
        # Pebbo's answer already shows that it knows. Saying "I know" again sounds odd.
        return ToolResult(outcome="known")
    replaced = settled.replaced
    # No entry with the old text stays among the person's facts, and the new one is stored once.
    removed = [
        m
        for m in facts
        if replaced is not None and (same_fact(m.text, replaced.text) or same_fact(m.text, fact))
    ]
    source = "learned" if quiet else "said"
    try:
        if removed:
            # One step: the old fact is not lost for a new one that could not be written.
            memory = store.replace_facts(person.id, removed, fact, source=source)
        else:
            memory = store.add_memory(person.id, "fact", fact, source=source)
    except MemoryChanged:
        # The control centre edited or deleted the fact since it was read here.
        return ToolResult(TOOL_CHANGED, ok=False, outcome="changed")
    if context.state is not None:
        # The numbers of removed facts may be given to later ones. "Vergiss das" must not find those.
        gone = {m.id for m in removed}
        created = context.state.created_memories
        created[:] = [number for number in created if number not in gone]
        created.append(memory.id)
    # What the answer says is what happened. The confirmation of a turn does not word it anew.
    if replaced is not None:
        return ToolResult(
            f"Alles klar, geändert: {fact}.", outcome="stored", data={"text": fact, "replaced": True}
        )
    if settled.unclear:
        # Said also for a fact heard in passing: the person may take the old fact for corrected.
        return ToolResult(
            f"Hab ich mir gemerkt: {memory.text}. {UNCLEAR_OLD_FACT}",
            outcome="stored",
            data={"text": fact, "unclear": True},
        )
    return ToolResult(
        "" if quiet else f"Hab ich mir gemerkt: {memory.text}.", outcome="stored", data={"text": fact}
    )


class Settled(NamedTuple):
    """What a new fact is to the stored facts of the person."""

    # It is stored already, or it repeats a stored fact in other words. Nothing is stored or changed.
    known: bool = False
    # The stored fact that no longer holds and goes.
    replaced: Memory | None = None
    # Something changed, but not clearly one stored fact. The new fact is kept beside the others.
    unclear: bool = False


def settle(facts: list[Memory], new: str, old: str = "") -> Settled:
    """Decide what ``new`` is to ``facts``, all stored facts of the person (decisions 49, 51, 148).

    ``old`` is what the call gave as the fact that no longer holds. A fact is replaced only when it
    is clear which one. In doubt the new fact is kept beside the others, and a changed value is
    never dropped as known.
    """
    stored = any(same_fact(m.text, new) for m in facts)
    if old:
        # The call says which fact no longer holds. Only that very fact goes, and no rule below
        # picks another in its place: the one that was meant may have been edited or deleted since.
        named = next((m for m in facts if same_fact(m.text, old)), None)
        if named is not None and not same_fact(old, new) and overlap(named.text, new) > 0:
            return Settled(replaced=named)
        # A stored fact that shares nothing with the new one still holds. Nothing is unclear then.
        return Settled(known=stored, unclear=named is None and not stored)
    if stored:
        return Settled(known=True)
    near = [m for m in facts if similarity(m.text, new) >= SAME_FACT]
    moved = [m for m in facts if only_numbers_differ(memory_text(m.text), new)]
    if moved:
        # A stored fact has these words with other numbers, so a number changed. That is never a
        # repetition, whatever numbers a fact with other words has.
        if all(same_fact(m.text, moved[0].text) for m in moved) and moved[0] in near:
            return Settled(replaced=moved[0])
        if len(moved) > 1 or near:
            # Several facts have these words, or one that is less alike than a neighbour.
            return Settled(unclear=True)
    elif near:
        # As alike as a repetition (decision 49). With other numbers it is a fact of its own.
        return Settled(known=any(same_numbers(memory_text(m.text), new) for m in near))
    return Settled(replaced=_variant(facts, new))


def _variant(facts: list[Memory], new: str) -> Memory | None:
    """The stored fact that a changed fact is the closest variant of (decision 51).

    Both are about the same thing ("Trinkt Kaffee mit Zucker" and "Trinkt lieber Kaffee ohne
    Zucker"), which small models often do not mark as a change.
    """
    first = _WORD.findall(new.lower())[:1]
    variants = [
        m
        for m in facts
        if similarity(m.text, new) >= SAME_TOPIC and _WORD.findall(m.text.lower())[:1] == first
    ]
    return max(variants, key=lambda m: similarity(m.text, new), default=None)


async def forget(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    person = speaker(context)
    what = text_argument(arguments, "what")
    store = context.store
    candidates = store.facts(person.id)
    # A quote from a conversation could still hold what is to be forgotten, in any wording.
    store.withdraw_summaries(person.id)
    if context.state is not None:
        context.state.note_forget()
    created = context.state.created_memories if context.state is not None else []
    target = None
    if what.lower() in _LAST and created:
        target = next((m for m in candidates if m.id == created[-1]), None)
    if target is None and candidates:
        best = max(candidates, key=lambda m: (overlap(m.text, what), similarity(m.text, what)))
        target = best if overlap(best.text, what) > 0 else None
    if target is None:
        return ToolResult("Dazu hatte ich nichts gespeichert.", ok=False, outcome="missing")
    store.delete_memory(target.id)
    if target.id in created:
        created.remove(target.id)
    return ToolResult(f"Okay, vergessen: {target.text}.", outcome="deleted", data={"text": target.text})


def claim_voice(context: ToolContext, name: str) -> ToolResult:
    """Link the unknown voice to a name once the person or the owner confirms it."""
    state = context.state
    store = context.store
    claim = store.add_voice_claim(name, state.unknown_embedding)
    state.claimed_names.add(name)
    state.pending_name = None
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


async def introduce(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    state = context.state
    name = clean_name(text_argument(arguments, "name"))
    # "Gast" is how the action agent sees an unknown voice, not a name.
    if state is None or context.person is not None or not name or name.lower() in ("pebbo", "gast"):
        return ToolResult(outcome="ignored")
    # The action agent sometimes takes a guest who talks about Sara for Sara introducing herself.
    if state.last_utterance and not introduces_self(state.last_utterance, name):
        logger.info("A name was mentioned, but nobody introduced themselves")
        return ToolResult(outcome="ignored")
    known = context.store.find_similar_person(name)
    name = known.name if known else name
    if name in state.claimed_names:
        return ToolResult(outcome="pending")
    if state.unknown_embedding is None:
        state.pending_name = name
        logger.info("Introduction heard, waiting for enough speech to learn the voice")
        return ToolResult(
            f"Sag mir bitte noch einen Satz, {name}, damit ich mir deine Stimme merken kann.",
            outcome="waiting",
        )
    return claim_voice(context, name)


def register_memory_tools(registry: ToolRegistry) -> None:
    registry.register(
        Tool(
            name="remember",
            description=(
                "Merkt sich dauerhaft etwas über die sprechende Person: wenn sie darum bittet, oder wenn sie "
                "nebenbei etwas Dauerhaftes über sich erzählt (Vorlieben, Abneigungen, Familie, Freunde, "
                "Haustiere, Arbeit, Hobbys, Gewohnheiten, Geburtstage, Allergien, grössere Pläne). Nicht "
                "für Smalltalk, Stimmungen des Moments oder schon Bekanntes. Wenn sich etwas Bekanntes "
                "geändert hat, gib den alten Eintrag wörtlich als replaces an."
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
                        "description": "Wörtlich der bisherige Eintrag, der nicht mehr stimmt, sonst leer",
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
