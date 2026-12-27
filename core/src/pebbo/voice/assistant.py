"""What the language model knows in a conversation, and how Pebbo acts on it.

Before each answer Pebbo adds a context message: the time, who is speaking, what Pebbo
knows about that person and their open reminders. The conversation model only talks. After
each sentence the action agent (``pebbo.voice.actions``) picks tools from the registry
(``pebbo.tools``), the registry checks the permissions and the tools run. Pebbo answers at
once, without tool results, and says what the tools really did right after its answer.
"""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Callable, Coroutine, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Literal, cast

from loguru import logger
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    DataFrame,
    Frame,
    InterruptionFrame,
    LLMContextFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
    OutputAudioRawFrame,
    TTSSpeakFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.processors.aggregators.llm_context import LLMContext, LLMContextMessage
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from pebbo import clock
from pebbo.briefing import personal_lines
from pebbo.calendars.storage import CalendarView, calendar_book
from pebbo.languages import DEFAULT, LANGUAGES, Phrase, joined, within
from pebbo.lists import EntryView, entry_book
from pebbo.providers.foreign import Foreign, only_agrees
from pebbo.routines.model import ROUTINE_TOOLS
from pebbo.routines.talk import OpenQuestion, RoutineTalk, Said
from pebbo.routines.tools import one_step
from pebbo.store import QUOTED_SUMMARY, PendingReminders, Person, Store
from pebbo.tools import builtin_tools
from pebbo.tools.memory import CHANGED, known_facts, overlap
from pebbo.tools.registry import CUT_OFF as CUT_OFF_OUTCOME
from pebbo.tools.registry import (
    NOT_WANTED,
    Consent,
    ToolContext,
    ToolRegistry,
    ToolResult,
    passive,
    text_argument,
)
from pebbo.voice.actions import GUEST, check_consent, choose_actions
from pebbo.voice.announce import (
    AnnouncementEndFrame,
    Announcements,
    AnnouncementStartFrame,
    AnnouncementStopFrame,
    SpeechResumesFrame,
)
from pebbo.voice.floor import Floor
from pebbo.voice.forgetting import asks_to_cancel, read_request
from pebbo.voice.honesty import HonestSpeech, promises
from pebbo.voice.ollama_setup import llm_request
from pebbo.voice.persona import SYSTEM_PROMPT
from pebbo.voice.sentences import begin, next_moment
from pebbo.voice.session import ConversationState, SpokenTurn, confirmed
from pebbo.voice.summary import outdated_messages, quotes_of, withdraw_if_asked
from pebbo.voice.untold import Done, NotDone, untold_for

CONTEXT_MARKER = "[Pebbo-Kontext]"
# Transcripts are personal. They are logged only when the owner turns this on for troubleshooting.
TRANSCRIPT_LEVEL = "INFO" if os.environ.get("PEBBO_LOG_TRANSCRIPTS") == "1" else "DEBUG"
ACTIONS_RULE = Phrase(
    "Was Pebbo tut, also merken, vergessen, Erinnerungen planen, Termine eintragen, Geräte schalten, Musik "
    "abspielen und mehr, passiert nach deiner Antwort von selbst und wird danach kurz bestätigt. Behaupte "
    "nie, du hättest etwas gemerkt, gelöscht, geplant, geschaltet oder ausgeführt, schreib keine Notizen "
    "darüber und sprich nie von einem System. Bei einer Bitte reicht ein kurzes 'Gern!' oder 'Mach ich!'.",
    "What Pebbo does, also remembering, forgetting, planning reminders, adding appointments, switching "
    "devices, playing music and more, happens by itself after your answer and is then briefly confirmed. "
    "Never claim that you remembered, deleted, planned, switched or carried out something, write no notes "
    "about it and never talk about a system. For a request a short 'Sure!' or 'Will do!' is enough.",
)
# Without a device list from an integration such as Home Assistant, Pebbo cannot switch anything.
NO_DEVICES_RULE = Phrase(
    "Geräte im Haus kannst du noch nicht steuern. Sag das ehrlich, wenn jemand darum bittet.",
    "You can't control devices in the house yet. Say so honestly when someone asks for it.",
)
KNOWLEDGE_RULE = Phrase(
    "Über Menschen weisst du nur, was hier steht. Sag es genau so, ohne etwas dazuzuerfinden, und "
    "erfinde nie Erinnerungen, Vorlieben, Eigenschaften oder Erlebnisse von jemandem. Wenn du etwas nicht "
    "weisst, frag nach oder sag es ehrlich.",
    "About people you only know what is written here. Say it exactly like that, without making anything "
    "up, and never invent memories, likes, traits or experiences of anyone. If you don't know something, "
    "ask or say so honestly.",
)
# Timers are for everyone who speaks to a Pebbo (decision 146), so guests hear this too.
TIMER_RULE = Phrase(
    "Einen kurzen Timer bekommt hier jeder, auch ein Gast. Er wird nach deiner Antwort von selbst gestellt, "
    "abgefragt oder abgebrochen und danach kurz bestätigt. Antworte darauf nur kurz, etwa 'Gern!', und "
    "nenne nie selbst eine Restzeit.",
    "Everyone here can get a short timer, also a guest. It is set, checked or cancelled by itself after "
    "your answer and then briefly confirmed. Answer only briefly, such as 'Sure!', and never say yourself "
    "how much time is left.",
)
# For a turn whose voice Pebbo did not surely recognise, also the first of a conversation.
UNSURE_RULES = (
    Phrase(
        "Du bist in einem Gespräch, hast die Stimme in diesem Satz aber nicht sicher erkannt. "
        "Vielleicht spricht gerade jemand anderes. Antworte kurz und freundlich auf das, was gesagt wurde.",
        "You are in a conversation, but did not surely recognise the voice in this sentence. "
        "Perhaps someone else is speaking right now. Answer what was said briefly and kindly.",
    ),
    Phrase(
        "Solange du die Stimme nicht sicher erkennst, gibst du keine persönlichen Informationen, "
        "Erinnerungen oder Termine weiter, auch nichts Persönliches aus dem Gespräch bisher, und nennst "
        "niemanden beim Namen. Du merkst dir nichts, planst nichts und schaltest nichts, versprich das auch "
        "nicht.",
        "As long as you don't surely recognise the voice, you pass on no personal information, memories "
        "or appointments, nothing personal from the conversation so far either, and call nobody by name. "
        "You remember nothing, plan nothing and switch nothing, and don't promise it either.",
    ),
    Phrase(
        "Wird nach so etwas gefragt oder darum gebeten, sag ehrlich, dass du die Stimme gerade nicht sicher "
        "erkannt hast, und bitte darum, es noch einmal in einem ganzen Satz zu sagen.",
        "If someone asks about such things or asks for them, say honestly that you did not surely recognise "
        "the voice just now, and ask them to say it again in a whole sentence.",
    ),
)
ROLE_NAMES = {
    "owner": Phrase("Besitzer", "owner"),
    "adult": Phrase("erwachsen", "adult"),
    "child": Phrase("Kind", "child"),
    "colleague": Phrase("Kollege", "colleague"),
}
# For a guest, whose voice nobody knows.
GUEST_RULES = (
    Phrase(
        "Du erkennst nur Stimmen von Menschen, die dir das selbst erlaubt und bestätigt haben. Diese Stimme "
        "hast du gerade nicht sicher erkannt, du sprichst also mit einem Gast. Wenn jemand fragt, ob du ihn "
        "erkennst, sag ehrlich, dass du die Stimme gerade nicht erkennst und dass das nur mit der eigenen "
        "Erlaubnis geht. Versprich nie, dass du sie bald erkennst.",
        "You only recognise the voices of people who allowed and confirmed that themselves. You did not "
        "surely recognise this voice just now, so you are talking to a guest. If someone asks whether you "
        "recognise them, say honestly that you don't recognise the voice right now, and that this only works "
        "with their own permission. Never promise that you will recognise it soon.",
    ),
    Phrase(
        "Wenn sich jemand mit Namen vorstellt, begrüsse die Person mit Namen. Wie es mit der Stimme "
        "weitergeht, wird danach von selbst gesagt.",
        "If someone introduces themselves by name, greet them by name. What happens with the voice is said "
        "by itself afterwards.",
    ),
    Phrase(
        "Gästen gibst du keine persönlichen Informationen, Erinnerungen oder Termine weiter. "
        "Für Gäste merkst du dir nichts und planst nichts, versprich das auch nicht.",
        "You pass on no personal information, memories or appointments to guests. "
        "You remember nothing and plan nothing for guests, and don't promise it either.",
    ),
    Phrase(
        "Über andere Menschen weisst du in diesem Gespräch nichts, auch nicht, was sie mögen oder wie "
        "sie etwas machen. Fragt der Gast nach jemand anderem, sag kurz und freundlich, dass du über "
        "andere nichts erzählst. Kennst du einen Namen nicht, sag das. Erfinde nie etwas über Menschen.",
        "You know nothing about other people in this conversation, also not what they like or how they do "
        "things. If the guest asks about someone else, say briefly and kindly that you don't talk about "
        "others. If you don't know a name, say so. Never make anything up about people.",
    ),
    Phrase(
        'Beispiel: Fragt der Gast "Was isst Tom gern?", antwortest du "Über andere erzähl ich nichts, '
        'frag Tom doch selbst!"',
        'Example: If the guest asks "What does Tom like to eat?", you answer "I don\'t talk about others, '
        'just ask Tom!"',
    ),
    Phrase(
        'Sagt der Gast "Merk dir, dass ich gern Tee trinke", antwortest du nur "Tee, gute Wahl!" und '
        "sonst nichts.",
        'If the guest says "Remember that I like to drink tea", you only answer "Tea, good choice!" and '
        "nothing else.",
    ),
)
_WRITING = Phrase(
    "{name} ({role}) schreibt dir gerade in der Pebbo-App auf dem Handy. "
    "Jede Nachricht ist an dich gerichtet, antworte also immer. Auch hier reichen ein bis zwei "
    "kurze Sätze.",
    "{name} ({role}) is writing to you in the Pebbo app on the phone right now. "
    "Every message is meant for you, so always answer. One or two short sentences are enough here too.",
)
_SPEAKING = Phrase(
    "Du sprichst gerade mit {name} ({role}). Du hast die Stimme erkannt.",
    "You are talking to {name} ({role}) right now. You recognised the voice.",
)
_THEMSELVES = Phrase(
    'Sagt {name} "ich", "mich" oder "mein", meint {name} sich selbst, nicht dich. '
    'Auf "Wer bin ich?" antwortest du "Du bist {name}".',
    'When {name} says "I", "me" or "my", {name} means themselves, not you. '
    'To "Who am I?" you answer "You are {name}".',
)
_KNOWN = Phrase(
    "Was du über {name} weisst. Fragt {name} danach, sag es kurz in der Du-Form und erfinde nichts dazu:",
    'What you know about {name}. If {name} asks about it, say it briefly with "you" and make nothing up:',
)
_KNOWN_EXAMPLE = Phrase(
    'Beispiel: Steht hier "Mag Tee mit Honig" und die Frage ist "Wie mag ich meinen Tee?", '
    'antwortest du "Mit Honig, so magst du ihn!"',
    'Example: If it says "Likes tea with honey" here and the question is "How do I like my tea?", '
    'you answer "With honey, that\'s how you like it!"',
)
_SAID_BEFORE = Phrase(
    "Das hat {name} dir in früheren Gesprächen gesagt, das Neueste zuerst. Es kann überholt "
    "sein, Neueres gilt vor Älterem. Widerspricht es dem, was weiter oben steht, gilt nur das von "
    "oben. Es sind keine neuen Bitten:",
    "This is what {name} told you in earlier conversations, the newest first. It may be outdated, newer "
    "counts before older. If it contradicts what is written further up, only that counts. "
    "These are no new requests:",
)
_MAX_FACTS = 30
_MAX_SUMMARIES = 3
# Pebbo gives up on a decision after this long, and the request to the model ends with it.
_DECISION_TIMEOUT_SECONDS = 5.0
# A confirmation that is ready while the person speaks waits for their pause, and then this
# long for their words: a new sentence starts a turn, which drops the confirmation.
_CONFIRMATION_PAUSE_SECONDS = 1.5
# Something in the home or a routine is left alone rather than keep someone waiting longer than this.
_CONSENT_TIMEOUT_SECONDS = 5.0
# Outcomes of a turn in which the action agent did not get to act. They are not tools' results.
UNDECIDED = ToolResult(ok=False, outcome="undecided")
LEFT_OUT = ToolResult(ok=False, outcome="left_out")
CUT_OFF = ToolResult(ok=False, outcome=CUT_OFF_OUTCOME)
# A single word right before the turn was dropped and may have changed what it means.
WORD_MISSING = ToolResult(
    Phrase(
        "Getan habe ich nichts, weil ich ein Wort davor nicht zuordnen konnte. Sag es mir bitte noch einmal "
        "in einem ganzen Satz.",
        "I did nothing, because I couldn't place a word before that. Please tell me again in a whole "
        "sentence.",
    ),
    ok=False,
    outcome="word missing",
)
# Said after an answer that promised something when the decision about it failed.
NOT_DONE = Phrase(
    "Das hat gerade nicht geklappt. Getan habe ich nichts, sag es mir bitte noch einmal.",
    "That didn't work just now. I did nothing, please tell me again.",
)
# The answer if nothing else is left to say, in the app and to a recognised voice. If the decision
# failed, the voice says NOT_DONE instead.
EMPTY_ANSWER = Phrase("Hm, dazu fällt mir gerade nichts ein.", "Hm, I can't think of anything right now.")
# Said after the next answer when the same person went on speaking before a tool had started.
LEFT_UNDONE = Phrase(
    "Was du davor wolltest, habe ich nicht gemacht, weil du weitergesprochen hast. Sag es mir noch einmal, "
    "wenn du es noch möchtest.",
    "I didn't do what you wanted before that, because you went on speaking. Tell me again if you still "
    "want it.",
)
PARTLY_UNDONE = Phrase(
    "Was du davor wolltest, habe ich nur zum Teil gemacht, weil du weitergesprochen hast. Sag mir, was "
    "noch fehlt.",
    "I only did part of what you wanted before that, because you went on speaking. Tell me what is still "
    "missing.",
)
# Said instead of a question about a routine when the person has said goodbye: the conversation ends,
# and a yes in the next one would answer nothing.
NO_YES_ANY_MORE = Phrase(
    "Für die Routine bräuchte ich noch dein Ja, aber du hast dich schon verabschiedet. An ihr habe ich "
    "nichts geändert. Sag es mir beim nächsten Mal noch einmal.",
    "I would still need your yes for the routine, but you have already said goodbye. I changed nothing "
    "about it. Tell me again next time.",
)
# The same for the question whether to forget a fact.
NOT_FORGOTTEN_ANY_MORE = Phrase(
    "Vergessen habe ich nichts: Dafür bräuchte ich noch dein Ja, aber du hast dich schon verabschiedet. "
    "Sag es mir beim nächsten Mal noch einmal.",
    "I forgot nothing: I would still need your yes for that, but you have already said goodbye. "
    "Tell me again next time.",
)
# Said before what took effect earlier without the person hearing so, and after it. Others may be
# listening by then and the entry may be gone, so none of it says what the entry is.
FROM_BEFORE = {"de": "Von vorhin:", "en": "From earlier:"}
WHERE_TO_LOOK = {
    "de": "Deine Einträge stehen in der App und im Kontrollzentrum.",
    "en": "Your entries are in the app and in the control centre.",
}
# The control centre shows nobody's lists (decision 182).
WHERE_LISTS_ARE = {"de": "Deine Listen stehen in der App.", "en": "Your lists are in the app."}
_DONE_BEFORE: dict[Done, dict[str, str]] = {
    "remembered": {"de": "Das habe ich mir gemerkt.", "en": "I remembered that."},
    "changed": {"de": "Das habe ich geändert.", "en": "I changed that."},
    "forgotten": {
        "de": "Was du vergessen haben wolltest, ist gelöscht.",
        "en": "What you wanted me to forget is deleted.",
    },
    "reminder set": {"de": "Deine Erinnerung ist gestellt.", "en": "Your reminder is set."},
    "listed": {"de": "Das steht jetzt so bei deinen Listen.", "en": "Your lists are up to date with that."},
}
# Said once with the next answer, after a request to forget that was not carried out before its
# conversation ended (issue 138). It never says what the request was about.
FORGOT_TOO_LATE = {
    "de": "Deine letzte Bitte, etwas zu vergessen, kam zu spät. Gelöscht habe ich nichts. Was meintest du?",
    "en": "Your last request to forget something came too late. I deleted nothing. What did you mean?",
}
# Said once with the person's next answer if something they asked for was dropped because of words that
# nobody could place, and they did not hear so. It never says what it was.
LEFT_UNDONE_BEFORE = {
    "de": "Etwas, das du vorhin wolltest, habe ich nicht gemacht. Sag es mir noch einmal, wenn du es noch "
    "möchtest.",
    "en": "I did not do something you asked for earlier. Tell me again if you still want it.",
}
_NOT_DONE_BEFORE: dict[NotDone, dict[str, str]] = {
    "forgot too late": FORGOT_TOO_LATE,
    "left undone": LEFT_UNDONE_BEFORE,
}
# What these tools did is said later if nobody heard it. A timer is heard by itself.
_SAID_LATER = frozenset({"set_reminder", "remember", "forget", "add_entry", "finish_entry"})
# Tools that do something without a second look. What one of them did is not undone with the rest.
_DONE_AT_ONCE = frozenset(
    {
        "start_timer",
        "cancel_timer",
        "set_reminder",
        "cancel_reminder",
        "remember",
        "forget",
        "add_entry",
        "finish_entry",
    }
)
# Pebbo stops waiting for the end of its confirmation after this long, if nobody heard of it.
_SPOKEN_AT_MOST_SECONDS = 60.0
# Pebbo answers without the tool sources' context (such as device states) rather than wait longer.
_SOURCE_CONTEXT_TIMEOUT_SECONDS = 1.5
# The parts of a spoken conversation next to those of recognised people, who are named by
# their number and voice epoch: what guests said and heard, and what no later turn may see.
_GUESTS: Literal["guests"] = "guests"
_NOBODY: Literal["nobody"] = "nobody"
_Part = tuple[int, int] | Literal["guests", "nobody"]


def context_message(
    state: ConversationState,
    reference: datetime | None = None,
    extra: Sequence[str] = (),
    channel: Literal["voice", "app"] = "voice",
) -> str:
    """Build the per-turn context for the person Pebbo assumes is speaking, or for a guest.

    A spoken turn uses :func:`context_for`, which also needs the person's voice in that turn.
    """
    return context_for(
        state.store, state.person, reference=reference, extra=extra, channel=channel, language=state.language
    )


def context_for(
    store: Store,
    person: Person | None,
    *,
    unsure: bool = False,
    reference: datetime | None = None,
    extra: Sequence[str] = (),
    channel: Literal["voice", "app"] = "voice",
    language: str = DEFAULT,
) -> str:
    """Build the per-turn context for a person, or for a guest when ``person`` is ``None``.

    ``unsure`` is for a turn in a known person's conversation whose voice was not surely
    theirs: the conversation goes on, but nothing Pebbo keeps about anyone is in the context.
    ``extra`` holds what tool sources add for a recognised person, for example the current
    state of the devices. It is never shown to guests. ``channel`` is "app" when the person
    writes in the phone app instead of speaking.
    """
    now = Phrase("Jetzt ist {now}.", "It is now {now}.").fill(now=clock.describe_now(reference))
    lines: list[str] = [CONTEXT_MARKER, now]
    if person is None and unsure:
        return within(joined("\n", [*lines, *UNSURE_RULES, TIMER_RULE, KNOWLEDGE_RULE]), language)
    if person is None:
        lines += [*GUEST_RULES, TIMER_RULE, KNOWLEDGE_RULE]
        return within(joined("\n", lines), language)
    name, role = person.name, ROLE_NAMES.get(person.role, person.role)
    lines.append((_WRITING if channel == "app" else _SPEAKING).fill(name=name, role=role))
    lines.append(_THEMSELVES.fill(name=name))
    facts = known_facts(store, person.id)[:_MAX_FACTS]
    household = [m.text for m in store.memories(None)][:_MAX_FACTS]
    # Older summaries were written by the model and can repeat its mistakes (decision 101).
    summaries = store.memories(person.id, kind="summary", source=QUOTED_SUMMARY, limit=_MAX_SUMMARIES)
    reminders = store.reminders(person.id)

    def at(stamp: float) -> datetime:
        return datetime.fromtimestamp(stamp, clock.timezone())

    if facts:
        lines.append(_KNOWN.fill(name=name))
        lines += [f"- {fact}" for fact in facts]
        lines.append(_KNOWN_EXAMPLE)
    if household:
        lines.append(Phrase("Was du über den Haushalt weisst:", "What you know about the household:"))
        lines += [f"- {fact}" for fact in household]
    if summaries:
        lines.append(_SAID_BEFORE.fill(name=name))
        lines += [
            joined("", ["- ", clock.spoken_datetime(at(m.created_at), reference), ": ", m.text])
            for m in summaries
        ]
    if reminders:
        lines.append(Phrase("Offene Erinnerungen:", "Open reminders:"))
        lines += [
            joined("", ["- ", clock.spoken_datetime(at(r.due_at), reference), ": ", r.text])
            for r in reminders
        ]
    lines += personal_lines(store, person, reference)
    sources = [text for text in extra if text]
    lines += sources or [NO_DEVICES_RULE]
    lines += [KNOWLEDGE_RULE, ACTIONS_RULE]
    if channel == "voice":
        # The phone app's chat has no Pebbo to say the end of a timer at.
        lines.append(TIMER_RULE)
    return within(joined("\n", lines), language)


def user_messages(context: LLMContext) -> list[dict[str, Any]]:
    """All user turns with text content, oldest first."""
    return [
        cast("dict[str, Any]", message)
        for message in context.get_messages()
        if isinstance(message, dict)
        and message.get("role") == "user"
        and isinstance(message.get("content"), str)
    ]


def user_texts(context: LLMContext) -> list[str]:
    """The texts of all user turns in the conversation, oldest first."""
    return [str(message["content"]) for message in user_messages(context)]


def confirmation(results: list[tuple[str, ToolResult]], language: str = DEFAULT) -> str:
    """What Pebbo says after its tools ran: their sentences, with a correction said as one."""
    return " ".join(confirmation_sentences(results, language))


def _said_later(results: list[tuple[str, ToolResult]]) -> list[Done]:
    """What took effect, for the next answer if nobody hears it now."""
    kinds: dict[str, Done] = {
        "set_reminder": "reminder set",
        "remember": "remembered",
        "forget": "forgotten",
        "add_entry": "listed",
        "finish_entry": "listed",
    }
    return [
        "changed" if result.data.get("replaced") else kinds[name]
        for name, result in results
        if result.ok and result.say and name in _SAID_LATER
    ]


def told_later(done: Sequence[Done], language: str = "de") -> str:
    """What the next answer says about what took effect earlier. It names no entry."""
    if not done:
        return ""
    where = [WHERE_TO_LOOK] if set(done) - {"listed"} else []
    if "listed" in done:
        where.append(WHERE_LISTS_ARE)
    texts = [FROM_BEFORE, *(_DONE_BEFORE[what] for what in dict.fromkeys(done)), *where]
    return " ".join(text.get(language, text["de"]) for text in texts)


def confirmation_sentences(results: list[tuple[str, ToolResult]], language: str = DEFAULT) -> list[str]:
    """The tools' sentences in order, without repeats, with a correction said as one.

    Small models often correct a fact by forgetting it and storing the new one. Only such a pair is
    said as one change: a fact that was simply stored, and a forgotten one that shares a word with
    it. Every other effect is said as its tool worded it, so nothing is claimed that did not happen.
    """
    forgotten = [r for name, r in results if name == "forget" and r.outcome == "deleted"]
    # (the fact that was stored, the forgotten fact whose place it took)
    pairs: list[tuple[ToolResult, ToolResult]] = []
    for name, result in results:
        simply_stored = name == "remember" and result.outcome == "stored" and bool(result.say)
        if not simply_stored or result.data.get("replaced") or result.data.get("unclear"):
            continue
        text = str(result.data.get("text", ""))
        free = [r for r in forgotten if all(r is not gone and result is not new for new, gone in pairs)]
        old = next((r for r in free if overlap(str(r.data.get("text", "")), text) > 0), None)
        if old is not None:
            pairs.append((result, old))
    replaced = " ".join(str(r.data.get("replaced", "")) for name, r in results if name == "remember")
    sentences: list[str] = []
    for _name, result in results:
        if not result.say or any(result is gone for _new, gone in pairs):
            continue
        if overlap(replaced, str(result.data.get("what", ""))):
            continue  # The agent also wanted to delete the fact, which was then replaced instead.
        say = result.say
        if any(result is new for new, _gone in pairs):
            say = CHANGED.fill(new=result.data.get("text", ""))
        say = within(say, language)
        if say not in sentences:
            sentences.append(say)
    return sentences


class SpokenAnswer:
    """The sentences Pebbo synthesised since the person's last turn.

    Pipecat adds a sentence to the context only once it has been played to its end. When the
    person interrupts the first sentence, the context then holds two questions in a row and
    the model answers the old one again. :class:`PersonalContext` puts what Pebbo had begun to
    say back between them.
    """

    def __init__(self) -> None:
        self._sentences: list[str] = []
        self._notes: list[str] = []

    def add(self, text: str) -> None:
        self._sentences.append(text.strip())

    def note(self, text: str) -> None:
        """Pebbo says something that the context must not hold. This stands there in its place."""
        if text not in self._notes:
            self._notes.append(text)

    def take_notes(self) -> str:
        text, self._notes = " ".join(self._notes), []
        return text

    def take(self) -> str:
        """What was said since the last call, and start over."""
        text, self._sentences = " ".join(s for s in self._sentences if s), []
        return text


@dataclass
class ConfirmationFrame(DataFrame):
    """Goes right before and right after a confirmation through speech synthesis and the output,
    which keep the order, so that :class:`HeardConfirmation` knows when it was played."""

    turn: int = 0
    ends: bool = False


class HeardConfirmation(FrameProcessor):
    """Sits after the output and tells the gate that a confirmation was played to its end.

    An interruption drops the frames that wait for the output, so a confirmation that was cut
    off is never reported. Neither is one of which no audio came: an announcement that was let go
    in between is not its audio.
    """

    def __init__(self, gate: ActionGate) -> None:
        super().__init__()
        self._gate = gate
        self._audible = self._announced = False

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, ConfirmationFrame):
            if frame.ends and self._audible:
                self._gate.heard(frame.turn)
            self._audible = False
            return
        if isinstance(frame, (AnnouncementStartFrame, AnnouncementEndFrame, InterruptionFrame)):
            self._announced = isinstance(frame, AnnouncementStartFrame)
        elif isinstance(frame, OutputAudioRawFrame) and not self._announced:
            self._audible = True
        await self.push_frame(frame, direction)


class ActionGate(FrameProcessor):
    """Says what Pebbo's tools did right after its answer, never in the middle of it.

    Sits right after the language model. The answer is never held back: the conversation
    model has no tools, so its answer holds no tool results and can be spoken while the action
    agent still decides. The tools' short confirmation is spoken once the answer has ended and
    the tools have really run. A confirmation of an answer the person interrupted is dropped,
    and Pebbo does not start one while the person is speaking or before it understood what they
    said (see :class:`~pebbo.voice.floor.Floor`).

    The stop of a private announcement clears what waits to be played, on its way from the output up
    to here. Until it has arrived nothing is handed over, because nobody could tell whether the stop
    still removes it. What was handed over before is surely gone (see ``AnnouncementHold``) and is
    said again. So a confirmation is heard exactly once, however the two meet.
    """

    def __init__(self, floor: Floor | None = None, announcements: Announcements | None = None) -> None:
        super().__init__()
        self._floor = floor or Floor()
        self._announcements = announcements or Announcements()
        self._announcements.resumes = True
        # The number of the last stop of an announcement that has arrived here.
        self._stop = 0
        # Called when a confirmation was played to its end, with whether nothing was said into it
        # that Pebbo failed to understand.
        self.on_heard: Callable[[bool], None] = lambda _clearly: None
        # Called when it was played to its end, whatever was said into it.
        self.on_played: Callable[[], None] = lambda: None
        # Called with what the conversation keeps of a confirmation that no prompt may hold.
        self.on_kept: Callable[[str], None] = lambda _text: None
        # Whether a part of the confirmation is only for the person, and what is kept in its place.
        self._kept_as = ""
        # Whether nothing of an answer may be said (``HonestSpeech.drops_all``).
        self.drops_all: Callable[[str], bool] = lambda _answer: False
        self._turn = 0
        self._open = False  # whether this turn may still get a confirmation
        self._answer_started = False
        self._answer_ended = False
        self._after: str = ""
        # Said instead of nothing if the answer promised to do something.
        self._if_promised: str = ""
        # Said instead of nothing if the whole answer was dropped.
        self._if_dropped: str = ""
        # Whether whom the turn was handled for is still who they were then.
        self._stands: Callable[[], bool] = lambda: True
        self._answer = ""
        # The confirmation that was handed to speech synthesis, and until when it counts as still
        # to come.
        self._said = ""
        self._unheard_until = 0.0
        # Whether it was played to its end, also if words that fell into it are not understood yet.
        self.played = False
        # How much speech had never been understood when it was handed over (``Floor.lost``).
        self._lost = 0
        self._person_speaking = False
        self._pauses: set[asyncio.Task[None]] = set()

    def begin(self) -> int:
        """Start a turn. Returns the turn to pass to :meth:`confirm`."""
        self._turn += 1
        self.drop()
        self._open, self._answer_started, self._answer_ended, self._answer = True, False, False, ""
        self._stands = lambda: True
        return self._turn

    def drop(self) -> None:
        """Nothing more is said about this turn. What was not heard yet never is."""
        self._open, self._after, self._unheard_until = False, "", 0.0
        self._if_promised = self._if_dropped = self._kept_as = ""
        self.played = False

    @property
    def owes(self) -> bool:
        """Whether a confirmation still waits to be spoken or has not been played to its end."""
        return bool(self._after) or time.monotonic() < self._unheard_until

    def heard(self, turn: int) -> None:
        """The confirmation of ``turn`` was played to its end.

        Words begun before that are no answer to it, however late their transcript comes. Until
        they are understood the confirmation counts as not heard, so they are sorted like
        everything said while Pebbo speaks.
        """
        if turn != self._turn or not self._unheard_until:
            return
        self.played = True
        self.on_played()
        if self._floor.open:
            self._later(self._heard_once_understood(turn, self._lost))
        else:
            self._was_heard(clearly=self._floor.lost == self._lost)

    async def _heard_once_understood(self, turn: int, lost: int) -> None:
        clearly = await self._floor.understood(lost)
        if turn == self._turn and self._unheard_until:
            self._was_heard(clearly=clearly)

    def _was_heard(self, *, clearly: bool) -> None:
        self._unheard_until = 0.0
        self.on_heard(clearly)

    async def confirm(
        self,
        turn: int,
        say: str = "",
        *,
        if_promised: str = "",
        if_dropped: str = "",
        kept_as: str = "",
        stands: Callable[[], bool] = lambda: True,
    ) -> bool:
        """Say ``say`` after the answer of ``turn``, now if that answer has already ended.

        ``if_promised`` is said if there is nothing else to say but the answer promised to do
        something, and ``if_dropped`` if that answer was dropped whole. With ``kept_as`` no later prompt
        gets to see the confirmation, but that text. ``stands`` is asked again
        right before it is spoken, because it may wait for a pause. False if nobody will hear it:
        the person spoke into that answer, or a new turn began.
        """
        if turn != self._turn or not self._open:
            return False
        self._stands = stands
        self._after = " ".join(part for part in (self._after, say) if part)
        self._if_promised = if_promised or self._if_promised
        self._if_dropped = if_dropped or self._if_dropped
        self._kept_as = kept_as or self._kept_as
        if self._answer_ended:
            await self._say_after()
        return True

    async def _say_after(self) -> None:
        """Speak the waiting confirmation, unless the person is speaking or was not understood yet."""
        if not self._stands():
            self.drop()
            return
        if not self._after and promises(self._answer):
            self._after = self._if_promised
        if not self._after and self._if_dropped and self.drops_all(self._answer):
            self._after = self._if_dropped
        self._if_promised = self._if_dropped = ""
        if self._person_speaking or not self._after or self._stop < self._announcements.stops:
            return  # The end of their speech, or the stop that is on its way here, takes it up again.
        if self._floor.open:
            self._say_later(0.0)
            return
        say, self._after = self._after, ""
        self._said, self._unheard_until = say, time.monotonic() + _SPOKEN_AT_MOST_SECONDS
        self._lost, self.played = self._floor.lost, False
        turn = self._turn
        if self._kept_as:
            self.on_kept(self._kept_as)
        speech = TTSSpeakFrame(say, append_to_context=not self._kept_as)
        for frame in (ConfirmationFrame(turn), speech, ConfirmationFrame(turn, ends=True)):
            await self.push_frame(frame)

    def _announcement_stopped(self) -> None:
        """A private announcement was stopped, and with it everything Pebbo was about to play.

        That includes a confirmation that was not played yet: it was handed over before the stop.
        Nobody cut this turn off, so what its tools did is still said. Its answer is not: whatever
        was missing of it does not come any more.
        """
        if self._unheard_until and not self.played:
            self._after, self._unheard_until = self._said, 0.0
        self._answer_ended = True
        if self._open:
            self._say_later(_CONFIRMATION_PAUSE_SECONDS)

    def _say_later(self, pause: float) -> None:
        self._later(self._say_after_pause(self._turn, pause))

    def _later(self, work: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(work)
        self._pauses.add(task)
        task.add_done_callback(self._pauses.discard)

    async def _say_after_pause(self, turn: int, pause: float) -> None:
        await asyncio.sleep(pause)
        if turn != self._turn or not self._after:
            return  # A new turn has begun, or it was said already.
        await self._floor.understood()
        if turn == self._turn and self._answer_ended and not self._floor.open:
            await self._say_after()

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, AnnouncementStopFrame):
            self._stop = max(self._stop, frame.number)
            await self.push_frame(SpeechResumesFrame(frame.number))
            self._announcement_stopped()
        elif isinstance(frame, InterruptionFrame) and self._answer_started:
            # The interruption that begins a turn can arrive after begin(), but always before
            # that turn's answer. Only an answer that was under way loses its confirmation.
            self.drop()
        elif isinstance(frame, VADUserStartedSpeakingFrame):
            self._person_speaking = True
        elif isinstance(frame, VADUserStoppedSpeakingFrame):
            self._person_speaking = False
            if self._after and self._answer_ended:
                self._say_later(_CONFIRMATION_PAUSE_SECONDS)
        if direction == FrameDirection.DOWNSTREAM and isinstance(frame, LLMFullResponseStartFrame):
            self._answer_started = True
            if self._stop < self._announcements.stops:
                # A new answer does not wait for the stop, and is not from before it either.
                await self.push_frame(SpeechResumesFrame(self._announcements.stops))
        elif direction == FrameDirection.DOWNSTREAM and isinstance(frame, LLMTextFrame):
            self._answer += frame.text
        await self.push_frame(frame, direction)
        if direction == FrameDirection.DOWNSTREAM and isinstance(frame, LLMFullResponseEndFrame):
            self._answer_ended = True
            await self._say_after()


def still_asked(
    results: Sequence[tuple[str, ToolResult]], question: OpenQuestion | None
) -> list[tuple[str, ToolResult]]:
    """The results without a question about a fact that a later call of the decision made pointless.

    Only the question that is open is put to the person.
    """
    fact = question.fact.id if question is not None and question.fact is not None else None
    return [
        (name, replace(result, say="") if result.data.get("fact", fact) != fact else result)
        for name, result in results
    ]


class ActionAgent:
    """Decides after a sentence which tools to use, and runs them with the registry's permissions.

    Used by the voice conversation (:class:`PersonalContext`) and by the text chat of the
    phone app (``pebbo.chat``), so both act the same way.
    """

    def __init__(
        self,
        state: ConversationState,
        llm_base_url: str = "",
        decision_model: str = "",
        registry: ToolRegistry | None = None,
        allowed: Callable[[], bool] | None = None,
        floor: Floor | None = None,
        origin: str = "voice",
        pairing: str = "",
        leaving: Callable[[], bool] = lambda: False,
    ) -> None:
        """``allowed`` and ``floor`` are asked right before a tool runs, see :class:`ToolContext`.

        ``leaving`` tells whether the conversation ends with this answer, because the person said
        goodbye. Then nobody will answer a question.
        """
        self._state = state
        self._decider = (llm_base_url, decision_model)
        self._registry = registry or builtin_tools()
        self._allowed = allowed
        self._floor = floor
        self._leaving = leaving
        # Where the person's words come from: a voice, or "phone:<id>" for the text chat. With the
        # hash of the token of the phone or body they came through.
        self._origin, self._pairing = origin, pairing
        # Whether a tool was started, whatever became of it.
        self.called = False

    async def source_context(self, person: Person | None) -> list[str]:
        """What the tool sources add to a person's context, for example device states. Never for guests."""
        if person is None:
            return []
        try:
            return await asyncio.wait_for(
                self._registry.context(ToolContext(self._state.store, person, self._state)),
                _SOURCE_CONTEXT_TIMEOUT_SECONDS,
            )
        except Exception:  # The answer goes on without it.
            logger.warning("Context from the tool sources is unavailable")
            return []

    async def act(
        self,
        person: Person | None,
        messages: list[dict[str, Any]],
        *,
        unsure: bool = False,
        spoken: SpokenTurn | None = None,
        cuts: int | None = None,
        lost: int | None = None,
        word_missing: bool = False,
        after_foreign: bool = False,
        calendar: CalendarView | None = None,
        reminders: PendingReminders | None = None,
        entries: EntryView | None = None,
    ) -> list[tuple[str, ToolResult]]:
        """Decide what to do after a sentence and do it.

        ``person`` is who the sentence surely came from. In the app's chat the phone's token says
        so, in a voice conversation the person's own voice in that turn (decision 151). A spoken
        turn in a known person's conversation without their voice is ``unsure``: it is handled
        for nobody, as a guest's turn is, and what is refused says why. ``spoken`` is that turn.

        ``cuts`` is how often Pebbo had been cut off when the sentence was taken up. A tool that
        asks for consent is not started if the person has spoken again since (see
        :meth:`ToolContext.cut_off`). ``lost`` is how often speech had not been understood by then.
        If more was lost since, it may have been a stop, so such a tool is not started either.
        With ``word_missing`` the sentence may lack its beginning (``Floor.word_missing``). Then no
        tool runs, and if the person asked for one, Pebbo asks for the whole sentence.
        With ``after_foreign`` a provider outside answered the sentence before (``pebbo.providers``).
        A mere "yes" to that asks Pebbo for nothing, whatever the model would make of it.

        When the decision fails, nothing is done and the results hold :data:`UNDECIDED`. A
        sentence about a routine only does that (see :func:`pebbo.routines.tools.one_step`);
        anything else the agent picked is left out, noted as :data:`LEFT_OUT`.

        While Pebbo waits for this person's answer to a question, a mere "yes" belongs to that
        question and cancels no appointment or reminder. Next to another tool such a call is noted as
        :data:`LEFT_OUT` too. A sentence that itself asks to cancel one is no mere yes, however short
        (:func:`pebbo.voice.forgetting.asks_to_cancel`).

        ``calendar`` and ``reminders`` are the appointments and the reminders a cancellation may
        choose from, and ``entries`` what a change of the person's lists may. Left out, they are read
        here, before anything is waited for.

        A person who was removed or whose voice was deleted gets nothing done from then on, and what
        was already found out for them is not said.
        """

        def allowed() -> bool:
            return (self._allowed is None or self._allowed()) and (
                person is None or self._state.still(person) is not None
            )

        last = messages[-1] if messages else {}
        if last.get("role") == "user" and isinstance(last.get("content"), str):
            self._state.last_utterance = last["content"]
        sentence = spoken.sentence if spoken is not None else None
        if sentence is None:
            sentence = begin(
                self._state.sentences,
                self._state.last_utterance,
                person.id if person is not None else None,
                unsure=unsure,
            )
        tool_context = ToolContext(
            self._state.store,
            person,
            self._state,
            unsure=unsure,
            allowed=allowed,
            floor=self._floor,
            cuts=cuts,
            lost=lost,
            origin=self._origin,
            pairing=self._pairing,
            utterance=self._state.last_utterance,
            previous_reply=(
                str(messages[-2].get("content", ""))
                if len(messages) >= 2 and messages[-2].get("role") == "assistant"
                else ""
            ),
            turn=spoken,
            sentence=sentence,
            calendar=calendar,
            reminders=reminders,
            entries=entries,
        )
        results: list[tuple[str, ToolResult]] = []
        try:
            if not allowed():
                return []
            if not all(self._decider):
                sentence.settle()
            else:
                if person is not None and not unsure:
                    if tool_context.calendar is None:
                        tool_context.calendar = calendar_book(self._state.store).view(person)
                    if tool_context.reminders is None:
                        tool_context.reminders = self._state.store.pending_reminders(person)
                    if tool_context.entries is None:
                        tool_context.entries = entry_book(self._state.store).view(person)
                if after_foreign and only_agrees(tool_context.utterance):
                    results = [("decision", UNDECIDED)]
                    tool_context.talk.moved_on(tool_context.talk.question)
                    sentence.settle()  # A mere "yes" had nothing to store that is lost now.
                else:
                    results += await self._decide_and_act(person, messages, tool_context, word_missing)
        finally:
            sentence.settle(failed=True)  # Unless it is settled already.
        if results:
            logger.info("Actions: {}", ", ".join(f"{name} ({result.outcome})" for name, result in results))
        return [(name, r.within(self._state.language)) for name, r in results] if allowed() else []

    def acted(self, results: list[tuple[str, ToolResult]]) -> bool:
        """Whether a tool that acts on the home ran, a routine changed or an entry was cancelled."""
        done = [(name, self._registry.get(name)) for name, result in results if result.ok]
        return any(name in ROUTINE_TOOLS or (tool is not None and tool.consent) for name, tool in done)

    def did_a_part(self, results: list[tuple[str, ToolResult]]) -> bool:
        """Whether something the person asked for was done, also a timer, a reminder or a memory.

        A tool that says nothing about it, such as a fact picked up in passing, does not count.
        """
        return self.acted(results) or any(
            result.ok and result.say and name in _DONE_AT_ONCE for name, result in results
        )

    async def _decide_and_act(
        self,
        person: Person | None,
        messages: list[dict[str, Any]],
        context: ToolContext,
        word_missing: bool,
    ) -> list[tuple[str, ToolResult]]:
        talk: RoutineTalk = context.talk
        # Whoever speaks and whatever fails: after this turn, a yes no longer answers what was asked
        # before it.
        asked = talk.question
        try:
            return await self._decided(person, messages, context, word_missing)
        finally:
            talk.moved_on(asked)

    async def _decided(
        self,
        person: Person | None,
        messages: list[dict[str, Any]],
        context: ToolContext,
        word_missing: bool,
    ) -> list[tuple[str, ToolResult]]:
        talk: RoutineTalk = context.talk
        asked = talk.open(person.id) if person is not None else None
        answered = talk.question
        calls = await self._decide(person, messages, context)
        if calls is None:
            return [("decision", UNDECIDED)]
        if word_missing:
            yes = [call for call in calls if call[0] == "confirm_routine"]
            if not yes:
                wanted = any(not passive(arguments) for _name, arguments in calls)
                # What it wanted Pebbo to remember is missing, so "das" does not mean an older fact.
                context.sentence.settle(failed=any(name in ("remember", "forget") for name, _args in calls))
                return [("decision", WORD_MISSING)] if wanted else []
            # Pebbo reads its question out again, and the answer to that one counts.
            talk.moved_on(answered)
            calls = yes
        if person is not None:
            # Deciding takes a moment. The person's role or phone may have changed since.
            context.person = self._state.still(person)
            if context.person is None or self._state.ended:
                return []
        chosen, left_out = one_step(calls)
        results: list[tuple[str, ToolResult]] = [("decision", LEFT_OUT)] if left_out else []

        async def consent(action: str) -> Consent:
            return await self._consent(person, messages, action, context.stands)

        async def second_thoughts(action: str, words: str) -> Consent:
            since = [*messages, {"role": "user", "content": words}]
            return await self._consent(person, since, action, context.stands)

        context.consent, context.second_thoughts = consent, second_thoughts
        kept = not left_out
        mere_yes = only_agrees(context.utterance) and not asks_to_cancel(context.utterance)
        if asked is not None and mere_yes:
            # This yes belongs to what Pebbo asked, so it selects no reminder or appointment to cancel.
            strays = [call for call in chosen if self._registry.selects(call[0])]
            chosen = [call for call in chosen if call not in strays]
            if strays and not chosen:
                results.append((strays[0][0], ToolResult(NOT_WANTED, ok=False, outcome="unwanted")))
            elif strays and not left_out:
                results.append(("decision", LEFT_OUT))

        def settle(open_calls: Sequence[tuple[str, dict[str, Any]]]) -> None:
            """What this sentence stores is clear once no such call is left."""
            if not any(name in ("remember", "forget") for name, _arguments in open_calls):
                context.sentence.settle(failed=not kept)

        settle(chosen)
        context.remembers = [
            text_argument(arguments, "text") for name, arguments in chosen if name == "remember"
        ]
        for index, (name, arguments) in enumerate(chosen):
            result, before = CUT_OFF, talk.question
            if not (talk.ended and name in ROUTINE_TOOLS):
                self.called = True
                result = await self._registry.call(name, arguments, context)
            if name == "remember":
                kept = kept and result.outcome in ("stored", "known")
            settle(chosen[index + 1 :])
            question = talk.question if talk.question is not before else None
            if question is not None and question.asked_for is context.sentence and self._leaving():
                talk.unheard(context.sentence)
                forgets = question.kind == "forget"
                result = replace(result, say=NOT_FORGOTTEN_ANY_MORE if forgets else NO_YES_ANY_MORE)
            if talk.ended and name in ROUTINE_TOOLS:
                # Whoever speaks next must not hear what a conversation that ended meanwhile was
                # about. What was done stays noted as done.
                result = ToolResult(ok=result.ok, outcome=result.outcome)
            results.append((name, result))
        return still_asked(results, talk.question)

    async def _consent(
        self, person: Person | None, messages: list[dict[str, Any]], action: str, allowed: Callable[[], bool]
    ) -> Consent:
        """Read the sentence a second time for one action. Whatever goes wrong, it is no consent."""
        try:
            consent = await asyncio.wait_for(
                asyncio.to_thread(
                    check_consent,
                    *self._decider,
                    messages,
                    person.name if person else GUEST,
                    action,
                    allowed=allowed,
                    language=self._state.language,
                ),
                _CONSENT_TIMEOUT_SECONDS,
            )
        except Exception as error:
            logger.warning("Could not check whether the person wants it: {}", type(error).__name__)
            return "failed"
        logger.info("Second look: {}", consent)
        # Checked last, because the phone may have been removed while the model was asked.
        return "unclear" if self._state.ended else consent

    async def _decide(
        self,
        person: Person | None,
        messages: list[dict[str, Any]],
        context: ToolContext,
    ) -> list[tuple[str, dict[str, Any]]] | None:
        """The tools to use, or ``None`` if the model failed."""
        store = self._state.store
        context.facts_at_decision = store.facts(person.id) if person else []
        facts = [m.text for m in context.facts_at_decision[:_MAX_FACTS]]
        reminders = [r.text for r in store.reminders(person.id)] if person else []
        # The device names and rooms, so the agent switches the right device. Never for guests.
        devices = await self.source_context(person)
        if not context.stands():
            return []
        talk: RoutineTalk = context.talk
        question = talk.decision_block(person.name, person.id, self._state.language) if person else ""
        if person is None and context.unsure:
            # That a question is open, so a yes gets its honest answer. Not what it is about.
            question = talk.unsure_block(self._state.language)

        def decide() -> list[tuple[str, dict[str, Any]]]:
            # A worker may only become available after the voice or pairing was revoked.
            if not context.stands():
                return []
            return choose_actions(
                *self._decider,
                tools,
                messages,
                person.name if person else GUEST,
                facts,
                reminders,
                devices,
                question,
                # The request ends with the wait, so an abandoned decision frees the model.
                timeout=_DECISION_TIMEOUT_SECONDS,
                allowed=context.stands,
                language=self._state.language,
            )

        started = time.monotonic()
        try:
            tools = self._registry.schemas(self._state.language)
            actions = await asyncio.wait_for(asyncio.to_thread(decide), _DECISION_TIMEOUT_SECONDS)
        except TimeoutError:  # The conversation goes on without the action.
            logger.warning("No decision on actions within {:.0f} s", _DECISION_TIMEOUT_SECONDS)
            return None
        except Exception as error:
            # No traceback: it would carry what the person said into the log.
            logger.warning("Could not decide on actions: {}", type(error).__name__)
            return None
        logger.debug("Decided in {:.2f} s", time.monotonic() - started)
        return actions


@dataclass(frozen=True)
class Question:
    """What the language model is about to answer, and who surely asked it."""

    context: LLMContext
    person: Person
    text: str
    # Told the answer when it comes from a provider instead of the model at home.
    outside: Callable[[str], None]


class PersonalContext(FrameProcessor):
    """Puts Pebbo's context message into the conversation and acts on each sentence.

    After every sentence the language model answers at once, while the action agent decides
    which tools to use (Ollama runs both at once). The :class:`ActionGate` speaks the tools'
    short factual sentences right after the answer. The answer itself never claims an action
    (see ``pebbo.voice.honesty``).

    The context only ever holds one recognised person's conversation. When someone else
    speaks, the earlier turns are handed to ``on_history_dropped`` (to be summarised for
    that person) and removed, so a guest never hears what the person before said.

    Who Pebbo assumes is speaking is a quick guess: it is kept through a short unclear turn
    and while an identification is still running, so the conversation flows. What Pebbo knows
    about the person and does for them needs more: their own voice in the speech of this very
    turn (``SpokenTurn.confirms``), known when the turn is handled. Without it the turn gets a
    short answer and nothing else.

    That is not left to the model. The language model and the action agent never get the
    context the aggregators write to, but a list made for the turn (decision 151): a turn that
    is surely a person's holds their own turns and Pebbo's answers to them, and a turn that is
    not surely anyone's holds that turn alone. Such a turn and its answer are in no later list.
    """

    def __init__(
        self,
        state: ConversationState,
        llm_base_url: str = "",
        llm_model: str = "",
        decision_model: str = "",
        registry: ToolRegistry | None = None,
        speech: HonestSpeech | None = None,
        gate: ActionGate | None = None,
        on_history_dropped: Callable[[Person, list[dict[str, Any]]], None] | None = None,
        answer: SpokenAnswer | None = None,
        floor: Floor | None = None,
        leaving: Callable[[], bool] = lambda: False,
        allowed: Callable[[], bool] | None = None,
        pairing: str = "",
    ) -> None:
        """``allowed`` says whether the client may still have something done, and ``pairing`` is
        the hash of its token, see :class:`ToolContext`. The PC app has neither. ``leaving`` is
        explained at :class:`ActionAgent`."""
        super().__init__()
        self._state = state
        self._allowed = allowed
        self.on_history_dropped = on_history_dropped
        self._floor = floor
        if floor is not None:
            floor.owes, floor.on_cut = self._owes, self._cut_off
        self._agent = ActionAgent(
            state,
            llm_base_url,
            decision_model or llm_model,
            registry,
            allowed=allowed,
            floor=floor,
            pairing=pairing,
            leaving=leaving,
        )
        self._speech = speech
        self._gate = gate
        if gate is not None:
            gate.on_heard = self._confirmation_heard
            gate.on_played = self._confirmation_played
            if answer is not None:
                gate.on_kept = answer.note
            if speech is not None:
                gate.drops_all = speech.drops_all
        self._answer = answer
        # The user turn that was handled. A repeated sentence is a new turn and is handled
        # again, the same turn passing by a second time is not.
        self._handled: dict[str, Any] | None = None
        self._turn: dict[str, Any] | None = None
        self._background: set[asyncio.Task[None]] = set()
        # Who the handled turn is surely from, and whether a known person is only assumed.
        self._speaker: Person | None = None
        self._unsure = False
        # From the person's turn until Pebbo has finished speaking.
        self._busy = False
        # The last turn's decision and tools. Pebbo can finish its answer before they are done.
        self._acting: asyncio.Task[None] | None = None
        # All of this conversation that are not done. One can outlast the answers to later turns.
        self._deciding: set[asyncio.Task[None]] = set()
        # The number of the last turn, of the first one since which only its person surely spoke, and
        # of the last one after which someone said stop.
        self._number, self._alone_since, self._stopped = 0, 0, 0
        # What the next answer adds if the person's request was not started because they went on
        # speaking, and whether the last turn's tools acted.
        self._left_undone = ""
        self._acted = False
        self._leaving = leaving
        # What took effect and what did not, to whom it is being said. Gone once it was played.
        self._telling: tuple[Person, list[Done], list[NotDone], int] | None = None
        # Which part of the conversation each message in the context belongs to. Kept with the
        # message itself, so the number it is filed under stays its own.
        self._parts: dict[int, tuple[Any, _Part]] = {}
        # The latest edit of a fact that what was said before this turn was checked against.
        self._edits_seen = 0
        # The part the handled turn belongs to.
        self._part: _Part = _NOBODY
        # The part of the turn before.
        self._part_before: _Part = _NOBODY
        # The part Pebbo's sentences belong to that reach the context now. After a turn it
        # changes to ``_answers`` once Pebbo has stopped saying what it said before that turn.
        self._said_in: _Part = _NOBODY
        self._answers: _Part | None = None
        self._speaking = False
        self._context: LLMContext | None = None
        # Only of a recognised person's new turn, for ``pebbo.providers.voice``.
        self.question: Question | None = None
        # Which of the answers in the context a provider gave. What decides never gets those.
        self._foreign = Foreign(state.language)
        # Whether the turn is still on its way to the language model.
        self._underway = False

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        if isinstance(frame, AnnouncementStopFrame):
            # It ends here: whoever spoke has not cut Pebbo off. An interruption also cancels what a
            # processor is working on. From here on up that is what the person says, and a stop that
            # comes late on a busy computer would cut the handling of their words short.
            return
        await super().process_frame(frame, direction)
        if isinstance(frame, (BotStartedSpeakingFrame, BotStoppedSpeakingFrame)):
            self._busy = self._speaking = isinstance(frame, BotStartedSpeakingFrame)
            if self._answers is not None:
                # What Pebbo was cut off in is in the context by now. From here on it answers
                # the turn after.
                self._note_what_pebbo_said()
                self._said_in, self._answers = self._answers, None
        elif isinstance(frame, InterruptionFrame) and self._unfinished():
            self._state.routines.cut_off()
        if isinstance(frame, LLMContextFrame):
            if frame.speculation:
                await self.push_frame(self._for_a_guess(frame), direction)
            else:
                await self._handle_context(frame, direction)
            return
        await self.push_frame(frame, direction)

    async def _handle_context(self, frame: LLMContextFrame, direction: FrameDirection) -> None:
        context = self._context = frame.context
        self._underway = True
        messages = user_messages(context)
        self._turn = messages[-1] if messages else None
        spoken = said_now = None
        if self._turn is not None:
            if self._turn is not self._handled:
                said_now = self._note_words(str(self._turn["content"]), turn=True)
            # Before waiting: a voice or word heard from now on belongs to the next turn.
            spoken = self._state.begin_turn(self._turn)
        word_missing = self._floor is not None and self._floor.word_missing
        await self._state.settled()
        if self._gone(context):
            return
        self._let_go_of_removed(context)
        # Read once for the whole turn: a voice identified from now on is the next turn's.
        person = self._state.person
        if self._turn is not None:
            logger.log(TRANSCRIPT_LEVEL, "User said: {}", self._turn["content"])
        new = self._is_new_turn()
        if new:
            # Decided once for the turn. A voice identified later does not change what this turn
            # was told and did: Pebbo has asked to hear it again by then.
            self._speaker = confirmed(person, spoken)
            # Words from before the last conversation ended are not a guest's in this one either.
            leftovers = spoken is not None and spoken.leftovers
            # A guest's part of the conversation goes on through a short word, like a person's.
            doubtful = spoken is not None and (
                spoken.doubtful or (spoken.unclear and not self._state.history_guest)
            )
            self._unsure = self._speaker is None and (person is not None or doubtful)
            if self._unsure:
                logger.info("The voice of this turn is not surely the person's, nothing personal is used")
            self._part = _NOBODY if self._unsure else _GUESTS
            if self._speaker is not None:
                self._part = (self._speaker.id, self._speaker.voice_epoch)
            if said_now is not None:
                known = self._speaker.id if self._speaker is not None else None
                if known is None and not self._unsure and spoken is not None and spoken.by_guests():
                    known = 0
                self._state.routines.said_by(said_now, known)
            self._not_heard()
            self._note_what_pebbo_said()
            self._restore_interrupted_answer(context)
            just_heard = self._foreign.just_answered(context.get_messages())
            self._let_go_of_edited(context)
            self._keep_history_private(context)
            self._file_turn(context)
            if self._turn is not None and not leftovers:
                # Also when the voice was unclear: not using a quote any more is the safe side.
                asking = [self._speaker]
                if self._unsure and spoken is not None:
                    asking = [*self._state.may_have_asked(spoken)]
                if self._speaker is None:
                    self._state.voice_requests.heard(str(self._turn["content"]), turn=self._state.turn_count)
                for each in asking:
                    withdraw_if_asked(self._state.store, each, self._turn["content"])
                if self._speaker is not None and read_request(str(self._turn["content"])).asks:
                    untold_for(self._state.store).asked_again(self._speaker)
            self._busy = True
            turn = self._gate.begin() if self._gate is not None else self._number + 1
            before, self._number = self._part_before, turn
            if self._speaker is None or before != self._part:
                # Whoever speaks now does not hear what was left undone for someone else.
                self._alone_since, self._left_undone = turn, ""
            self._part_before = self._part
            self._state.routines.aloud = self._gate is not None
            if self._speech is not None:
                self._speech.allow_claims(False)
            if spoken is not None and self._turn is not None:
                # In the order of the turns, whenever the decisions are in.
                spoken.sentence = begin(
                    self._state.sentences,
                    str(self._turn["content"]),
                    self._speaker.id if self._speaker is not None else None,
                    unsure=self._unsure,
                )
            view = self._view(context)
            said = [dict(m) for m in self._foreign.left_out(view) if isinstance(m, dict)]
            # A "Ja" answers what this person was told last, or what everyone just heard.
            after_foreign = just_heard or self._foreign.just_answered(view)
            # Taken here, not when the task starts: whoever speaks from now on cuts this turn off.
            cuts = self._state.routines.cuts
            lost = self._floor.lost if self._floor is not None else None
            task = asyncio.create_task(
                self._act_and_confirm(
                    turn,
                    self._speaker,
                    said,
                    turn_count=self._state.turn_count,
                    unsure=self._unsure,
                    spoken=spoken,
                    cuts=cuts,
                    lost=lost,
                    word_missing=word_missing,
                    after_foreign=after_foreign,
                    answers=self._speaker is not None
                    and self._state.routines.to_forget(self._speaker.id) is not None
                    and only_agrees(str(self._turn["content"]) if self._turn is not None else ""),
                )
            )
            self._acting = task
            for tasks in (self._background, self._deciding):
                tasks.add(task)
                task.add_done_callback(tasks.discard)
        elif self._turn is None:
            self._speaker, self._unsure, self._part = None, False, _NOBODY
        extra = await self._agent.source_context(self._speaker)
        if self._gone(context):
            return
        self._let_go_of_removed(context)
        self._let_go_of_edited(context, again=True)
        language = self._state.language
        text = context_for(
            self._state.store, self._speaker, unsure=self._unsure, extra=extra, language=language
        )
        # Nothing waits from here to the push, so the model gets what was just put together.
        self._underway = False
        self._note_what_pebbo_said()
        if new:
            if self._speaking:
                self._answers = self._part
            else:
                self._said_in, self._answers = self._part, None
        system: LLMContextMessage = {"role": "system", "content": _prompt(text, language)}
        seen = LLMContext(
            [system, *self._foreign.marked(self._view(context))], context.tools, context.tool_choice
        )
        self.question = None
        if new and self._speaker is not None and self._turn is not None:
            turn_message = self._turn
            self.question = Question(
                seen,
                self._speaker,
                str(turn_message["content"]),
                lambda answer: self._foreign.note(turn_message, answer),
            )
        await self.push_frame(LLMContextFrame(seen), direction)

    def _gone(self, context: LLMContext) -> bool:
        """Whether the conversation, or the client's right to it, ended while Pebbo waited. Its turn
        is not handled any more, and marked as dropped if the right to it ended."""
        if self._allowed is not None and not self._allowed():
            if self._turn is not None:
                self._state.drop_turn(self._turn)
            return True
        return self._turn is not None and not any(m is self._turn for m in context.get_messages())

    def _let_go_of_removed(self, context: LLMContext) -> None:
        """Remove the part of a person who was removed or whose voice was deleted (decision 160).

        It is not summarised: the person is gone, or nobody knows any more whether it was them.
        If that happens while their turn is handled, the turn goes on as nobody's.
        """
        valid = self._state.drop_ended()
        ended = {
            key for key, (_, part) in self._parts.items() if isinstance(part, tuple) and part not in valid
        }
        if isinstance(self._part, tuple) and self._part not in valid:
            self._speaker, self._unsure, self._part = None, True, _NOBODY
            if self._turn is not None and self._turn is self._handled:
                self._parts[id(self._turn)] = (self._turn, _NOBODY)
                ended.discard(id(self._turn))
        if not ended:
            return
        context.set_messages([m for m in context.get_messages() if id(m) not in ended])
        self._state.turns = [turn for turn in self._state.turns if id(turn.message) not in ended]
        for key in ended:
            del self._parts[key]

    def _let_go_of_edited(self, context: LLMContext, *, again: bool = False, over: bool = False) -> None:
        """Remove what repeats a fact as it was before someone edited it on a screen (decision 182).

        Else the model would go on with the old value, and the summary would bring it back. The turn
        being handled stays: it may be newer than the edit. The next look comes back to it, so
        ``again`` marks a second look in the same turn, and ``over`` the last one.
        """
        people = {part[0] for _, part in self._parts.values() if isinstance(part, tuple)}
        latest, edits = self._state.store.edits_since(self._edits_seen, people)
        if not again:
            self._edits_seen = latest
        messages = [m for m in context.get_messages() if not _is_context(m)]
        now = next((i for i, m in enumerate(messages) if m is self._turn and not over), len(messages))
        ended = outdated_messages(messages[:now], edits) if edits else set()
        if not ended:
            return
        context.set_messages([m for m in context.get_messages() if id(m) not in ended])
        self._state.turns = [turn for turn in self._state.turns if id(turn.message) not in ended]
        self._parts = {key: part for key, part in self._parts.items() if key not in ended}

    def _for_a_guess(self, frame: LLMContextFrame) -> LLMContextFrame:
        """A guess at a turn that is not over is answered like a turn that is nobody's for sure."""
        turns = user_messages(frame.context)
        language = self._state.language
        text = context_for(self._state.store, None, unsure=True, language=language)
        system: LLMContextMessage = {"role": "system", "content": _prompt(text, language)}
        seen = LLMContext([system, *turns[-1:]], frame.context.tools, frame.context.tool_choice)  # type: ignore[list-item]
        return LLMContextFrame(seen, speculation=True)

    def _note_what_pebbo_said(self) -> None:
        """File Pebbo's sentences that are new in the context under the part they were said in."""
        if self._context is None:
            return
        for message in self._context.get_messages():
            if id(message) in self._parts:
                continue
            # A person's sentence is filed when its turn is handled.
            if not (isinstance(message, dict) and message.get("role") == "user"):
                self._parts[id(message)] = (message, self._said_in)

    def _file_turn(self, context: LLMContext) -> None:
        """File the turn under its part.

        A sentence before it that got no turn of its own was never checked for who said it.
        It is in nobody's part, so it does not pass as the words of whoever speaks now.
        """
        if self._turn is None:
            return
        for message in context.get_messages():
            if message is self._turn:
                break
            if id(message) not in self._parts:
                self._parts[id(message)] = (message, _NOBODY)
        self._parts[id(self._turn)] = (self._turn, self._part)

    def _view(self, context: LLMContext) -> list[LLMContextMessage]:
        """What the language model and the action agent get for the handled turn.

        A turn that is nobody's for sure stands alone: nothing said or answered before it is
        in the list. Any other turn comes after its own part of the conversation, never after
        what someone else said or what Pebbo answered them.
        """
        if self._turn is None:
            return []
        turn = cast("LLMContextMessage", self._turn)
        if self._part == _NOBODY:
            return [turn]
        own = [
            message
            for message in context.get_messages()
            if message is not self._turn
            and self._parts.get(id(message), (None, _NOBODY))[1] == self._part
            and not _is_context(message)
        ]
        return [*own, turn]

    def _unfinished(self) -> bool:
        """Whether Pebbo still thinks about the last turn, or has not finished speaking about it."""
        return self._busy or self._owes()

    def _owes(self) -> bool:
        """Whether the last turn's tools still run or what they did was not heard yet."""
        acting = self._acting is not None and not self._acting.done()
        return acting or (self._gate is not None and self._gate.owes)

    def _confirmation_heard(self, clearly: bool) -> None:
        """Pebbo's question can be answered now, unless words that fell into it were not understood."""
        talk = self._state.routines
        if clearly:
            talk.heard()
        else:
            talk.unheard()

    def _confirmation_played(self) -> None:
        self._telling = None

    def _not_heard(self) -> None:
        """What took effect was not said to its end, so the next answer to the person mentions it."""
        if self._telling is not None:
            speaker, done, not_done, since = self._telling
            untold = untold_for(self._state.store)
            untold.done(speaker, *done)
            untold.not_done(speaker, *not_done, since=since)
            self._telling = None

    def _cut_off(self, stop: bool, text: str = "") -> None:
        """The person spoke again. The start strategy knows it before any frame arrives here."""
        if stop:
            self._stopped, self._left_undone = self._number, ""
        unfinished = self._unfinished()
        said = self._note_words(text, stop=stop, unclear=not stop and not text)
        if said is not None:
            # A stop gets no turn that would tell later, and neither do words that end the conversation.
            said.speaker = self._state.surely_speaking()
        if unfinished and self._gate is not None:
            self._gate.drop()

    def _note_words(self, text: str, **how: bool) -> Said | None:
        """Note what was said for every request that is still open, also one from before the last answer
        (decision 176)."""
        unfinished = self._unfinished()
        if not (unfinished or self._deciding):
            return None
        return self._state.routines.cut_off(text, answered=not unfinished, **how)

    async def wait_for_decisions(self) -> None:
        """Wait until the decisions still running in the background are done."""
        while self._background:
            pending = self._background.copy()
            await asyncio.gather(*pending, return_exceptions=True)
            # If all tasks were already done, gather may return before their discard callbacks run.
            self._background.difference_update(pending)

    def end_conversation(self, context: LLMContext) -> None:
        """Hand the finished conversation over for its summary and start the next one fresh.

        Only a recognised person's conversation is kept. Guests' small talk is not, and neither
        is the conversation of someone who was removed, whoever has their number now.
        """
        person, messages = None, []
        try:
            if self._underway:
                self._gone(context)  # A turn that will be given up has to be known as such by now.
            self._let_go_of_removed(context)
            self._let_go_of_edited(context, over=True)
            person = self._state.history_person()
            if person is not None:
                messages = self._with_speakers(context.get_messages(), person)
        finally:
            # Whatever went wrong, the next conversation knows nothing of this one.
            self._forget_conversation(context)
        if person is not None and messages and self.on_history_dropped is not None:
            self.on_history_dropped(person, messages)
        # What is still being decided goes by the quotes there are now, not by those of the next
        # conversations.
        for sentence in self._state.sentences:
            if sentence.person_id is not None and sentence.quotes is None:
                sentence.quotes = quotes_of(self._state.store, sentence.person_id)

    def _forget_conversation(self, context: LLMContext) -> None:
        context.set_messages([])
        self._parts.clear()
        self._foreign.forget()
        self._speaker, self._unsure, self._part = None, False, _NOBODY
        # What Pebbo is still saying when the conversation ends is nobody's in the next one.
        self._said_in, self._answers = _NOBODY, None
        self._part_before, self._left_undone = _NOBODY, ""
        self._deciding = set()
        self._not_heard()
        if self._gate is not None:
            self._gate.drop()
        self._state.reset()

    def _with_speakers(self, messages: Sequence[Any], person: Person) -> list[dict[str, Any]]:
        spoken = [m for m in messages if isinstance(m, dict) and not _is_context(m)]
        conversation = self._foreign.left_out(spoken)
        return self._state.with_speakers(conversation, person.id)

    def _keep_history_private(self, context: LLMContext) -> None:
        """Remove the turns so far from the context when someone else surely speaks.

        A recognised person's turns are summarised for them first. A guest's turns are only
        dropped, so they never end up in the summary of the person who speaks next. A turn
        that is nobody's for sure changes nothing: it stands alone, and whoever the
        conversation belongs to may well go on with it.
        """
        state = self._state
        if self._part == _NOBODY:
            return
        owner = state.history_owner
        speaker = self._part[0] if isinstance(self._part, tuple) else None
        if (owner is not None and speaker != owner) or (state.history_guest and speaker is not None):
            previous = state.history_person()
            # Everything filed so far. The new turn is not, and neither is a sentence that
            # arrived while Pebbo was busy with it.
            before = [m for m in context.get_messages() if id(m) in self._parts]
            earlier = self._with_speakers(before, previous) if previous is not None else []
            state.turns = [turn for turn in state.turns if turn.message is self._turn]
            context.set_messages([m for m in context.get_messages() if id(m) not in self._parts])
            self._parts.clear()
            logger.info("Another voice speaks, the conversation so far is set aside")
            if previous is not None and earlier and self.on_history_dropped is not None:
                self.on_history_dropped(previous, earlier)
        state.history_owner, state.history_guest = speaker, speaker is None

    def _restore_interrupted_answer(self, context: LLMContext) -> None:
        """Put an answer the person interrupted back before their new turn."""
        spoken = self._answer.take() if self._answer is not None else ""
        note = self._answer.take_notes() if self._answer is not None else ""
        messages = context.get_messages()
        index = next((i for i, m in enumerate(messages) if m is self._turn), -1)
        earlier = [m for m in messages[:index] if isinstance(m, dict) and not _is_context(m)]
        if note and earlier and earlier[-1].get("role") == "assistant":
            earlier[-1]["content"] = f"{earlier[-1].get('content') or ''} {note}".strip()
        if not (spoken or note) or not earlier or earlier[-1].get("role") != "user":
            return
        said = " ".join(part for part in (spoken and f"{spoken} …", note) if part)
        restored: LLMContextMessage = {"role": "assistant", "content": said}
        messages.insert(index, restored)
        context.set_messages(messages)
        # It answers the turn before it, whoever that was from.
        self._parts[id(restored)] = (restored, self._parts.get(id(earlier[-1]), (None, _NOBODY))[1])

    def _is_new_turn(self) -> bool:
        if self._turn is None or self._turn is self._handled:
            return False
        self._handled = self._turn
        return True

    async def _act_and_confirm(
        self,
        turn: int,
        speaker: Person | None,
        messages: list[dict[str, Any]],
        *,
        turn_count: int,
        unsure: bool,
        spoken: SpokenTurn | None,
        cuts: int,
        lost: int | None,
        word_missing: bool,
        after_foreign: bool,
        answers: bool,
    ) -> None:
        """``answers`` whether the sentence is a mere yes to the question whether to forget a fact."""
        # A task scheduled just before the end must not start with the next turn's context.
        if self._state.turn_count != turn_count:
            if spoken is not None and spoken.sentence is not None:
                spoken.sentence.settle(failed=True)
            self._note_too_late(speaker, spoken, [], answers=answers)
            return
        results: list[tuple[str, ToolResult]] = []
        talk = self._state.routines
        try:
            results = await self._agent.act(
                speaker,
                messages,
                unsure=unsure,
                spoken=spoken,
                cuts=cuts,
                lost=lost,
                word_missing=word_missing,
                after_foreign=after_foreign,
            )
        finally:
            language = self._state.language
            sentences = confirmation_sentences(results, language)
            kept = {r.say: r.kept_as for _name, r in results if r.kept_as}
            done = _said_later(results)
            # Sara's request was dropped because of what may be someone else's words, or because of
            # words nobody understood. The second is said now, if anyone hears it.
            unsure = any(r.data.get("unsure") for _name, r in results)
            unheard = any(name in _SAID_LATER and r.outcome == "not heard" for name, r in results)
            untold = untold_for(self._state.store)
            if turn == self._number:
                self._acted = self._agent.acted(results)
                note, self._left_undone = self._left_undone, ""
                if note and not self._acted:
                    sentences.append(note)
                if speaker is not None and self._gate is not None:
                    if earlier := untold.take(speaker):
                        sentences.insert(0, told_later(earlier, language))
                        done = [*earlier, *done]
                    # A question to someone who is leaving would get no answer. It waits.
                    not_done = [] if self._leaving() else untold.take_not_done(speaker)
                    for what in not_done:
                        texts = _NOT_DONE_BEFORE[what]
                        sentences.append(texts.get(language, texts["de"]))
                    if unheard and "left undone" not in not_done:
                        not_done.append("left undone")
                    told = (speaker, done, not_done, next_moment())
                    self._telling = told if done or not_done else None
            elif speaker is not None:
                untold.done(speaker, *done)
                unsure = unsure or unheard or any(r.data.get("unchecked") for _name, r in results)
            too_late = self._note_too_late(speaker, spoken, results, answers=answers)
            if speaker is not None and unsure and not too_late and self._stands(speaker):
                untold.not_done(speaker, "left undone")
            undecided = any(result is UNDECIDED for _name, result in results)
            if_dropped = within(NOT_DONE if undecided else EMPTY_ANSWER, language)
            if speaker is None or any(result.outcome == CUT_OFF_OUTCOME for _name, result in results):
                if_dropped = ""  # A guest hears no more than before, whoever went on speaking no filler.
            if self._gate is not None and not await self._say(
                turn,
                speaker,
                " ".join(sentences),
                if_promised=within(NOT_DONE, language) if undecided else "",
                if_dropped=if_dropped,
                kept_as=" ".join(kept.get(part, part) for part in sentences) if kept else "",
            ):
                # Nobody hears what was just asked. Whoever spoke into it was counted as a cut
                # when they did, so the turn they began is not cut off by this.
                talk.unheard(spoken.sentence if spoken is not None else None)
                if turn == self._number:
                    self._not_heard()
            if speaker is not None and not talk.ended:
                await self._tell_left_undone(turn, speaker, results)

    def _note_too_late(
        self,
        speaker: Person | None,
        spoken: SpokenTurn | None,
        results: list[tuple[str, ToolResult]],
        *,
        answers: bool,
    ) -> bool:
        """Note that a request to forget, or the yes to one, deleted nothing because its conversation
        ended first. Whether that was so.

        Only for a voice that was surely recognised. Not if the person took the request back, asked
        again since, or if it was about something that another tool did, such as a reminder.
        """
        sentence = spoken.sentence if spoken is not None else None
        if speaker is None or sentence is None or not sentence.over or not self._stands(speaker):
            return False
        forgets = [result for name, result in results if name == "forget"]
        ended = any(result.data.get("ended") for result in forgets)
        if not (answers or ended or read_request(sentence.text).asks):
            return False
        settled = any(
            result.outcome in ("deleted", "replaced", "kept", "unwanted")
            or (result.outcome == CUT_OFF_OUTCOME and not result.data.get("ended"))
            for result in forgets
        )
        if settled or (not forgets and self._agent.acted(results)):
            return False
        return untold_for(self._state.store).not_done(speaker, "forgot too late", since=sentence.began)

    def _stands(self, speaker: Person | None) -> bool:
        """Whether what was found out for the speaker may still be said (decision 160)."""
        return speaker is None or self._state.still(speaker) is not None

    async def _say(
        self,
        turn: int,
        speaker: Person | None,
        say: str,
        *,
        if_promised: str = "",
        if_dropped: str = "",
        kept_as: str = "",
    ) -> bool:
        """Hand Pebbo's own sentences to the gate. False if nobody will hear them."""
        for text in (say, if_promised):
            if text and self._speech is not None:
                self._speech.allow(text)
        return self._gate is not None and await self._gate.confirm(
            turn,
            say,
            if_promised=if_promised,
            if_dropped=if_dropped,
            kept_as=kept_as,
            stands=lambda: self._stands(speaker),
        )

    async def _tell_left_undone(
        self, turn: int, speaker: Person, results: list[tuple[str, ToolResult]]
    ) -> None:
        """Say that a tool was not started because the person went on speaking, after the next answer.

        Only to the same person, recognised in every turn since, and never after a stop. The
        sentence does not say what it was.
        """
        outcomes = [result.outcome for _name, result in results]
        if CUT_OFF_OUTCOME not in outcomes or "not heard" in outcomes:
            return
        if any(result.data.get("unsure") for _name, result in results):
            return  # The person's next answer says it, see ``pebbo.voice.untold``.
        if turn <= self._stopped or turn < self._alone_since:
            return
        note = within(PARTLY_UNDONE if self._agent.did_a_part(results) else LEFT_UNDONE, self._state.language)
        if self._number == turn or (self._acting is not None and not self._acting.done()):
            self._left_undone = note  # The next turn says it with its own.
        elif not self._acted:
            await self._say(self._number, speaker, note)


def _prompt(text: str, language: str) -> str:
    return f"{within(SYSTEM_PROMPT, language)}\n\n{text}"


def refresh(context: LLMContext, text: str, language: str = DEFAULT) -> None:
    """Put the persona and the per-turn context into one system message at the start.

    Ministral's chat template keeps only one system message, so both go into the same one. The
    persona comes first: it never changes, so Ollama reuses it from its cache on every turn.
    """
    messages = [m for m in context.get_messages() if not _is_context(m)]
    context.set_messages([{"role": "system", "content": _prompt(text, language)}, *messages])


def warm_up(base_url: str, model: str, language: str = DEFAULT) -> None:
    """Let the conversation model read the persona once, before anyone speaks.

    The persona starts every answer's prompt and stays in the model server's cache afterwards.
    """
    body = {
        "model": model,
        "stream": False,
        "max_tokens": 1,
        "messages": [
            {"role": "system", "content": _prompt(CONTEXT_MARKER, language)},
            {"role": "user", "content": "Hallo"},
        ],
    }
    llm_request(base_url, "/v1/chat/completions", body, timeout=120)


def conversation_messages(context: LLMContext) -> list[dict[str, Any]]:
    """The conversation without Pebbo's context messages."""
    return [dict(m) for m in context.get_messages() if isinstance(m, dict) and not _is_context(m)]


def _is_context(message: Any) -> bool:
    content = message.get("content") if isinstance(message, dict) else None
    starts = (CONTEXT_MARKER, *(_prompt(CONTEXT_MARKER, language) for language in LANGUAGES))
    return isinstance(content, str) and content.startswith(starts)
