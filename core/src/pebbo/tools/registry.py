"""Tools Pebbo can use, each with the permission it needs.

Pebbo has no list of command words. After each sentence the action agent (see
``pebbo.voice.actions``) reads the conversation and picks tools from this registry by their
name, description and parameters. Adding a capability means registering a tool, never
teaching new phrases. The registry, not the model, checks who may use a tool.

Every tool returns a :class:`ToolResult`. Its ``say`` is a short factual sentence spoken
after Pebbo's answer, so Pebbo never has to claim an action itself.

Tools that act on the home set ``consent``: before one runs in a conversation, the person's
sentence is read a second time to check that they want exactly this now. A question about a
lamp is no wish to switch it, whatever the action agent picked. If in doubt, nothing happens.
Such a tool is also not started once the person has spoken again or the conversation has ended
since their sentence, and if someone is speaking right then, Pebbo first waits for what they say
(:meth:`ToolContext.halted`). What was already sent to a device stays done.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from loguru import logger

from pebbo.store import Person, Store

# everyone: also guests. household: recognised household members. owner: only the owner.
Permission = Literal["everyone", "household", "owner"]

GUEST_UNKNOWN = (
    "Dich kenne ich noch nicht. Sag mir zuerst, wie du heisst, dann merke ich mir Sachen für dich."
)
GUEST_UNCONFIRMED = (
    "Das mache ich gern, sobald deine Stimme im Kontrollzentrum bestätigt ist. "
    "Danach sag es mir einfach nochmal."
)
OWNER_ONLY = "Das darf bei mir nur der Besitzer."
VOICE_UNSURE = (
    "Ich war mir gerade nicht sicher, wer das gesagt hat. Sag es mir bitte noch einmal in einem ganzen Satz."
)
NOT_WANTED = "Getan habe ich nichts, weil ich nicht sicher war, ob du das jetzt möchtest."
NOT_CHECKED = (
    "Getan habe ich nichts, weil ich gerade nicht prüfen konnte, ob du das möchtest. Versuch es bitte noch "
    "einmal."
)
NOT_HEARD = "Getan habe ich nichts, weil ich dich gerade nicht verstanden habe. Sag es mir bitte noch einmal."
# The outcome of a tool that was not started because the person spoke again or left.
CUT_OFF = "cut off"

# What a person's sentence means for something Pebbo is about to do. Only "given" lets it happen.
# question: they want to know something. change: they want it differently. refused: they do not
# want it. unclear: anything else. failed: the model gave no usable answer, which says nothing about
# the person.
Consent = Literal["given", "question", "change", "refused", "unclear", "failed"]
# Reads the person's last sentence again for an action, described in German. Never raises.
ConsentCheck = Callable[[str], Awaitable[Consent]]


@dataclass
class ToolContext:
    """Who a tool runs for, and the conversation it runs in."""

    store: Store
    person: Person | None
    # The conversation state (pebbo.voice.session.ConversationState), if any.
    state: Any = None
    # Set in a conversation. A routine runs without it: the person agreed when they saved it.
    consent: ConsentCheck | None = None
    # Pebbo assumes a known person is speaking, but did not surely hear their voice in this
    # turn. ``person`` is then ``None``: nothing is done for them or read about them.
    unsure: bool = False
    # Asked right before a tool runs. ``False`` once whoever asked lost the right to, for
    # example a phone that was unpaired while the model decided. Then nothing runs.
    allowed: Callable[[], bool] | None = None
    # In a voice conversation: waits until everything someone began to say is understood, and is
    # false if that took too long. Returns at once when nobody is speaking.
    listen: Callable[[], Awaitable[bool]] | None = None
    # What the conversation is saying about routines (pebbo.routines.talk). Kept from the start of the
    # turn: it may end while a tool still runs, and its question must not reach the next conversation.
    talk: Any = field(init=False)
    # How often Pebbo had been cut off in this conversation when the turn began (``talk.cuts``).
    # Left out, it is taken when the context is made.
    cuts: int | None = None

    def __post_init__(self) -> None:
        self.talk = getattr(self.state, "routines", None)
        if self.cuts is None:
            self.cuts = self._cuts_now()

    def _cuts_now(self) -> int:
        return int(getattr(self.talk, "cuts", 0))

    def cut_off(self) -> bool:
        """Whether someone spoke again, or the conversation ended, since this turn began."""
        return self._cuts_now() != self.cuts

    async def halted(self) -> ToolResult | None:
        """The last look before something the person agreed to is sent or saved: why it must not
        be, or ``None``.

        Someone who is speaking right now may be saying stop. Nobody knows before their words
        are understood, so Pebbo waits for that, and does nothing if they never are.
        """
        if self.cut_off():
            return ToolResult(ok=False, outcome=CUT_OFF)
        if self.listen is not None and not await self.listen() and not self.cut_off():
            if self.talk is not None:
                self.talk.cut_off()  # Nothing else this turn wanted is started either.
            return ToolResult(NOT_HEARD, ok=False, outcome="not heard")
        if self.cut_off():
            return ToolResult(ok=False, outcome=CUT_OFF)
        if self.allowed is not None and not self.allowed():
            return ToolResult(ok=False, outcome="revoked")
        return None


@dataclass
class ToolResult:
    """What a tool did. ``say`` is spoken to the person, an empty ``say`` stays quiet."""

    say: str = ""
    ok: bool = True
    # A short machine-readable outcome, for example "stored", "deleted" or "denied".
    outcome: str = ""
    data: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Preview:
    """What a call would do, worked out from the call itself and never from the model's words."""

    # German, ending in an infinitive, for example "Küchenlicht (Küche) einschalten".
    text: str = ""
    # Why the call cannot work, as a German sentence, for example because of an unknown device.
    problem: str = ""
    # Whether a routine with this call needs the owner, for example because it opens a lock.
    needs_owner: bool = False


ToolRun = Callable[[ToolContext, dict[str, Any]], Awaitable[ToolResult]]
# Returns lines for Pebbo's per-turn context, for example the state of the lights.
ContextRun = Callable[[ToolContext], Awaitable[str]]


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict[str, Any]
    run: ToolRun
    permission: Permission = "household"
    # Where the tool comes from: "pebbo" or "mcp:<server>".
    source: str = "pebbo"
    # Whether the person's sentence is read a second time before the tool runs.
    consent: bool = False
    preview: Callable[[dict[str, Any]], Preview] | None = None
    # What the tool says to a voice that is nobody's for sure, in place of the general sentence.
    # It gets no person and must neither read nor change anything of one.
    unsure: Callable[[ToolContext], ToolResult] | None = None

    def schema(self) -> dict[str, Any]:
        """The tool in the OpenAI function format that Ollama understands."""
        return {
            "type": "function",
            "function": {"name": self.name, "description": self.description, "parameters": self.parameters},
        }


def passive(arguments: dict[str, Any]) -> bool:
    """Whether the agent chose this action on its own rather than because the person asked."""
    return arguments.get("explicit") is False


@dataclass
class ContextSource:
    """Something a tool source adds to Pebbo's context before each answer, never for guests."""

    source: str
    run: ContextRun
    permission: Permission = "household"


class ToolRegistry:
    """The tools available to the action agent."""

    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}
        self._contexts: dict[str, ContextSource] = {}

    def register(self, tool: Tool) -> None:
        self._tools[tool.name] = tool

    def unregister_source(self, source: str) -> None:
        self._tools = {name: tool for name, tool in self._tools.items() if tool.source != source}
        self._contexts.pop(source, None)

    def add_context(self, context: ContextSource) -> None:
        self._contexts[context.source] = context

    async def context(self, context: ToolContext) -> list[str]:
        """What the context sources add for this person. Guests get nothing. Never raises."""
        person = context.person
        if person is None:
            return []
        texts = []
        for source in list(self._contexts.values()):
            if source.permission == "owner" and person.role != "owner":
                continue
            try:
                text = await source.run(context)
            except Exception:
                logger.exception("Context from {} failed", source.source)
                continue
            if text:
                texts.append(text)
        return texts

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def tools(self) -> list[Tool]:
        return list(self._tools.values())

    def schemas(self) -> list[dict[str, Any]]:
        return [tool.schema() for tool in self._tools.values()]

    def denial(self, tool: Tool, context: ToolContext) -> ToolResult | None:
        """Why the person may not use the tool, or ``None`` if they may."""
        person = context.person
        if tool.permission == "everyone":
            return None
        if person is None:
            if context.unsure:
                if tool.unsure is not None:
                    return tool.unsure(context)
                return ToolResult(VOICE_UNSURE, ok=False, outcome="denied")
            claimed = bool(getattr(context.state, "claimed_names", None))
            return ToolResult(GUEST_UNCONFIRMED if claimed else GUEST_UNKNOWN, ok=False, outcome="denied")
        if tool.permission == "owner" and person.role != "owner":
            return ToolResult(OWNER_ONLY, ok=False, outcome="denied")
        return None

    def preview(self, name: str, arguments: dict[str, Any]) -> Preview:
        """What a call would do and whether it can work, as far as the tool can tell."""
        tool = self._tools.get(name)
        if tool is None:
            return Preview(problem=f"Das kann ich noch nicht: {name or 'unbekannt'}.")
        required = tool.parameters.get("required") or []
        missing = [str(key) for key in required if arguments.get(key) in (None, "", [], {})]
        if missing:
            return Preview(problem=f"Dafür fehlt mir noch eine Angabe: {', '.join(missing)}.")
        return tool.preview(arguments) if tool.preview is not None else Preview()

    async def _without_consent(
        self, tool: Tool, arguments: dict[str, Any], context: ToolContext
    ) -> ToolResult | None:
        """The result of not running a tool because the person did not ask for it, else ``None``.

        The person also does not want it any more if they spoke again, said stop or left before
        the tool started: then it is not started. A call that is already on its way cannot be
        taken back, so this is checked last, right before the tool runs. A tool that takes time
        before it sends anything asks :meth:`ToolContext.halted` once more itself.
        """
        if not tool.consent or context.consent is None:
            return None
        if context.cut_off():
            return ToolResult(ok=False, outcome=CUT_OFF)
        plan = self.preview(tool.name, arguments).text
        if not plan:
            details = "".join(f", {key}: {value}" for key, value in arguments.items())
            plan = f"das Werkzeug «{tool.description.split('. ', 1)[0]}» benutzen{details}"
        consent = await context.consent(plan)
        if context.cut_off():
            return ToolResult(ok=False, outcome=CUT_OFF)
        if consent == "given":
            return await context.halted()
        if consent == "failed":
            return ToolResult(NOT_CHECKED, ok=False, outcome="unchecked")
        # A question gets its answer from the conversation model, so there is nothing to add.
        return ToolResult("" if consent == "question" else NOT_WANTED, ok=False, outcome="unwanted")

    async def call(self, name: str, arguments: dict[str, Any], context: ToolContext) -> ToolResult:
        """Run a tool after checking that the context still stands, the permission and, in a
        conversation, the consent. Never raises."""
        tool = self._tools.get(name)
        if tool is None:
            return ToolResult(ok=False, outcome="unknown")
        if context.allowed is not None and not context.allowed():
            return ToolResult(ok=False, outcome="revoked")
        denied = self.denial(tool, context)
        if denied is not None:
            # Something the agent chose on its own is not worth a refusal.
            return ToolResult(ok=False, outcome="denied") if passive(arguments) else denied
        try:
            unwanted = await self._without_consent(tool, arguments, context)
            return unwanted if unwanted is not None else await tool.run(context, arguments)
        except Exception as error:
            logger.exception("Tool {} failed", name)
            return ToolResult(
                "Das hat leider nicht geklappt.", ok=False, outcome="failed", data={"error": str(error)}
            )


def speaker(context: ToolContext) -> Person:
    """The person a household tool runs for. The registry already refused guests."""
    if context.person is None:
        raise PermissionError("This tool needs a recognised person.")
    return context.person


def flag(arguments: dict[str, Any], key: str) -> bool:
    """A yes or no argument. Models sometimes send "true" as text."""
    value = arguments.get(key)
    return value is True or (isinstance(value, str) and value.strip().lower() in ("true", "ja", "1"))


def text_argument(arguments: dict[str, Any], key: str) -> str:
    """A text argument as a clean string. Models sometimes send numbers or lists."""
    value = arguments.get(key, "")
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        return " ".join(str(item) for item in value).strip()
    return json.dumps(value, ensure_ascii=False) if value not in (None, "") else ""
