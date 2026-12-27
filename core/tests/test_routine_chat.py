"""Teaching and confirming routines in the phone chat: from the first sentence to the simulated run.

The tests write through the phone API to the real chat, action agent, second look and structurer. Only
the model is a scripted stand-in on 127.0.0.1, and the home is simulated.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import pytest
from clients import local_client
from fake_ollama import Call, FakeOllama, Kind, fake_ollama, tool_calls, verdict, words
from number_reuse import give_numbers_again
from routine_probe import TURN_OFF, TURN_ON, SimulatedHome

from pebbo import app, clock, phones
from pebbo.app import create_app
from pebbo.approvals.service import Approvals
from pebbo.chat import (
    NOT_POSSIBLE,
    NOTHING_DONE,
    ONLY_THE_ROUTINE,
    ROLE_CHANGED,
    TRY_AGAIN,
    ChatModel,
    NotPaired,
    TextChat,
)
from pebbo.routines.engine import CHANGED, DRAFT_SECONDS, NOT_APPROVED, Firing, RoutineScheduler
from pebbo.routines.storage import Routine, RoutineBook, routine_book
from pebbo.routines.structure import NOT_REACHED, SEVERAL, llm_structurer
from pebbo.routines.talk import OPEN_SECONDS, RoutineTalk
from pebbo.routines.tools import (
    ANSWER_NOT_CHECKED,
    APPROVE_QUESTION,
    NEEDS_OWNER,
    NEEDS_YOU,
    NO_STATES,
    NOT_CHANGED,
    NOT_CLEAR,
    NOT_UNDERSTOOD,
    NOTHING_OPEN,
    SAVE_QUESTION,
    matching,
    one_step,
    routine_text,
)
from pebbo.store import Person, Store
from pebbo.tools import builtin_tools
from pebbo.tools.mcp import NO_DEVICES
from pebbo.tools.registry import NOT_CHECKED, NOT_WANTED, Tool, ToolContext, ToolResult

TEACH: Call = ("teach_routine", {"text": "Jeden Morgen um halb sieben das Küchenlicht an"})
YES: Call = ("confirm_routine", {})
# The tools of a core without voice, before the tests put a simulated home in their place.
REGISTRY = app._registry


def light(at: str = "06:30", device: str = "Küchenlicht", **more: Any) -> dict[str, Any]:
    """A routine as the structurer's model fills it in."""
    action = {"type": "tool", "tool": TURN_ON, "arguments": {"name": device}, "spoken": "Licht anmachen"}
    return {"name": "Morgenlicht", "trigger": {"type": "time", "at": at}, "actions": [action], **more}


def unlocking(**arguments: Any) -> dict[str, Any]:
    """A routine that unlocks the front door, by its name or with everything in a room."""
    action = {"type": "tool", "tool": TURN_OFF, "arguments": arguments or {"name": "Haustür"}}
    return light("16:00", name="Haustür auf", actions=[action])


@dataclass
class Script:
    """What the model answers to the next message. An exception makes that request fail."""

    decide: Any = field(default_factory=lambda: tool_calls(("nothing", {})))
    consent: Any = field(default_factory=lambda: verdict("anderes"))
    structure: Any = field(default_factory=lambda: words("Das ist aber eine schöne Routine."))
    answer: Any = field(default_factory=lambda: words("[neutral] Schauen wir mal."))


class Home:
    """A core with a simulated home and a scripted model, used through the phone API."""

    def __init__(self, store: Store, ollama: FakeOllama, monkeypatch: pytest.MonkeyPatch) -> None:
        self.store, self.ollama, self.script = store, ollama, Script()
        ollama.brain = self._think
        model = ChatModel(f"{ollama.url}/v1", "test", "test")
        self.registry = builtin_tools(llm_structurer(lambda: (model.base_url, model.model)))
        self.devices = SimulatedHome()
        self.devices.register(self.registry)
        monkeypatch.setattr("pebbo.app._registry", lambda: self.registry)
        core = create_app(store=store, chat=TextChat(store, lambda: model, self.registry))
        # The simulated home is not an MCP server, so it tells the approvals about its devices itself.
        self.approvals: Approvals = core.state.approvals
        self.approvals.add_source(self.devices)
        self.client = local_client(core)
        self.spoken: list[str] = []
        self.scheduler = RoutineScheduler(store, self.registry, self._speak)
        self.book: RoutineBook = routine_book(store)

    async def _speak(self, text: str, _allowed: Callable[[], bool]) -> bool:
        self.spoken.append(text)
        return True

    def _think(self, kind: Kind, _body: dict[str, Any]) -> dict[str, Any]:
        value = getattr(self.script, kind)
        if isinstance(value, Exception):
            raise value
        assert isinstance(value, dict)
        return value

    @property
    def switched(self) -> list[tuple[str, str]]:
        return self.devices.switched

    def statuses(self) -> list[str]:
        return [routine.status for routine in self.book.routines()]

    def only(self) -> Routine:
        [routine] = self.book.routines()
        return routine

    def approve(self) -> Any:
        """The owner approves the only routine in the control centre, as it is listed there."""
        [shown] = self.client.get("/api/control/routines").json()
        decision = {"status": "active", "version": shown["version"], "approve": shown["approval_missing"]}
        return self.client.post(f"/api/control/routines/{shown['id']}/status", json=decision)

    def phone(self, person: Person) -> Phone:
        pairing = self.client.post("/api/control/phones/pairings", json={"person_id": person.id}).json()
        paired = self.client.post("/api/app/pair", json={"code": pairing["code"], "name": "Testhandy"}).json()
        return Phone(self, paired["phone"]["id"], paired["token"])

    def at(self, moment: str, day: int = 1) -> None:
        """Let a simulated moment pass."""
        hour, minute = clock.parse_clock_time(moment)
        today = clock.now().replace(hour=hour, minute=minute, second=0, microsecond=0)
        asyncio.run(self._pass(today + timedelta(days=day)))

    async def _pass(self, moment: datetime) -> None:
        await self.scheduler.tick(moment - timedelta(minutes=1))
        await self.scheduler.tick(moment)


@dataclass
class Phone:
    home: Home
    id: int
    token: str

    @property
    def pairing(self) -> str:
        """What the chat knows the phone's pairing by."""
        return phones.token_hash(self.token)

    def says(
        self,
        text: str,
        *calls: Call,
        consent: Any = "zustimmung",
        routine: dict[str, Any] | None = None,
        **script: Any,
    ) -> str:
        """Write a message for which the agent picks ``calls``. Returns the whole reply."""
        self.home.script = Script(**script)
        if calls:
            self.home.script.decide = tool_calls(*calls)
        self.home.script.consent = verdict(consent) if isinstance(consent, str) else consent
        if routine is not None:
            self.home.script.structure = tool_calls(("teach_routine", routine))
        reply = self.home.client.post(
            "/api/app/chat", json={"text": text}, headers={"Authorization": f"Bearer {self.token}"}
        )
        assert reply.status_code == 200, reply.text
        body = reply.json()
        return " ".join(filter(None, [body["answer"], *body["actions"]]))


@pytest.fixture
def store() -> Iterator[Store]:
    store = Store(":memory:")
    yield store
    store.close()


@pytest.fixture
def home(store: Store, monkeypatch: pytest.MonkeyPatch) -> Iterator[Home]:
    monkeypatch.setenv("PEBBO_HOST", "0.0.0.0")  # noqa: S104 - only read, nothing binds
    monkeypatch.setattr(phones, "local_addresses", lambda: ["192.168.1.20"])
    with fake_ollama(lambda _kind, _body: {}) as ollama:
        yield Home(store, ollama, monkeypatch)


@pytest.fixture
def sara(store: Store) -> Person:
    return store.add_person("Sara", "owner")


@pytest.fixture
def mia(store: Store) -> Person:
    return store.add_person("Mia", "child")


def demote(store: Store, person: Person, role: str = "adult") -> None:
    db, lock = store.extension("")
    with lock, db:
        db.execute("UPDATE people SET role = ? WHERE id = ?", (role, person.id))


def test_a_routine_from_the_first_sentence_to_its_end(
    home: Home, sara: Person, monkeypatch: pytest.MonkeyPatch
) -> None:
    phone = home.phone(sara)

    said = phone.says("Mach jeden Morgen um halb sieben das Küchenlicht an", TEACH, routine=light())
    assert said == (
        "Ich habe verstanden: Jeden Tag um 06:30 werde ich Küchenlicht einschalten. " + SAVE_QUESTION
    )
    assert home.statuses() == ["draft"] and not home.switched
    home.at("06:30")
    assert not home.switched, "a draft never runs"

    said = phone.says("Lieber erst um Viertel vor", TEACH, routine=light("06:45"))
    assert "Jeden Tag um 06:45" in said and said.endswith(SAVE_QUESTION)
    asked = home.ollama.asked("structure")[-1]["messages"][0]["content"]
    assert "Gerade offen ist dieser Entwurf" in asked and "06:30" in asked
    assert home.only().trigger["at"] == "06:45", "the new version replaced the draft"

    assert phone.says("Ja, genau so", YES) == "Gespeichert: «Morgenlicht» gilt ab jetzt."
    checked = home.ollama.asked("consent")[-1]["messages"][-1]["content"]
    assert "Ja, genau so" in checked and "Jeden Tag um 06:45 werde ich Küchenlicht einschalten." in checked
    assert home.statuses() == ["active"] and not home.switched

    noon = clock.now().replace(hour=12)
    with monkeypatch.context() as patch:
        patch.setattr(clock, "now", lambda: noon)
        said = phone.says("Probier sie jetzt aus", ("test_routine", {}))
    assert said == (
        "Wenn «Morgenlicht» jetzt liefe, würde ich Küchenlicht einschalten. "
        "Der nächste Termin ist morgen um 06:45."
    )
    assert not home.switched, "a dry run switches nothing"

    home.at("06:44")
    assert not home.switched
    home.at("06:45")
    assert home.switched == [("Küchenlicht", "on")]

    said = phone.says("Pausier sie bitte", ("pause_routine", {"name": ""}), consent="bitte")
    assert said == "«Morgenlicht» ist pausiert."
    home.at("06:45", day=2)
    assert len(home.switched) == 1, "a paused routine does not run"

    said = phone.says("Lass sie wieder laufen", ("pause_routine", {"name": "", "resume": True}))
    assert said == "«Morgenlicht» läuft wieder."
    home.at("06:45", day=3)
    assert len(home.switched) == 2

    said = phone.says("Lösch sie", ("discard_routine", {"name": "Morgenlicht"}), consent="bitte")
    assert said.endswith("Soll ich «Morgenlicht» wirklich löschen?") and home.statuses() == ["active"]
    assert phone.says("Ja, weg damit", YES) == "Routine gelöscht: «Morgenlicht»."
    home.at("06:45", day=4)
    assert home.statuses() == [] and len(home.switched) == 2


def test_no_to_a_draft_saves_nothing(home: Home, sara: Person) -> None:
    phone = home.phone(sara)
    phone.says("Mach morgens Licht", TEACH, routine=light())
    assert phone.says("Nein, doch nicht", ("discard_routine", {})) == "Okay, die Routine speichere ich nicht."
    assert home.statuses() == []
    assert phone.says("Ja", YES) == NOTHING_OPEN
    home.at("06:30")
    assert not home.switched


def test_no_to_deleting_keeps_the_routine(home: Home, sara: Person) -> None:
    phone = home.phone(sara)
    phone.says("Mach morgens Licht", TEACH, routine=light())
    phone.says("Ja", YES)
    phone.says("Lösch sie", ("discard_routine", {}))
    # "Nein, doch nicht" fits discard_routine as well, so the second look decides.
    said = phone.says("Nein, doch nicht", ("discard_routine", {}), consent="ablehnung")
    assert said == "Okay, «Morgenlicht» bleibt." and home.statuses() == ["active"]
    assert phone.says("Ja", YES) == NOTHING_OPEN


@pytest.mark.parametrize(
    ("consent", "note"),
    [
        ("frage", ""),
        ("anderes", NOT_WANTED),
        ("ablehnung", NOT_WANTED),
        # Both answers of the second look have to agree.
        (verdict("bitte", wanted=False), NOT_WANTED),
        # Whatever is wrong with the second look, nothing is switched. That is no doubt about the person.
        (words("Ja, klar!"), NOT_CHECKED),
        (words("[]"), NOT_CHECKED),
        (words('{"meaning": "ja", "wanted": true}'), NOT_CHECKED),
        (words(""), NOT_CHECKED),
        (RuntimeError("synthetic failure"), NOT_CHECKED),
    ],
)
def test_a_question_never_switches_a_device(home: Home, sara: Person, consent: Any, note: str) -> None:
    phone = home.phone(sara)
    said = phone.says(
        "Brennt das Küchenlicht noch?",
        (TURN_ON, {"name": "Küchenlicht"}),
        consent=consent,
        answer=words("[curious] Nein. Ich habe das Küchenlicht eingeschaltet."),
    )
    assert not home.switched
    assert said == " ".join(filter(None, ["Nein.", note])), "no invented success"


def test_a_request_switches_a_device_after_the_second_look(home: Home, sara: Person) -> None:
    phone = home.phone(sara)
    said = phone.says("Mach die Stehlampe aus", (TURN_OFF, {"name": "Stehlampe"}), consent="bitte")
    assert home.switched == [("Stehlampe", "off")] and said.endswith("Erledigt.")
    checked = home.ollama.asked("consent")[-1]["messages"][-1]["content"]
    assert checked.endswith("Pebbo will jetzt: Stehlampe ausschalten")


def test_a_question_about_the_draft_neither_saves_nor_switches(home: Home, sara: Person) -> None:
    phone = home.phone(sara)
    phone.says("Mach morgens Licht", TEACH, routine=light())
    said = phone.says(
        "Gilt das auch am Sonntag?", YES, consent="frage", answer=words("[neutral] Ja, täglich.")
    )
    assert said == "Ja, täglich. Die Routine «Morgenlicht» ist noch nicht gespeichert."
    assert home.statuses() == ["draft"] and not home.switched


def test_a_yes_counts_only_where_and_from_whom_pebbo_asked(home: Home, sara: Person, mia: Person) -> None:
    phone, tablet, mias = home.phone(sara), home.phone(sara), home.phone(mia)
    phone.says("Mach morgens Licht", TEACH, routine=light())

    for other in (tablet, mias):
        assert other.says("Ja, speichern", YES) == NOTHING_OPEN
        assert (
            other.says("Welche Routinen habe ich?", ("list_routines", {})) == "Du hast noch keine Routinen."
        )
        other.says("Weg damit", ("discard_routine", {"name": "Morgenlicht"}))
        other.says("Weg damit", ("discard_routine", {}))
    assert home.statuses() == ["draft"]

    # Teaching on another phone leaves this draft alone, and each yes means its own.
    tablet.says("Mach abends Licht", TEACH, routine=light("19:00", name="Abendlicht"))
    mias.says("Mach mittags Licht", TEACH, routine=light("12:00", name="Mittagslicht"))
    assert home.statuses() == ["draft"] * 3
    assert phone.says("Ja", YES) == "Gespeichert: «Morgenlicht» gilt ab jetzt."
    assert mias.says("Ja", YES) == "Gespeichert: «Mittagslicht» gilt ab jetzt."
    saved = {r.name: (r.status, r.person_id) for r in home.book.routines()}
    assert saved == {
        "Morgenlicht": ("active", sara.id),
        "Mittagslicht": ("active", mia.id),
        "Abendlicht": ("draft", sara.id),
    }

    # The owner may manage everyone's routines, a child only their own.
    said = mias.says("Pausier das Morgenlicht", ("pause_routine", {"name": "Morgenlicht"}), consent="bitte")
    assert "Morgenlicht" not in said and home.book.routines(sara.id)[0].status != "paused"
    said = phone.says(
        "Pausier das Mittagslicht", ("pause_routine", {"name": "Mittagslicht"}), consent="bitte"
    )
    assert said == "«Mittagslicht» von Mia ist pausiert."


def test_a_yes_that_comes_too_late_saves_nothing(
    home: Home, sara: Person, monkeypatch: pytest.MonkeyPatch
) -> None:
    phone = home.phone(sara)
    phone.says("Mach morgens Licht", TEACH, routine=light())
    monkeypatch.setattr("pebbo.routines.talk.OPEN_SECONDS", -1)
    assert phone.says("Ja", YES) == NOTHING_OPEN
    assert home.statuses() == ["draft"] and OPEN_SECONDS < DRAFT_SECONDS

    # The forgotten draft itself is removed later.
    home.at("05:00")
    assert home.statuses() == ["draft"]
    monkeypatch.setattr("pebbo.routines.engine.DRAFT_SECONDS", -1)
    home.at("05:00")
    assert home.statuses() == []


def test_a_yes_after_other_talk_reads_the_routine_again(home: Home, sara: Person) -> None:
    phone = home.phone(sara)
    phone.says("Mach morgens Licht", TEACH, routine=light())
    said = phone.says("Magst du Regen?", answer=words("[happy] Sehr! Soll ich dir ein Regenlied summen?"))
    assert said.endswith("Die Routine «Morgenlicht» ist noch nicht gespeichert.")

    said = phone.says("Ja", YES)
    assert said.startswith("Zur Sicherheit noch einmal: Jeden Tag um 06:30") and said.endswith(SAVE_QUESTION)
    assert home.statuses() == ["draft"]
    assert phone.says("Ja", YES) == "Gespeichert: «Morgenlicht» gilt ab jetzt."


def test_a_yes_with_a_change_is_a_change(home: Home, sara: Person) -> None:
    phone = home.phone(sara)
    phone.says("Mach morgens Licht", TEACH, routine=light())
    said = phone.says("Ja, aber erst um acht", YES, consent="aenderung", routine=light("08:00"))
    assert "Jeden Tag um 08:00" in said and said.endswith(SAVE_QUESTION)
    assert home.statuses() == ["draft"] and home.only().trigger["at"] == "08:00"
    # The agent may also see the yes and the change as two tools. The change wins.
    said = phone.says("Ja, aber lieber um neun", YES, TEACH, routine=light("09:00"))
    assert "Jeden Tag um 09:00" in said and home.statuses() == ["draft"]


def test_an_unclear_answer_is_asked_again(home: Home, sara: Person) -> None:
    phone = home.phone(sara)
    phone.says("Mach morgens Licht", TEACH, routine=light())
    said = phone.says("Naja", YES, consent="anderes")
    assert said.startswith(NOT_CLEAR) and said.endswith(SAVE_QUESTION)
    assert home.statuses() == ["draft"]


def test_a_second_look_that_failed_is_not_an_unclear_answer(
    home: Home, sara: Person, monkeypatch: pytest.MonkeyPatch
) -> None:
    phone = home.phone(sara)
    phone.says("Mach morgens Licht", TEACH, routine=light())
    again = f"{ANSWER_NOT_CHECKED} Jeden Tag um 06:30 werde ich Küchenlicht einschalten. {SAVE_QUESTION}"
    for broken in (RuntimeError("synthetic failure"), words("Ja, klar!")):
        assert phone.says("Ja", YES, consent=broken) == again and home.statuses() == ["draft"]
    with monkeypatch.context() as patch:
        # A model that answers yes, but too late.
        patch.setattr("pebbo.voice.assistant._CONSENT_TIMEOUT_SECONDS", 0.05)
        think = home.ollama.brain

        def slowly(kind: Kind, body: dict[str, Any]) -> dict[str, Any]:
            if kind == "consent":
                time.sleep(0.3)
            return think(kind, body)

        home.ollama.brain = slowly
        assert phone.says("Ja", YES) == again and home.statuses() == ["draft"]
        home.ollama.brain = think
    phone.says("Ja", YES)
    pause: Call = ("pause_routine", {"name": "Morgenlicht"})
    said = phone.says("Pausier das Morgenlicht", pause, consent=RuntimeError("synthetic failure"))
    assert said == NOT_CHECKED and home.statuses() == ["active"]


def test_teaching_a_routine_does_nothing_else(home: Home, sara: Person) -> None:
    phone = home.phone(sara)
    said = phone.says(
        "Mach jeden Morgen das Küchenlicht an",
        (TURN_ON, {"name": "Küchenlicht"}),
        TEACH,
        consent="bitte",
        routine=light(),
    )
    assert not home.switched and home.statuses() == ["draft"]
    assert SAVE_QUESTION in said and said.endswith(ONLY_THE_ROUTINE)


def test_the_read_back_says_what_the_routine_really_does(home: Home, sara: Person) -> None:
    phone = home.phone(sara)
    # The model describes one device and calls another, and invents a limit nobody asked for.
    wrong = light(device="Stehlampe", cooldown_minutes=120)
    wrong["actions"][0]["spoken"] = "Küchenlicht einschalten"
    said = phone.says("Mach morgens das Küchenlicht an", TEACH, routine=wrong)
    assert "werde ich Stehlampe einschalten." in said and "Küchenlicht" not in said
    assert "Zwischen zwei Läufen vergehen mindestens 120 Minuten." in said


def test_devices_and_states_pebbo_does_not_know_are_refused(home: Home, sara: Person) -> None:
    phone = home.phone(sara)
    said = phone.says("Mach morgens das Dachlicht an", TEACH, routine=light(device="Dachlicht"))
    assert said == "Das Gerät «Dachlicht» finde ich im Haus nicht."
    waits = light() | {"trigger": {"type": "device", "entity": "Stehlampe", "to": "on"}}
    assert phone.says("Wenn die Stehlampe angeht, mach Licht", TEACH, routine=waits) == NO_STATES
    assert home.statuses() == []


def test_without_a_device_list_no_device_routine_is_taught(home: Home, sara: Person) -> None:
    phone = home.phone(sara)
    home.devices.devices.clear()
    assert phone.says("Mach morgens das Küchenlicht an", TEACH, routine=light()) == NO_DEVICES
    assert home.statuses() == [] and phone.says("Ja", YES) == NOTHING_OPEN


def test_switching_a_room_off_says_that_it_unlocks_the_door(home: Home, sara: Person) -> None:
    phone = home.phone(sara)
    said = phone.says("Mach um vier im Flur alles aus", TEACH, routine=unlocking(area="Flur"))
    effect = "werde ich alles im Bereich Flur ausschalten (auch Haustür aufschliessen)."
    assert effect in said and said.endswith(APPROVE_QUESTION)
    assert phone.says("Ja, gib sie frei", YES) == "Gespeichert und freigegeben: «Haustür auf» gilt ab jetzt."
    checked = home.ollama.asked("consent")[-1]["messages"][-1]["content"]
    assert effect in checked and "als Besitzer freigeben" in checked
    assert home.only().approved_by == sara.id
    home.at("16:00")
    assert home.switched == [("Flurlicht", "off"), ("Haustür", "unlocked")]

    # The same for a request to do it now.
    phone.says("Mach den Flur aus", (TURN_OFF, {"area": "Flur"}), consent="frage")
    checked = home.ollama.asked("consent")[-1]["messages"][-1]["content"]
    assert checked.endswith("alles im Bereich Flur ausschalten (auch Haustür aufschliessen)")
    assert len(home.switched) == 2


@pytest.mark.parametrize(
    "no",
    [
        "Nein, danke",
        "Ja, aber jetzt nicht",
        "Lieber nicht, Pebbo",
        "No, thanks",
        "I don't think so",
        "Ich glaube nicht",
        "Maybe",
        "Vielleicht",
        "Ja, vielleicht",
        "Yes, maybe",
        "Are you sure?",
        "Bist du sicher?",
        "Hmm",
        "Ähm",
        "No, I don't",
        "Nein, will ich nicht",
        "No, I changed my mind",
        "Nein, ich habe es mir anders überlegt",
        "I've changed my mind",
        "Ich hab's mir anders überlegt",
    ],
)
def test_a_no_starts_nothing_even_if_the_wrong_tool_is_chosen(home: Home, sara: Person, no: str) -> None:
    """Both looks of the model take it for a yes."""
    phone = home.phone(sara)
    phone.says(no, ("set_reminder", {"text": "Blumen giessen", "in_minutes": 75}))
    phone.says(no, ("remember", {"text": "Mag Blumen", "explicit": True}))
    phone.says(no, (TURN_ON, {"name": "Küchenlicht"}))
    assert home.store.reminders() == [] and home.store.memories(sara.id) == [] and home.switched == []


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ("Yes, um, please", True),
        ("Ja, ähm, bitte", True),
        ("Sure, please do", True),
        ("Klar, mach das", True),
        ("Please do", True),
        ("Um acht bitte", True),
        ("Lieber morgen", True),
        ("Tomorrow instead", True),
        ("Erzähl mir einen Witz", False),
        ("Tell me a joke", False),
        ("Mach das Licht an", False),
        ("Turn on the light", False),
        ("Um sieben", True),
        ("At seven", True),
        ("At eight please", True),
        ("Das wäre super", True),
        ("That would be great", True),
        ("Das wäre super, aber nein", False),
        ("That would be great, but no", False),
        ("Mach das bitte", True),
        ("Remind me?", False),
        ("Erinnere mich?", False),
        ("Remind me, but wait", False),
        ("Erinnere mich, aber warte", False),
        ("No, I changed my mind", False),
        ("Nein, ich habe es mir anders überlegt", False),
        ("No, I don't", False),
        ("Nein, will ich nicht", False),
        ("I disagree", False),
        ("Ich lehne ab", False),
        ("Interesting", False),
        ("Interessant", False),
        ("Remind me at noon instead", True),
        ("Set a reminder for noon instead", True),
        ("Stell eine Erinnerung für zwölf Uhr", True),
        ("Add a reminder for tomorrow", True),
        ("Leg eine Erinnerung für morgen an", True),
        ("Make a reminder for Friday", True),
        ("Mach eine Erinnerung für Freitag", True),
        ("Let me know at seven", True),
        ("Sag mir um sieben Bescheid", True),
        ("Erinnere mich lieber mittags", True),
    ],
)
def test_a_reminder_offer_needs_a_yes_or_a_request(
    home: Home, sara: Person, answer: str, expected: bool
) -> None:
    phone = home.phone(sara)
    phone.says("Meine Blumen!", answer=words("[curious] Soll ich dich ans Giessen erinnern?"))
    phone.says(answer, ("set_reminder", {"text": "Blumen giessen", "in_minutes": 75}))
    assert bool(home.store.reminders()) is expected


@pytest.mark.parametrize(
    ("offer", "reply"),
    [
        ("Shall I let you know at seven?", "Thanks, I'll pass"),
        ("Shall I let you know at seven?", "What time?"),
        ("Soll ich dir um sieben Bescheid geben?", "Wann?"),
        ("Soll ich dir um sieben Bescheid geben?", "Danke, ich verzichte"),
        ("Shall I tell you at seven?", "Interesting"),
        ("Soll ich mich um sieben melden?", "Interessant"),
        ("Shall I wake you at seven?", "Thanks"),
        ("Soll ich dich um sieben wecken?", "Danke"),
    ],
)
def test_a_reworded_offer_still_needs_consent(home: Home, sara: Person, offer: str, reply: str) -> None:
    phone = home.phone(sara)
    phone.says("Meine Blumen!", answer=words(offer))
    phone.says(reply, ("set_reminder", {"text": "Blumen giessen", "in_minutes": 75}))
    assert home.store.reminders() == []


@pytest.mark.parametrize("yes", ["That's needed", "That's necessary", "Das ist nötig", "Das ist notwendig"])
def test_an_affirmative_answer_allows_the_reminder(home: Home, sara: Person, yes: str) -> None:
    home.phone(sara).says(yes, ("set_reminder", {"text": "Water the plants", "in_minutes": 75}))
    assert [item.text for item in home.store.reminders()] == ["Water the plants"]


@pytest.mark.parametrize(
    ("answer", "consent"),
    [
        # Even if both looks of the model take it for a yes, a question approves nothing.
        ("Ja?", "zustimmung"),
        ("I disagree", "zustimmung"),
        ("Ich lehne ab", "zustimmung"),
        ("I'm unsure", "zustimmung"),
        ("Ich bin unsicher", "zustimmung"),
        ("Interesting", "zustimmung"),
        ("Interessant", "zustimmung"),
        ("Yes, I'm unsure", "zustimmung"),
        ("Okay, I decline", "zustimmung"),
        ("Yes, as long as I'm home", "zustimmung"),
        ("Ja, solange ich zu Hause bin", "zustimmung"),
        ("Okay, let me think", "zustimmung"),
        ("Ja, ich überlege es mir", "zustimmung"),
        ("Yes, that's wrong", "zustimmung"),
        ("Ja, das ist falsch", "zustimmung"),
        ("Yes, provided I am home", "zustimmung"),
        ("Ja, sofern ich da bin", "zustimmung"),
        ("Okay, ich lehne ab", "zustimmung"),
        ("Sure, I refuse", "zustimmung"),
        ("Ja, ich verzichte", "zustimmung"),
        ("Okay, I reject that", "zustimmung"),
        ("Ja, ich passe", "zustimmung"),
        ("Sure, I'll pass", "zustimmung"),
        ("Klar, lass es", "zustimmung"),
        ("Ja, ich bin unsicher", "zustimmung"),
        ("Yes, delete it", "zustimmung"),
        ("Ja, lösch sie", "zustimmung"),
        ("Ja, und was heisst das?", "zustimmung"),
        ("Ich will das nicht mehr", "zustimmung"),
        ("I don't want it anymore", "zustimmung"),
        ("Yes, I don't need it any more", "zustimmung"),
        ("Ja, ich brauche sie nicht mehr", "zustimmung"),
        ("Ja, vielleicht später", "anderes"),
        # Nor does a yes with a no or a condition in it.
        ("Ja, vielleicht später", "zustimmung"),
        ("Ja, aber nicht am Sonntag", "zustimmung"),
        ("Ja, ausser es regnet", "zustimmung"),
        ("Yeah no", "zustimmung"),
        ("Sure, but not now", "zustimmung"),
        ("Ja, gern", RuntimeError("synthetic failure")),
    ],
)
def test_only_a_yes_without_doubt_approves(home: Home, sara: Person, answer: str, consent: Any) -> None:
    phone = home.phone(sara)
    phone.says("Schliess um vier die Haustür auf", TEACH, routine=unlocking())
    said = phone.says(answer, YES, consent=consent)
    assert said.startswith(ANSWER_NOT_CHECKED if isinstance(consent, Exception) else NOT_CLEAR)
    assert "Jeden Tag um 16:00 werde ich Haustür aufschliessen." in said and said.endswith(APPROVE_QUESTION)
    assert home.statuses() == ["draft"] and not home.only().waiting_for_owner
    home.at("16:00")
    assert not home.switched

    said = phone.says("Probier sie aus", ("test_routine", {}))
    assert "Noch ist sie nicht gespeichert. Jeden Tag um 16:00 werde ich Haustür aufschliessen." in said
    assert said.endswith(APPROVE_QUESTION)
    assert phone.says("Ja, genau so", YES).startswith("Gespeichert und freigegeben:")
    assert home.statuses() == ["active"] and home.only().approved_by == sara.id


@pytest.mark.parametrize(
    ("question", "yes", "delete"),
    [
        ("Are you sure?", "Yes", "Yes, delete it"),
        ("Bist du sicher?", "Ja", "Ja, lösch sie, ich brauche sie nicht mehr"),
        ("Are you sure", "Yes, please", "Yes, delete it, I don't need it anymore"),
        ("Bist du sicher", "Ja, bitte", "Ja, weg damit"),
        ("Really?", "Yes, um, please", "Yes, cancel it"),
        ("Wirklich?", "Ja, genau so um sieben Uhr", "Ja, abbrechen"),
        ("Really?", "Go ahead", "Cancel it"),
        ("Cancel", "Yes", "Cancel the routine"),
        ("Abbrechen", "Ja", "Ja, brich sie ab"),
        ("Wirklich?", "Mach das", "Lösch sie"),
    ],
)
def test_a_question_neither_saves_nor_deletes_a_routine(
    home: Home, sara: Person, question: str, yes: str, delete: str
) -> None:
    phone = home.phone(sara)
    phone.says("Mach um sieben Licht", TEACH, routine=light("07:00"))
    assert phone.says(question, YES, consent="zustimmung").endswith(SAVE_QUESTION)
    assert home.statuses() == ["draft"]
    phone.says(yes, YES)
    assert home.statuses() == ["active"]
    phone.says("Lösch sie", ("discard_routine", {}))
    assert phone.says(question, YES, consent="zustimmung").endswith("wirklich löschen?")
    assert home.statuses() == ["active"]
    phone.says(delete, YES)
    assert home.statuses() == []


def test_only_the_time_it_starts_at_confirms_a_routine(home: Home, sara: Person) -> None:
    phone = home.phone(sara)
    window = {"type": "time_window", "from": "06:00", "to": "09:00"}
    assert "06:00" in phone.says("Mach Licht", TEACH, routine=light("07:30", conditions=[window]))
    assert phone.says("Ja, um sechs", YES).endswith(SAVE_QUESTION)
    assert home.statuses() == ["draft"]
    phone.says("Ja, um halb acht", YES)
    assert home.statuses() == ["active"]


@pytest.mark.parametrize("text", ["Vielleicht", "Maybe", "Bist du sicher?", "Are you sure?"])
def test_a_mistaken_discard_keeps_a_draft_open(home: Home, sara: Person, text: str) -> None:
    phone = home.phone(sara)
    phone.says("Mach morgens Licht", TEACH, routine=light())
    said = phone.says(text, ("discard_routine", {}), consent="zustimmung")
    assert said.endswith(SAVE_QUESTION) and home.statuses() == ["draft"]
    phone.says("Ja", YES)
    assert home.statuses() == ["active"]


@pytest.mark.parametrize(
    ("question", "time"),
    [
        ("Wann soll ich dich erinnern?", "Um sieben"),
        ("When shall I remind you?", "At seven"),
        ("Wann soll ich dich erinnern?", "Lieber morgen"),
        ("When shall I remind you?", "Tomorrow instead"),
        ("Woran soll ich dich erinnern?", "Milch kaufen"),
        ("What should I remind you of?", "Buy milk"),
    ],
)
def test_the_time_answers_the_question(home: Home, sara: Person, question: str, time: str) -> None:
    phone = home.phone(sara)
    phone.says("Meine Blumen!", answer=words(question))
    phone.says(time, ("set_reminder", {"text": "Blumen giessen", "in_minutes": 75}))
    assert len(home.store.reminders()) == 1


def test_a_yes_approves_nothing_pebbo_can_no_longer_check(home: Home, sara: Person) -> None:
    phone = home.phone(sara)
    said = phone.says("Schliess um vier die Haustür auf", TEACH, routine=unlocking())
    assert said.endswith(APPROVE_QUESTION)

    # The device list is gone when Pebbo asks again. The words stay the same, but what they
    # reach cannot be checked, so the yes saves the routine without approving it.
    home.devices.devices.clear()
    said = phone.says("Probier sie aus", ("test_routine", {}))
    assert said.endswith(f"{NEEDS_YOU} {SAVE_QUESTION}")
    phone.says("Ja, genau so", YES)
    assert home.only().approved_by is None
    home.at("16:00")
    assert not home.switched


def test_a_yes_approves_only_what_pebbo_said_it_would(
    home: Home, store: Store, sara: Person, mia: Person
) -> None:
    # Mia becomes the owner between the question and the yes, but was not asked for an approval.
    mias = home.phone(mia)
    assert NEEDS_OWNER in mias.says("Schliess um vier die Haustür auf", TEACH, routine=unlocking())
    demote(store, sara)
    demote(store, mia, "owner")
    said = mias.says("Ja", YES)
    assert said == "Danke! «Haustür auf» gilt, sobald du sie im Kontrollzentrum freigibst."
    assert home.only().waiting_for_owner and home.only().approved_by is None


def test_a_tool_pebbo_cannot_describe_is_not_approved_in_the_chat(home: Home, sara: Person) -> None:
    async def run(_context: ToolContext, _arguments: dict[str, Any]) -> ToolResult:
        raise AssertionError("never runs in this test")

    parameters = {"type": "object", "properties": {"zone": {"type": "string"}}}
    home.registry.register(Tool("other_disarm", "Disarms a zone.", parameters, run, permission="owner"))
    phone = home.phone(sara)
    action = {"type": "tool", "tool": "other_disarm", "arguments": {"zone": "1"}, "spoken": "Licht anmachen"}
    said = phone.says("Mach um vier Zone 1 aus", TEACH, routine=light("16:00", actions=[action]))
    assert "other_disarm" in said and said.endswith(f"{NEEDS_YOU} {SAVE_QUESTION}")
    said = phone.says("Ja", YES)
    assert said == "Danke! «Morgenlicht» gilt, sobald du sie im Kontrollzentrum freigibst."
    assert home.only().waiting_for_owner and home.only().approved_by is None


def test_only_the_owner_resumes_what_needed_an_approval(home: Home, sara: Person, mia: Person) -> None:
    phone, mias = home.phone(sara), home.phone(mia)
    mias.says("Schliess um vier die Haustür auf", TEACH, routine=unlocking())
    mias.says("Ja", YES)
    approve = home.approve()
    assert approve.status_code == 200 and home.only().approved_by == sara.id
    said = phone.says("Pausier die Haustür", ("pause_routine", {"name": "Haustür auf"}), consent="bitte")
    assert said == "«Haustür auf» von Mia ist pausiert."

    # The approval is still valid, but the owner paused it.
    resume: Call = ("pause_routine", {"name": "Haustür auf", "resume": True})
    said = mias.says("Lass sie wieder laufen", resume, consent="bitte")
    assert said.startswith("«Haustür auf» darf nur der Besitzer wieder laufen lassen")
    home.at("16:00")
    assert home.statuses() == ["paused"] and not home.switched
    said = phone.says("Lass sie wieder laufen", resume, consent="bitte")
    assert said == "«Haustür auf» von Mia läuft wieder."
    home.at("16:00", day=2)
    assert home.switched == [("Haustür", "unlocked")]


def test_an_approved_routine_for_a_room_waits_when_the_room_changed(home: Home, sara: Person) -> None:
    phone = home.phone(sara)
    said = phone.says("Mach um vier im Flur alles aus", TEACH, routine=unlocking(area="Flur"))
    read_out = "werde ich alles im Bereich Flur ausschalten (auch Haustür aufschliessen)."
    assert read_out in said
    phone.says("Ja, gib sie frei", YES)
    home.at("16:00")
    switched = list(home.switched)
    assert ("Haustür", "unlocked") in switched

    # A button moves into the hall. The routine still reads the same, so nothing tells the
    # owner. It reaches more than they approved, and the step waits for a new approval.
    home.devices.devices["Klingeltaster"] = {"domain": "button", "areas": "Flur", "state": "off"}
    assert read_out in routine_text(home.only(), home.store, sara)
    home.at("16:00", day=2)

    assert home.switched == switched
    assert [action["outcome"] for action in home.book.runs(home.only().id)[0].actions] == ["held"]
    [waiting] = [found for found in home.approvals.visible(None) if found.status == "pending"]
    assert (waiting.origin, waiting.approver_id) == (f"routine:{home.only().id}", sara.id)
    assert "Klingeltaster" in [target["name"] for target in waiting.targets]


def test_an_approved_alarm_routine_does_not_run_blindly(home: Home, sara: Person) -> None:
    # Without the device list its text would be the same, only nobody could tell what it reaches.
    phone = home.phone(sara)
    home.devices.devices["Anlage"] = {"domain": "alarm_control_panel", "areas": "Flur", "state": "on"}
    phone.says("Mach um vier die Anlage aus", TEACH, routine=unlocking(name="Anlage"))
    phone.says("Ja", YES)
    assert home.only().approved_by == sara.id
    home.devices.devices.clear()
    home.at("16:00")
    assert home.book.runs(home.only().id)[0].conditions == [{"text": CHANGED, "ok": False}]


def test_a_routine_for_a_lock_needs_the_owner_also_when_it_runs(
    home: Home, store: Store, sara: Person, mia: Person
) -> None:
    phone = home.phone(mia)
    unlock = light("16:00", name="Haustür auf")
    # The model does not notice that a lock concerns everyone. Pebbo does.
    unlock |= {
        "affects_others": False,
        "actions": [{"type": "tool", "tool": TURN_OFF, "arguments": {"name": "Haustür"}}],
    }
    said = phone.says("Schliess um vier die Haustür auf", TEACH, routine=unlock)
    assert "werde ich Haustür aufschliessen." in said and NEEDS_OWNER in said
    said = phone.says("Ja", YES)
    assert said == "Danke! «Haustür auf» gilt, sobald der Besitzer sie im Kontrollzentrum freigibt."
    home.at("16:00")
    assert home.statuses() == ["draft"] and not home.switched

    # Saying it again or asking to resume does not replace the approval.
    assert phone.says("Ja", YES) == NOTHING_OPEN
    phone.says("Lass sie laufen", ("pause_routine", {"name": "", "resume": True}), consent="bitte")
    assert home.statuses() == ["draft"]

    routine = home.only()
    approved = home.approve()
    assert approved.status_code == 200, approved.text
    home.at("16:00", day=2)
    assert home.switched == [("Haustür", "unlocked")]

    # Whoever approved it is no longer the owner, so the lock stays shut.
    demote(store, sara)
    home.at("16:00", day=3)
    assert len(home.switched) == 1
    run = home.book.runs(routine.id)[0]
    assert run.result == "skipped" and {"text": NOT_APPROVED, "ok": False} in run.conditions
    phone.says("Pausier sie", ("pause_routine", {"name": ""}), consent="bitte")
    said = phone.says(
        "Lass sie wieder laufen", ("pause_routine", {"name": "", "resume": True}), consent="bitte"
    )
    assert said == "«Haustür auf» muss zuerst der Besitzer im Kontrollzentrum freigeben."


def test_talking_never_renews_an_approval_that_lapsed(
    home: Home, store: Store, sara: Person, mia: Person
) -> None:
    phones_of = {person.name: home.phone(person) for person in (sara, mia)}
    unlock = light("16:00", name="Haustür auf")
    unlock["actions"][0] |= {"tool": TURN_OFF, "arguments": {"name": "Haustür"}}
    for name in ("Sara", "Mia"):
        phones_of[name].says("Schliess um vier die Haustür auf", TEACH, routine=unlock)
        phones_of[name].says("Ja", YES)
    for routine in home.book.routines():
        active = home.book.activate(routine, approved_by=sara.id)
        assert active is not None and home.book.set_status(active, "paused")
    resume: Call = ("pause_routine", {"name": "Haustür auf", "resume": True})
    demote(store, sara)
    said = phones_of["Sara"].says("Lass sie wieder laufen", resume, consent="bitte")
    assert said == "«Haustür auf» muss zuerst der Besitzer im Kontrollzentrum freigeben."
    store.remove_person(sara.id)  # The approval goes with the owner who gave it.
    alex = store.add_person("Alex", "owner")
    phones_of["Alex"] = home.phone(alex)
    assert [(r.person_id, r.approved_by) for r in home.book.routines()] == [(mia.id, None)]

    for name, whose in (("Alex", " von Mia"), ("Mia", "")):
        said = phones_of[name].says("Lass sie wieder laufen", resume, consent="bitte")
        assert said == f"«Haustür auf»{whose} muss zuerst der Besitzer im Kontrollzentrum freigeben."
    assert home.statuses() == ["paused"]
    home.book.set_status(home.only(), "active")
    said = phones_of["Mia"].says("Probier sie aus", ("test_routine", {"name": "Haustür auf"}))
    assert said.startswith(
        f"Gerade würde «Haustür auf» nichts tun, weil nicht erfüllt ist, dass {NOT_APPROVED}."
    )
    home.at("16:00")
    assert not home.switched and home.book.runs(limit=1)[0].result == "skipped"

    assert home.approve().status_code == 200
    assert home.only().approved_by == alex.id
    home.at("16:00", day=2)
    assert home.switched == [("Haustür", "unlocked")]


def test_without_an_owner_nobody_can_approve(home: Home, store: Store, sara: Person, mia: Person) -> None:
    phone = home.phone(mia)
    unlock = light("16:00", name="Haustür auf")
    unlock["actions"][0] |= {"tool": TURN_OFF, "arguments": {"name": "Haustür"}}
    phone.says("Schliess um vier die Haustür auf", TEACH, routine=unlock)
    phone.says("Ja", YES)
    demote(store, sara)
    reply = home.approve()
    assert reply.status_code == 409 and home.statuses() == ["draft"]


def test_a_role_lost_after_the_question_counts(home: Home, store: Store, sara: Person, mia: Person) -> None:
    phone, mias = home.phone(sara), home.phone(mia)
    mias.says("Mach morgens Licht", TEACH, routine=light())
    mias.says("Ja", YES)
    said = phone.says("Lösch das Morgenlicht", ("discard_routine", {"name": "Morgenlicht"}))
    assert said.endswith("Soll ich «Morgenlicht» von Mia wirklich löschen?")

    # Not even while Pebbo reads the yes a second time.
    think = home.ollama.brain

    def demoted_meanwhile(kind: Kind, body: dict[str, Any]) -> dict[str, Any]:
        if kind == "consent":
            demote(store, sara)
        return think(kind, body)

    home.ollama.brain = demoted_meanwhile
    # The message was begun as the owner, so its answer is not shown either (decision 138).
    assert phone.says("Ja", YES) == ROLE_CHANGED
    assert home.statuses() == ["active"]
    # Nor does the yes count when it is said again in the new role.
    assert phone.says("Ja", YES) == NOTHING_OPEN
    assert home.statuses() == ["active"]


def test_a_no_the_agent_took_for_a_yes_discards_the_draft(home: Home, sara: Person) -> None:
    phone = home.phone(sara)
    phone.says("Mach morgens Licht", TEACH, routine=light())
    assert phone.says("Nein, lass es", YES, consent="ablehnung") == "Okay, die Routine speichere ich nicht."
    assert home.statuses() == [] and phone.says("Ja", YES) == NOTHING_OPEN


@pytest.mark.parametrize("later", ["lamp became a lock", "lock moved into the room", "no device list"])
def test_a_target_that_became_risky_is_not_harmless(home: Home, sara: Person, later: str) -> None:
    phone = home.phone(sara)
    routine = light("16:00", name="Küche an")
    routine["actions"][0]["arguments"] = {"area": "Küche"}
    phone.says("Mach um vier in der Küche alles an", TEACH, routine=routine)
    phone.says("Ja", YES)
    home.at("16:00")
    assert home.switched == [("Küchenlicht", "on")] and not home.only().needs_owner

    if later == "lamp became a lock":
        home.devices.devices["Küchenlicht"] |= {"domain": "lock"}
    elif later == "lock moved into the room":
        home.devices.devices["Haustür"] |= {"areas": "Küche"}
    else:
        home.devices.devices.clear()
    # Also not when the owner had approved the routine for another reason.
    for approver in (None, sara.id):
        home.book.activate(home.only(), approved_by=approver)
        home.at("16:00", day=2 if approver is None else 3)
        run = home.book.runs(home.only().id)[0]
        assert run.result == "skipped" and run.conditions == [{"text": CHANGED, "ok": False}]
    assert len(home.switched) == 1


def test_an_approval_covers_what_was_read_out_and_nothing_more(home: Home, sara: Person) -> None:
    phone = home.phone(sara)
    routine = light("22:30", name="Flur zu")
    routine["actions"][0]["arguments"] = {"area": "Flur"}
    said = phone.says("Mach abends den Flur zu", TEACH, routine=routine)
    assert "alles im Bereich Flur einschalten (auch Haustür abschliessen)" in said
    phone.says("Ja", YES)
    home.at("22:30")
    assert ("Haustür", "locked") in home.switched
    switched = len(home.switched)
    home.devices.devices["Kellertür"] = {"domain": "lock", "areas": "Flur", "state": "unlocked"}
    home.at("22:30", day=2)
    assert len(home.switched) == switched and home.book.runs(home.only().id)[0].result == "skipped"


def test_the_current_role_counts_not_the_one_from_the_question(
    home: Home, store: Store, sara: Person
) -> None:
    phone = home.phone(sara)
    unlock = light("16:00", name="Haustür auf")
    unlock["actions"][0] |= {"tool": TURN_OFF, "arguments": {"name": "Haustür"}}
    phone.says("Schliess um vier die Haustür auf", TEACH, routine=unlock)
    demote(store, sara)
    assert phone.says("Ja", YES).startswith("Danke! «Haustür auf» gilt, sobald der Besitzer")
    assert home.statuses() == ["draft"]


def test_when_the_model_fails_pebbo_says_that_nothing_was_done(home: Home, sara: Person) -> None:
    phone = home.phone(sara)
    broken = tool_calls(TEACH)
    broken["tool_calls"][0]["function"]["arguments"] = '{"text": "Jeden Mor'
    for decide in (RuntimeError("synthetic failure"), broken):
        said = phone.says(
            "Mach morgens Licht", decide=decide, answer=words("[happy] Gern! Die Routine läuft jetzt.")
        )
        assert said == f"Gern! {NOTHING_DONE}"
    said = phone.says("Koch mir Tee", ("make_tea", {}), answer=words("[happy] Gern!"))
    assert said == f"Gern! {NOT_POSSIBLE}"

    # While a routine waits for a yes, a friendly answer would sound as if the yes had counted.
    phone.says("Mach morgens Licht", TEACH, routine=light())
    said = phone.says(
        "Ja", decide=RuntimeError("synthetic failure"), answer=words("[happy] Super, mache ich!")
    )
    assert said == f"{TRY_AGAIN} Die Routine «Morgenlicht» ist noch nicht gespeichert."
    assert home.statuses() == ["draft"] and not home.switched
    # The next yes may answer something else, so the routine is read again.
    assert phone.says("Ja", YES).startswith("Zur Sicherheit noch einmal:") and home.statuses() == ["draft"]


def test_when_the_routine_cannot_be_structured_nothing_is_saved(home: Home, sara: Person) -> None:
    phone = home.phone(sara)
    said = phone.says("Mach morgens Licht", TEACH, structure=RuntimeError("synthetic failure"))
    assert said == NOT_REACHED
    assert phone.says("Mach irgendwas", TEACH) == NOT_UNDERSTOOD
    assert len(home.ollama.asked("structure")) == 3, "an answer in words is asked for once more"
    several = tool_calls(("teach_routine", light()), ("teach_routine", light("19:00")))
    assert phone.says("Mach morgens und abends Licht", TEACH, structure=several) == SEVERAL
    assert home.statuses() == [] and phone.says("Ja", YES) == NOTHING_OPEN


def test_a_failed_change_leaves_the_old_draft_unconfirmed(home: Home, sara: Person) -> None:
    phone = home.phone(sara)
    phone.says("Mach morgens Licht", TEACH, routine=light())
    phone.says("Lieber um acht", TEACH, structure=RuntimeError("synthetic failure"))
    said = phone.says("Ja", YES)
    assert said.startswith("Zur Sicherheit noch einmal: Jeden Tag um 06:30"), "the yes meant eight o'clock"
    assert home.statuses() == ["draft"]


def test_the_reply_tells_what_was_done_when_only_the_answer_failed(home: Home, sara: Person) -> None:
    phone = home.phone(sara)
    phone.says("Mach morgens Licht", TEACH, routine=light())
    said = phone.says("Ja", YES, answer=RuntimeError("synthetic failure"))
    assert said == "Gespeichert: «Morgenlicht» gilt ab jetzt." and home.statuses() == ["active"]


def test_names_that_fit_several_routines_are_asked_about(home: Home, sara: Person) -> None:
    phone = home.phone(sara)
    for name, at in (("Licht am Morgen", "06:30"), ("Licht am Abend", "19:00")):
        phone.says("Mach Licht", TEACH, routine=light(at, name=name))
        phone.says("Ja", YES)
    said = phone.says("Pausier das Licht", ("pause_routine", {"name": "Licht"}), consent="bitte")
    assert said.startswith("Welche Routine meinst du:") and home.statuses() == ["active", "active"]
    for call in (("pause_routine", {"name": "Morgen"}), ("discard_routine", {"name": "Morgen"})):
        said = phone.says("Wie war das mit dem Morgen?", call, consent="anderes")
    assert home.statuses() == ["active", "active"], "an unclear wish changes no routine"
    names = [r.name for r in matching(home.book.routines(), "die Routine am Morgen")]
    assert names == ["Licht am Morgen"]


def test_an_unclear_wish_pauses_nothing(home: Home, sara: Person) -> None:
    phone = home.phone(sara)
    phone.says("Mach morgens Licht", TEACH, routine=light())
    phone.says("Ja", YES)
    pause: Call = ("pause_routine", {"name": "Morgenlicht"})
    assert phone.says("Hm, das Morgenlicht", pause, consent="anderes") == NOT_CHANGED
    assert phone.says("Läuft das Morgenlicht?", pause, consent="frage") == "Schauen wir mal."
    assert home.statuses() == ["active"]


def test_a_routine_paused_or_deleted_at_the_last_moment_does_not_run(home: Home, sara: Person) -> None:
    phone = home.phone(sara)
    phone.says("Mach morgens Licht", TEACH, routine=light())
    phone.says("Ja", YES)
    routine = home.only()
    paused = home.book.set_status(routine, "paused")
    assert asyncio.run(home.scheduler.engine.fire(routine, Firing("Test"))) is None
    assert paused is not None and home.book.delete(paused)
    assert asyncio.run(home.scheduler.engine.fire(routine, Firing("Test"))) is None
    assert not home.switched


def test_a_phone_removed_while_pebbo_thinks_changes_nothing(home: Home, sara: Person) -> None:
    model = ChatModel(f"{home.ollama.url}/v1", "test", "test")
    chat = TextChat(home.store, lambda: model, home.registry)

    def removed_while(step: Kind, *calls: Call) -> None:
        phone = home.phone(sara)

        def think(kind: Kind, _body: dict[str, Any]) -> dict[str, Any]:
            if kind == step:
                home.store.remove_phone(phone.id)
                chat.forget(phone.id)
            return {
                "decide": tool_calls(*calls),
                "consent": verdict("bitte"),
                "structure": tool_calls(("teach_routine", light())),
                "answer": words("[neutral] Gut."),
            }[kind]

        home.ollama.brain = think
        with pytest.raises(NotPaired):
            asyncio.run(chat.reply(phone.id, sara, "Mach das Küchenlicht an", phone.pairing))

    removed_while("decide", (TURN_ON, {"name": "Küchenlicht"}))
    removed_while("consent", (TURN_ON, {"name": "Küchenlicht"}))
    assert not home.switched
    removed_while("structure", TEACH)
    assert home.statuses() == []


def test_a_new_phone_with_an_old_number_starts_from_scratch(home: Home, sara: Person) -> None:
    # An earlier version gave the number of a removed phone to the next one.
    model = ChatModel(f"{home.ollama.url}/v1", "test", "test")
    chat = TextChat(home.store, lambda: model, home.registry)
    home.script = Script(
        decide=tool_calls(TEACH),
        structure=tool_calls(("teach_routine", light())),
        consent=verdict("zustimmung"),
    )
    old = home.phone(sara)
    asyncio.run(chat.reply(old.id, sara, "Mach morgens Licht", old.pairing))
    home.store.remove_phone(old.id)
    give_numbers_again(home.store)
    new = home.phone(sara)
    assert new.id == old.id
    home.script.decide = tool_calls(YES)
    assert asyncio.run(chat.reply(new.id, sara, "Ja", new.pairing)).answer == NOTHING_OPEN
    assert [m["content"] for m in chat.history(new.id)] == ["Ja", NOTHING_OPEN]
    assert home.statuses() == ["draft"]


def test_a_core_without_voice_teaches_routines_too(
    home: Home, sara: Person, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("pebbo.app._registry", REGISTRY)
    monkeypatch.setenv("PEBBO_LLM_BASE_URL", f"{home.ollama.url}/v1")
    home.client = local_client(create_app(store=home.store))
    says = {
        "name": "Gruss",
        "trigger": {"type": "time", "at": "08:00"},
        "actions": [{"type": "say", "text": "Hoi"}],
    }
    said = home.phone(sara).says("Sag um acht Hoi", TEACH, routine=says)
    assert said == f"Ich habe verstanden: Jeden Tag um 08:00 sage ich «Hoi». {SAVE_QUESTION}"


def test_one_sentence_is_one_step() -> None:
    lamp: Call = (TURN_ON, {"name": "Küchenlicht"})
    discard: Call = ("discard_routine", {})
    noticed: Call = ("remember", {"text": "Steht früh auf", "explicit": False})
    assert one_step([lamp, noticed]) == ([lamp, noticed], False)
    assert one_step([lamp, TEACH, TEACH]) == ([TEACH], True)
    assert one_step([noticed, TEACH]) == ([TEACH], False), "what nobody asked for is not worth a note"
    assert one_step([YES, TEACH, discard]) == ([TEACH], False)
    assert one_step([discard, YES]) == ([YES], False)
    merged, _ = one_step([("teach_routine", {"text": "Licht an"}), ("teach_routine", {"text": "Musik an"})])
    assert merged == [("teach_routine", {"text": "Licht an. Musik an"})]


def test_the_agent_hears_what_pebbo_asked(home: Home, sara: Person, mia: Person) -> None:
    assert RoutineTalk().decision_block("Sara", sara.id) == ""
    phone = home.phone(sara)
    phone.says("Mach morgens Licht", TEACH, routine=light())
    phone.says("Ja", YES)
    asked = home.ollama.asked("decide")[-1]["messages"][-1]["content"]
    assert "Entwurf einer Routine" in asked and "Küchenlicht einschalten" in asked
    phone.says("Danke")
    assert "Entwurf einer Routine" not in home.ollama.asked("decide")[-1]["messages"][-1]["content"]
