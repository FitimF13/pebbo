"""Tools for what Pebbo knows about people: remembering, forgetting and introductions."""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Any

from loguru import logger

from pebbo.store import Memory, Store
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
    known = next(
        (m for m in store.facts(person.id) if similarity(m.text, fact) >= SAME_FACT),
        None,
    )
    quiet = passive(arguments)
    if known is not None:
        # Pebbo's answer already shows that it knows. Saying "I know" again sounds odd.
        context.sentence.note(known)
        return ToolResult(outcome="known")
    replaced = _replaced(store, person.id, text_argument(arguments, "replaces"), fact)
    if replaced is not None:
        store.delete_memory(replaced.id)
        # An old quote must not bring back what was just corrected.
        withdraw_outdated(store, person.id, replaced.text, fact)
        if context.turn is not None:
            context.turn.corrected.append((replaced.text, fact))
    memory = store.add_memory(person.id, "fact", fact, source="learned" if quiet else "said")
    context.sentence.note(memory)
    if replaced is not None:
        return ToolResult(f"Alles klar, geändert: {fact}.", outcome="stored", data={"text": fact})
    return ToolResult(
        "" if quiet else f"Hab ich mir gemerkt: {memory.text}.", outcome="stored", data={"text": fact}
    )


def _replaced(store: Store, person_id: int, old: str, new: str) -> Memory | None:
    """The stored fact that a changed fact replaces.

    Either the agent names it, or the new fact is a variant of a stored one about the same
    thing ("Trinkt Kaffee mit Zucker" and "Trinkt Kaffee ohne Zucker"), which small models
    often do not mark as a change.
    """
    facts = store.facts(person_id)
    if old:
        named = max(facts, key=lambda m: similarity(m.text, old), default=None)
        if named is not None and similarity(named.text, old) >= 0.6 and overlap(named.text, new) > 0:
            return named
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
    # Without a stored fact in the words of the sentence, the agent may have understood it better than
    # words can tell. Not next to another request: then the fact may belong to that one.
    candidates = about if request.topic and (about or request.mixed) else facts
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


def _withdraw_quotes(context: ToolContext, person_id: int) -> None:
    """A quote from a conversation could still hold what is to be forgotten, in any wording."""
    context.store.withdraw_summaries(person_id)
    if context.turn is not None:
        context.turn.forgets = True


async def forget(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    person = speaker(context)
    what = text_argument(arguments, "what")
    store = context.store
    request = read_request(context.utterance or "")
    if not request.is_about_something_else(what):
        _withdraw_quotes(context, person.id)
    if not request.allows_deleting(what):
        # The agent took "Sag die Erinnerung ab" or "Vergiss das nicht" for this tool. A deleted fact
        # is gone, so the sentence itself has the last word.
        return ToolResult(
            f"{NOTHING_FORGOTTEN} {ONE_AT_A_TIME}" if request.forgets else NOTHING_FORGOTTEN,
            ok=False,
            outcome="missing",
        )
    facts = store.facts(person.id)
    last, certain = context.sentence.last_memory(person.id)
    bare = what.lower() in _LAST or not subject_words(what)
    if bare:
        # Without a memory before it there is nothing "das gerade" could mean, whatever facts contain.
        target = _to_delete(request, what, facts, last) if last is not None else None
    else:
        target = _to_delete(request, what, facts)
        if target is not None and context.utterance and not request.means(target.text):
            # The sentence only says "das". The agent may have picked any fact for it.
            certain = certain and target == last
        else:
            certain = target is None or not context.sentence.may_mean_newer(person.id, target, request)
    if target is None or not certain:
        if not certain or any(bare or content_words(m.text) & subject_words(what) for m in facts):
            return ToolResult(f"{NOTHING_FORGOTTEN} {ONE_AT_A_TIME}", ok=False, outcome="missing")
        return ToolResult("Dazu hatte ich nichts gespeichert.", ok=False, outcome="missing")
    store.delete_memory(target.id)
    _withdraw_quotes(context, person.id)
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
    if context.utterance and not introduces_self(context.utterance, name):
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
