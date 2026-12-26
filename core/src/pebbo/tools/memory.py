"""Tools for what Pebbo knows about people: remembering, forgetting and introductions."""

from __future__ import annotations

import re
import time
from collections.abc import Sequence
from dataclasses import replace
from difflib import SequenceMatcher
from typing import Any, NamedTuple

from loguru import logger

from pebbo import voice_consent
from pebbo.languages import Phrase, joined
from pebbo.routines.talk import (
    ANSWER_NOT_CHECKED,
    NOT_CLEAR,
    READ_AGAIN,
    UNSURE,
    OpenQuestion,
    agreed,
    question_to_forget,
    talk_of,
)
from pebbo.store import Memory, MemoryChanged, Person, Store
from pebbo.tools.corrections import names_differ, only_numbers_differ, same_text
from pebbo.tools.registry import (
    CUT_OFF,
    NOT_HEARD,
    VOICE_UNSURE,
    Tool,
    ToolContext,
    ToolRegistry,
    ToolResult,
    passive,
    speaker,
    text_argument,
)
from pebbo.voice.forgetting import (
    Request,
    content_words,
    means_everything,
    names_an_entry,
    read_request,
    says_only_that,
    subject_words,
)
from pebbo.voice.named_fact import refers_back, says_exactly, says_instead, says_of_themselves
from pebbo.voice.summary import withdraw_outdated

# From here on (0 to 1) two different texts are almost the same: what differs may be a typing error
# or the very thing that changed.
ALMOST_SAME = 0.92
# A stored fact this alike, starting with the same word, is the same topic and gets updated.
SAME_TOPIC = 0.8
# Said when the action agent wanted to forget something that nobody asked for.
NOTHING_FORGOTTEN = Phrase(
    "Aus deinem Gedächtnis habe ich nichts gelöscht.", "I deleted nothing from what I know about you."
)
# Added when the person did ask, but it is not sure enough that this fact was meant.
ONE_AT_A_TIME = Phrase(
    "Sag mir bitte in einem eigenen Satz, was ich vergessen soll.",
    "Please tell me in a sentence of its own what I should forget.",
)
# Added when an earlier sentence may be meant that was not stored (yet), so the same words do not help.
ASK_FIRST = Phrase(
    "Frag mich, was ich über dich weiss, und sag mir dann mit diesen Worten, was ich vergessen soll.",
    "Ask me what I know about you, and then tell me in those words what I should forget.",
)
# Said when the sentence asks to forget a statement that was corrected in this conversation.
ALREADY_REPLACED = Phrase(
    "Das habe ich in diesem Gespräch schon ersetzt.", "I already replaced that in this conversation."
)
FACT_CHANGED = Phrase("Der Eintrag hat sich inzwischen geändert.", "That entry has changed in the meantime.")
NOTHING_STORED = Phrase("Dazu hatte ich nichts gespeichert.", "I had nothing stored about that.")
KEPT = Phrase("Okay, das bleibt.", "Okay, that stays.")
# Said when a stored fact may no longer hold, but it is not clear that it does or which one. It is
# just as true when the person meant no correction, and beside what else happened in the turn.
UNCLEAR_OLD_FACT = Phrase(
    "Dafür habe ich keinen bisherigen Eintrag geändert.", "I changed no earlier entry for it."
)
_REMEMBERED = Phrase("Hab ich mir gemerkt: {text}.", "I'll remember that: {text}.")
# Said when a fact took the place of another one: of the one that was named, or of one Pebbo chose.
CHANGED = Phrase("Alles klar, geändert: {new}.", "Got it, changed: {new}.")
_CHANGED = {
    "changed": CHANGED,
    "guessed": Phrase(
        "Alles klar, geändert: {new}. Dafür habe ich «{old}» gelöscht.",
        "Got it, changed: {new}. I deleted «{old}» for it.",
    ),
}
_WORD = re.compile(r"[\wäöüß]+", re.IGNORECASE)
_MEMORY_SUBJECT = re.compile(
    r"^\s*(?:die person|der nutzer|die nutzerin|der benutzer|die benutzerin|der user|die userin"
    r"|the person|the user)\s+",
    re.IGNORECASE,
)
# What Pebbo asks to say in full is about its question: "Ja, vergiss den Eintrag."
_THIS_ENTRY = re.compile(r"\b(?:den|diesen) Eintrag\b", re.IGNORECASE)
_THIS_ENTRY_EN = re.compile(r"\b(?:the|this|that) entry\b", re.IGNORECASE)
_NAME = re.compile(r"[^\W\d_]+(?:-[^\W\d_]+)?")
_LAST = {
    "",
    "das",
    "zuletzt",
    "letzte",
    "das letzte",
    "das gerade",
    "eben",
    "last",
    "the last",
    "the last one",
    "that",
    "it",
}


_NO_NAMES = ("pebbo", "gast", "guest")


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
    old = memory_text(text_argument(arguments, "replaces")) or _no_longer(context.utterance, facts, fact)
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
    if not old and settled.replaced is not None and any(same_fact(m.text, fact) for m in context.guessed()):
        # The person says again what Pebbo had replaced on its own. Guessing again would cost the next one.
        settled = Settled(unclear=True)
    replaced = settled.replaced
    said = context.utterance
    if replaced is not None and said and not says_of_themselves(said, fact, replaced.text, context.remembers):
        # Also if the call names the old fact. Without a sentence the caller decided.
        settled, replaced = Settled(unclear=True), None
        if known := next((m for m in facts if same_fact(m.text, fact)), None):
            context.sentence.note(known)
            return ToolResult(outcome="known")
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
        # Whoever did not name the old fact has to hear which one went, or nobody notices a wrong guess.
        kind = "changed" if old and same_fact(replaced.text, old) else "guessed"
        say = _CHANGED[kind].fill(new=fact, old=replaced.text)
        return ToolResult(say, outcome="stored", data={"text": fact, "replaced": replaced.text})
    if settled.unclear and (old or not quiet):
        # In passing, it is said only when the call named an old fact: the person may take that one
        # for corrected. Otherwise nobody asked for a change, and a remark would only disturb.
        return ToolResult(
            _REMEMBERED.fill(text=memory.text) + " " + UNCLEAR_OLD_FACT,
            outcome="stored",
            data={"text": fact, "unclear": True},
        )
    return ToolResult(
        "" if quiet else _REMEMBERED.fill(text=memory.text), outcome="stored", data={"text": fact}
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
    variant = _variant(facts, new)
    if variant is not None and names_differ(memory_text(variant.text), new):
        # Two cats, or one with a new name. Nothing goes, also no neighbour that is less alike.
        return Settled(unclear=True)
    return Settled(replaced=variant)


def _no_longer(sentence: str, facts: list[Memory], new: str) -> str:
    """The fact that the speaker says ``new`` holds instead of, if the call did not name it: "Ich wohne
    nicht mehr in Bern, sondern in Basel" (decision 176)."""
    return next((memory_text(m.text) for m in facts if says_instead(sentence, m.text, new)), "")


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


def _meant(
    request: Request,
    what: str,
    facts: list[Memory],
    last: Memory | None = None,
    *,
    gone: Sequence[Memory] = (),
    remembers: Sequence[str] = (),
) -> Memory | None:
    """The one stored fact the sentence most likely means, or ``last`` if it can be that one.

    The agent sees all facts and may name the wrong one. So the fact is held against the sentence: if
    the sentence says what is to be forgotten, the fact must be about that, and about nothing that is to
    be kept. The words of the sentence come first, then what the agent named. That is only a choice of
    what to ask about: what goes at once is decided in :func:`forget`.

    ``gone`` are facts that the same decision has already corrected. They can still be the ones that
    are meant, and of two that fit equally they are. ``remembers`` is what it remembers, stored by
    now or not. None of that is meant.
    """
    facts = [m for m in (*gone, *facts) if request.permits(m.text) and not request.protects(m.text)]
    facts = [m for m in facts if not _said(m, remembers)]
    about = [m for m in facts if request.covers(m.text)]
    # A fact with the very word ("Kennt viele Fussballer") rather than one that only has a part of it
    # ("Spielt Fussball"), whichever the agent named (issue 141).
    about = [m for m in about if request.states(m.text) or content_words(m.text) & request.topic] or about
    fitting = about if about or (request.names_topic and not request.everything) else facts
    if last in fitting or (last is not None and not about):
        return last if last in fitting else None
    named = subject_words(what)
    alike = [m for m in fitting if content_words(m.text) & named or similarity(m.text, what) >= ALMOST_SAME]
    return max(
        alike or about,
        key=lambda m: (
            len(request.covers(m.text)),
            same_fact(m.text, what),
            len(content_words(m.text) & named),
            m in gone,
            similarity(m.text, what),
        ),
        default=None,
    )


def _was_replaced(sentence: str, request: Request, replaced: Sequence[Memory], target: Memory | None) -> bool:
    """Whether the sentence means a fact that was corrected before it rather than ``target``.

    The words the agent chose do not count here. It only sees what stands now.
    """
    rival = request.covers(target.text) if target is not None else frozenset[str]()
    return any(
        says_exactly(sentence, old.text)
        or (rival < request.covers(old.text) and request.means(old.text) and not request.protects(old.text))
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
    return ToolResult(
        joined(" ", [NOTHING_FORGOTTEN, *more]), ok=False, outcome="missing", data={"what": what}
    )


async def forget(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    """Forget a fact at once if the request names it in full, otherwise ask about it (decision 167)."""
    person = speaker(context)
    what = text_argument(arguments, "what")
    store, sentence = context.store, context.utterance
    request = read_request(sentence)
    # A newer fact may also match the words. Only what this decision was made about counts. A
    # fact someone else changed since stays in view, so that no other one is taken in its place.
    view = context.facts_in_view()
    facts = view[0] if view is not None else store.facts(person.id)
    question = talk_of(context).to_forget(person.id)
    try:
        if request.gives_up_quotes:
            _withdraw_quotes(context, person)
        if question is not None and sentence and _answers(question, request, sentence, what):
            return await _answered(context, question, what, facts)
        if not request.allows_deleting(what):
            # The agent took "Sag die Erinnerung ab" or "Danke" for this tool. A deleted fact is gone, so
            # the sentence itself has the last word.
            unclear = request.asks or request.unclear
            return _nothing_forgotten(what, *([ONE_AT_A_TIME] if unclear else []))
        # What the same decision remembers is not to be forgotten, unless the call gives its very text.
        remembers = [text for text in context.remembers if not same_fact(text, what)]
        standing = [fact.text for fact in facts]
        gone, before = ([m for m in some if not _said(m, standing)] for some in context.replaced())
        last, certain = context.last_stored()
        bare = what.lower() in _LAST or not subject_words(what)
        in_full = [m for m in (*gone, *facts) if says_exactly(sentence, m.text) and not _said(m, remembers)]
        if len(in_full) == 1:
            target: Memory | None = in_full[0]
        elif bare and (last is None or last in gone) and not request.names_topic:
            # Without a memory before it there is nothing "das gerade" could mean, whatever facts contain.
            target = last
        else:
            target = _meant(request, what, facts, last if bare else None, gone=gone, remembers=remembers)
        if target is not None and (target in in_full or request.means(target.text)):
            certain = not context.sentence.may_mean_newer(person.id, target, request)
        elif target is not None:
            # The sentence only says "das". The agent may have picked any fact for it.
            certain = certain and target == last
        else:
            certain = certain or not bare
        if target not in gone and target not in in_full and _was_replaced(sentence, request, before, target):
            say = NOTHING_FORGOTTEN + " " + ASK_FIRST if not certain else ALREADY_REPLACED
            return ToolResult(say, ok=False, outcome="missing", data={"what": what})
        if target is None or not certain:
            if target is not None and (target in in_full or request.means(target.text)):
                return _nothing_forgotten(what, ASK_FIRST)
            if not certain or any(bare or content_words(m.text) & subject_words(what) for m in facts):
                return _nothing_forgotten(what, ONE_AT_A_TIME)
            return ToolResult(NOTHING_STORED, ok=False, outcome="missing")
        if target in gone:
            # The correction in the same decision was this very request. It has said so itself.
            _withdraw_quotes(context, person)
            return ToolResult(outcome="replaced", data={"what": what})
        # "Ich trinke keinen Kaffee mehr" does not ask for anything. If the agent then names something
        # else, one of the two is mistaken.
        doubted = not request.asks and (
            last not in (None, target) if bare else not content_words(target.text) & subject_words(what)
        )
        at_once = (
            ([target] == in_full and not doubted and not refers_back(sentence))
            or (request.everything and means_everything(sentence))
            if sentence
            # Without a sentence the caller decided, for example an approval. It has to name the very fact.
            else same_fact(target.text, what)
        )
        return _forget_now(context, person, target) if at_once else _ask_to_forget(context, target)
    except LookupError:
        return ToolResult(ok=False, outcome="revoked")


def _forget_now(context: ToolContext, person: Person, fact: Memory) -> ToolResult:
    """Delete this very fact. Raises ``LookupError`` if the voice of ``person`` was deleted since."""
    if not context.store.forget_memory(fact, epoch=person.voice_epoch):
        return ToolResult(FACT_CHANGED, ok=False, outcome="changed")
    _withdraw_quotes(context, person)
    # A following remember may correct the very fact that was just removed. Only a deletion of
    # the conversation's own changes what a decision takes for known.
    context.note_change(removed=[fact])
    forgotten = Phrase("Okay, vergessen: {text}.", "Okay, forgotten: {text}.")
    return ToolResult(forgotten.fill(text=fact.text), outcome="deleted", data={"text": fact.text})


def _ask_to_forget(context: ToolContext, fact: Memory, why: str = "") -> ToolResult:
    """Name the fact and ask. Only a yes to this question deletes it, see :func:`_answered`."""
    talk = talk_of(context)
    if talk.ended:
        return ToolResult(ok=False, outcome=CUT_OFF, data={"ended": True})
    talk.ask(question_to_forget(fact, speaker(context).id), context.sentence)
    ask = Phrase("Soll ich «{text}» vergessen?", "Shall I forget «{text}»?").fill(text=fact.text)
    return ToolResult(why + " " + ask if why else ask, ok=False, outcome="asked", data={"fact": fact.id})


def _answers(question: OpenQuestion, request: Request, sentence: str, what: str) -> bool:
    """Whether the sentence answers Pebbo's question instead of asking to forget something else.

    "Vergiss das mit dem Hund" is a new request, and "Ich trinke keinen Kaffee mehr" as well. "Ja, vergiss
    das" is an answer, and so is a bare "Vergiss es" right after the question, though not a yes.
    """
    if not request.allows_deleting(what):
        return True
    topic = (
        read_request(_THIS_ENTRY_EN.sub("that", _THIS_ENTRY.sub("das", sentence)))
        if request.names_topic
        else request
    )
    if topic.names_topic and not request.covers(question.text):
        return False
    return request.asks and (_agrees(sentence) or (question.direct and says_only_that(sentence)))


def _agrees(sentence: str) -> bool:
    # Imported here: the module of the providers reads the wording of routines, which use the tools.
    from pebbo.providers.foreign import only_agrees

    return only_agrees(sentence)


async def _answered(
    context: ToolContext, question: OpenQuestion, what: str, facts: Sequence[Memory]
) -> ToolResult:
    """The person's answer to whether to forget a fact. Like ``confirm_routine``, only a yes that the
    second look confirms counts, and only for the entry that was named, while it still reads the same.
    """
    person, talk, fact = speaker(context), talk_of(context), question.fact
    if fact is None or context.store.memory_by_id(fact.id) != fact:
        talk.question = None
        return ToolResult(FACT_CHANGED, ok=False, outcome="changed")
    # "Okay, sag den Zahnarzt ab" asks for something else and is no yes, whatever else it shares.
    request = read_request(context.utterance)
    other = None if request.everyday else _rather(context.utterance, fact, facts)
    if other is not None and not same_fact(what, fact.text):
        return _ask_to_forget(context, other)
    if any(same_fact(m.text, what) for m in facts if m != fact):
        # The agent took the answer for one about another fact.
        return _ask_to_forget(context, fact, NOT_CLEAR)
    if not question.direct and not (context.answers is question and context.only_others_spoke()):
        return _ask_to_forget(context, fact, READ_AGAIN)
    plan = Phrase("den Eintrag «{text}» für immer vergessen", "forget the entry «{text}» forever")
    consent = await agreed(context, plan.fill(text=fact.text), others_may_speak=True)
    if consent == "cut off":
        return ToolResult(ok=False, outcome=CUT_OFF, data={"ended": talk.ended})
    if consent == "not heard":
        return ToolResult(NOT_HEARD, ok=False, outcome="not heard")
    if talk.question is not question or consent == "question":
        # The conversation model answers a question. The fact stays.
        return ToolResult(ok=False, outcome="unconfirmed")
    if consent == "refused":
        talk.question = None
        return ToolResult(KEPT, ok=False, outcome="kept")
    if consent == "unsure":
        return _unsure_yes(context)
    if other is not None:
        # Even if the agent names the entry that was asked about, and the second look takes this for a yes.
        return _ask_to_forget(context, other)
    means_other = request.asks or (names_an_entry(context.utterance) and not names_an_entry(fact.text))
    if consent != "given" or request.everyday or (means_other and not _agrees(context.utterance)):
        return _ask_to_forget(context, fact, ANSWER_NOT_CHECKED if consent == "failed" else NOT_CLEAR)
    talk.question = None
    return _forget_now(context, person, fact)


def _rather(sentence: str, asked: Memory, facts: Sequence[Memory]) -> Memory | None:
    """The fact an answer such as "Nein, das mit der Katze" names rather than the one asked about."""
    said = content_words(sentence)
    others = [m for m in facts if len(content_words(m.text) & said) > len(content_words(asked.text) & said)]
    return max(others, key=lambda m: len(content_words(m.text) & said), default=None)


def _unsure_yes(context: ToolContext) -> ToolResult:
    """A yes in a voice that is nobody's for sure (decision 151): nothing is forgotten, the question
    stays open, and nothing about the fact is said again."""
    talk = talk_of(context)
    question = talk.waits()
    if question is None or question.kind != "forget":
        return ToolResult(VOICE_UNSURE, ok=False, outcome="denied")
    talk.ask(replace(question, asked_at=time.time()), context.sentence)
    whole = Phrase(
        "Sag bitte im ganzen Satz: Ja, vergiss den Eintrag.",
        "Please say the whole sentence: Yes, forget the entry.",
    )
    return ToolResult(UNSURE + " " + whole, ok=False, outcome="unsure")


# What Pebbo says to a voice that introduces itself. It asks for the permission without ever saying the
# sentence itself, so its own echo can never agree for anyone.
_INTRODUCTIONS = {
    "de": {
        "ask": "Sag mir bitte in einem Satz, dass du {name} bist und dass ich mir deine Stimme merken darf. "
        "Ich speichere davon nur einen Stimmabdruck auf diesem Pebbo, keine Aufnahme, und du kannst es "
        "jederzeit zurücknehmen.",
        "ask again": "Sag mir bitte noch einmal in einem ganzen Satz, dass du {name} bist und dass ich mir "
        "deine Stimme merken darf.",
        "repeat": "Sag mir bitte noch einmal in einem ganzen Satz, dass du {name} bist, damit ich mir deine "
        "Stimme merken kann.",
        "full name": "Sag mir bitte in einem Satz deinen vollen Namen, {name}, und dass ich mir deine Stimme "
        "merken darf.",
        "own name": "Sag mir bitte in einem Satz deinen eigenen Namen und dass ich mir deine Stimme merken "
        "darf. Ich speichere davon nur einen Stimmabdruck auf diesem Pebbo, keine Aufnahme, und du kannst "
        "es jederzeit zurücknehmen.",
        "child": "Stimmen von Kindern merke ich mir nicht, {name}. Reden können wir trotzdem.",
        "no profile": "{name}, dich gibt es bei mir noch nicht. Im Kontrollzentrum kann man dich hinzufügen, "
        "dann erkenne ich dich.",
        "claimed": "Bestätige deine Stimme bitte einmal im Kontrollzentrum, {name}, dann erkenne ich dich.",
        "rejected": "Die Anfrage für {name} wurde im Kontrollzentrum abgelehnt. In diesem Gespräch merke ich "
        "mir deine Stimme darum nicht.",
    },
    "en": {
        "ask": "Please tell me in one sentence that you are {name} and that I may remember your voice. "
        "I only keep a voice fingerprint on this Pebbo, no recording, and you can take it back at any time.",
        "ask again": "Please tell me once more in a whole sentence that you are {name} and that I may "
        "remember your voice.",
        "repeat": "Please tell me once more in a whole sentence that you are {name}, so I can remember your "
        "voice.",
        "full name": "Please tell me your full name in one sentence, {name}, and that I may remember your "
        "voice.",
        "own name": "Please tell me your own name in one sentence, and that I may remember your voice. "
        "I only keep a voice fingerprint on this Pebbo, no recording, and you can take it back at any time.",
        "child": "I do not remember the voices of children, {name}. We can still talk.",
        "no profile": "{name}, I do not know you yet. Someone can add you in the control centre, then I will "
        "recognise you.",
        "claimed": "Please confirm your voice once in the control centre, {name}, then I will recognise you.",
        "rejected": "The request for {name} was rejected in the control centre. So I will not remember your "
        "voice in this conversation.",
    },
}


def _introduction(context: ToolContext, sentence: str, name: str, outcome: str) -> ToolResult:
    sentences = _INTRODUCTIONS.get(context.language, _INTRODUCTIONS["de"])
    return ToolResult(sentences[sentence].format(name=name), outcome=outcome)


async def introduce(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
    """Keep the voice of this turn under its name, if it agreed, until someone confirms whose it is."""
    state = context.state
    store = context.store
    name = clean_name(text_argument(arguments, "name"))
    # "Gast" or "guest" is how the action agent sees an unknown voice, not a name.
    if state is None or context.person is not None or not name or name.lower() in _NO_NAMES:
        return ToolResult(outcome="ignored")
    if not context.same_turn():
        # Someone has spoken since, or the conversation ended. Whose name this is is not sure any more.
        return ToolResult(outcome="ignored")
    # Only the name that was said counts, never one the agent made up.
    said = voice_consent.agreed_name(context.utterance or "")
    heard = said or _introduced_as(context.utterance or "", name)
    # The action agent sometimes takes a guest who talks about Sara for Sara introducing herself.
    if heard is None or heard.lower() in _NO_NAMES:
        logger.info("A name was mentioned, but nobody introduced themselves")
        return ToolResult(outcome="ignored")
    # Whoever says "Hier ist Sara" may be someone else. Without the permission only "Ich bin Sara" counts,
    # and only as the whole sentence.
    theirs = said is not None or voice_consent.same_name(
        heard, voice_consent.own_name(context.utterance or "") or ""
    )
    try:
        known = store.person_called(heard)
    except voice_consent.SomeoneElsesName:
        return _introduction(context, "own name", heard, "waiting")
    except voice_consent.NameUnclear:
        if not theirs:
            return _introduction(context, "own name", heard, "waiting")
        return _introduction(context, "full name", heard, "waiting")
    # Pebbo only ever says the name it heard: a stranger learns nothing about the profiles from it.
    name = known.name if known else heard
    earlier = state.claims.get(name)
    became = store.voice_claim_state(earlier.id) if earlier is not None else "gone"
    if became == "open":
        return ToolResult(outcome="pending")
    if became == "rejected":
        # Saying the name once more must not put the same question to whoever just said no.
        return _introduction(context, "rejected", heard, "refused")
    if not theirs:
        return _introduction(context, "own name", heard, "waiting")
    if context.voice is None or context.people_revision is None:
        # The name does not wait for the next sentence, which may be someone else's.
        logger.info("Introduction heard, but the voice was too short, mixed or not sure")
        return _repeat_introduction(context, heard, agreed=said is not None, known=known)
    try:
        claim = store.add_voice_claim(
            heard,
            context.voice,
            revision=context.people_revision,
            agreed_to=voice_consent.AGREED_TO if said is not None else None,
        )
    except voice_consent.ChildsVoice:
        return _introduction(context, "child", heard, "refused")
    except voice_consent.NotAgreed:
        return _introduction(context, "ask", heard, "waiting")
    except LookupError:
        return _repeat_introduction(
            context, heard, agreed=said is not None, known=store.person(known.id) if known else None
        )
    state.claimed(name, claim)
    logger.info("Voice claim {} created", claim.id)
    return _introduction(
        context, "claimed" if claim.person_id is not None else "no profile", heard, "claimed"
    )


def _introduced_as(sentence: str, name: str) -> str | None:
    """The name with which a sentence introduces someone, if the agent heard the same one.

    With any no in it nobody does, so Pebbo does not ask for a yes whoever just said no.
    """
    if voice_consent.takes_back(sentence, right_after=True):
        return None
    for heard in voice_consent.introduced_names(sentence):
        if any(similarity(part, name) >= SAME_TOPIC for part in heard.lower().split()):
            return " ".join(part[:1].upper() + part[1:] for part in heard.split())
    return None


def _repeat_introduction(
    context: ToolContext, name: str, *, agreed: bool, known: Person | None
) -> ToolResult:
    """Ask for the introduction again, with the permission in it if it is still needed.

    Only chooses the words. The store decides what is needed when the voice is to be kept.
    """
    if known is not None and known.role == "child":
        return _introduction(context, "child", name, "refused")
    if known is not None and known.voice_enabled and voice_consent.same_name(name, known.name):
        return _introduction(context, "repeat", name, "waiting")
    return _introduction(context, "ask again" if agreed else "ask", name, "waiting")


def register_memory_tools(registry: ToolRegistry) -> None:
    registry.register(
        Tool(
            name="remember",
            description=Phrase(
                "Merkt sich dauerhaft etwas über die sprechende Person: wenn sie darum bittet, oder wenn sie "
                "nebenbei etwas Dauerhaftes über sich erzählt (Vorlieben, Abneigungen, Familie, Freunde, "
                "Haustiere, Arbeit, Hobbys, Gewohnheiten, Geburtstage, Allergien, grössere Pläne). Nicht "
                "für Smalltalk, Stimmungen des Moments oder schon Bekanntes. Wenn sich etwas Bekanntes "
                "geändert hat, gib den alten Eintrag wörtlich als replaces an.",
                "Permanently remembers something about the person speaking: when they ask for it, or when "
                "they mention something lasting about themselves in passing (likes, dislikes, family, "
                "friends, pets, work, hobbies, habits, birthdays, allergies, bigger plans). Not for small "
                "talk, moods of the moment or what is already known. If something known has changed, give "
                "the old entry word for word as replaces.",
            ),
            parameters={
                "type": "object",
                "properties": {
                    "text": {
                        "type": "string",
                        "description": Phrase(
                            "Kurz und ohne Subjekt, z. B. 'Mag Kaffee ohne Zucker'",
                            "Short, in English and without a subject, e.g. 'Likes coffee without sugar'",
                        ),
                    },
                    "explicit": {
                        "type": "boolean",
                        "description": Phrase(
                            "true, wenn die Person ausdrücklich ums Merken gebeten hat",
                            "true if the person explicitly asked to remember it",
                        ),
                    },
                    "replaces": {
                        "type": "string",
                        "description": Phrase(
                            "Wörtlich der bisherige Eintrag, der nicht mehr stimmt, sonst leer",
                            "Word for word the earlier entry that is no longer true, otherwise empty",
                        ),
                    },
                },
                "required": ["text", "explicit"],
            },
            run=remember,
            revocable="undoable",
        )
    )
    registry.register(
        Tool(
            name="forget",
            description=Phrase(
                "Löscht etwas Gemerktes der sprechenden Person: wenn sie das möchte, oder wenn ein "
                "bekannter Eintrag nicht mehr stimmt. Pebbo fragt zuerst, ausser die Bitte selbst "
                "nennt den ganzen Eintrag.",
                "Deletes something remembered about the person speaking: when they want that, or when a "
                "known entry is no longer true. Pebbo asks first, unless the request itself names the "
                "whole entry.",
            ),
            parameters={
                "type": "object",
                "properties": {
                    "what": {
                        "type": "string",
                        "description": Phrase(
                            "Der Eintrag, der gelöscht werden soll, oder 'zuletzt'",
                            "The entry to delete, or 'last'",
                        ),
                    }
                },
                "required": ["what"],
            },
            run=forget,
            revocable="careful",
            unsure=_unsure_yes,
            requires_turn=True,
            not_approvable=Phrase(
                "Das kann ich nicht später freigeben lassen. Bitte lösch den Eintrag in der App.",
                "I can't ask for approval later. Please delete the entry in the app.",
            ),
        )
    )
    registry.register(
        Tool(
            name="introduce",
            description=Phrase(
                "Wenn eine noch unbekannte Stimme sagt, wie sie heisst, zum Beispiel 'ich bin Sara' oder "
                "'hier ist Tom', auch wenn sie dazu sagt, dass Pebbo sich ihre Stimme merken darf. Pebbo "
                "fragt sonst danach und lernt die Stimme nach einer Bestätigung im Kontrollzentrum.",
                "When a voice that is still unknown says its name, for example 'I am Sara' or 'this is "
                "Tom', also when it adds that Pebbo may remember its voice. Otherwise Pebbo asks for that, "
                "and it learns the voice after a confirmation in the control centre.",
            ),
            parameters={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": Phrase("Der Vorname", "The first name")}
                },
                "required": ["name"],
            },
            run=introduce,
            permission="everyone",
        )
    )
