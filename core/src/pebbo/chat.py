"""Text chat with Pebbo from the phone app.

The chat uses the same persona, per-person context and action agent as the voice
conversation (see ``pebbo.voice.assistant``): the action agent picks tools from the
registry while the language model answers, the registry checks the permissions, and the
tools' sentences are returned after the answer. Each phone keeps a short history of its
own, so "vergiss das" still knows what "das" is.

A conversation belongs to one pairing, named by the hash of the phone's token (decisions 138 and 151).
The chat reloads the person after waiting for an earlier message and after gathering context.
Both model requests check access when their workers start and after connecting and any TLS
handshake, before sending HTTP data. The chat checks again before each tool and before saving a turn.
A message with an id is carried out once, however often it arrives (``pebbo.sent_messages``).

Routine tools and requests to clarify a cancellation replace the model's guess. A successful
cancellation goes into actions with the other confirmations.
When the action agent fails or leaves something out, the reply says that nothing was done, and
as long as a routine waits for a yes, the reply says that it is not saved.
"""

from __future__ import annotations

import asyncio
import json
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from loguru import logger
from pipecat.processors.aggregators.llm_context import LLMContext

from pebbo.calendars.storage import calendar_book
from pebbo.config import VoiceConfig
from pebbo.languages import DEFAULT, Phrase, within
from pebbo.lists import entry_book
from pebbo.local_http import MODEL_ANSWER, fetch
from pebbo.providers.foreign import Foreign
from pebbo.providers.service import providers_for
from pebbo.routines.model import ROUTINE_TOOLS
from pebbo.sent_messages import OutcomeUnknown, sent_messages_for
from pebbo.store import Person, Store
from pebbo.tools.registry import ToolRegistry, ToolResult
from pebbo.voice.assistant import (
    EMPTY_ANSWER,
    TRANSCRIPT_LEVEL,
    UNDECIDED,
    ActionAgent,
    confirmation_sentences,
    context_message,
    refresh,
)
from pebbo.voice.brevity import shorten
from pebbo.voice.emotion import EMOTIONS, split_emotion
from pebbo.voice.forgetting import read_request
from pebbo.voice.honesty import HonestSpeech, sentences
from pebbo.voice.session import ConversationState
from pebbo.voice.speech_text import clean_for_speech
from pebbo.voice.summary import outdated_messages, withdraw_if_asked
from pebbo.voice.untold import untold_for

if TYPE_CHECKING:
    from pebbo.voice.pipeline import VoiceServices

# Messages of a phone's chat the model sees: the last five exchanges.
HISTORY_MESSAGES = 10
MAX_ANSWER_TOKENS = 200
# Outcomes of tools that read out what the person asked for: appointments, the day, routines.
ANSWERING_OUTCOMES = frozenset({"listed", "briefed", "tested", "empty"})
# Tools that ask which entry or list is meant instead of guessing. The question replaces the model's answer.
_SELECTING = ("delete_event", "cancel_reminder", "add_entry", "finish_entry", "change_entry", "remove_entry")
# What the reply adds when something the model may have promised did not happen.
NOTHING_DONE = Phrase(
    "Ob ich dafür etwas tun soll, konnte ich gerade nicht prüfen. Getan habe ich nichts.",
    "I couldn't check just now whether I should do something for that. I did nothing.",
)
NOT_POSSIBLE = Phrase(
    "Das kann ich noch nicht, getan habe ich dafür nichts.", "I can't do that yet, so I did nothing for it."
)
ONLY_THE_ROUTINE = Phrase("Sonst habe ich jetzt nichts getan.", "Apart from that I did nothing now.")
TRY_AGAIN = Phrase(
    "Das konnte ich gerade nicht verarbeiten. Schreib es mir bitte noch einmal.",
    "I couldn't process that just now. Please write it to me again.",
)
ROLE_CHANGED = Phrase(
    "Deine Rolle hat sich geändert. Ich kann die Antwort nicht zeigen. Was ich schon getan habe, bleibt "
    "bestehen.",
    "Your role has changed. I can't show the answer. What I have already done stays as it is.",
)
# To a message sent again whose answer may name what was deleted since, or is not for this person any more.
ALREADY_ANSWERED = Phrase(
    "Darum habe ich mich schon gekümmert. Die Antwort von damals zeige ich nicht mehr, denn seither "
    "hat sich etwas geändert.",
    "I have already dealt with that. I no longer show the answer from then, because something has "
    "changed since.",
)
_NOTES = {"undecided": NOTHING_DONE, "unknown": NOT_POSSIBLE, "left_out": ONLY_THE_ROUTINE}


@dataclass(frozen=True)
class ChatModel:
    """Where the chat thinks: the Ollama endpoint, the answer model and the action agent's model."""

    base_url: str
    model: str
    decision_model: str


def current_model(voice: VoiceServices | None) -> Callable[[], ChatModel]:
    """The model of the best reachable compute device, as for a new voice conversation."""
    config = voice.config if voice is not None else VoiceConfig()

    def current() -> ChatModel:
        if voice is None:
            return ChatModel(config.llm_base_url, config.llm_model, config.decision_model or config.llm_model)
        device = voice.device()
        decision = config.decision_model if device.id == 0 else ""
        return ChatModel(device.base_url, device.model, decision or device.model)

    return current


class ChatUnavailable(Exception):
    """The language model could not be reached."""

    def __init__(self, *, nothing_done: bool = False) -> None:
        """``nothing_done``: no tool was started either, so the message may count again."""
        super().__init__()
        self.nothing_done = nothing_done


class NotPaired(Exception):
    """The phone was unpaired, or its person removed, before the answer was ready."""


@dataclass(frozen=True)
class ChatReply:
    answer: str
    emotion: str
    # What Pebbo did, as the tools' short sentences.
    actions: list[str]


def complete(
    base_url: str,
    model: str,
    messages: list[dict[str, Any]],
    *,
    allowed: Callable[[], bool] | None = None,
) -> str:
    """Ask the model for Pebbo's answer, on this computer or a compute device at home.

    Like every request to the model, it goes straight to an address at home, without proxies
    or redirects (see ``pebbo.local_http``). The chat supplies ``allowed`` to check its pairing
    after connecting, before sending any HTTP data. Raises ``OSError`` or ``ValueError``.
    """
    body = {"model": model, "stream": False, "max_tokens": MAX_ANSWER_TOKENS, "messages": messages}
    url = f"{base_url.rstrip('/')}/chat/completions"
    reply = json.loads(fetch(url, body, timeout=60, limit=MODEL_ANSWER, allowed=allowed))
    return str(reply.get("choices", [{}])[0].get("message", {}).get("content") or "")


def honest_answer(text: str, allowed: list[str]) -> str:
    """Drop sentences that claim an action the system did not carry out (see pebbo.voice.honesty)."""
    speech = HonestSpeech()
    for sentence in allowed:
        speech.allow(sentence)
    # The app shows the actions under the answer, so the answer need not repeat them.
    repeated = {" ".join(sentence.split()).lower() for sentence in allowed}
    kept = [
        "" if " ".join(sentence.split()).lower() in repeated else speech.filter(sentence)
        for sentence in sentences(text)
    ]
    return " ".join(sentence for sentence in kept if sentence).strip()


def _answers(name: str, result: ToolResult) -> bool:
    """Whether a tool's sentence is the answer itself, so the model's own answer is dropped."""
    if not result.say:
        return False
    if name in _SELECTING:
        return not result.ok
    if name == "forget":
        return result.outcome == "asked"
    return name in ROUTINE_TOOLS or (result.ok and result.outcome in ANSWERING_OUTCOMES)


def _open_note(state: ConversationState, person: Person) -> str:
    """Says that something still waits for a yes, so silence is never mistaken for success."""
    question = state.routines.open(person.id)
    if question is None:
        return ""
    if question.kind == "forget":
        return Phrase(
            "Den Eintrag «{text}» habe ich nicht vergessen.", "I have not forgotten the entry «{text}»."
        ).fill(text=question.text)
    if question.kind == "delete":
        note = Phrase("Die Routine «{name}» ist nicht gelöscht.", "The routine «{name}» is not deleted.")
    else:
        note = Phrase(
            "Die Routine «{name}» ist noch nicht gespeichert.", "The routine «{name}» is not saved yet."
        )
    return note.fill(name=question.name)


@dataclass
class _Session:
    state: ConversationState
    # The hash of the token of the phone this conversation belongs to. An earlier version gave
    # the numbers of removed phones and people away again, a token is never given out twice.
    pairing: str
    history: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=HISTORY_MESSAGES))
    # Which of the answers a provider gave. What decides never gets those.
    foreign: Foreign = field(default_factory=Foreign)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    # The latest edit of a fact that the history was checked against.
    edits_seen: int = 0

    def let_go_of_edited(self, store: Store, person_id: int, *, again: bool = False) -> None:
        """Remove what repeats a fact as it was before someone edited it on a screen (decision 182).

        ``again`` marks a second look at the same message. The next message comes back to it.
        """
        latest, edits = store.edits_since(self.edits_seen, {person_id})
        if not again:
            self.edits_seen = latest
        ended = outdated_messages(self.history, edits) if edits else set()
        if ended:
            kept = [message for message in self.history if id(message) not in ended]
            self.history.clear()
            self.history.extend(kept)


class TextChat:
    """Pebbo's text answers for paired phones, one short conversation per phone."""

    def __init__(
        self,
        store: Store,
        model: Callable[[], ChatModel],
        registry: ToolRegistry | None = None,
        *,
        language: str = DEFAULT,
    ) -> None:
        """``language`` is the one the core speaks, for the sentences Pebbo has in both."""
        self._store = store
        self._model = model
        self._registry = registry
        self._language = language
        self._sessions: dict[int, _Session] = {}
        self._sent = sent_messages_for(store)
        # The messages with an id that are being carried out, by the pairing and that id.
        self._running: dict[tuple[str, str], asyncio.Task[ChatReply]] = {}

    def forget(self, phone_id: int) -> None:
        """Drop a phone's conversation, for example when it is unpaired."""
        session = self._sessions.pop(phone_id, None)
        if session is not None:
            session.state.ended = True
            session.state.routines.end()

    def history(self, phone_id: int) -> list[dict[str, Any]]:
        session = self._sessions.get(phone_id)
        return list(session.history) if session else []

    def _paired_person(self, phone_id: int, person_id: int, pairing: str) -> Person | None:
        """The person as stored now, only while the original token still belongs to this phone and person."""
        person = self._store.person(person_id)
        # Check the token last. A removed person's number can already belong to someone else.
        phone = self._store.phone_by_token_hash(pairing)
        if phone is None or phone.id != phone_id or phone.person_id != person_id:
            return None
        return person

    def drop_unpaired(self) -> None:
        """Forget the conversations of phones that are gone, for example with their person."""
        for phone_id, session in list(self._sessions.items()):
            if self._store.phone_by_token_hash(session.pairing) is None:
                self.forget(phone_id)

    async def answer(
        self,
        phone_id: int,
        person: Person,
        text: str,
        pairing: str,
        message_id: str | None = None,
        repeated_after: int | None = None,
    ) -> ChatReply:
        """Like :meth:`reply`, but a message with an id is carried out at most once per pairing.

        When it arrives again, also over another way, this waits for the first one or gives its answer.
        ``repeated_after``: see :meth:`pebbo.sent_messages.SentMessages.take`.

        Raises:
            OtherWords: It was not carried out.
            OutcomeUnknown: Nobody knows what became of it, now or when it was here before.
        """
        if message_id is None:  # An app from before the ids.
            return await self.reply(phone_id, person, text, pairing)
        key = pairing, message_id
        try:
            new = self._sent.take(phone_id, person.id, pairing, message_id, text, repeated_after)
        except LookupError as error:
            raise NotPaired from error
        if new:
            # A task of its own: it goes on when the phone hangs up.
            self._running[key] = asyncio.create_task(
                self._once(phone_id, person, text, pairing, message_id), name="chat message"
            )
        if (running := self._running.get(key)) is not None:
            reply = await asyncio.shield(running)
            if new:
                return reply
            # What the answer names may be gone since it was written, so a repeat gets only what is kept.
        kept = self._sent.answer(pairing, message_id)
        return kept or ChatReply(within(ALREADY_ANSWERED, self._language), "neutral", [])

    async def _once(
        self, phone_id: int, person: Person, text: str, pairing: str, message_id: str
    ) -> ChatReply:
        before = self._sent.changes(person.id)
        try:
            reply = await self.reply(phone_id, person, text, pairing)
            self._sent.keep(pairing, message_id, person.id, reply, before)
            return reply
        except ChatUnavailable as error:
            if not error.nothing_done:
                raise OutcomeUnknown from error
            self._sent.had_no_effect(phone_id, message_id)
            raise
        finally:
            del self._running[pairing, message_id]

    async def reply(self, phone_id: int, person: Person, text: str, pairing: str) -> ChatReply:
        """Answer a message from the phone whose token has the hash ``pairing``.

        Raises :class:`NotPaired` if that pairing does not stand, also when it ends while Pebbo
        thinks: then no tool runs any more, nothing is kept and no answer goes out.
        """
        self.drop_unpaired()
        person_id, language = person.id, self._language
        if self._paired_person(phone_id, person_id, pairing) is None:
            raise NotPaired
        session = self._sessions.get(phone_id)
        if session is None or session.pairing != pairing:
            self.forget(phone_id)
            state = ConversationState(self._store, recognizer=None, by_phone=True, language=self._language)
            session = _Session(state, pairing, foreign=Foreign(self._language))
            self._sessions[phone_id] = session

        def current_person() -> Person | None:
            if session.state.ended:
                return None
            return self._paired_person(phone_id, person_id, pairing)

        def require_pairing() -> Person:
            current = current_person()
            if current is None:
                # The same phone number may already have a new conversation.
                if self._sessions.get(phone_id) is session:
                    self.forget(phone_id)
                raise NotPaired
            return current

        def allowed() -> bool:
            # A model request can carry device states restricted to the role that read them.
            current = current_person()
            return current is not None and current.role == person.role

        # A previous message or a context source may keep this request waiting.
        calendar = calendar_book(self._store).view(person)
        reminders = self._store.pending_reminders(person)
        entries = entry_book(self._store).view(person)
        async with session.lock:
            state = session.state
            # An earlier message of this phone may have held the lock for a while.
            person = require_pairing()
            state.person = person
            state.people_in_conversation.add(person.id)
            logger.log(TRANSCRIPT_LEVEL, "App message: {}", text)
            withdraw_if_asked(self._store, person, text)
            if read_request(text).asks:
                untold_for(self._store).asked_again(person)
            turn = {"role": "user", "content": text}
            session.let_go_of_edited(self._store, person.id)
            model = self._model()
            agent = ActionAgent(
                state,
                model.base_url,
                model.decision_model,
                self._registry,
                allowed=allowed,
                origin=f"phone:{phone_id}",
                pairing=pairing,
            )
            extra = await agent.source_context(person)
            current = require_pairing()
            if current.role != person.role:
                extra = []  # Sources may have included devices only the owner can see.
            person = state.person = current
            session.let_go_of_edited(self._store, person.id, again=True)
            messages = [*session.history, turn]
            initial: list[Any] = [dict(message) for message in session.foreign.marked(messages)]
            context = LLMContext(messages=initial)
            refresh(context, context_message(state, extra=extra, channel="app"), language)
            prompt = [dict(message) for message in context.get_messages() if isinstance(message, dict)]

            def write_answer() -> str:
                # Check after the wait, leaving forget() to the event loop instead of this worker.
                if not allowed():
                    raise PermissionError
                return complete(model.base_url, model.model, prompt, allowed=allowed)

            from_outside = False

            async def answering() -> tuple[str, str]:
                nonlocal from_outside
                # The one place before the model at home gets the question (decision 166).
                asked = await providers_for(self._store).ask(person, text, allowed=allowed)
                from_outside = bool(asked.answer)
                return asked.answer or await asyncio.to_thread(write_answer), asked.note

            decided_by = agent.act(
                person,
                session.foreign.left_out(messages),
                after_foreign=session.foreign.just_answered(messages),
                calendar=calendar,
                reminders=reminders,
                entries=entries,
            )

            # Deciding and answering run at the same time, as in the voice conversation.
            answered, results = await asyncio.gather(answering(), decided_by, return_exceptions=True)
            if require_pairing().role != person.role:
                return ChatReply(within(ROLE_CHANGED, language), "neutral", [])
            if isinstance(results, BaseException):
                logger.warning("The action agent failed for the app: {}", type(results).__name__)
                results = [("decision", UNDECIDED)]
            if isinstance(answered, BaseException):
                logger.warning("The language model did not answer the app: {}", type(answered).__name__)
                if not any(result.say for _name, result in results):
                    raise ChatUnavailable(nothing_done=not agent.called) from answered
                # The tools did run. An error would make the person ask for the same thing twice.
                answered = "", ""
            answer, outside_note = answered
            actions = confirmation_sentences(results, language)
            emotion, rest = split_emotion(answer)
            # The same cleaning as before speech: no stage directions, emojis or markdown.
            answer_text = shorten(honest_answer(clean_for_speech(rest), actions))
            # The model answered before the tools ran. When a tool read what was asked, such as
            # the calendar of a day, its sentence is the answer and the model's guess is dropped.
            # The same question can come from two calls. It is said once, as in a voice conversation.
            answers = list(dict.fromkeys(result.say for name, result in results if _answers(name, result)))
            if answers:
                answer_text = " ".join(answers)
                actions = [sentence for sentence in actions if sentence not in answers]
            quiet = [r.outcome for _name, r in results if not r.say]
            notes: list[str] = [_NOTES[outcome] for outcome in quiet if outcome in _NOTES]
            if outside_note and answer_text and not answers:
                notes.append(outside_note)
            waiting = "" if answers else _open_note(state, person)
            if waiting:
                if NOTHING_DONE in notes:
                    # The model may have answered as if the yes had counted.
                    answer_text, notes = within(TRY_AGAIN, language), []
                notes.append(waiting)
            actions += [note for note in (within(n, language) for n in notes) if note not in actions]
            if not answer_text and not actions:
                answer_text = within(EMPTY_ANSWER, language)
            # What a tool read out is for the person, not for the next prompt.
            kept = {result.say: result.kept_as for _name, result in results if result.kept_as}
            said = [kept.get(part, part) for part in (*(answers or [answer_text]), *actions) if part]
            if require_pairing().role != person.role:
                return ChatReply(within(ROLE_CHANGED, language), "neutral", [])
            if from_outside and answer_text and not answers:
                session.foreign.note(turn, answer_text)
            session.history.append(turn)
            session.history.append({"role": "assistant", "content": " ".join(dict.fromkeys(said))})
            return ChatReply(answer_text, emotion if emotion in EMOTIONS else "neutral", actions)
