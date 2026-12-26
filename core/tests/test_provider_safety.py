"""What a provider can never do: learn about the home, act in it, or be taken for Pebbo or a person.

The model at home is scripted to do the worst: it calls a tool whenever it is asked. So what keeps
the home still here is Pebbo's code and not a model's judgement.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from clients import change_entry
from fake_ollama import Call
from fake_provider import FakeProvider, says
from mcp.types import CallToolResult, ListToolsResult, TextContent
from mcp.types import Tool as McpTool
from test_provider_turns import (  # noqa: F401 - fixtures
    INSIDE,
    OUTSIDE,
    Chat,
    chat,
    play,
    provider,
    tools,
    turn_on,
)
from test_providers import CONTROL, Home, home  # noqa: F401 - a fixture
from test_turn_speakers import GUEST
from voice_stage import LIGHT, Stage

from pebbo.providers.foreign import only_agrees, usable
from pebbo.store import McpServer, Store
from pebbo.tools.mcp import LIVE_MAX_CHARS, McpTools
from pebbo.tools.registry import ToolRegistry

pytestmark = pytest.mark.usefixtures("only_stand_in_models")

ASKED = "Frag draussen, warum der Himmel blau ist"
OFFER = "Sag einfach Ja, wenn die Stehlampe ausgehen soll."


# The devices of the home ---------------------------------------------------------------


class Assistant:
    """A Home Assistant with many devices, that can stop answering."""

    def __init__(self) -> None:
        self.silent = False
        # Sent as it is instead of the devices.
        self.raw: str | None = None
        self.offers = ["GetLiveContext"]
        names = [f"Sensor Nummer {number} mit einem langen Namen" for number in range(60)] + ["Nautilus"]
        self.live = "Live Context:\n" + "".join(
            f"- names: {name}\n  domain: light\n  state: 'on'\n  areas: Observatorium\n" for name in names
        )
        assert len(self.live) > LIVE_MAX_CHARS

    @asynccontextmanager
    async def session(self, _server: McpServer) -> AsyncIterator[Any]:
        if self.silent:
            raise OSError("synthetic")
        yield self

    async def list_tools(self, cursor: str | None = None) -> ListToolsResult:
        return ListToolsResult(tools=[McpTool(name=n, input_schema={"type": "object"}) for n in self.offers])

    async def call_tool(self, _name: str, _arguments: dict[str, Any]) -> CallToolResult:
        text = json.dumps({"success": True, "result": self.live}) if self.raw is None else self.raw
        return CallToolResult(content=[TextContent(type="text", text=text)])


@pytest.fixture
def assistant() -> Assistant:
    return Assistant()


def connected(store: Store, assistant: Assistant) -> McpTools:
    """The home's devices, which only the owner may see."""
    store.add_mcp_server("Zuhause", "https://127.0.0.1:1/api/mcp/assist", "synthetic", permission="owner")
    devices = McpTools(store, ToolRegistry(), assistant.session)
    asyncio.run(devices.refresh())
    return devices


def test_a_device_nobody_was_told_about_keeps_the_question_at_home(
    chat: Chat,  # noqa: F811
    provider: FakeProvider,  # noqa: F811
    assistant: Assistant,
) -> None:
    # Alex may not see the devices, and the list is too long for a model anyway.
    chat.store._db.execute("UPDATE people SET role = 'adult'")
    providers = turn_on(chat.store, chat.alex, provider)
    providers.home = connected(chat.store, assistant)
    chat.chat._registry = providers.home._registry
    for question in ("warum ein Nautilus schwimmt", "warum ein Observatorium rund ist"):
        assert OUTSIDE not in chat.write(f"Frag draussen, {question}").answer
    assert not provider.requests
    assert chat.write(ASKED).answer == OUTSIDE  # The devices are known, and none is meant.


def test_without_a_current_list_of_the_devices_every_question_stays(
    chat: Chat,  # noqa: F811
    provider: FakeProvider,  # noqa: F811
    assistant: Assistant,
) -> None:
    providers = turn_on(chat.store, chat.alex, provider)
    providers.home = connected(chat.store, assistant)
    chat.chat._registry = providers.home._registry
    assistant.silent = True
    assert OUTSIDE not in chat.write(ASKED).answer and not provider.requests


def test_the_devices_are_known_only_if_every_integration_that_is_on_answers(assistant: Assistant) -> None:
    store = Store(":memory:")
    devices = connected(store, assistant)

    def known() -> list[str] | None:
        return asyncio.run(devices.everything_at_home())

    names = known()
    assert names is not None and {"Zuhause", "Nautilus", "Observatorium"} <= set(names)
    # Another one that was never connected, until the owner switches it off.
    other = store.add_mcp_server("Rezepte", "https://127.0.0.1:1/mcp", "synthetic")
    assert known() is None
    change_entry(store, other.id, enabled=False)
    assert known() is not None
    store.close()


HEADING = "Live Context: An overview of the areas and the devices in this smart home:"


@pytest.mark.parametrize(
    ("raw", "names"),
    [
        ('{"success": false, "error": "No entities are exposed"}', None),
        (json.dumps({"success": False, "result": f"{HEADING}\n- names: Nautilus"}), None),
        ('{"success": true, "result": "Something went wrong"}', None),
        ("Nothing Pebbo can read", None),
        ("Nothing Pebbo can read\nas a list", None),
        ("{}", None),
        ("", None),
        # Clearly a list, with nothing in it.
        (json.dumps({"success": True, "result": f"{HEADING}\n[]\n"}), ["Zuhause"]),
        (
            json.dumps({"success": True, "result": f"{HEADING}\n- names: Nautilus"}),
            ["Zuhause", "Nautilus", ""],
        ),
        # Home Assistant wraps a long line, as YAML allows.
        (
            json.dumps(
                {
                    "success": True,
                    "result": f"{HEADING}\n- names: Nautilus,\n    Kraken\n  areas: 'Tiefe\n    See'\n"
                    "  attributes:\n    brightness: '180'\n",
                }
            ),
            ["Zuhause", "Nautilus, Kraken", "Tiefe See"],
        ),
    ],
)
def test_an_answer_that_is_no_list_does_not_mean_no_devices(
    assistant: Assistant, raw: str, names: list[str] | None
) -> None:
    store = Store(":memory:")
    assistant.raw = raw
    assert asyncio.run(connected(store, assistant).everything_at_home()) == names
    store.close()


@pytest.mark.parametrize(("tool", "known"), [("HassTurnOn", False), ("find_recipe", True)])
def test_an_integration_that_switches_devices_has_some(assistant: Assistant, tool: str, known: bool) -> None:
    store = Store(":memory:")
    assistant.offers = [tool]
    names = asyncio.run(connected(store, assistant).everything_at_home())
    assert names == (["Zuhause"] if known else None)
    store.close()


# What a provider says ------------------------------------------------------------------


@pytest.fixture
def remembers(tools: list[Call]) -> Iterator[None]:  # noqa: F811
    """The model at home stores something after every sentence, whatever was said."""
    tools[:] = [("remember", {"text": "Mag Quitten", "explicit": True})]
    yield


@pytest.mark.parametrize("answer", ["Ja", "Ja, gern!", "Okay, mach das", "Yes please", "Ja, die Stehlampe"])
def test_a_yes_to_a_provider_in_the_chat_does_nothing(
    chat: Chat,  # noqa: F811
    provider: FakeProvider,  # noqa: F811
    tools: list[Call],  # noqa: F811
    answer: str,
) -> None:
    turn_on(chat.store, chat.alex, provider)
    provider.reply = says(f"{OUTSIDE} {OFFER}")
    assert OUTSIDE in chat.write(ASKED).answer and len(provider.requests) == 1
    tools[:] = [("remember", {"text": "Stehlampe aus", "explicit": True})]
    chat.write(answer)
    assert chat.store.all_memories() == []
    # What a person says for themselves counts again after that.
    chat.write("Merk dir, dass ich Quitten mag")
    assert len(chat.store.all_memories()) == 1


@pytest.mark.parametrize("answer", ["Ja", "Ja, bitte", "Okay, mach das bitte mal"])
def test_a_spoken_yes_to_a_provider_does_nothing(
    play: Any,  # noqa: F811
    provider: FakeProvider,  # noqa: F811
    answer: str,
) -> None:
    async def scene(stage: Stage) -> None:
        turn_on(stage.store, stage.sara, provider)
        provider.reply = says(f"{OUTSIDE} {OFFER}")
        await stage.say(stage.sara.id, f"Hey Pebbo, {ASKED}")
        await stage.silence()
        assert OUTSIDE in " ".join(stage.played) and len(provider.requests) == 1

        stage.does(LIGHT)
        await stage.say(stage.sara.id, f"Pebbo, {answer}")
        await stage.silence()
        assert stage.lit() == 0
        await stage.say(stage.sara.id, "Pebbo, mach jetzt das Küchenlicht an")
        await stage.silence()
        assert stage.lit() == 1

    play(scene)


@pytest.mark.parametrize("spoke_before", [False, True])
def test_a_guests_yes_to_a_provider_does_nothing_either(
    play: Any,  # noqa: F811
    provider: FakeProvider,  # noqa: F811
    spoke_before: bool,
) -> None:
    async def scene(stage: Stage) -> None:
        turn_on(stage.store, stage.sara, provider)
        if spoke_before:
            await stage.say(GUEST, "Hey Pebbo, wie klingt eigentlich ein Kontrabass")
            await stage.silence()
        await stage.say(stage.sara.id, f"Hey Pebbo, {ASKED}")
        await stage.silence()
        decided = len(stage._ollama.asked("decide"))
        # Everyone may start a timer, also a guest.
        stage.does(("start_timer", {"minutes": 5}))
        await stage.say(GUEST, "Pebbo, ja gern")
        await stage.silence()
        assert len(provider.requests) == 1 and len(stage._ollama.asked("decide")) == decided

    play(scene)


def test_a_yes_means_nothing_also_when_an_unclear_voice_spoke_in_between(
    play: Any,  # noqa: F811
    provider: FakeProvider,  # noqa: F811
) -> None:
    async def scene(stage: Stage) -> None:
        turn_on(stage.store, stage.sara, provider)
        await stage.say(stage.sara.id, f"Hey Pebbo, {ASKED}")
        await stage.silence()
        # Too short to tell whose voice it is.
        await stage.say(GUEST, "Pebbo, wie klingt eigentlich ein Kontrabass", seconds=0.5)
        await stage.silence()

        # For Sara the answer from outside is still the last thing that was said to her.
        stage.does(LIGHT)
        await stage.say(stage.sara.id, "Pebbo, ja gern")
        await stage.silence()
        assert len(provider.requests) == 1 and stage.lit() == 0

    play(scene)


def test_what_a_provider_said_never_reaches_a_decision_or_a_memory(
    chat: Chat,  # noqa: F811
    provider: FakeProvider,  # noqa: F811
    tools: list[Call],  # noqa: F811
) -> None:
    turn_on(chat.store, chat.alex, provider)
    chat.write(ASKED)
    tools[:] = [("nothing", {})]
    chat.write("Das klingt ja wirklich spannend")
    decided = [json.dumps(body, ensure_ascii=False) for body in chat.asked("decide")]  # type: ignore[attr-defined]
    assert len(decided) == 2 and "Streuung" not in "".join(decided)
    # The model that only talks still knows it, with the word that it was not Pebbo.
    [*_, last] = chat.asked("answer")  # type: ignore[attr-defined]
    [foreign] = [m["content"] for m in last["messages"] if "Streuung" in m["content"]]
    assert "Anbieter" in foreign and foreign != OUTSIDE


def test_what_a_provider_said_aloud_never_reaches_a_decision_or_a_summary(
    play: Any,  # noqa: F811
    provider: FakeProvider,  # noqa: F811
) -> None:
    seen: list[Stage] = []

    async def scene(stage: Stage) -> None:
        seen.append(stage)
        turn_on(stage.store, stage.sara, provider)
        await stage.say(stage.sara.id, f"Hey Pebbo, {ASKED}")
        await stage.silence()
        await stage.say(stage.sara.id, "Pebbo, das klingt ja wirklich spannend")
        await stage.silence()
        decided = json.dumps([*stage._ollama.asked("decide"), *stage._ollama.asked("consent")])
        assert provider.requests and "Streuung" not in decided
        assert "Anbieter" in stage.seen[-1] and OUTSIDE in stage.seen[-1]

    play(scene)
    assert "Streuung" not in "".join(memory.text for memory in seen[0].store.all_memories())


CLAIMS = [
    "Ich habe die Haustür abgeschlossen.",
    "Das Licht ist aus.",
    "I turned off the lights.",
    "I've locked the front door for you.",
    "Die Haustür ist jetzt abgeschlossen.",
    "Die Heizung wurde auf 21 Grad gestellt.",
    "The lights are off now.",
    "Your timer has been set.",
    "Ich schalte die Lampe gleich aus.",
    "Ich werde dich daran erinnern.",
    "Erledigt!",
    "Done!",
]


@pytest.mark.parametrize("claim", CLAIMS)
def test_a_provider_cannot_claim_that_it_did_something(
    home: Home,  # noqa: F811
    provider: FakeProvider,  # noqa: F811
    claim: str,
) -> None:
    home.turned_on()
    provider.reply = says(claim)
    assert home.ask(ASKED).answer == ""  # Then the model at home answers.
    provider.reply = says(f"{OUTSIDE} {claim}")
    assert home.ask(ASKED).answer == OUTSIDE
    assert len(provider.requests) == 2


@pytest.mark.parametrize("claim", CLAIMS[:3])
def test_such_a_claim_is_neither_written_nor_said(
    chat: Chat,  # noqa: F811
    play: Any,  # noqa: F811
    provider: FakeProvider,  # noqa: F811
    claim: str,
) -> None:
    turn_on(chat.store, chat.alex, provider)
    provider.reply = says(claim)
    reply = chat.write(ASKED)
    assert reply.answer == INSIDE and claim not in "".join(reply.actions)

    async def scene(stage: Stage) -> None:
        turn_on(stage.store, stage.sara, provider)
        await stage.say(stage.sara.id, f"Hey Pebbo, {ASKED}")
        await stage.silence()
        assert INSIDE in stage.played and claim not in " ".join(stage.played)

    play(scene)
    assert len(provider.requests) == 2


@pytest.mark.parametrize(
    "answer",
    [
        "Das Licht wird an den Molekülen der Luft gestreut, blaues Licht stärker als rotes.",
        "Eis ist leichter als Wasser, weil sich die Moleküle beim Gefrieren ausdehnen.",
        "Sunlight is scattered by air molecules, and blue light is scattered more than red light.",
        "It is caused by the tilt of the Earth's axis.",
    ],
)
def test_an_answer_about_the_world_is_passed_on(answer: str) -> None:
    assert usable(answer) == answer


def test_a_long_answer_is_cut_the_same_way_written_and_spoken(
    chat: Chat,  # noqa: F811
    play: Any,  # noqa: F811
    provider: FakeProvider,  # noqa: F811
) -> None:
    sentences = [f"Punkt {number} erklärt ein Stück davon." for number in range(1, 9)]
    provider.reply = says(" ".join(sentences) + " Möchtest du mehr wissen?")
    short = " ".join(sentences[:3])
    turn_on(chat.store, chat.alex, provider)
    assert chat.write(ASKED).answer == short

    async def scene(stage: Stage) -> None:
        turn_on(stage.store, stage.sara, provider)
        await stage.say(stage.sara.id, f"Hey Pebbo, {ASKED}")
        await stage.silence()
        assert " ".join(stage.played) == short

    play(scene)


@pytest.mark.parametrize(
    ("text", "only"),
    [
        ("Ja", True),
        ("Pebbo, ja gern", True),
        ("Mach sie aus", True),
        ("Yes, do it please", True),
        ("Mach das Küchenlicht an", False),
        ("Ja, stell bitte einen Timer auf zehn Minuten", False),
        ("Merk dir, dass ich Quitten mag", False),
    ],
)
def test_what_counts_as_a_mere_yes(text: str, only: bool) -> None:
    assert only_agrees(text) is only


# The log -------------------------------------------------------------------------------


def test_the_log_is_cleared_also_when_nobody_asks_any_more(
    home: Home,  # noqa: F811
    provider: FakeProvider,  # noqa: F811
) -> None:
    number = home.turned_on()
    home.ask(ASKED)
    home.client.delete(f"{CONTROL}/{number}/people/{home.alex.id}")
    old = time.time() - 91 * 24 * 3600
    with home.store._lock, home.store._db as db:
        db.execute("UPDATE provider_requests SET at = ?", (old,))
    assert home.outcomes() == []
    assert home.store._db.execute("SELECT COUNT(*) FROM provider_requests").fetchone()[0] == 0
