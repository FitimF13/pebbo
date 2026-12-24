# Approvals

Some things Pebbo can do concern more than the person who asked: opening the front door, switching off the alarm, running a script nobody can look into. Pebbo does not do these on a spoken sentence. It holds the call and asks the right person to approve exactly this call, once, on their paired phone or in the control centre.

This page describes what is built: the service in the core and its API. The screens for it in the control centre and the phone app are not built yet, see [what is still open](#what-is-still-open).

## What happens to a call

The tool registry asks the approvals service right before any tool runs, whoever asked for it: a voice, the phone chat or a routine. The check is in the core, in the layer that carries the call out. A client cannot skip it. Every call gets one of four answers:

| Answer | Meaning |
| --- | --- |
| `allow` | The call runs at once. |
| `confirm` | The person who asked confirms it on their own phone. |
| `owner` | Only the owner approves it. |
| `refuse` | The call never runs. |

A held call does nothing. Pebbo says "Das mache ich erst, wenn der Besitzer es freigibt." (or "…, wenn du es in der App freigibst." when the person may confirm it themselves) and stores the request. Asking again while it waits opens no second request.

A voice never approves anything, not even the owner's. Voice recognition tells Pebbo who is probably speaking. It does not prove it.

## What needs an approval

Pebbo judges a call by the tool, by the devices its arguments reach in the integration's own device list, and by the owner's rules. It does not trust what the language model or a server says about a call.

- **Pebbo's own tools** (memories, reminders, routines, calendar) run without an approval. Their permissions are checked by the registry as before.
- **Device actions of Home Assistant** are judged by the devices they reach. Lights, switches, fans, media players, climate devices, humidifiers, vacuum cleaners, lawn mowers and covers that only shade a room (blinds, shutters, awnings, curtains) run at once. Locks, alarms, garage doors, gates, doors, windows, valves and every device of a kind Pebbo does not know need the owner.
- **A call that reaches several devices** needs what its strictest device needs. "Mach im Flur alles aus" reaches the lock in the hall, so it is held. Arguments Pebbo cannot check against the device list are ignored, which can only make a call reach more devices in Pebbo's eyes, never fewer.
- **Reads, lists and timers** of Home Assistant run at once.
- **Scripts, and tools Pebbo does not know**, need the owner. This includes every tool of another MCP server, also one the server marks as read-only: Pebbo cannot verify that.
- **Without a current device list**, every device action needs the owner, even for a lamp. A list is current for 30 seconds. If reading it fails, the devices read earlier are not used for this decision.
- **A device that is not in the list** is refused ("Dieses Gerät finde ich nicht.").
- **Guests** are refused as soon as a call would need an approval. No request is stored for them.
- **Actions the agent chose on its own**, without the person asking, are dropped quietly instead of opening a request.

## The owner's rules

The owner can set what a tool, a device, or a tool on one device needs: `allow`, `confirm`, `owner` or `refuse`. A device is named as in the device list.

- A rule can always make things stricter.
- A rule relaxes only what it was made for. It remembers the definition of the tool (name, description, parameters, permission and the settings of its server, never the token) and the kind of the device. When a script is changed at its source, or another kind of device takes the name, the rule stops relaxing anything until the owner sets it again. The rule list marks such a rule as not current.
- A rule for a device that is not in the device list when the rule is made relaxes nothing.
- No rule lets a lock, an alarm, a door, a garage door, a gate or a window act without an approval. The owner can relax these to `confirm`, so adults confirm on their own phone, but a voice alone never moves them.

Rules are set in the control centre API. They are part of the owner's settings and can only be changed on the computer that runs the core.

## Who approves

- With `owner`, the owner approves: on their paired phone, or in the control centre.
- With `confirm`, the person who asked confirms on their own paired phone, if they are the owner or an adult and the call uses their own permissions. Otherwise the owner approves: for children and colleagues, for someone without a paired phone, and for a call that runs with someone else's permissions.
- Only the person the request was meant for can approve it. The owner cannot confirm for an adult, but can turn the request down.
- The person who asked, the intended approver and the owner can each end a waiting request. When the person who asked does it, the request counts as withdrawn.
- Without an owner nobody can approve, and the call is refused.
- A person can have five requests waiting. Further ones are refused until some are decided.

## What an approval is bound to

A request stores the exact tool and arguments, the devices they reach, the person whose permissions the call uses, the person who asked, the intended approver, the roles of all three, where the request came from, and the definition of the tool with the settings of its source.

When the approver says yes, Pebbo reads the device list again, reads the people and their roles again, and works all of this out from the current state. If anything differs, the approval is invalid and nothing runs: a changed rule, a device that was added, removed, moved or replaced, a tool that changed or disappeared, a changed server setting, a changed role, a new owner. The person then asks again and gets a request for what is true now.

If nothing changed, the approval is used up in one database step and the stored call runs once, at that moment. Two decisions at the same instant cannot both win. Whatever a client sends along with its decision is ignored: a decision names a request, and what runs is what the core stored.

- A request lasts five minutes. After that it has expired.
- A call that fails is not tried again. Its approval is used up.
- If the core stops while an approved call runs, the call is marked as failed and never repeated, because nobody knows whether it took effect.
- Removing a person removes their waiting requests.

## Routines

A routine is not a way around this. Its tool actions pass the same check on every run.

- A routine that needs the owner and was approved by the owner on their phone or in the control centre ([safety rules](routines.md#safety-rules)) runs the steps that were read out to the owner then, without a new request. This holds only while the routine is active, the person who approved it is still the owner, the step is one Pebbo spelled out itself, it still reads the same, and a current device list shows what it reaches.
- Everything else a routine calls is held like any other call. Approving a routine does not give it the owner's rights.
- A script, a tool Pebbo does not know and a call without a current device list are never covered by a routine's approval.
- A request from a routine names the person who taught it as the one who asked, and the person whose permissions it runs with separately.

## The log

Every request, decision, refusal, expiry, run and rule change is logged with the time, the tool, the names of the devices, the person and the channel. The log never contains arguments. The arguments of a request are deleted when it closes, whatever the outcome. The log keeps its entries when the people or requests they name are removed.

## API

The control centre routes answer only on the computer that runs the core and act for the owner. The app routes need the token of a paired phone and act for that phone's person, who is read from the database on every request ([app API](phone.md#app-api)).

| Route | Purpose |
| --- | --- |
| `GET /api/control/approvals` | Waiting requests and those closed in the last 24 hours |
| `POST /api/control/approvals/{id}` `{approve}` | Approve as the owner, or turn down |
| `GET /api/control/approvals/audit` | The log, newest first |
| `GET /api/control/approvals/rules` | The rules, and every tool and device with what it needs without a rule |
| `PUT /api/control/approvals/rules` `{tool, device, policy}` | Set a rule for a tool, a device or both |
| `DELETE /api/control/approvals/rules/{id}` | Remove a rule |
| `GET /api/app/approvals` | The requests the phone's person asked for or is to decide |
| `POST /api/app/approvals/{id}` `{approve}` | Approve, turn down or withdraw |

A request someone may not see answers 404, one they may see but not approve 403, and one that is no longer waiting 409. An approval that turned out invalid answers 200 with the status `invalid`.

The implementation is in [`core/src/pebbo/approvals`](../core/src/pebbo/approvals): `policy.py` judges a call, `service.py` holds and decides, `storage.py` keeps requests, rules and the log, `api.py` serves the routes.

## What is still open

- **Screens.** The control centre and the phone app do not show requests, rules or the log yet. Until they do, a held call can be decided only through the API above, so in daily use it does not run.
- **Telling the approver.** Nobody is notified about a waiting request. Push notifications are not built ([phone app](phone.md#what-is-still-open)).
- **Teaching routines** does not look at the owner's rules yet. A routine can be saved whose step is later held on every run.
- **Other integrations.** Only Home Assistant's device tools are judged by device. Tools of other MCP servers need the owner unless the owner makes a rule for them.
- **Messages to other people and handoffs between instances** do not use this service yet.
- **A real Home Assistant.** Everything is tested against local fakes with synthetic devices.

## Tests

`core/tests/test_approvals.py` runs offline with the network guard, against a synthetic home: what is held, refused and allowed; guests; expiry; denial and withdrawal; one run for two decisions at the same moment; every change that makes an approval invalid; rules per tool and device and what they cannot relax; routines; a log and database without arguments; and both APIs with their person checks. `core/tests/test_mcp.py` checks the device list of a fake Home Assistant MCP server, including that an old list is not used after a failed reading.
