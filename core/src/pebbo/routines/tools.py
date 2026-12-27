"""Tools that let people teach, confirm, pause, test and remove routines by talking.

The action agent passes a sentence such as "Wenn ich gehe und niemand mehr da ist, sag
tschüss" to ``teach_routine``, and a focused second call (``pebbo.routines.structure``)
turns it into a trigger, conditions and actions. That only creates a draft: Pebbo reads it
back in its own words and asks. The routine is saved active only after the person's yes
(``confirm_routine``). Routines that affect other people, watch someone else or use tools
only the owner may use also need the owner's approval.

The yes has to answer the question Pebbo asked last in the same conversation
(``pebbo.routines.talk``), and it is read a second time before it counts
(``ToolContext.consent``). A model that calls the wrong tool can therefore at most make Pebbo
ask again. Deleting a saved routine asks first as well, because it cannot be undone. An answer
counts for the version of the routine that was read out, never for another one that has its
number by now.

A voice only suggests who is speaking. So a spoken yes counts only if this very sentence was
recognised as the person's, and even the owner's voice does not approve what needs the owner:
that takes their paired phone or the control centre. On the phone, the question says so when a yes
is also the approval, and Pebbo itself has to know what every device call does.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Callable, Collection, Sequence
from dataclasses import replace
from typing import Any, Literal

from pebbo import clock
from pebbo.approvals.service import Approvals, Review
from pebbo.languages import Phrase, in_language, joined, listed, reason, within
from pebbo.routines.engine import Firing, RoutineEngine, approved
from pebbo.routines.model import (
    ACTION_TYPES,
    CONDITION_TYPES,
    DEFAULT_COOLDOWN_MINUTES,
    DEFAULT_DAILY_LIMIT,
    ROUTINE_TOOLS,
    TRIGGER_TYPES,
    RoutineError,
    UnclearField,
    describe,
    describe_limits,
    limits,
    named_limits,
    normalise,
    people_referenced,
    refuse_lost_limits,
    short_days,
)
from pebbo.routines.schedule import fold_label, next_occurrence
from pebbo.routines.storage import Routine, RoutineBook, RoutineRun, routine_book
from pebbo.routines.structure import RoutineRequest, Structurer
from pebbo.routines.talk import ANSWER_NOT_CHECKED as ANSWER_NOT_CHECKED
from pebbo.routines.talk import NOT_CLEAR as NOT_CLEAR
from pebbo.routines.talk import READ_AGAIN as READ_AGAIN
from pebbo.routines.talk import UNSURE as UNSURE
from pebbo.routines.talk import OpenQuestion, agreed, talk_of
from pebbo.store import Person, Store
from pebbo.tools.memory import similarity
from pebbo.tools.registry import (
    CUT_OFF,
    NOT_CHECKED,
    NOT_HEARD,
    VOICE_UNSURE,
    Tool,
    ToolContext,
    ToolRegistry,
    ToolResult,
    flag,
    passive,
    speaker,
    text_argument,
)
from pebbo.voice.refusals import asks_to_discard, confirms

NEEDS_OWNER = Phrase(
    "Weil sie andere betrifft, muss sie danach der Besitzer im Kontrollzentrum freigeben.",
    "Because it affects others, the owner has to approve it in the control centre afterwards.",
)
NEEDS_YOU = Phrase(
    "Damit sie gilt, musst du sie danach im Kontrollzentrum freigeben.",
    "For it to work, you have to approve it in the control centre afterwards.",
)
NOT_FOUND = Phrase("Diese Routine habe ich nicht gefunden.", "I didn't find that routine.")
NOT_UNDERSTOOD = Phrase(
    "Diese Routine habe ich nicht ganz verstanden, gespeichert ist nichts. Sag sie mir bitte noch einmal "
    "anders.",
    "I didn't quite understand that routine, so nothing is saved. Please tell me again in other words.",
)
NOTHING_OPEN = Phrase(
    "Ich habe gerade keine Routine, die auf ein Ja wartet. Sag sie mir bitte noch einmal.",
    "I have no routine waiting for a yes right now. Please tell me the routine again.",
)
DISCARDED = Phrase("Okay, die Routine speichere ich nicht.", "Okay, I won't save the routine.")
NOT_CHANGED = Phrase(
    "An deinen Routinen habe ich nichts geändert, weil ich nicht sicher war, ob du das möchtest.",
    "I changed nothing about your routines, because I wasn't sure whether you want that.",
)
ROUTINE_CHANGED = Phrase(
    "Diese Routine hat sich inzwischen geändert, getan habe ich nichts. Sag mir bitte noch einmal, was du "
    "möchtest.",
    "That routine has changed in the meantime, so I did nothing. Please tell me again what you would like.",
)
SAVE_QUESTION = Phrase("Soll ich die Routine so speichern?", "Shall I save the routine like this?")
APPROVE_QUESTION = Phrase(
    "Dein Ja ist zugleich deine Freigabe als Besitzer. Soll ich die Routine so speichern und freigeben?",
    "Your yes is also your approval as the owner. Shall I save and approve the routine like this?",
)
NO_STATES = Phrase(
    "Auf den Zustand von Geräten kann ich in Routinen noch nicht reagieren, weil ihn mir nichts meldet. "
    "Zu einer Uhrzeit oder wenn jemand kommt oder geht, klappt es.",
    "I can't react to the state of devices in routines yet, because nothing reports it to me. "
    "At a time of day, or when somebody comes or leaves, it works.",
)
_WHOLE_SENTENCE = {
    "save": Phrase(
        "Sag bitte im ganzen Satz: Ja, speichere die Routine.",
        "Please say the whole sentence: Yes, save the routine.",
    ),
    "delete": Phrase(
        "Sag bitte im ganzen Satz: Ja, lösch die Routine.",
        "Please say the whole sentence: Yes, delete the routine.",
    ),
}
_DELETE_WHICH = Phrase("Welche Routine soll ich löschen?", "Which routine shall I delete?")
_NO_ROUTINES = Phrase("Du hast noch keine Routinen.", "You have no routines yet.")
_STATES = {
    "active": Phrase(" (aktiv)", " (active)"),
    "paused": Phrase(" (pausiert)", " (paused)"),
}
_WAITING = Phrase(" (wartet auf Freigabe)", " (waiting for approval)")
_NOT_CHECKABLE = Phrase(" (Geräte noch nicht prüfbar)", " (devices can't be checked yet)")
_NOT_REVIEWED = Phrase(
    " (läuft erst, wenn der Besitzer die Geräte im Kontrollzentrum prüft und freigibt)",
    " (runs only once the owner has checked and approved the devices in the control centre)",
)
_REALLY_DELETE = Phrase("Soll ich {name} wirklich löschen?", "Shall I really delete {name}?")
# Everything about one routine. A sentence that does one of these does nothing else.
_STEPS = frozenset(ROUTINE_TOOLS) - {"list_routines"}
_WORD = re.compile(r"\w+")
# Words that say nothing about which routine is meant.
_FILLERS = {
    "die", "der", "das", "den", "dem", "des", "ein", "eine", "einen", "mein", "meine", "meinen", "und", "um",
    "im", "in", "am", "an", "auf", "bei", "beim", "zum", "zur", "mit", "von", "für", "wenn", "ich", "du",
    "sie", "es", "mir", "mich", "bitte", "routine", "routinen",
    "the", "a", "my", "and", "at", "on", "for", "with", "when", "i", "you", "it", "me", "please",
    "routines",
}  # fmt: skip


def routine_text(routine: Routine, store: Store, person: Person | None) -> str:
    """A routine read back, addressed to ``person``."""
    lost = routine_book(store).lost_people(routine)
    text = describe(routine.trigger, routine.conditions, routine.actions, routine.report, store, person, lost)
    return joined(" ", [part for part in (text, describe_limits(_agreed_limits(routine))) if part])


def shown_version(routine: Routine, text: str) -> str:
    """Names a routine as it was shown with ``text``, for whoever decides about it later.

    The words count as well as the stored routine: they contain names of people, which can change
    or belong to someone else while the routine stays the same. A phrase counts with its German wording, so
    a page stays good when the owner changes the language (decision 192).
    """
    shown = json.dumps([routine.version, routine.name, str(text)], ensure_ascii=False)
    return hashlib.sha256(shown.encode()).hexdigest()


async def approve(
    registry: ToolRegistry, book: RoutineBook, shown: Routine, approver: Callable[[], Person | None]
) -> Routine | None:
    """The owner's approval of exactly the version ``shown``, see ``Guard.approve_routine``."""
    if registry.guard is not None:
        return await registry.guard.approve_routine(shown, approver)
    owner = approver()
    return book.activate(shown, approved_by=owner.id) if owner is not None else None


def saved_routines(book: RoutineBook, person: Person) -> list[Routine]:
    """The routines a person may see and manage: their own, the owner all of them.

    Drafts are not among them, not even the owner sees them here: only the conversation a draft
    was taught in can say yes or no to it.
    """
    routines = book.routines() if person.role == "owner" else book.routines(person.id)
    return [r for r in routines if r.status != "draft" or r.confirmed_at is not None]


Resume = Literal["allowed", "approval", "owner"]


def review_state(guard: object, routine: Routine) -> Review | None:
    """Whether the owner has to look at the devices of an older routine first (decision 196)."""
    return guard.routine_review(routine) if isinstance(guard, Approvals) else None


def may_resume(store: Store, guard: object, routine: Routine, person: Person, *, by_phone: bool) -> Resume:
    """Whether a person can let a paused routine run again, or what that takes.

    approval: the owner's approval is missing or lapsed, and only the control centre gives a new one,
    whoever asks here. owner: only the owner, on their own paired phone or in the control centre. They
    may have paused it on purpose.
    """
    if review_state(guard, routine) == "required" or not approved(store, routine):
        return "approval"
    return "owner" if routine.needs_owner and not (by_phone and person.role == "owner") else "allowed"


def _shared(text: str, query: str) -> int:
    """How many telling words of ``query`` are in ``text``, also as the start of a longer word."""
    known = set(_WORD.findall(text.lower()))

    def matches(word: str) -> bool:
        return word in known or any(
            other.startswith(word) or word.startswith(other)
            for other in known
            if min(len(word), len(other)) >= 4
        )

    return sum(1 for word in set(_WORD.findall(query.lower())) - _FILLERS if matches(word))


def matching(routines: Sequence[Routine], name: str) -> list[Routine]:
    """The routines ``name`` fits best. Several mean that Pebbo has to ask which one."""
    wanted = name.strip().casefold()
    exact = [r for r in routines if r.name.casefold() == wanted]
    if exact:
        return exact
    scores = {r.id: (_shared(r.name, name), _shared(f"{r.name} {r.text}", name)) for r in routines}
    best = max(scores.values(), default=(0, 0))
    if best > (0, 0):
        return [r for r in routines if scores[r.id] == best]
    return [r for r in routines if similarity(r.name, name) >= 0.6]


def question_about(
    kind: Literal["save", "delete"], routine: Routine, person: Person, text: str, *, approves: bool = False
) -> OpenQuestion:
    """A question about exactly the version of a routine that is being read out as ``text``."""
    return OpenQuestion(
        kind,
        routine.id,
        person.id,
        routine.name,
        text,
        version=routine.version,
        uid=routine.uid,
        approves=approves,
    )


def label(routine: Routine, store: Store, person: Person) -> str:
    """The routine's name in quotes, with whose it is when it is someone else's."""
    owner = store.person(routine.person_id) if routine.person_id != person.id else None
    if owner is None:
        return f"«{routine.name}»"
    return Phrase("«{name}» von {owner}", "«{name}» of {owner}").fill(name=routine.name, owner=owner.name)


def one_step(calls: Sequence[tuple[str, dict[str, Any]]]) -> tuple[list[tuple[str, dict[str, Any]]], bool]:
    """What a sentence really does when the action agent picked several tools for it.

    A sentence about a routine does that one thing only. "Wenn ich gehe, schalte die Lichter aus"
    teaches a routine, it does not switch the lights now. A change wins over a yes or no ("Ja, aber
    um acht"), and a yes together with a no is no answer, which the second look sorts out. Returns
    the calls to make and whether something else was left out.
    """
    chosen: list[tuple[str, dict[str, Any]]] = []
    for call in calls:
        if call not in chosen:
            chosen.append(call)
    steps = [call for call in chosen if call[0] in _STEPS]
    if not steps:
        return chosen, False
    left_out = any(name not in ROUTINE_TOOLS and not passive(arguments) for name, arguments in chosen)
    names = {name for name, _ in steps}
    taught = [call for call in steps if call[0] == "teach_routine"]
    if len(taught) > 1:
        # The agent split the sentence. The structurer reads it as a whole instead.
        return [("teach_routine", {"text": ". ".join(str(a.get("text", "")) for _, a in taught)})], left_out
    if taught:
        return taught, left_out
    if {"confirm_routine", "discard_routine"} <= names:
        steps = [call for call in steps if call[0] != "discard_routine"]
    return steps, left_out


def conflicts(book: RoutineBook, trigger: dict[str, Any], exclude: int | None = None) -> list[Routine]:
    """Active routines that start on the same trigger, so the person can decide which wins."""
    return [r for r in book.routines(status="active") if r.trigger == trigger and r.id != exclude]


def _needs_owner(
    registry: ToolRegistry,
    person: Person,
    trigger: dict[str, Any],
    conditions: list[dict[str, Any]],
    actions: list[dict[str, Any]],
    affects_others: bool,
) -> bool:
    """Whether the owner has to approve. The model may ask for it, but its silence decides nothing."""
    tools = [a for a in actions if a["type"] == "tool"]
    owner_tools = any(
        (tool := registry.get(a["tool"])) is not None and tool.permission == "owner" for a in tools
    )
    guarded = any(registry.preview(a["tool"], a.get("arguments", {})).needs_owner for a in tools)
    others = bool(people_referenced(trigger, conditions) - {person.id})
    return affects_others or owner_tools or guarded or others


def _short(description: str) -> str:
    """The first sentence of a tool description, for the list of tools a routine may use."""
    first = description.split(". ", 1)[0].split(": ", 1)[0].strip()
    return first if len(first) <= 120 else first[:117] + "..."


def _arguments(parameters: dict[str, Any]) -> str:
    """The argument names of a tool, so a routine action can fill them in."""
    names = [str(name) for name in (parameters.get("properties") or {}) if name != "explicit"]
    return (
        Phrase(" (Argumente: {names})", " (arguments: {names})").fill(names=", ".join(names)) if names else ""
    )


def fit_arguments(arguments: dict[str, Any], parameters: dict[str, Any]) -> dict[str, Any]:
    """Keep only the arguments a tool knows, with a single value wrapped where it expects a list.

    Small models filled in Home Assistant's ``domain`` as "light" instead of ["light"], which
    the server rejects when the routine runs.
    """
    properties = parameters.get("properties") or {}
    fitted: dict[str, Any] = {}
    for key, value in arguments.items():
        schema = properties.get(key)
        if not isinstance(schema, dict):
            continue
        types = schema.get("type")
        if "anyOf" in schema:
            types = [option.get("type") for option in schema["anyOf"] if isinstance(option, dict)]
        wants_list = types == "array" or (
            isinstance(types, list) and "array" in types and "string" not in types
        )
        fitted[key] = [value] if wants_list and isinstance(value, str) else value
    return fitted


def _parts(routine: Routine, language: str) -> dict[str, Any]:
    """Give the structurer a draft it can copy without reinterpreting stored day indices."""
    names = [within(name, language) for name in short_days()]
    trigger = routine.trigger.copy()
    if "weekdays" in trigger:
        trigger["weekdays"] = [names[day] for day in trigger["weekdays"]]
    conditions = [condition.copy() for condition in routine.conditions]
    for condition in conditions:
        if condition["type"] == "weekday":
            condition["days"] = [names[day] for day in condition["days"]]
    # Limits that were named or are not the usual ones were agreed on, so a change of something else has
    # to keep them.
    return {
        "trigger": trigger,
        "conditions": conditions,
        "actions": routine.actions,
        "report": routine.report,
        **_agreed_limits(routine),
    }


def _agreed_limits(routine: Routine) -> dict[str, int]:
    """The limits a routine is read back with: those that someone named or that are not the usual ones."""
    return {
        name: value
        for name, value, usual in (
            ("cooldown_minutes", routine.cooldown_minutes, DEFAULT_COOLDOWN_MINUTES),
            ("daily_limit", routine.daily_limit, DEFAULT_DAILY_LIMIT),
        )
        if value != usual or name in routine.named_limits
    }


def _unsure_yes(context: ToolContext) -> ToolResult:
    """A yes in a voice that is nobody's for sure (decision 151): nothing changes, the question
    Pebbo just asked stays open, and nothing about the routine is said again."""
    talk = talk_of(context)
    question = talk.waits()
    if question is None or question.kind == "forget":
        return ToolResult(VOICE_UNSURE, ok=False, outcome="denied")
    talk.ask(replace(question, asked_at=time.time()), context.sentence)
    return ToolResult(UNSURE + " " + _WHOLE_SENTENCE[question.kind], ok=False, outcome="unsure")


def _unsure_change(_context: ToolContext) -> ToolResult:
    return ToolResult(UNSURE, ok=False, outcome="unsure")


def _by_phone(context: ToolContext) -> bool:
    return getattr(context.state, "by_phone", False) is True


def _may_approve(context: ToolContext, person: Person) -> bool:
    """Whether the person can approve in this conversation: only the owner on their own paired phone."""
    return person.role == "owner" and _by_phone(context)


def register_routine_tools(registry: ToolRegistry, structure: Structurer | None = None) -> None:
    """Add the routine tools. They check tool actions against this registry.

    ``structure`` turns the person's words into the routine format. Without it, ``teach_routine``
    needs the trigger, conditions and actions in its arguments, as in tests.
    """

    def asked_about(context: ToolContext, question: OpenQuestion) -> Routine | None:
        """The routine a question is about, while it still is the version that was read out."""
        routine = routine_book(context.store).routine(question.routine_id)
        return routine if routine is not None and routine.version == question.version else None

    def open_draft(context: ToolContext, person: Person) -> Routine | None:
        """The draft this conversation is about, if it still waits for a yes."""
        question = talk_of(context).about_routine(person.id)
        return asked_about(context, question) if question is not None and question.kind == "save" else None

    def ask_to_save(context: ToolContext, person: Person, routine: Routine) -> str:
        """Open the question whether to save a routine that is being read out. Returns the question.

        It says what else the routine needs, or that the yes is also the owner's approval. That is
        only possible if Pebbo worked out itself what each tool does, not from the model's words.
        """
        plans = [
            registry.preview(action["tool"], action.get("arguments", {}))
            for action in routine.actions
            if action["type"] == "tool"
        ]
        # A plan with a problem, such as a missing device list, says what Pebbo could not check.
        spelled_out = all(plan.text and not plan.problem for plan in plans)
        approves = routine.needs_owner and spelled_out and _may_approve(context, person)
        text = routine_text(routine, context.store, person)
        question = question_about("save", routine, person, text, approves=approves)
        talk_of(context).ask(question, context.sentence)
        if approves:
            return APPROVE_QUESTION
        if not routine.needs_owner:
            return SAVE_QUESTION
        return (NEEDS_YOU if person.role == "owner" else NEEDS_OWNER) + " " + SAVE_QUESTION

    def ask_again(context: ToolContext, question: OpenQuestion, why: str) -> ToolResult:
        """Read the open question out once more, so the next yes has something to answer."""
        person, routine = speaker(context), asked_about(context, question)
        if routine is None:
            return gone(context, question)
        text = routine_text(routine, context.store, person)
        if question.kind == "delete":
            talk_of(context).ask(
                replace(question, name=routine.name, text=text, asked_at=time.time(), direct=True),
                context.sentence,
            )
            ask: str = _REALLY_DELETE.fill(name=f"«{routine.name}»")
        else:
            ask = ask_to_save(context, person, routine)
        return ToolResult(joined(" ", [why, text, ask]), ok=False, outcome="asked")

    def gone(context: ToolContext, question: OpenQuestion) -> ToolResult:
        """The routine asked about is no longer what was read out, so there is nothing to answer."""
        talk_of(context).question = None
        routine = routine_book(context.store).routine(question.routine_id)
        if question.kind == "delete" and routine is not None and routine.version != question.version:
            return ToolResult(ROUTINE_CHANGED, ok=False, outcome="changed")
        return ToolResult(NOTHING_OPEN, ok=False, outcome="missing")

    def which(context: ToolContext, person: Person, name: str) -> Routine | ToolResult:
        """The saved routine a person means, or what to say when that is not clear.

        Without a name it is the routine talked about last, otherwise the only one there is.
        """
        routines, meant = saved_routines(routine_book(context.store), person), talk_of(context).last
        last = next((r for r in routines if r.uid == meant), None)
        found = matching(routines, name) if name else [last] if last is not None else routines
        # "Sie" is not simply the one that is left, or that has the number now.
        lost = not name and meant is not None and last is None
        if len(found) == 1 and not lost:
            return found[0]
        if not found:
            return ToolResult(NOT_FOUND, ok=False, outcome="missing")
        names = [label(r, context.store, person) for r in found[:5]]
        ask = Phrase("Welche Routine meinst du: {names}?", "Which routine do you mean: {names}?")
        either = joined(Phrase(" oder ", " or "), names)
        return ToolResult(ask.fill(names=either), ok=False, outcome="ambiguous")

    async def structured(
        context: ToolContext, arguments: dict[str, Any], draft: Routine | None, refused: str
    ) -> dict[str, Any] | None:
        if arguments.get("trigger") or structure is None:
            return arguments
        person = speaker(context)
        said = context.utterance.strip()
        text = text_argument(arguments, "text") or said
        if not text:
            return None
        fields = (
            json.dumps({"name": draft.name, **_parts(draft, context.language)}, ensure_ascii=False)
            if draft
            else ""
        )
        language = context.language
        tools = [
            (
                tool.name,
                _short(within(tool.description, language)) + within(_arguments(tool.parameters), language),
            )
            for tool in registry.tools()
            if tool.name not in ROUTINE_TOOLS and registry.denial(tool, context) is None
        ]
        talk = talk_of(context)

        def allowed() -> bool:
            return not talk.ended and context.stands()

        devices = await registry.context(context)
        if not allowed():
            return None
        filled = await structure(
            RoutineRequest(
                text, person.name, said, fields, refused, tools, devices, allowed=allowed, language=language
            ),
            in_language(TEACH_SCHEMA, language),
        )
        if filled is None:
            return None
        return {**filled, "text": said or text}

    def fit_actions(actions: Any) -> None:
        for action in actions if isinstance(actions, list) else [actions]:
            if not isinstance(action, dict) or not isinstance(action.get("arguments"), dict):
                continue
            tool = registry.get(str(action.get("tool", "")))
            if tool is not None:
                action["arguments"] = fit_arguments(action["arguments"], tool.parameters)

    def tool_fields(name: str) -> Collection[str]:
        tool = registry.get(name)
        return tool.parameters.get("properties") or () if tool is not None else ()

    async def check_devices(context: ToolContext, parts: Sequence[dict[str, Any]]) -> None:
        """Refuse a routine that waits for a device state nobody reports: it would never run."""
        entities = [str(part["entity"]) for part in parts if part.get("entity")]
        engine = RoutineEngine(context.store, registry)
        if entities and not engine.sources:
            raise RoutineError(NO_STATES)
        for entity in entities:
            if await engine.device_state(entity) is None:
                unknown = Phrase(
                    "Den Zustand von «{entity}» kenne ich nicht.", "I don't know the state of «{entity}»."
                )
                raise RoutineError(unknown.fill(entity=entity))

    async def teach(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
        person = speaker(context)
        store = context.store
        talk = talk_of(context)
        draft = open_draft(context, person)
        # From here on a yes to the old version saves nothing, also while the model still thinks.
        talk.moved_on(talk.question)
        refused, talk.refused = talk.refused, ""
        try:
            filled = await structured(context, arguments, draft, refused)
            if talk.ended or not context.stands():
                return ToolResult(ok=False, outcome="cut off")
            if filled is None:
                return ToolResult(NOT_UNDERSTOOD, ok=False, outcome="incomplete")
            # Before anything the model sent is left out.
            refuse_lost_limits(filled, tool_fields)
            if filled is not arguments:
                fit_actions(filled.get("actions"))
            arguments = filled
            trigger, conditions, actions = normalise(arguments, store, person, registry.preview)
            cooldown, daily = limits(arguments.get("cooldown_minutes"), arguments.get("daily_limit"))
            await check_devices(context, [trigger, *conditions])
        except RoutineError as error:
            if isinstance(error, UnclearField):
                talk.refused = within(reason(error), context.language)
            return ToolResult(reason(error), ok=False, outcome="incomplete")
        if talk.ended or not context.stands():
            return ToolResult(ok=False, outcome="cut off")
        book = routine_book(store)
        needs_owner = _needs_owner(
            registry, person, trigger, conditions, actions, flag(arguments, "affects_others")
        )
        try:
            routine = book.add(
                person.id,
                " ".join(text_argument(arguments, "name").replace("_", " ").split()) or "Routine",
                text_argument(arguments, "text"),
                trigger,
                conditions,
                actions,
                report=flag(arguments, "report"),
                needs_owner=needs_owner,
                cooldown_minutes=cooldown,
                daily_limit=daily,
                named_limits=named_limits(arguments, _agreed_limits(draft) if draft is not None else ()),
                epoch=context.voice_epoch if context.voice_epoch is not None else person.voice_epoch,
            )
        except LookupError:
            return ToolResult(ok=False, outcome="revoked")
        # A new version replaces the open draft of this conversation, never one of another phone.
        if draft is not None:
            book.delete(draft)
        same = draft is not None and routine_text(draft, store, person) == routine_text(
            routine, store, person
        )
        head = Phrase("Ich habe verstanden:", "I understood:")
        if same:
            head = Phrase("Daran hat sich nichts geändert:", "Nothing has changed about it:")
        parts = [head, routine_text(routine, store, person)]
        clashes = conflicts(book, trigger)
        if clashes:
            names = ", ".join(f"«{r.name}»" for r in clashes)
            clash = Phrase(
                "Achtung, {names} startet auch dann. Sag mir, ob beide gelten sollen.",
                "Careful, {names} also starts then. Tell me whether both should apply.",
            )
            parts.append(clash.fill(names=names))
        parts.append(ask_to_save(context, person, routine))
        return ToolResult(joined(" ", parts), outcome="draft", data={"routine_id": routine.id})

    async def confirm(context: ToolContext, _arguments: dict[str, Any]) -> ToolResult:
        """The person's yes to the question Pebbo asked last, whether to save or to delete."""
        person = speaker(context)
        book = routine_book(context.store)
        talk = talk_of(context)
        question = talk.about_routine(person.id)

        def routine_meant() -> Routine | None:
            """The routine asked about, if the person may still decide about it."""
            routine = asked_about(context, question) if question is not None else None
            if routine is None or question is None or question.kind == "save":
                return routine
            mine = [r.id for r in saved_routines(book, speaker(context))]
            return routine if routine.id in mine else None

        def as_read_out(routine: Routine) -> bool:
            """Whether the routine still reads as it did. A person in it may have another name now."""
            words = (routine.name, routine_text(routine, context.store, person))
            return question is not None and words == (question.name, question.text)

        if question is None:
            return ToolResult(NOTHING_OPEN, ok=False, outcome="missing")
        routine = routine_meant()
        if routine is None:
            return gone(context, question)
        if not question.direct or not as_read_out(routine):
            return ask_again(context, question, READ_AGAIN)
        if question.kind == "save":
            doing = Phrase(
                "die Routine genau so speichern: {text}", "save the routine exactly like this: {text}"
            )
            if question.approves:
                doing = Phrase(
                    "die Routine genau so speichern und als Besitzer freigeben: {text}",
                    "save the routine exactly like this and approve it as the owner: {text}",
                )
            consent = await agreed(context, doing.fill(text=question.text))
        else:
            forever = Phrase("die Routine «{name}» für immer löschen", "delete the routine «{name}» forever")
            consent = await agreed(context, forever.fill(name=question.name))
        if consent == "cut off":
            return ToolResult(ok=False, outcome=CUT_OFF)
        if consent == "not heard":
            return ToolResult(NOT_HEARD, ok=False, outcome="not heard")
        if talk.question is not question:
            return ToolResult(ok=False, outcome="unconfirmed")
        if consent == "question":
            # The conversation model answers it. The routine stays as it is.
            return ToolResult(ok=False, outcome="unconfirmed")
        if consent == "refused":
            talk.question = None
            if question.kind == "delete":
                kept = Phrase("Okay, «{name}» bleibt.", "Okay, «{name}» stays.")
                return ToolResult(kept.fill(name=question.name), outcome="kept")
            if not book.delete(routine):
                return gone(context, question)
            return ToolResult(DISCARDED, outcome="discarded")
        if consent == "unsure":
            talk.ask(replace(question, asked_at=time.time()), context.sentence)
            return ToolResult(UNSURE + " " + _WHOLE_SENTENCE[question.kind], ok=False, outcome="unsure")
        if consent == "change" and question.kind == "save":
            return await teach(context, {"text": context.utterance})
        if consent == "failed":
            return ask_again(context, question, ANSWER_NOT_CHECKED)
        # The person may repeat it in either wording, whichever they heard.
        # Only the time it starts at counts as its time, not one in a condition or a message.
        starts = routine.trigger["at"] if routine.trigger["type"] == "time" else ""
        read_out = f"«{question.name}» {question.text} {within(question.text, 'en')}"
        read_out = re.sub(r"\b\d{1,2}:\d{2}\b", lambda m: m[0] if m[0] == starts else " ", read_out)
        if consent != "given" or not confirms(context.utterance, question.kind, read_out):
            return ask_again(context, question, NOT_CLEAR)
        # Look again: the routine or the person's role may have changed while the model thought.
        person, routine = speaker(context), routine_meant()
        if routine is None:
            return gone(context, question)
        if not as_read_out(routine):
            return ask_again(context, question, READ_AGAIN)
        talk.question = None
        if question.kind == "delete":
            if not book.delete(routine):
                return gone(context, question)
            deleted = Phrase("Routine gelöscht: «{name}».", "Routine deleted: «{name}».")
            return ToolResult(deleted.fill(name=routine.name), outcome="deleted")
        approving = routine.needs_owner and question.approves and _may_approve(context, person)

        def stands() -> Person | None:
            """The person, if their phone is still paired and the conversation goes on."""
            allowed = context.allowed is None or context.allowed()
            return context.store.person(speaker(context).id) if allowed and not talk.ended else None

        def approver() -> Person | None:
            # Pebbo read the devices since. The yes was for what was read out, by the owner.
            now, still = stands(), routine_meant()
            counts = now is not None and _may_approve(context, now)
            return now if counts and still is not None and as_read_out(still) else None

        if approving:
            saved = await approve(registry, book, routine, approver)
        elif routine.needs_owner:
            saved = book.confirm(routine)
        else:
            saved = book.activate(routine)
        if saved is None:
            now = stands()
            if now is None:
                return ToolResult(ok=False, outcome="cut off")
            context.person = now
            return ask_again(context, question, READ_AGAIN)
        if saved.waiting_for_owner:
            waits = Phrase(
                "Danke! «{name}» gilt, sobald du sie im Kontrollzentrum freigibst.",
                "Thanks! «{name}» works as soon as you approve it in the control centre.",
            )
            if person.role != "owner":
                waits = Phrase(
                    "Danke! «{name}» gilt, sobald der Besitzer sie im Kontrollzentrum freigibt.",
                    "Thanks! «{name}» works as soon as the owner approves it in the control centre.",
                )
            return ToolResult(waits.fill(name=routine.name), outcome="waiting")
        done = Phrase("Gespeichert: «{name}» gilt ab jetzt.", "Saved: «{name}» is active from now on.")
        if approving:
            done = Phrase(
                "Gespeichert und freigegeben: «{name}» gilt ab jetzt.",
                "Saved and approved: «{name}» is active from now on.",
            )
        return ToolResult(done.fill(name=routine.name), outcome="active")

    async def discard(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
        person = speaker(context)
        store = context.store
        book = routine_book(store)
        talk = talk_of(context)
        name = text_argument(arguments, "name")
        question = talk.about_routine(person.id)
        if question is not None and question.kind == "delete":
            # "Ja, lösch sie" and "Nein, doch nicht" both come here, so the second look decides.
            return await confirm(context, {})
        draft = open_draft(context, person)
        if draft is not None:
            if question is not None and not asks_to_discard(context.utterance):
                return ask_again(context, question, NOT_CLEAR)
            others = matching(saved_routines(book, person), name) if name else []
            if not others or matching([draft], name):
                talk.question = None
                if not book.delete(draft):
                    return ToolResult(NOTHING_OPEN, ok=False, outcome="missing")
                return ToolResult(DISCARDED, outcome="discarded")
        elif question is not None and not name:
            # "Nein" to a draft that is no longer the one that was read out.
            return gone(context, question)
        elif not name and talk.last is None:
            return ToolResult(_DELETE_WHICH, ok=False, outcome="ambiguous")
        routine = which(context, person, name)
        if isinstance(routine, ToolResult):
            return routine
        parts: list[str] = []
        if draft is not None:
            book.delete(draft)
            dropped = Phrase("Den Entwurf «{name}» speichere ich nicht.", "I won't save the draft «{name}».")
            parts.append(dropped.fill(name=draft.name))
        text = routine_text(routine, store, person)
        talk.ask(question_about("delete", routine, person, text), context.sentence)
        parts += [text, _REALLY_DELETE.fill(name=label(routine, store, person))]
        return ToolResult(joined(" ", parts), outcome="asked")

    async def list_all(context: ToolContext, _arguments: dict[str, Any]) -> ToolResult:
        person = speaker(context)
        routines = saved_routines(routine_book(context.store), person)
        if not routines:
            return ToolResult(_NO_ROUTINES, outcome="empty")
        lines = []
        for routine in routines[:8]:
            state = _STATES.get(routine.status, _WAITING)
            review = review_state(registry.guard, routine)
            if review == "unavailable":
                state += _NOT_CHECKABLE
            elif review == "required":
                state += _NOT_REVIEWED
            lines.append(f"«{routine.name}»" + state + ": " + routine_text(routine, context.store, person))
        count = len(routines)
        head = Phrase("Du hast {count} Routinen.", "You have {count} routines.").fill(count=count)
        if count == 1:
            head = Phrase("Du hast eine Routine.", "You have one routine.")
        return ToolResult(joined(" ", [head, *lines]), outcome="listed", data={"count": count})

    async def pause(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
        person = speaker(context)
        store = context.store
        book = routine_book(store)
        routine = which(context, person, text_argument(arguments, "name"))
        if isinstance(routine, ToolResult):
            return routine
        if routine.status == "draft":
            waits = Phrase(
                "«{name}» wartet noch auf die Freigabe.", "«{name}» is still waiting for approval."
            )
            return ToolResult(waits.fill(name=routine.name), ok=False, outcome="waiting")
        resume, name = flag(arguments, "resume"), label(routine, store, person)
        doing = Phrase("die Routine {name} pausieren", "pause the routine {name}")
        if resume:
            doing = Phrase("die Routine {name} wieder laufen lassen", "let the routine {name} run again")
        consent = await agreed(context, doing.fill(name=name))
        if consent == "cut off":
            return ToolResult(ok=False, outcome=CUT_OFF)
        if consent != "given":
            say = {"question": "", "not heard": NOT_HEARD, "unsure": UNSURE, "failed": NOT_CHECKED}.get(
                consent, NOT_CHANGED
            )
            return ToolResult(say, ok=False, outcome="unwanted")
        # Look again: the routine or the person's role may have changed while the model thought.
        current = next((r for r in saved_routines(book, speaker(context)) if r.id == routine.id), None)
        if current is None:
            return ToolResult(NOT_FOUND, ok=False, outcome="missing")
        if current.version != routine.version:
            return ToolResult(ROUTINE_CHANGED, ok=False, outcome="changed")
        allowed = may_resume(store, registry.guard, current, speaker(context), by_phone=_by_phone(context))
        if resume and allowed == "approval":
            first = Phrase(
                "{name} muss zuerst der Besitzer im Kontrollzentrum freigeben.",
                "The owner has to approve {name} in the control centre first.",
            )
            return ToolResult(first.fill(name=name), ok=False, outcome="waiting")
        if resume and allowed == "owner":
            only = Phrase(
                "{name} darf nur der Besitzer wieder laufen lassen, im Chat auf dem eigenen Handy oder im "
                "Kontrollzentrum.",
                "Only the owner may let {name} run again, in the chat on their own phone or in the "
                "control centre.",
            )
            return ToolResult(only.fill(name=name), ok=False, outcome="waiting")
        changed = book.set_status(routine, "active" if resume else "paused")
        if changed is None:
            return ToolResult(ROUTINE_CHANGED, ok=False, outcome="changed")
        talk_of(context).last = changed.uid
        if resume:
            runs = Phrase("{name} läuft wieder.", "{name} is running again.")
            return ToolResult(runs.fill(name=name), outcome="active")
        return ToolResult(
            Phrase("{name} ist pausiert.", "{name} is paused.").fill(name=name), outcome="paused"
        )

    async def test(context: ToolContext, arguments: dict[str, Any]) -> ToolResult:
        person = speaker(context)
        store = context.store
        name = text_argument(arguments, "name")
        engine = RoutineEngine(store, registry)
        draft = open_draft(context, person)
        if draft is not None:
            others = matching(saved_routines(routine_book(store), person), name) if name else []
            if not others or matching([draft], name):
                tried = await dry_run(engine, draft)
                if tried is None:
                    return ToolResult(NOTHING_OPEN, ok=False, outcome="missing")
                # The dry run leaves out when it starts, which belongs to what the owner approves.
                whole = [routine_text(draft, store, person)] if draft.needs_owner else []
                yet = Phrase("Noch ist sie nicht gespeichert.", "It isn't saved yet.")
                parts = [tried[0], yet, *whole, ask_to_save(context, person, draft)]
                return ToolResult(joined(" ", parts), outcome="tested")
        routine = which(context, person, name)
        if isinstance(routine, ToolResult):
            return routine
        talk_of(context).last = routine.uid
        tried = await dry_run(engine, routine)
        if tried is None:
            return ToolResult(NOT_FOUND, ok=False, outcome="missing")
        return ToolResult(tried[0], outcome="tested")

    registry.register(
        Tool(
            name="teach_routine",
            description=Phrase(
                "Bringt Pebbo eine neue Routine bei: wenn die Person möchte, dass Pebbo künftig von selbst "
                "etwas tut, sobald etwas eintritt, z. B. 'Wenn ich gehe und niemand mehr da ist, schalte "
                "die Lichter aus' oder 'Jeden Werktag um sieben sag mir guten Morgen'. Auch wenn sie eine "
                "Routine, die Pebbo gerade vorgelesen hat, noch ändern möchte. Nicht für eine einmalige "
                "Erinnerung (dafür set_reminder). Pebbo liest die Routine vor und fragt, bevor sie gilt.",
                "Teaches Pebbo a new routine: when the person wants Pebbo to do something by itself in the "
                "future as soon as something happens, e.g. 'When I leave and nobody is at home any more, "
                "turn off the lights' or 'Every weekday at seven tell me good morning'. Also when they want "
                "to change a routine that Pebbo has just read out. Not for a one-time reminder (use "
                "set_reminder for that). Pebbo reads out the routine and asks before it counts.",
            ),
            parameters=TEACH_SHORT if structure is not None else TEACH_PARAMETERS,
            run=teach,
        )
    )
    registry.register(
        Tool(
            name="confirm_routine",
            description=Phrase(
                "Speichert die Routine, die Pebbo gerade vorgelesen hat, wenn die Person auf die Frage "
                "'Soll ich die Routine so speichern?' zustimmt (ja, passt, genau so). Auch wenn sie "
                "zustimmt, dass Pebbo eine Routine löscht.",
                "Saves the routine that Pebbo has just read out, when the person agrees to the question "
                "'Shall I save the routine like this?' (yes, that's right, exactly). Also when they agree "
                "that Pebbo deletes a routine.",
            ),
            parameters={"type": "object", "properties": {}},
            run=confirm,
            takes_a_no=True,
            unsure=_unsure_yes,
        )
    )
    registry.register(
        Tool(
            name="discard_routine",
            description=Phrase(
                "Verwirft die gerade vorgelesene Routine, wenn die Person sie doch nicht möchte, oder löscht "
                "eine gespeicherte Routine, wenn die Person das möchte. Vor dem Löschen fragt Pebbo nach.",
                "Drops the routine that was just read out when the person does not want it after all, or "
                "deletes a saved routine when the person wants that. Pebbo asks before deleting.",
            ),
            parameters=_NAME_ONLY,
            run=discard,
            takes_a_no=True,
        )
    )
    registry.register(
        Tool(
            name="list_routines",
            description=Phrase(
                "Zählt die Routinen der Person auf, wenn sie wissen möchte, welche Routinen es gibt.",
                "Lists the person's routines when they want to know which routines there are.",
            ),
            parameters={"type": "object", "properties": {}},
            run=list_all,
        )
    )
    registry.register(
        Tool(
            name="pause_routine",
            description=Phrase(
                "Pausiert eine Routine, wenn die Person sie vorübergehend nicht möchte, oder setzt sie mit "
                "resume=true wieder fort.",
                "Pauses a routine when the person does not want it for a while, or continues it with "
                "resume=true.",
            ),
            parameters={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": _WHICH_ROUTINE},
                    "resume": {
                        "type": "boolean",
                        "description": Phrase(
                            "true zum Fortsetzen, sonst false", "true to continue, otherwise false"
                        ),
                    },
                },
                "required": ["name"],
            },
            run=pause,
            takes_a_no=True,
            unsure=_unsure_change,
        )
    )
    registry.register(
        Tool(
            name="test_routine",
            description=Phrase(
                "Probelauf einer Routine, wenn die Person 'probier es jetzt' oder 'teste die Routine' sagt: "
                "Pebbo prüft die Bedingungen und sagt, was er tun würde, ohne es zu tun.",
                "Dry run of a routine when the person says 'try it now' or 'test the routine': Pebbo checks "
                "the conditions and says what it would do, without doing it.",
            ),
            parameters=_NAME_ONLY,
            run=test,
        )
    )


async def dry_run(engine: RoutineEngine, routine: Routine) -> tuple[str, RoutineRun] | None:
    """Check a routine now and say what it would do, without doing it. The run is logged.

    ``None`` if the routine was deleted in the meantime.
    """
    now = clock.now()
    run = await engine.run(routine, Firing(Phrase("Probelauf", "Dry run")), now, dry_run=True)
    if run is None:
        return None
    text = _what_it_would_do(routine, run)
    if routine.status == "active":
        moment = next_occurrence(routine, now, days_ahead=366, backup_at=engine.book.backup_at)
        if moment is not None:
            following = Phrase(" Der nächste Termin ist {when}{side}.", " The next time is {when}{side}.")
            text += following.fill(when=clock.spoken_datetime(moment, now), side=fold_label(moment))
    return text, run


def _what_it_would_do(routine: Routine, run: RoutineRun) -> Phrase:
    """The run speaks the language of the core, so only this wording of the sentence is a whole one."""
    failed = [c["text"] for c in run.conditions if not c["ok"]]
    doing = Phrase(_would(run.actions), _would_en(run.actions))
    if failed:
        nothing = Phrase(
            "Gerade würde «{name}» nichts tun, weil nicht erfüllt ist, dass {failed}. Sonst {doing}.",
            "Right now «{name}» would do nothing, because it isn't true that {failed}. Otherwise {doing}.",
        )
        both = Phrase(" und ", " and ")
        return nothing.fill(name=routine.name, failed=joined(both, failed), doing=doing)
    now = Phrase("Wenn «{name}» jetzt liefe, {doing}.", "If «{name}» ran now, {doing}.")
    return now.fill(name=routine.name, doing=doing)


def _would_en(actions: Sequence[dict[str, Any]]) -> str:
    """ "I'll say «Hello»" and "I'll use «x»" as "I would say «Hello» and use «x»"."""
    return "I would " + listed([a["text"].removeprefix("I'll ") for a in actions]).en


def _would(actions: Sequence[dict[str, Any]]) -> str:
    """ "sage ich «Hallo»" and "nutze ich «x»" as "würde ich «Hallo» sagen und «x» nutzen"."""
    phrases = []
    for action in actions:
        verb, _, rest = action["text"].partition(" ich ")
        if verb == "werde":
            # "werde ich Lichter ausschalten" already ends with the infinitive.
            phrases.append(rest)
            continue
        infinitive = {"sage": "sagen", "erinnere": "erinnern", "nutze": "nutzen"}.get(verb, verb)
        phrases.append(f"{rest} {infinitive}")
    return "würde ich " + str(listed(phrases))


_WHICH_ROUTINE = Phrase("Name oder Inhalt der Routine", "Name or content of the routine")
_NAME_ONLY: dict[str, Any] = {
    "type": "object",
    "properties": {
        "name": {
            "type": "string",
            "description": Phrase(
                "Name oder Inhalt der Routine, leer für die gerade besprochene",
                "Name or content of the routine, empty for the one just talked about",
            ),
        }
    },
}

TEACH_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "name": {
            "type": "string",
            "description": Phrase(
                "Kurzer Name, z. B. 'Lichter aus beim Gehen'", "Short name, e.g. 'Lights off when leaving'"
            ),
        },
        "text": {
            "type": "string",
            "description": Phrase("Was die Person gesagt hat", "What the person said"),
        },
        "trigger": {
            "type": "object",
            "description": Phrase("Wann die Routine startet", "When the routine starts"),
            "properties": {
                "type": {
                    "type": "string",
                    "enum": list(TRIGGER_TYPES),
                    "description": Phrase(
                        "time: zu einer Uhrzeit; sunrise oder sunset: bei Sonnenaufgang oder -untergang; "
                        "arrive oder leave: wenn jemand heimkommt oder geht; device: wenn ein Gerät seinen "
                        "Zustand ändert",
                        "time: at a time of day; sunrise or sunset: at sunrise or sunset; arrive or leave: "
                        "when somebody comes home or leaves; device: when a device changes its state",
                    ),
                },
                "at": {
                    "type": "string",
                    "description": Phrase("Bei time: Uhrzeit HH:MM", "For time: time of day HH:MM"),
                },
                "weekdays": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": Phrase(
                        "Nur bei time, sunrise oder sunset: Mo, Di, Mi, Do, Fr, Sa, So (1 bis 7) oder "
                        "werktags. Für täglich weglassen oder []. Bei arrive, leave oder device gehören "
                        "Tage in eine Bedingung weekday.",
                        "Only for time, sunrise or sunset: Mon, Tue, Wed, Thu, Fri, Sat, Sun (1 to 7) or "
                        "weekdays. Leave out or [] for every day. For arrive, leave or device, days belong "
                        "in a condition weekday.",
                    ),
                },
                "offset_minutes": {
                    "type": "integer",
                    "description": Phrase(
                        "Bei sunrise oder sunset: Minuten danach (positiv) oder davor (negativ), "
                        "-720 bis 720, sonst leer",
                        "For sunrise or sunset: minutes after it (positive) or before it (negative), "
                        "-720 to 720, otherwise empty",
                    ),
                },
                "who": {
                    "type": "string",
                    "description": Phrase(
                        "Bei arrive oder leave: ein Vorname, 'ich' für die sprechende Person, 'jemand', "
                        "'erste' (die erste Person kommt) oder 'letzte' (die letzte Person geht)",
                        "For arrive or leave: a first name, 'me' for the person speaking, 'anyone', "
                        "'first' (the first person comes) or 'last' (the last person leaves)",
                    ),
                },
                "entity": {
                    "type": "string",
                    "description": Phrase("Bei device: das Gerät", "For device: the device"),
                },
                "to": {
                    "type": "string",
                    "description": Phrase(
                        "Bei device: der neue Zustand, z. B. on oder off",
                        "For device: the new state, e.g. on or off",
                    ),
                },
            },
            "required": ["type"],
        },
        "conditions": {
            "type": "array",
            "description": Phrase(
                "Nur wenn ... (leer, wenn es keine Bedingung gibt)",
                "Only if ... (empty if there is no condition)",
            ),
            "items": {
                "type": "object",
                "properties": {
                    "type": {
                        "type": "string",
                        "enum": list(CONDITION_TYPES),
                        "description": Phrase(
                            "weekday: an bestimmten Tagen; time_window: zwischen zwei Uhrzeiten; "
                            "quiet_hours oder outside_quiet_hours: während oder ausserhalb der Ruhezeit; "
                            "person_home oder "
                            "person_away: eine Person ist da oder weg; nobody_home: niemand ist da; "
                            "someone_home: jemand ist da; device_state: ein Gerät hat einen Zustand",
                            "weekday: on certain days; time_window: between two times of day; quiet_hours or "
                            "outside_quiet_hours: during or outside quiet hours; person_home or person_away: "
                            "a person is at home or away; nobody_home: nobody is at home; someone_home: "
                            "somebody is at home; device_state: a device has a state",
                        ),
                    },
                    "days": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": Phrase(
                            "Nur bei weekday: die erlaubten Tage, z. B. Mo, Fr oder Wochenende.",
                            "Only for weekday: the allowed days, e.g. Mon, Fri or weekend.",
                        ),
                    },
                    "from": {
                        "type": "string",
                        "description": Phrase("Bei time_window: HH:MM", "For time_window: HH:MM"),
                    },
                    "to": {
                        "type": "string",
                        "description": Phrase("Bei time_window: HH:MM", "For time_window: HH:MM"),
                    },
                    "who": {
                        "type": "string",
                        "description": Phrase(
                            "Bei person_home oder person_away: Vorname oder 'ich'",
                            "For person_home or person_away: first name or 'me'",
                        ),
                    },
                    "entity": {
                        "type": "string",
                        "description": Phrase("Bei device_state: das Gerät", "For device_state: the device"),
                    },
                    "state": {
                        "type": "string",
                        "description": Phrase("Bei device_state: der Zustand", "For device_state: the state"),
                    },
                },
                "required": ["type"],
            },
        },
        "actions": {
            "type": "array",
            "description": Phrase("Was Pebbo dann tut, der Reihe nach", "What Pebbo does then, in order"),
            "items": {
                "type": "object",
                "properties": {
                    "type": {
                        "type": "string",
                        "enum": list(ACTION_TYPES),
                        "description": Phrase(
                            "say: etwas laut sagen; remind: die Person an etwas erinnern; tool: ein anderes "
                            "Werkzeug von Pebbo benutzen, z. B. für Geräte",
                            "say: say something aloud; remind: remind the person of something; tool: use "
                            "another tool of Pebbo's, e.g. for devices",
                        ),
                    },
                    "text": {
                        "type": "string",
                        "description": Phrase("Bei say und remind: der Text", "For say and remind: the text"),
                    },
                    "in_minutes": {
                        "type": "integer",
                        "description": Phrase(
                            "Bei remind: wie viele Minuten später, 0 bis 1440, sonst leer",
                            "For remind: how many minutes later, 0 to 1440, otherwise empty",
                        ),
                    },
                    "tool": {
                        "type": "string",
                        "description": Phrase(
                            "Bei tool: der Name des Werkzeugs", "For tool: the name of the tool"
                        ),
                    },
                    "arguments": {
                        "type": "object",
                        "description": Phrase(
                            "Bei tool: die Argumente des Werkzeugs", "For tool: the arguments of the tool"
                        ),
                    },
                    "spoken": {
                        "type": "string",
                        "description": Phrase(
                            "Nur bei tool: was dann passiert, kurz auf Deutsch, z. B. 'Lichter ausschalten'",
                            "Only for tool: what happens then, briefly in English, e.g. 'turn off lights'",
                        ),
                    },
                },
                "required": ["type"],
            },
        },
        "report": {
            "type": "boolean",
            "description": Phrase(
                "true, wenn Pebbo danach sagen soll, was er getan hat",
                "true if Pebbo should say afterwards what it did",
            ),
        },
        "affects_others": {
            "type": "boolean",
            "description": Phrase(
                "true, wenn die Routine andere Personen betrifft oder Türen, Schlösser oder Alarme steuert",
                "true if the routine affects other people or controls doors, locks or alarms",
            ),
        },
        "cooldown_minutes": {
            "type": "integer",
            "description": Phrase(
                "Mindestabstand zwischen zwei Läufen in Minuten, 0 bis 10080. Nicht genannt: leer, nicht 0",
                "Least gap between two runs in minutes, 0 to 10080. Not mentioned: empty, not 0",
            ),
        },
        "daily_limit": {
            "type": "integer",
            "description": Phrase(
                "Höchstens so oft pro Tag, 1 bis 100. Nicht genannt: leer, nicht 0",
                "At most this often a day, 1 to 100. Not mentioned: empty, not 0",
            ),
        },
        "not_possible": {
            "type": "string",
            "description": Phrase(
                "Nur ein Abstand oder eine Ausnahme, die in kein Feld passt, wörtlich, z. B. 'jeden zweiten "
                "Montag' oder 'nicht an Feiertagen'. Sonst leer",
                "Only an interval or an exception that fits into no field, word for word, e.g. 'every other "
                "Monday' or 'not on public holidays'. Otherwise empty",
            ),
        },
    },
    "required": ["name", "trigger", "actions"],
}

# What the action agent sees: only the person's words. The full format goes to the structurer.
TEACH_SHORT: dict[str, Any] = {
    "type": "object",
    "properties": {
        "text": {
            "type": "string",
            "description": Phrase(
                "Die Routine in den Worten der Person, vollständig. Bei einer Änderung: die Änderung.",
                "The routine in the person's words, complete. For a change: the change.",
            ),
        }
    },
    "required": ["text"],
}

TEACH_SCHEMA: dict[str, Any] = {
    "name": "teach_routine",
    "description": Phrase(
        "Legt eine Routine an: wann sie startet, unter welchen Bedingungen und was Pebbo dann tut.",
        "Creates a routine: when it starts, under which conditions and what Pebbo does then.",
    ),
    "parameters": TEACH_PARAMETERS,
}
