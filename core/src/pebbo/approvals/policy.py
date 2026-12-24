"""How sensitive a call is: what it reaches, and what the owner decided for it.

Nothing here trusts what a model or a server says about a call. A call is judged by the tool it
names, the devices its arguments reach in the source's own device overview, and the owner's rules.

- Pebbo's own tools run without an approval unless the owner made a rule for one.
- A tool of an integration is harmless only if Pebbo knows what it does: a known device action
  whose devices are all of a harmless kind, or a known read, list or timer tool. A script, a tool
  Pebbo does not know and a tool of a source without a device overview need the owner.
- A device action without a current overview needs the owner, and one whose device is not in the
  overview is refused. Locks, alarms, doors, gates and devices of an unknown kind need the owner.
- A rule can make anything stricter. It relaxes only what it was made for: the same definition
  of the tool and the same kind of device. A lamp's rule never opens a lock that took its name.
- No rule lets a lock, an alarm, a door, a gate or a window act without an approval. The owner
  can let people confirm those on their own phone, but a voice alone never moves them.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from pebbo.approvals.storage import Policy, Rule
from pebbo.tools.registry import Tool

ORDER: dict[Policy, int] = {"allow": 0, "confirm": 1, "owner": 2, "refuse": 3}

# Kinds of devices that anyone who may use the integration may switch without an approval.
HARMLESS_DOMAINS = frozenset(
    {"light", "switch", "fan", "media_player", "climate", "humidifier", "vacuum", "lawn_mower"}
)
# Covers that only shade a room. Garage doors, gates and covers of an unknown kind are not among them.
SHADING = frozenset({"awning", "blind", "curtain", "damper", "shade", "shutter"})
# What lets someone into the home. A rule relaxes these to a confirmation at most.
SECURED_DOMAINS = frozenset({"lock", "alarm_control_panel"})
SECURED_COVERS = frozenset({"door", "garage", "gate", "window"})
_MEDIA = frozenset({"media_player"})
_OPENING = frozenset({"cover", "valve"})
# Home Assistant's intents that act on devices chosen by name, area, domain or device class, with
# the kinds of devices each can reach (``None``: any kind).
DEVICE_INTENTS: dict[str, frozenset[str] | None] = {
    "hassturnon": None,
    "hassturnoff": None,
    "hasstoggle": None,
    "hasssetposition": _OPENING,
    "hassopencover": _OPENING,
    "hassclosecover": _OPENING,
    "hassstopmoving": _OPENING,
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


@dataclass(frozen=True)
class ToolInfo:
    """What a tool source knows about one of its tools."""

    # The tool's own name at its source, in lower case and without the prefix of a tool set.
    intent: str
    # The settings of the source the tool runs with. Never contains a credential.
    config: str
    # Whether the source offers an overview of its devices.
    overview: bool


class ToolSource(Protocol):
    """A source of tools that knows its tools and devices, for example the MCP integrations."""

    def describe(self, tool: str) -> ToolInfo | None:
        """What the source knows about a tool in the registry, or ``None`` if it is not its tool."""

    async def overview(self, source: str, *, fresh: bool = False) -> list[dict[str, str]] | None:
        """The devices of a tool source, or ``None`` when it has no current overview.

        With ``fresh`` the overview is read again now instead of taken from a recent reading.
        """


@dataclass(frozen=True)
class Verdict:
    policy: Policy
    # builtin, known, device, guarded device, rule, unknown tool, no overview or unknown target.
    reason: str
    targets: list[dict[str, str]] = field(default_factory=list)


def stricter(first: Policy, second: Policy) -> Policy:
    return first if ORDER[first] >= ORDER[second] else second


def definition(tool: Tool, info: ToolInfo | None) -> str:
    """A fingerprint of everything that defines a tool: a changed tool is a different tool."""
    parts = [
        tool.name,
        tool.source,
        tool.permission,
        tool.description,
        tool.parameters,
        [info.intent, info.config, info.overview] if info is not None else None,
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


def kind(domain: str, device_class: str) -> str:
    """The kind of a device as a rule remembers it, for example ``cover/garage``."""
    return f"{domain}/{device_class}"


def harmless(target: dict[str, str]) -> bool:
    domain = target.get("domain", "")
    return domain in HARMLESS_DOMAINS or (domain == "cover" and target.get("kind", "") in SHADING)


def secured(target: dict[str, str]) -> bool:
    """Whether a device lets someone into the home, so it never acts without an approval."""
    domain = target.get("domain", "")
    return domain in SECURED_DOMAINS or (domain == "cover" and target.get("kind", "") in SECURED_COVERS)


def as_target(device: dict[str, str]) -> dict[str, str]:
    """A device of an overview as an approval stores it: its names, domain, areas and device class."""
    return {
        "name": ", ".join(_parts(device.get("names"))),
        "domain": device.get("domain", ""),
        "area": ", ".join(_parts(device.get("areas"))),
        "kind": device.get("device_class", ""),
    }


def reached(
    intent: str, arguments: dict[str, Any], devices: Sequence[dict[str, str]]
) -> list[dict[str, str]]:
    """The devices a device action reaches, from its arguments and the overview.

    Arguments Pebbo cannot check against the overview, such as a floor, are left out. That can only
    add devices, so the call is judged by more devices than it reaches, never by fewer.
    """
    only = DEVICE_INTENTS[intent]
    name, area = _text(arguments.get("name")).casefold(), _text(arguments.get("area")).casefold()
    domains, classes = _parts(arguments.get("domain")), _parts(arguments.get("device_class"))

    def listed(wanted: str, value: str | None) -> bool:
        return not wanted or wanted in [part.casefold() for part in _parts(value)]

    found = [
        as_target(device)
        for device in devices
        if listed(name, device.get("names"))
        and listed(area, device.get("areas"))
        and (not domains or device.get("domain") in domains)
        and (not classes or device.get("device_class") in classes)
        and (only is None or device.get("domain") in only)
    ]
    return sorted(found, key=lambda target: (target["name"], target["area"], target["domain"]))


def device_default(target: dict[str, str]) -> tuple[Policy, str]:
    return ("allow", "device") if harmless(target) else ("owner", "guarded device")


def _device_policy(
    tool: str, target: dict[str, str], rules: dict[tuple[str, str], Rule], current: str
) -> tuple[Policy, str]:
    default, reason = device_default(target)
    chosen: Policy | None = None
    for name in _parts(target["name"]):
        rule = rules.get((tool, name.casefold())) or rules.get(("", name.casefold()))
        if rule is None:
            continue
        made_for_this = rule.domain == kind(target["domain"], target["kind"]) and (
            not rule.tool or rule.definition == current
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
    if info is not None and info.overview and info.intent in QUIET_TOOLS:
        return "allow", "known"
    if info is not None and info.intent in DEVICE_INTENTS:
        return "owner", "no overview"
    return "owner", "unknown tool"


def classify(
    tool: Tool,
    info: ToolInfo | None,
    arguments: dict[str, Any],
    devices: Sequence[dict[str, str]] | None,
    rules: Sequence[Rule],
) -> Verdict:
    """What a call needs before it may run."""
    by = {(rule.tool, rule.device): rule for rule in rules}
    current = definition(tool, info)
    own = by.get((tool.name, ""))
    if info is None or not info.overview or info.intent not in DEVICE_INTENTS:
        default, reason = tool_default(tool, info)
        if own is None:
            return Verdict(default, reason)
        return Verdict(own.policy if own.definition == current else stricter(own.policy, default), "rule")
    base: Policy = own.policy if own is not None else "allow"
    if devices is None:
        return Verdict(stricter(base, "owner"), "no overview")
    targets = reached(info.intent, arguments, devices)
    if not targets:
        return Verdict("refuse", "unknown target")
    policy, reason = base, "rule" if own is not None else "device"
    for target in targets:
        wanted, why = _device_policy(tool.name, target, by, current)
        if ORDER[wanted] > ORDER[policy]:
            policy, reason = wanted, why
    return Verdict(policy, reason, targets)
