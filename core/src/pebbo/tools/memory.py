"""Tools for what Pebbo knows about people: remembering, forgetting and introductions."""

from __future__ import annotations

import re
from collections.abc import Sequence
from difflib import SequenceMatcher
from typing import Any, NamedTuple

from loguru import logger

from pebbo.store import Memory, MemoryChanged, Person, Store
from pebbo.tools.corrections import only_numbers_differ, same_text
from pebbo.tools.registry import Tool, ToolContext, ToolRegistry, ToolResult, passive, speaker, text_argument
from pebbo.voice.forgetting import Request, content_words, read_request, subject_words
from pebbo.voice.summary import withdraw_outdated

# From here on (0 to 1) two different texts are almost the same: what differs may be a typing error
# or the very thing that changed.
ALMOST_SAME = 0.92
# A stored fact this alike, starting with the same word, is the same topic and gets updated.
SAME_TOPIC = 0.8
# Said when the action agent wanted to forget something that nobody asked for.
NOTHING_FORGOTTEN = "Aus deinem Gedächtnis habe ich nichts gelöscht."
# Added when the person did ask, but it is not sure enough that this fact was meant.
ONE_AT_A_TIME = "Sag mir bitte in einem eigenen Satz, was ich vergessen soll."
# Added when the same words do not help: an earlier sentence may be meant that was not stored (yet), or a
# fact in other words.
ASK_FIRST = "Frag mich, was ich über dich weiss, und sag mir dann mit diesen Worten, was ich vergessen soll."
# Said when the sentence asks to forget a statement that was corrected in this conversation.
ALREADY_REPLACED = "Das habe ich in diesem Gespräch schon ersetzt."
# Said when it asks to forget a statement, and what is stored about it says something else.
NOT_STORED_SO = "Das habe ich so nicht gespeichert."
# Said when a stored fact may no longer hold, but it is not clear that it does or which one. It is
# just as true when the person meant no correction, and beside what else happened in the turn.
UNCLEAR_OLD_FACT = "Dafür habe ich keinen bisherigen Eintrag geändert."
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
    facts = store.facts(person.id)
    old = memory_text(text_argument(arguments, "replaces"))
    view = context.facts_in_view()
    context.remembers.append(fact)
    # What else this decision remembers, new or stored before. A call may name one of these as outdated.
    others = [t for t in context.remembers if not same_fact(t, fact) and not same_fact(t, old)]
    stored = settle(facts, fact, old, others)
    quiet = passive(arguments)
    if stored.known:
        # Pebbo's answer already shows that it knows. Saying "I know" again sounds odd.
        context.sentence.note(next(m for m in facts if same_fact(m.text, fact)))
        return ToolResult(outcome="known")
    settled = stored if view is None else _in_view(context, view, facts, fact, old, others, stored)
    if settled is None:
        # Someone else stored, edited or deleted it during the wait, or its number was reused.
        return ToolResult(ok=False, outcome="changed")
    replaced = settled.replaced
    # No entry with the old text stays among the person's facts, and the new one is stored once.
    removed = [
        m
        for m in facts
        if replaced is not None and (same_fact(m.text, replaced.text) or same_fact(m.text, fact))
    ]
    try:
        # One step: the old fact is not lost for a new one that could not be written. The control
        # centre may also remove the person at any moment, and their number may be given away.
        memory = store.add_memory(
            person.id,
            "fact",
            fact,
            source="learned" if quiet else "said",
            epoch=person.voice_epoch,
            replaces=replaced,
            duplicates=[m for m in removed if m != replaced],
        )
        context.note_change(stored=memory, removed=removed, named=bool(old) and replaced is not None)
        if replaced is not None:
            if context.turn is not None:
                context.turn.corrected.append((replaced.text, fact))
            # An old quote must not bring back what was just corrected.
            among = context.sentence.quotes
            withdraw_outdated(store, person.id, replaced.text, fact, among=among, epoch=person.voice_epoch)
    except MemoryChanged:
        # The control centre edited or deleted the fact since it was read here.
        return ToolResult(ok=False, outcome="changed")
    except LookupError:
        return ToolResult(ok=False, outcome="revoked")
    # What the answer says is what happened. The confirmation of a turn does not word it anew.
    if replaced is not None:
        return ToolResult(
            f"Alles klar, geändert: {fact}.", outcome="stored", data={"text": fact, "replaced": replaced.text}
        )
    if settled.unclear and (old or not quiet):
        # In passing, it is said only when the call named an old fact: the person may take that one
        # for corrected. Otherwise nobody asked for a change, and a remark would only disturb.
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

    # The same text is stored already. Nothing is stored or changed.
    known: bool = False
    # The stored fact that no longer holds and goes.
    replaced: Memory | None = None
    # A stored fact may no longer hold, but not clearly which one. The new fact is kept beside them.
    unclear: bool = False


def _said(memory: Memory, others: Sequence[str]) -> bool:
    """Whether the decision itself says this fact, in another call."""
    return any(same_fact(memory.text, text) for text in others)


def settle(facts: list[Memory], new: str, old: str = "", others: Sequence[str] = ()) -> Settled:
    """Decide what ``new`` is to ``facts``, all stored facts of the person (decisions 51 and 148).

    ``old`` is what the call gave as the fact that no longer holds. ``others`` are the other facts
    of the same decision, without ``old``. They were said together ("um 8 und um 20 Uhr"), so none
    goes for another. They still count as stored facts: leaving them out would make a fact that
    nobody mentioned look like the one that is meant.
    """
    found = _rules(facts, new, old)
    if found.replaced is not None and _said(found.replaced, others):
        return Settled()
    if found.unclear and not old and _rules([m for m in facts if not _said(m, others)], new) == Settled():
        # Only facts that were said together are alike. None of them may be outdated.
        return Settled()
    return found


def _rules(facts: list[Memory], new: str, old: str = "") -> Settled:
    """The rules for one new fact on its own.

    A fact is replaced only when it is clear which one. In doubt the new fact is kept beside the
    others. Only the same text is known.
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
    moved = [m for m in facts if only_numbers_differ(memory_text(m.text), new)]
    if moved:
        # The new fact is about these words with another number, so no other fact goes for it,
        # however alike. One text goes if it is alike enough on its own. Several leave it open.
        one = moved[0]
        alike = similarity(one.text, new) >= ALMOST_SAME or _variant([one], new) is not None
        if alike and all(same_fact(m.text, one.text) for m in moved):
            return Settled(replaced=one)
        return Settled(unclear=True)
    if any(similarity(m.text, new) >= ALMOST_SAME for m in facts):
        # A changed name, a negation and a typing error look the same.
        return Settled(unclear=True)
    return Settled(replaced=_variant(facts, new))


def _in_view(
    context: ToolContext,
    view: tuple[list[Memory], list[Memory]],
    facts: list[Memory],
    new: str,
    old: str,
    others: Sequence[str],
    settled: Settled,
) -> Settled | None:
    """What the decision on this sentence may replace (decision 160), or ``None`` if someone else
    changed what it meant.

    ``view`` is what the decision knew to stand, and what the conversation removed itself since.
    The same rule that settled the fact against what is stored now, ``settled``, is asked about
    what the decision knew. Both must mean the same entry.
    """
    seen, gone = view
    named = next((m for m in gone if same_fact(m.text, old)), None) if old else None
    if named is not None and not any(same_fact(m.text, old) for m in seen):
        # The conversation removed the named fact itself. Only what it stored in its place can be
        # meant, never a fact that merely resembles the old one.
        if settled.replaced is not None:
            # The same words now find a fact that someone else stored.
            return None
        steps = context.succession(named)
        successor = steps[-1].stored
        if successor is None or _said(successor, others):
            # It forgot the fact, or this decision says what stands in its place. Neither is outdated.
            return Settled()
        if successor not in facts:
            return None
        # A guess (decision 51) may have put a fact about something else in the place of the named
        # one. It goes only when the new fact would replace it without a name as well.
        if all(step.named for step in steps):
            return Settled(replaced=successor)
        return Settled(replaced=settle([successor], new).replaced)
    if settle(seen, new, old, others).replaced != settled.replaced:
        return None
    # A fact the conversation replaced is out of the question, and the rule holds for what
    # stands. One it forgot still counts: if the rule gives another answer with it, the new fact
    # may be about that one ("Vergiss den Honig, ich trinke Kaffee mit Milch"), and nothing goes.
    forgotten = [m for m in gone if context.succession(m)[-1].stored is None]
    if not old and settle([*seen, *forgotten], new, others=others).replaced != settled.replaced:
        return settled._replace(replaced=None)
    return settled


def _variant(facts: list[Memory], new: str) -> Memory | None:
    """The fact a new fact is the closest variant of (decision 51). Of two equally close, the first.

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


def _to_delete(
    request: Request,
    what: str,
    facts: list[Memory],
    last: Memory | None = None,
    *,
    gone: Sequence[Memory] = (),
    remembers: Sequence[str] = (),
) -> Memory | None:
    """The stored fact that ``what`` means, or ``last`` if it is still stored as it was, if the
    sentence allows deleting exactly that one.

    The agent sees all facts and may name the wrong one, or more than was asked for. So the fact
    itself is held against the sentence: if the sentence says what is to be forgotten, the fact must
    be about that, and about nothing that belongs to another request or is to be kept.

    ``gone`` are facts that the same decision has already corrected. They can still be the ones that
    are meant, and of two that fit equally they are. ``remembers`` is what it remembers, stored by
    now or not. None of that is meant, and no fact that fits the words less well goes in its place.
    The same holds for a fact that says the opposite of what is to be forgotten, or something else in
    its place (decision 167).
    """
    facts = [m for m in (*gone, *facts) if request.permits(m.text)]
    about = [m for m in facts if request.covers(m.text)]
    named_in_sentence = request.names_topic and not request.everything
    fitting = about if about or named_in_sentence else facts
    candidates = [m for m in fitting if not (_said(m, remembers) or request.contradicts(m.text))]
    if last is not None:
        best = last if last in candidates else None
    else:
        named = subject_words(what)
        candidates = [
            m for m in candidates if content_words(m.text) & named or similarity(m.text, what) >= ALMOST_SAME
        ]
        best = max(
            candidates,
            key=lambda m: (
                same_fact(m.text, what),
                len(content_words(m.text) & named),
                m in gone,
                not request.differs(m.text),
                similarity(m.text, what),
            ),
            default=None,
        )
        shared = len(content_words(best.text) & named) if best is not None else 0
        if any(len(content_words(text) & named) > shared for text in remembers):
            return None
    if best is None or request.differs(best.text):
        # If the agent named the wrong one, the choice of another would be a guess.
        return None
    covered = request.covers(best.text)
    if request.protects(best.text) or any(covered < request.covers(m.text) for m in about):
        return None
    return best


def _says_otherwise(request: Request, fact: Memory) -> bool:
    return request.contradicts(fact.text) or request.differs(fact.text)


def _was_replaced(request: Request, replaced: Sequence[Memory], target: Memory | None) -> bool:
    """Whether the sentence means a fact that was corrected before it rather than ``target``.

    The words the agent chose do not count here. It only sees what stands now.
    """
    rival = request.covers(target.text) if target is not None else frozenset[str]()
    return any(
        rival < request.covers(old.text)
        and request.means(old.text)
        and not (_says_otherwise(request, old) or request.protects(old.text))
        for old in replaced
    )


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
        # What the same decision remembers is not to be forgotten, unless the call gives its very text.
        remembers = [text for text in context.remembers if not same_fact(text, what)]
        standing = [fact.text for fact in facts]
        gone, before = ([m for m in some if not _said(m, standing)] for some in context.replaced())
        last, certain = context.last_stored()
        bare = what.lower() in _LAST or not subject_words(what)
        if bare:
            # Without a memory before it there is nothing "das gerade" could mean, whatever facts contain.
            if last is None or last in gone:
                target = last
            else:
                target = _to_delete(request, what, facts, last, gone=gone, remembers=remembers)
        else:
            target = _to_delete(request, what, facts, gone=gone, remembers=remembers)
            if target is not None and not request.means(target.text):
                # The sentence only says "das". The agent may have picked any fact for it.
                certain = certain and target == last
            else:
                certain = target is None or not context.sentence.may_mean_newer(person.id, target, request)
        others = (
            [m for m in facts if _says_otherwise(request, m)]
            if target is None and not request.is_bare
            else []
        )
        meant = any(request.means(m.text) and m not in others for m in facts)
        if any(context.sentence.may_mean_newer(person.id, m, request) for m in others):
            # What is meant may still be stored, or was lost. It is too early to say that it is not there.
            return _nothing_forgotten(what, ASK_FIRST)
        if target not in gone and _was_replaced(request, before, target):
            return ToolResult(ALREADY_REPLACED, ok=False, outcome="missing", data={"what": what})
        if others and not meant:
            # Other words may still mean the same: "spiele gern Tennis" and "Mag Tennis".
            unsure = not any(request.contradicts(m.text) for m in others)
            say = f"{NOT_STORED_SO} {ASK_FIRST}" if unsure else NOT_STORED_SO
            return ToolResult(say, ok=False, outcome="missing", data={"what": what})
        if target is None or not certain:
            alike = target is None and any(request.resembles(m.text) for m in facts)
            if alike or (target is not None and request.means(target.text)):
                return _nothing_forgotten(what, ASK_FIRST)
            if not certain or any(bare or content_words(m.text) & subject_words(what) for m in facts):
                return _nothing_forgotten(what, ONE_AT_A_TIME)
            return ToolResult("Dazu hatte ich nichts gespeichert.", ok=False, outcome="missing")
        if target in gone:
            # The correction in the same decision was this very request. It has said so itself.
            _withdraw_quotes(context, person)
            return ToolResult(outcome="replaced", data={"what": what})
        if not store.forget_memory(target, epoch=person.voice_epoch):
            return ToolResult("Der Eintrag hat sich inzwischen geändert.", ok=False, outcome="changed")
        _withdraw_quotes(context, person)
    except LookupError:
        return ToolResult(ok=False, outcome="revoked")
    # A following remember may correct the very fact that was just removed. Only a deletion of
    # the conversation's own changes what a decision takes for known.
    context.note_change(removed=[target])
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
    state.claims[name] = claim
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
    earlier = state.claims.get(name)
    became = context.store.voice_claim_state(earlier.id) if earlier is not None else "gone"
    if became == "open":
        return ToolResult(outcome="pending")
    if became == "rejected":
        # Saying the name once more must not put the same question to whoever just said no.
        return ToolResult(
            f"Die Anfrage für {name} wurde im Kontrollzentrum abgelehnt. In diesem Gespräch merke ich mir "
            "deine Stimme darum nicht.",
            outcome="refused",
        )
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
