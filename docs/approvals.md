# Approvals

Some things Pebbo can do concern more than the person who asked: opening the front door, switching off the alarm, running a script nobody can look into. Pebbo does not do these on a spoken sentence. It holds the call and asks the right person to approve exactly this call, once, on their paired phone or in the control centre.

This page describes what is built: the service in the core, its API and the screen in the control centre where the owner decides. The phone app has no screen for it yet, see [what is still open](#what-is-still-open).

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

## Naming the home's Home Assistant

Pebbo judges device actions one by one only for a server the owner named as the home's Home Assistant: with the switch "Das ist das Home Assistant dieses Haushalts" when adding an integration, with "Als Home Assistant führen" on an existing one, or by connecting it with `pebbo setup --home-assistant-url`. Offering Home Assistant's tool names and a device list is not enough, because any MCP server can do both.

The owner's word is for that entry at that address. After the address changes it has to be given again. Every call to a server without it waits for the owner, whatever the tool is called. An integration that was added before this existed has to be named once, otherwise all its actions wait.

## What needs an approval

Pebbo judges a call by the tool, by the devices its arguments reach in the integration's own device list, and by the owner's rules. It does not trust what the language model or a server says about a call.

- **Pebbo's own tools** (memories, reminders, routines, calendar) run without an approval. Their permissions are checked by the registry as before.
- **Device actions of Home Assistant** are judged by the devices they reach. Lights, switches, fans, media players, climate devices, humidifiers, vacuum cleaners, lawn mowers and covers that only shade a room (blinds, shutters, awnings, curtains) run at once. Locks, alarms, every other cover (garage doors, gates, doors, windows and covers of a kind nobody named), valves and every device of a kind Pebbo does not know need the owner.
- **A call that reaches several devices** needs what its strictest device needs. "Mach im Flur alles aus" reaches the lock in the hall, so it is held. Arguments Pebbo cannot check against the device list are ignored, which can only make a call reach more devices in Pebbo's eyes, never fewer.
- **Reads, lists and timers** of Home Assistant run at once.
- **Scripts, and tools Pebbo does not know**, need the owner. This includes every tool of another MCP server, also one the server marks as read-only: Pebbo cannot verify that.
- **Without a current device list**, every device action needs the owner, even for a lamp and whatever the rules say. A list is current for 30 seconds. If reading it fails, the devices read earlier are not used for this decision.
- **A device that is not in the list** is refused ("Dieses Gerät finde ich nicht.").
- **Guests** are refused as soon as a call would need an approval. No request is stored for them.
- **Actions the agent chose on its own**, without the person asking, are dropped quietly instead of opening a request.

Two limits of this judgement are worth knowing:

- **A switch is a switch.** Pebbo cannot see what is wired to it. A relay that opens a door, exposed as a switch, runs like a lamp. The same goes for heating, mowers and vacuum cleaners in the hands of children. Give such a device a rule, or do not expose it to Assist.
- **The device list is Home Assistant's.** Pebbo knows the devices Home Assistant lists for Assist. Whether a call for a whole room reaches something Home Assistant does not list there has not been checked against a real Home Assistant.

## The owner's rules

The owner can set what a tool, a device, or a tool on one device needs: `allow`, `confirm`, `owner` or `refuse`. A device is named as in the device list. When several rules apply to a device, the strictest counts.

- A rule can always make things stricter, for every device with that name.
- A rule relaxes only the one thing it was made for: a tool as it was defined then, and one device of the same integration, kind and room that is the only one with its name. When another kind of device takes the name, the device moves to another room, a second device gets the same name, or the name belongs to a device of another integration, the rule stops relaxing anything until the owner sets it again. The rule list marks such a rule as not current.
- A rule for a name that no device or several devices have when the rule is made relaxes nothing.
- No rule lets a lock, an alarm, a valve or a cover that does not just shade a room act without an approval. The owner can relax these to `confirm`, so adults confirm on their own phone, but a voice alone never moves them.
- A rule relaxes no device action whose devices Pebbo cannot work out, because a lock may be among them. That is so for a server that is not named as the home's Home Assistant, for a Home Assistant that offers no device list, while the list cannot be read, and for a device action of Home Assistant that Pebbo does not know. Each such call needs the owner, also with an `allow` rule for the tool.
- What a script or a tool of another server does, its name does not tell. An `allow` rule for one is the owner's own statement that it may run on a spoken sentence, also if it moves a lock.

What a rule knows of a tool is its name, description, parameters, permission and the settings of its server (never the token), as of the last time the server listed its tools. Pebbo does not see what a tool does. A script that is changed in Home Assistant while all of this stays the same is still the tool the rule was made for. An `allow` rule for a script is therefore also the owner's trust in whoever can edit that script.

Rules are set in the control centre API. They are part of the owner's settings and can only be changed on the computer that runs the core.

## Who approves

- With `owner`, the owner approves: on their paired phone, or in the control centre.
- With `confirm`, the person who asked confirms on their own paired phone, if they are the owner or an adult and the call uses their own permissions. Otherwise the owner approves: for children and colleagues, for someone without a paired phone, and for a call that runs with someone else's permissions.
- Only the person the request was meant for can approve it. The owner cannot confirm for an adult, but can turn the request down.
- The person who asked, the intended approver and the owner can each end a waiting request. When the person who asked does it, the request counts as withdrawn, or as turned down if they were also the one to approve it.
- Without an owner nobody can approve, and the call is refused.
- A person can have five requests waiting. Further ones are refused until some are decided. Held steps of a routine count for the person who taught it.

An approval belongs to a person, not to one of their phones: any phone paired for the approver can decide, also one paired after the request was made. The phone a decision comes from must be paired at the moment the decision takes effect.

What a person told one of Pebbo's own tools, such as the text of a reminder, is shown only to that person. If the owner made a rule that holds such a tool, the owner decides whether it runs without reading what it was given.

## Deciding in the control centre

The section **Freigaben** (`#/control/approvals`), in German and English, acts for the owner on the computer that runs the core.

- **Every section** says when requests wait for the owner's yes, also to screen readers. It gives only how many there are, and says so when nobody knows whether something waits. Following the link, opening a request or changing the section decides nothing.
- **The list** gives each request a number that counts on this page only, and shows the tool, the state and the times, without people, devices or arguments. What expires first comes first, so a new request never moves the others.
- **The details of one request** show who asks, whose permissions the call uses if that is someone else, where the request came from, the tool and its integration, the devices with their kind and room, the exact arguments, why it needs an approval, who can say yes and until when. All of it is shown as text, with invisible characters and characters that change the direction of writing spelled out. Arguments the core withholds are called withheld, which is not the same as a call without arguments. A browser rounds whole numbers beyond 2^53, so the page says when one may not be shown exactly.
- **Yes and no** appear only while the core says that the owner may decide this way. For a request that an adult confirms on their own phone, only the no is there, and the page says that the phone app has no screen for the yes yet. When the time is up or the right is gone, so are the buttons, and the focus stays in the details. While the core does not answer, they do nothing.
- **One click sends one decision.** For 0.7 seconds after a button appeared, moved or changed, the buttons do nothing, and each click in that time starts the wait again. A key that is held down counts once. Another request can be decided while a slow call still runs.
- **What came of it:** carried out, failed, result unknown, turned down, withdrawn, expired and no longer valid are told apart, for the requests of the last 24 hours. "Failed" also covers a call that got no answer, so the page says to check whether something happened anyway.
- **Without a clear answer** to a decision (no connection, an error in the core, an answer that does not fit), the page claims nothing and sends nothing again. It reads the list and shows what the core has stored. If the request is still open, yes and no come back only after a press on **Neu entscheiden**, also after a refusal.
- **Each message names its request** by number and time, never by its content. Warnings about several requests stand side by side in every section, until someone closes them or the core says what holds. A success about one request does not remove the warning about another. A result that the core gives only later is announced too.
- **A request that disappears after a yes** may have run: the core removes requests together with a person they name, also while the call runs, and then answers 404. The page says that the result is unknown.
- **A request from a routine** says that the core does not check the routine again: a yes carries out the step also when the routine was paused, changed or deleted since.
- **Held steps in the run log:** the log says that a step was held during the run. It adds whether a request of this routine is open, running or was approved in the last 24 hours, or that this is not known. It names neither the step a request belongs to nor claims that nothing happened afterwards.

The page keeps requests in memory only. Nothing of them is written to the browser's storage, its log or the address.

## What an approval is bound to

A request stores the exact tool and arguments, the devices they reach, the person whose permissions the call uses, the person who asked, the intended approver, the roles of all three, where the request came from, the pairing of the phone it came from, and the definition of the tool with the settings of its source.

When the approver says yes, Pebbo reads the device list again. That takes a moment, so everything else is read after it and nothing is waited for between that reading and the start of the call: the pairing of the deciding phone, the people and their roles, the rules, the tool as it is registered at that moment, and the pairing of the phone the request came from. A phone is recognised by the hash of its token, never by its number, which a later phone can get. If anything differs, the approval is invalid and nothing runs: a rule that changes what the call needs, a device that was added, removed, moved or replaced, a tool that changed, disappeared or was registered again in the meantime, a changed server setting, a changed role, a new owner, or a requesting phone that is no longer paired. The person then asks again and gets a request for what is true now. If the deciding phone was removed in the meantime, its yes does not count and the request stays open.

If nothing changed, the approval is used up in one database step and the stored call runs once, at that moment. Two decisions at the same instant cannot both win. Whatever a client sends along with its decision is ignored: a decision names a request, and what runs is what the core stored.

- A request lasts five minutes. After that it has expired.
- A request does not outlive the core that made it. When the core starts, every request that was still waiting is invalid.
- A decision names a request by its number, and a client may send it long after it showed the request. So no number is given out twice: numbers are random, not counted, also after a person was removed or a backup was restored. The same holds for rules, and a rule that is replaced gets a new number.
- A call that fails is not tried again. Its approval is used up.
- A call that is cut off, or that was running when the core stopped, is marked as failed and never repeated, because nobody knows whether it took effect.
- Removing a person removes their waiting requests.

A call that needs no approval is checked the same way right before it runs: the tool must still be the one that was checked, the phone still paired and the person still allowed. Otherwise Pebbo says "Das hat sich gerade geändert. Sag es bitte noch einmal." or does nothing.

## Routines

A routine is not a way around this. Its tool actions pass the same check on every run.

- When the owner approves a routine, on their phone or in the control centre ([safety rules](routines.md#safety-rules)), Pebbo remembers each step it spelled out, together with the devices the step reaches in a device list read at that moment, what they need and the rules that apply to them.
- Only a routine that the clock starts is covered: a time, sunrise or sunset, with no other conditions than weekdays, a time window and quiet hours. Pebbo notices that someone arrives, leaves or is at home by their voice, and a device that starts a routine may be one that anyone can switch by voice. A voice never approves anything, so steps that need an approval wait on every such run, also when the owner approved the routine. Steps that need none run as always.
- The approval is for exactly the version of the routine that the owner was shown or read ([which version a decision is for](routines.md#which-version-a-decision-is-for)). Pebbo reads the devices first. If the routine was changed, deleted or replaced meanwhile, if the owner is another person by then or if the phone the yes came from is no longer paired, nothing is approved. Otherwise the routine becomes active, and the steps and the log entry are stored in the same step, or none of it is.
- An approval counts for what comes after it. A time that had passed when the owner approved does not start the routine later.
- A run that started before the routine was paused, approved again or replaced is not covered by an approval given since. Its remaining steps that need one wait.
- A run is covered by that approval only while all of it is the same: the routine is active, what starts it and its conditions are what they were, the person who approved it is still the owner, the tool is defined as it was, and the step reaches exactly the same devices under the same rules. The read-back alone is not enough. "Alles im Flur ausschalten" reads the same after a new device moved into the hall, but the step then waits for a new approval.
- A rule the owner sets later for a device or tool of an approved step makes the step wait again, also when the rule would relax it.
- Everything else a routine calls is held like any other call. Approving a routine does not give it the owner's rights.
- A script, a tool Pebbo does not know and a call without a current device list are never covered by a routine's approval.
- A request from a routine names the person who taught it as the one who asked, and the person whose permissions it runs with separately.
- To approve a routine again as it is now, pause it and resume it in the control centre. A routine that was approved before this was built has to be approved once more in that way.

## The log

Every request, decision, refusal, expiry, run, rule change and routine approval is logged with the time, the tool, the names of the devices, the person and the channel. The log never contains arguments. The arguments of a request are deleted when it closes, whatever the outcome. An expired request is closed the next time anyone asks for, lists or decides an approval, or when the core starts, so until then its arguments stay in the database. The log keeps its entries when the people or requests they name are removed. It holds the newest 5000 entries, so many refusals in a row can push older entries out.

## After restoring a backup

A backup holds the approvals as they were when it was made. Whatever was denied, withdrawn, used or tightened since is missing in it. A restore therefore has to meet these conditions:

| What the backup holds | After the restore |
| --- | --- |
| Waiting requests | Invalid. The core does this itself when it starts, so a restore must replace the database only while the core is stopped, and start it afterwards. |
| Calls that were running | Failed and never repeated, also done when the core starts. |
| Numbers of requests and rules | Never reused. A yes from a screen that was open before the restore finds no request. |
| Approved routines (`approval_grants`) | Must not count on their own, because the owner may have paused or changed a routine since. The restore has to delete them, and the owner approves the routines again. This is not built yet. |
| Versions of routines | Drawn again when the core starts, so no page or question from before the restore can decide about a routine. This also needs the core to be stopped while the database is replaced. |
| Rules, and which server is Home Assistant | Come back as they were in the backup. The restore has to show them to the owner to check, because a stricter rule made since is lost. This is not built yet. |
| Paired phones | A phone that was removed since is paired again. The restore has to let the owner check or end the pairings. This is not built yet. |

[Encrypted backups](backup.md) can be made and checked, but there is no command for restoring one until these conditions are met. The parts that are not built belong to backup and restore ([issue 48](https://github.com/FitimF13/pebbo/issues/48)).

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

The number of a request or a rule is a random whole number below 2^53. It says nothing about the order; the lists are sorted. A number the database cannot hold answers 422. A request someone may not see answers 404, one they may see but not approve 403, and one that is no longer waiting 409. An approval that turned out invalid answers 200 with the status `invalid`. The `arguments` of a request are `null` for someone who may not read them.

Whether a server is the home's Home Assistant is the field `home_assistant` of `/api/control/integrations`.

The TypeScript types are in [`packages/contracts/src/approvals.ts`](../packages/contracts/src/approvals.ts). The implementation is in [`core/src/pebbo/approvals`](../core/src/pebbo/approvals): `policy.py` judges a call, `service.py` holds and decides, `storage.py` keeps requests, rules and the log, `api.py` serves the routes. The service only acts when it is set as the registry's guard, which the core does at start. A registry built without it, as in some tests and tools, runs every call.

## What is still open

- **Screens.** The phone app does not show requests, so a request that an adult is to confirm can be decided there only through the API. The rules and the log have no screen yet.
- **What a call does, in words.** The API gives the tool, the devices and the arguments, but not the read-back Pebbo has for routines ("Haustür aufschliessen"). The control centre therefore shows `HassTurnOff` on a lock with a general note that this unlocks it.
- **Which request belongs to a held step.** The run log stores that a step was held, but not the number of its request. The control centre can only say what is known about the requests of this routine.
- **Failed or no answer.** A call that was never sent and one whose answer got lost both end as `failed`.
- **Changed routines.** A request made by a routine stays open when the routine is paused, changed or deleted, and a yes still carries it out. The control centre says so. It has to be turned down.
- **Telling the approver.** Only an open control centre says that a request waits. Push notifications are not built ([phone app](phone.md#what-is-still-open)).
- **Teaching routines** does not look at the owner's rules or at what starts the routine yet. A routine can be saved, and approved, whose step is then held on every run, for example "unlock the door when Jonas comes home". Pebbo does not say so when it asks.
- **Reading out routines** names what guards the home. A device of a kind Pebbo does not know, such as a siren in a room that is switched as a whole, is part of what the owner approves but is not named.
- **Cleaning up.** Expired requests are closed only when something asks for approvals.
- **Other integrations.** Only the device tools of the home's Home Assistant are judged by device. Tools of other MCP servers need the owner unless the owner makes a rule for them.
- **Messages to other people and handoffs between instances** do not use this service yet.
- **A real Home Assistant.** Everything is tested against local fakes with synthetic devices.

## Tests

`apps/web/src/control/Approvals.test.tsx` tests the control centre against a synthetic core: that the shared types have the fields, states and refusals of `api.py` and `storage.py`; what is shown and withheld in both languages; double clicks, two decisions at the same time and lists that arrive late; every kind of unclear answer, held keys and repeated clicks after it, several at once, in another section and with a late result; requests that are gone after a yes; refusals, expiry and rights that end while someone looks at a request; the hint in other sections; the focus; and that nothing reaches the browser's storage or log.

`core/tests/test_approvals.py` runs offline with the network guard, against a synthetic home whose read-backs come from the real code: what is held, refused and allowed; guests; expiry; denial and withdrawal; one run for two decisions at the same moment; every change that makes an approval invalid, also while Pebbo is reading the devices; phones that are removed or replaced; a call that is cut off; rules per tool and device and what they cannot relax, also while the devices are not known; routines whose room, devices, rules or start changed, and routines that a voice, a device or a hand starts; a late decision after a person was removed, a restart or a restored database; a log and database without arguments; and both APIs with their person checks. `core/tests/test_mcp.py` checks the device list of a fake Home Assistant MCP server, that it counts only once the owner named the server, and that an old list is not used after a failed reading. `core/tests/test_routine_chat.py` runs an approved routine in a simulated home and checks that it waits after its room changed.
