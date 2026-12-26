"""How sensitive a call is: what it reaches, and what the owner decided for it.

Nothing here trusts what a model or a server says about a call. A call is judged by the tool it
names, the devices its arguments reach in the source's own device overview, and the owner's rules.

- Pebbo's own tools run without an approval unless the owner made a rule for one.
- A tool of an integration is judged by its name and its devices only if the owner named the
  source as the home's Home Assistant. Then a known device action whose devices are all of a
  harmless kind runs, and so does a known read, list or timer tool. Everything else needs the
  owner: a script, a tool Pebbo does not know, and every tool of another source, whatever it is
  called and whatever it lists.
- A device action without a current overview, or of a source the owner did not name, needs the
  owner whatever the rules say, and one whose device is not in the overview is refused. Locks,
  alarms, covers that do not just shade a room, valves and devices of an unknown kind need the
  owner.
- Playing something at the home's Home Assistant needs exactly one available player of a current
  overview. Anything else is refused with the reason, also when the overview cannot be read or
  the server offers none, so the choice is never left to Home Assistant.
- A rule that refuses a tool, or the device a known device action names, is the whole answer. It is
  the same whether that device is listed, in which room the call looks for it and whether the
  overview can be read, so what the owner forbade is never answered with something about a device.
  What a name means to any other tool is not known: a rule for a device does not apply to it.
- A rule can make anything stricter. It relaxes only the one thing it was made for: the same
  definition of the tool, and one device of the same source, kind and room that is the only one
  with its name. A lamp's rule never opens a lock that took its name or shares it.
- No rule lets a lock, an alarm, a cover that does not just shade a room or a valve act without
  an approval. The owner can let people confirm those on their own phone, but a voice alone
  never moves them.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from pebbo.approvals.storage import Policy, Rule
from pebbo.languages import Phrase
from pebbo.tools.registry import Tool

ORDER: dict[Policy, int] = {"allow": 0, "confirm": 1, "owner": 2, "refuse": 3}

# Kinds of devices that anyone who may use the integration may switch without an approval.
HARMLESS_DOMAINS = frozenset(
    {"light", "switch", "fan", "media_player", "climate", "humidifier", "vacuum", "lawn_mower"}
)
# Covers that only shade a room. Garage doors, gates and covers of an unknown kind are not among them.
SHADING = frozenset({"awning", "blind", "curtain", "damper", "shade", "shutter"})
# What lets someone or something into the home. A rule relaxes these to a confirmation at most.
SECURED_DOMAINS = frozenset({"lock", "alarm_control_panel"})
# Devices that open and close. Unless one only shades a room, it counts as a door.
OPENING = frozenset({"cover", "valve"})
_MEDIA = frozenset({"media_player"})
# Home Assistant's intents that act on devices chosen by name, area, domain or device class, with
# the kinds of devices each can reach (``None``: any kind).
DEVICE_INTENTS: dict[str, frozenset[str] | None] = {
    "hassturnon": None,
    "hassturnoff": None,
    "hasstoggle": None,
    "hasssetposition": OPENING,
    "hassopencover": OPENING,
    "hassclosecover": OPENING,
    "hassstopmoving": OPENING,
    "hasslightset": frozenset({"light"}),
    "hassmediapause": _MEDIA,
    "hassmediaunpause": _MEDIA,
    "hassmedianext": _MEDIA,
    "hassmediaprevious": _MEDIA,
    "hasssetvolume": _MEDIA,
    "hasssetvolumerelative": _MEDIA,
    "hassmediaplayermute": _MEDIA,
    "hassmediaplayerunmute": _MEDIA,
    "hassmediasearchandplay": _MEDIA,
    "hassclimatesettemperature": frozenset({"climate"}),
    "hassfansetspeed": frozenset({"fan"}),
    "hassvacuumstart": frozenset({"vacuum"}),
    "hassvacuumreturntobase": frozenset({"vacuum"}),
    "hasslawnmowerstartmowing": frozenset({"lawn_mower"}),
    "hasslawnmowerdock": frozenset({"lawn_mower"}),
    "hasshumidifiersetpoint": frozenset({"humidifier"}),
    "hasshumidifiermode": frozenset({"humidifier"}),
}
# Intents that start something new on one player, which the call has to name or place in a room.
PLAY_INTENTS = frozenset({"hassmediasearchandplay"})
# States of a player that nobody can count on right now. A missing state is one of them.
_UNAVAILABLE = frozenset({"", "unavailable", "unknown"})
# What Pebbo says when a request to play something reaches no single available player.
PLAYER_PROBLEMS = {
    "no player overview": Phrase(
        "Welche Lautsprecher bereit sind, sehe ich gerade nicht. Versuch es bitte später noch einmal.",
        "I can't see right now which speakers are ready. Please try again later.",
    ),
    "no player chosen": Phrase(
        "Auf welchem Lautsprecher soll ich das abspielen?", "On which speaker should I play that?"
    ),
    # The same sentence as for any other device that is not in the overview.
    "unknown target": Phrase("Dieses Gerät finde ich nicht.", "I can't find that device."),
    "unavailable player": Phrase(
        "Dieser Lautsprecher ist gerade nicht erreichbar.", "That speaker isn't available right now."
    ),
    "several players": Phrase(
        "Das passt auf mehrere Lautsprecher. Welchen meinst du?",
        "That fits several speakers. Which one do you mean?",
    ),
}
# Home Assistant's own actions carry this prefix, scripts carry the name the household gave them.
_INTENT_PREFIX = "hass"
# Says something on the speakers. It needs the owner without a rule, but moves no device.
_BROADCAST = "hassbroadcast"
# Home Assistant's tools that switch no device and reach nobody else: reads, lists and timers.
QUIET_TOOLS = frozenset(
    {
        "hassrespond",
        "hassnevermind",
        "hassshoppinglistadditem",
        "hassshoppinglistcompleteitem",
        "hassgetstate",
        "hassgetweather",
        "hassgetcurrentdate",
        "hassgetcurrenttime",
        "hassclimategettemperature",
        "todo_get_items",
        "calendar_get_events",
        "hasslistadditem",
        "hasslistcompleteitem",
        "hassstarttimer",
        "hasscanceltimer",
        "hasscancelalltimers",
        "hassincreasetimer",
        "hassdecreasetimer",
        "hasspausetimer",
        "hassunpausetimer",
        "hasstimerstatus",
    }
)


_AWAY = {
    "de": ("{name} ist gerade nicht erreichbar.", " Getan habe ich nichts."),
    "en": ("{name} cannot be reached right now.", " I have done nothing."),
}


def away(name: str, language: str = "de", *, nothing_done: bool = False) -> str:
    """What Pebbo says when a source of tools, such as Home Assistant, does not answer."""
    says, nothing = _AWAY.get(language, _AWAY["de"])
    return says.format(name=name) + (nothing if nothing_done else "")


@dataclass(frozen=True)
class ToolInfo:
    """What a tool source knows about one of its tools."""

    # The tool's own name at its source, in lower case and without the prefix of a tool set.
    intent: str
    # The settings of the source the tool runs with. Never contains a credential.
    config: str
    # Whether the tool may be judged by its name and by the devices it reaches: the owner named
    # the source as the home's Home Assistant, and the source offers an overview of its devices.
    # A name or a device list alone never earns that, because any server can offer both.
    judged: bool
    # Whether the owner named the source as the home's Home Assistant, also if it offers no
    # overview of its devices. Then it is not ``judged``, but nothing is played through it either.
    home: bool = False
    # The source can read once just before sending. Only a simple call may use its current cache.
    reads_before_send: bool = False
    cached: list[dict[str, str]] | None = field(default=None, compare=False, repr=False)
    # For comparing existing routine grants made before MCP recorded original tool names.
    previous_config: str = ""
    # The name of the source while it cannot be reached. Only for what Pebbo says, never for a decision.
    away: str = field(default="", compare=False)

    @property
    def plays_at_home(self) -> bool:
        """Whether the tool starts something on one player of the home, which then has to be available."""
        return self.home and self.intent in PLAY_INTENTS


class ToolSource(Protocol):
    """A source of tools that knows its tools and devices, for example the MCP integrations."""

    def describe(self, tool: str) -> ToolInfo | None:
        """What the source knows about a tool in the registry, or ``None`` if it is not its tool."""

    def cached_overview(self, tool: str) -> list[dict[str, str]] | None:
        """The last known devices behind a tool, without waiting. For notices, never to allow a call."""
        ...

    async def overview(self, source: str, *, fresh: bool = False) -> list[dict[str, str]] | None:
        """The devices of a tool source, or ``None`` when it has no current overview.

        With ``fresh`` the overview is read again now instead of taken from a recent reading.
        """


@dataclass(frozen=True)
class Verdict:
    policy: Policy
    # builtin, known, device, guarded device, rule, unknown tool, unknown source, no overview,
    # unknown target or one of ``PLAYER_PROBLEMS``.
    reason: str
    targets: list[dict[str, str]] = field(default_factory=list)


def stricter(first: Policy, second: Policy) -> Policy:
    return first if ORDER[first] >= ORDER[second] else second


def definition(tool: Tool, info: ToolInfo | None) -> str:
    """A fingerprint of what Pebbo knows of a tool.

    That is its name, description, parameters, permission and the settings of its source, as of
    the last time the source listed its tools. It does not see what a tool does: a script that is
    changed at its source while all of this stays the same has the same fingerprint.
    """
    parts = [
        tool.name,
        tool.source,
        tool.permission,
        tool.description,
        tool.parameters,
        [info.intent, info.config, info.judged] if info is not None else None,
    ]
    text = json.dumps(parts, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(text.encode()).hexdigest()[:32]


def _parts(value: Any) -> list[str]:
    """The text values of an argument or attribute, which may be a list or separated by commas."""
    items = value if isinstance(value, list) else str("" if value is None else value).split(",")
    return [str(item).strip() for item in items if str(item).strip()]


def _text(value: Any) -> str:
    return (
        " ".join(str(item).strip() for item in value) if isinstance(value, list) else str(value or "").strip()
    )


def made_for(target: dict[str, str]) -> str:
    """The device a rule remembers: its kind and its room, for example ``cover/garage@Garage``."""
    return f"{target.get('domain', '')}/{target.get('kind', '')}@{target.get('area', '')}"


def harmless(target: dict[str, str]) -> bool:
    domain = target.get("domain", "")
    return domain in HARMLESS_DOMAINS or (domain == "cover" and target.get("kind", "") in SHADING)


def secured(target: dict[str, str]) -> bool:
    """Whether a device guards the home, so it never acts without an approval.

    A lock, an alarm, and every cover or valve that does not just shade a room: a door, a gate, a
    garage door, a window, and also one of an unknown kind, because nobody can tell it is not one.
    The read-back of a routine uses the same rule (``pebbo.tools.mcp``).
    """
    domain = target.get("domain", "")
    return domain in SECURED_DOMAINS or (domain in OPENING and target.get("kind", "") not in SHADING)


def as_target(device: dict[str, str]) -> dict[str, str]:
    """A device of an overview as an approval stores it: its names, domain, areas and device class."""
    return {
        "name": ", ".join(_parts(device.get("names"))),
        "domain": device.get("domain", ""),
        "area": ", ".join(_parts(device.get("areas"))),
        "kind": device.get("device_class", ""),
    }


def names(target: dict[str, str]) -> list[str]:
    """The names a device answers to, in lower case."""
    return [name.casefold() for name in _parts(target.get("name"))]


def single_names(devices: Sequence[dict[str, str]]) -> frozenset[str]:
    """The names that exactly one device of an overview answers to, in lower case."""
    counts = Counter(name for device in devices for name in set(names(as_target(device))))
    return frozenset(name for name, count in counts.items() if count == 1)


def unchecked_selectors(intent: str, arguments: dict[str, Any]) -> list[str]:
    """Extra fields that could narrow the selection beyond what _matching can verify."""
    unchecked = arguments.keys() - {"name", "area", "domain", "device_class"}
    if intent == "hasssetposition":
        # How far to move a cover, not a choice of which cover to move.
        unchecked.discard("position")
    return sorted(unchecked)


def _matching(
    intent: str, arguments: dict[str, Any], devices: Sequence[dict[str, str]]
) -> list[dict[str, str]]:
    """The devices of an overview that a device action reaches, as the overview lists them."""
    only = DEVICE_INTENTS[intent]
    name, area = _text(arguments.get("name")).casefold(), _text(arguments.get("area")).casefold()
    domains, classes = _parts(arguments.get("domain")), _parts(arguments.get("device_class"))

    def listed(wanted: str, value: str | None) -> bool:
        return not wanted or wanted in [part.casefold() for part in _parts(value)]

    return [
        device
        for device in devices
        if listed(name, device.get("names"))
        and listed(area, device.get("areas"))
        and (not domains or device.get("domain") in domains)
        and (not classes or device.get("device_class") in classes)
        and (only is None or device.get("domain") in only)
    ]


def reached(
    intent: str, arguments: dict[str, Any], devices: Sequence[dict[str, str]], *, reviewed: bool = False
) -> list[dict[str, str]]:
    """The devices a device action reaches, from its arguments and the overview.

    Arguments Pebbo cannot check against the overview, such as a floor, are left out. That can only
    add devices, so the call is judged by more devices than it reaches, never by fewer.
    """
    targets = []
    for device in _matching(intent, arguments, devices):
        target = as_target(device)
        if reviewed:
            # Only a new review can bind identifiers. Existing approvals keep their original form.
            for key in ("unique_id", "device_id", "entity_id"):
                if device.get(key):
                    target[key] = device[key]
        targets.append(target)
    return sorted(
        targets,
        key=lambda target: (target["name"], target["area"], target["domain"], target["kind"]),
    )


def player_problem(intent: str, arguments: dict[str, Any], devices: Sequence[dict[str, str]] | None) -> str:
    """Why a request to play something reaches no single available player, or "" if it does.

    Only a name and a room choose a player. Everything else a call says about it is ignored here,
    because Home Assistant may ignore it as well. A group is a player with a name of its own.
    The result is a key of :data:`PLAYER_PROBLEMS`.
    """
    if devices is None:
        return "no player overview"
    chosen = {key: arguments[key] for key in ("name", "area") if _text(arguments.get(key))}
    if not chosen:
        return "no player chosen"
    players = _matching(intent, chosen, devices)
    if not players:
        return "unknown target"
    if all(player.get("state", "").strip().casefold() in _UNAVAILABLE for player in players):
        return "unavailable player"
    return "several players" if len(players) > 1 else ""


def device_default(target: dict[str, str]) -> tuple[Policy, str]:
    return ("allow", "device") if harmless(target) else ("owner", "guarded device")


def applying(tool: str, targets: Sequence[dict[str, str]], rules: Sequence[Rule]) -> list[Rule]:
    """The rules that say something about this tool on these devices."""
    reached_names = {name for target in targets for name in names(target)}
    return [rule for rule in rules if rule.tool in ("", tool) and rule.device in ("", *reached_names)]


def _device_policy(
    tool: Tool, target: dict[str, str], rules: Sequence[Rule], current: str, single: frozenset[str]
) -> tuple[Policy, str]:
    """What one device needs: its default, unless rules for it say otherwise.

    Every rule for the device counts and the strictest wins. A rule replaces the default only for
    the device it was made for. For any other device with that name it can only add to it.
    """
    default, reason = device_default(target)
    chosen: Policy | None = None
    for rule in applying(tool.name, [target], rules):
        if not rule.device:
            continue
        made_for_this = (
            rule.source == tool.source
            and rule.domain == made_for(target)
            and rule.device in single
            and (not rule.tool or rule.definition == current)
        )
        policy = rule.policy if made_for_this else stricter(rule.policy, default)
        chosen = policy if chosen is None else stricter(chosen, policy)
    if chosen is None:
        return default, reason
    return (stricter(chosen, "confirm") if secured(target) else chosen), "rule"


def tool_default(tool: Tool, info: ToolInfo | None) -> tuple[Policy, str]:
    """What a tool needs when no device decides it and the owner made no rule."""
    if tool.source == "pebbo":
        return "allow", "builtin"
    if info is None:
        return "owner", "unknown tool"
    if not info.judged:
        return "owner", "unknown source"
    return ("allow", "known") if info.intent in QUIET_TOOLS else ("owner", "unknown tool")


def by_device(info: ToolInfo | None) -> bool:
    """Whether a tool is a device action that is judged by the devices it reaches."""
    return info is not None and info.judged and info.intent in DEVICE_INTENTS


def moves_devices(tool: Tool, info: ToolInfo | None) -> bool:
    """Whether a tool may act on devices of a home, going by its name at its source.

    Home Assistant's own actions do, also one this version of Pebbo has no name for. So does a tool
    of an integration that nobody describes any more, because then nothing about it is known.
    """
    if info is None:
        return tool.source != "pebbo"
    return info.intent in DEVICE_INTENTS or (
        info.intent.startswith(_INTENT_PREFIX) and info.intent not in QUIET_TOOLS | {_BROADCAST}
    )


def classify(
    tool: Tool,
    info: ToolInfo | None,
    arguments: dict[str, Any],
    devices: Sequence[dict[str, str]] | None,
    rules: Sequence[Rule],
) -> Verdict:
    """What a call needs before it may run."""
    if _forbidden(tool, info, arguments, rules):
        # The devices are for the owner's log only. The answer does not depend on them.
        noted: list[dict[str, str]] = []
        if info is not None and by_device(info) and devices is not None:
            noted = reached(info.intent, arguments, devices)
        return Verdict("refuse", "rule", noted)
    verdict = _by_tool_and_devices(tool, info, arguments, devices, rules)
    if info is None or not info.plays_at_home:
        return verdict
    if verdict.policy == "refuse" and verdict.reason == "rule":
        # A rule refuses a device the call reaches through its room or another of its names.
        return verdict
    # An approval could not make such a call work, so nobody is asked for one.
    problem = player_problem(info.intent, arguments, devices if info.judged else None)
    return Verdict("refuse", problem) if problem else verdict


def _forbidden(tool: Tool, info: ToolInfo | None, arguments: dict[str, Any], rules: Sequence[Rule]) -> bool:
    """Whether a rule of the owner refuses the call outright: its tool, or the device it names.

    This needs no overview. A rule for a device is found by the name that a known device action asks
    for, so it holds as well when that device is not listed, is looked for in another room or cannot
    be read. A device the call reaches only through its room or another of its names is found in the
    overview, see :func:`_device_policy`. What a name means to any other tool is not known.
    """
    asked = ""
    if info is not None and info.intent in DEVICE_INTENTS:
        # As a rule stores the name of its device.
        asked = " ".join(_text(arguments.get("name")).split()).casefold()
    for rule in rules:
        if rule.policy != "refuse" or rule.tool not in ("", tool.name):
            continue
        if rule.device == asked if rule.device else bool(rule.tool):
            return True
    return False


def _by_tool_and_devices(
    tool: Tool,
    info: ToolInfo | None,
    arguments: dict[str, Any],
    devices: Sequence[dict[str, str]] | None,
    rules: Sequence[Rule],
) -> Verdict:
    """What a call needs by its tool, the devices it reaches and the owner's rules."""
    current = definition(tool, info)
    own = next((rule for rule in rules if rule.tool == tool.name and not rule.device), None)
    if info is None or not by_device(info):
        default, reason = tool_default(tool, info)
        if own is None:
            return Verdict(default, reason)
        # Which devices the call reaches is not known here, so a lock may be among them, and a rule
        # for one device cannot be applied. A rule for the tool then relaxes nothing.
        relaxes = own.definition == current and not moves_devices(tool, info)
        return Verdict(own.policy if relaxes else stricter(own.policy, default), "rule")
    base: Policy = own.policy if own is not None else "allow"
    if devices is None:
        return Verdict(stricter(base, "owner"), "no overview")
    targets = reached(info.intent, arguments, devices)
    if not targets:
        return Verdict("refuse", "unknown target")
    single = single_names(devices)
    policy, reason = base, "rule" if own is not None else "device"
    for target in targets:
        wanted, why = _device_policy(tool, target, rules, current, single)
        if ORDER[wanted] > ORDER[policy]:
            policy, reason = wanted, why
    return Verdict(policy, reason, targets)
