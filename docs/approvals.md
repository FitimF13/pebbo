# Approvals

Some things Pebbo can do concern more than the person who asked: opening the front door, switching off the alarm, running a script nobody can look into. Pebbo does not do these on a spoken sentence. It holds the call and asks the right person to approve exactly this call, once, on their paired phone or in the control centre.

This page describes what is built: the service in the core, its API and the [tab in the phone app](phone.md#approving-on-the-phone). It also describes the [section in the control centre](#deciding-in-the-control-centre) where the owner decides. The owner's rules and the log have no screen yet, see [what is still open](#what-is-still-open).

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

The owner's word is for that entry at that address. After the address changes it has to be given again, also when the earlier address comes back. It is not accepted for Home Assistant's address that reaches every entity, `/api/mcp`: devices are judged by what is exposed to Assist, see [the address of the home's Home Assistant](smart-home.md#the-address-of-the-homes-home-assistant). Every call to a server without it waits for the owner, whatever the tool is called. An integration that was added before this existed has to be named once, otherwise all its actions wait.

## What needs an approval

Pebbo judges a call by the tool, by the devices its arguments reach in the integration's own device list, and by the owner's rules. It does not trust what the language model or a server says about a call.

- **Pebbo's own tools** (memories, reminders, routines, calendar) run without an approval. Their permissions are checked by the registry as before.
- **Device actions of Home Assistant** are judged by the devices they reach. Lights, switches, fans, media players, climate devices, humidifiers, vacuum cleaners, lawn mowers and covers that only shade a room (blinds, shutters, awnings, curtains) run at once. Locks, alarms, every other cover (garage doors, gates, doors, windows and covers of a kind nobody named), valves and every device of a kind Pebbo does not know need the owner.
- **A call that reaches several devices** needs what its strictest device needs. "Mach im Flur alles aus" reaches the lock in the hall, so it is held. Arguments Pebbo cannot check against the device list are ignored, which can only make a call reach more devices in Pebbo's eyes, never fewer.
- **Reads, lists and timers** of Home Assistant run at once.
- **Scripts, and tools Pebbo does not know**, need the owner. This includes every tool of another MCP server, also one the server marks as read-only: Pebbo cannot verify that.
- **Without a current device list**, every device action needs the owner, even for a lamp and whatever a rule allows. A request to play something at the home's Home Assistant is refused instead, see below. A list is current for 30 seconds. If reading it fails, the devices read earlier are not used for this decision. An unavailable list at dispatch stops a protected device action, even after a yes.
- **A device that is not in the list** is refused ("Dieses Gerät finde ich nicht.").
- **A request to play something** at the home's Home Assistant has to reach exactly one available player of the list, otherwise it is refused with the reason and nobody is asked to approve it, also when the list cannot be read or the server offers none. A [rule that refuses](#the-owners-rules) the tool or the player comes first, without a word about the players. See [choosing a player](smart-home.md#choosing-a-player).
- **Guests** are refused as soon as a call would need an approval. No request is stored for them.
- **Actions the agent chose on its own**, without the person asking, are dropped quietly instead of opening a request.

Two limits of this judgement are worth knowing:

- **A switch is a switch.** Pebbo cannot see what is wired to it. A relay that opens a door, exposed as a switch, runs like a lamp. The same goes for heating, mowers and vacuum cleaners in the hands of children. Give such a device a rule, or do not expose it to Assist.
- **The device list is Home Assistant's.** Pebbo knows the devices Home Assistant lists for Assist. Whether a call for a whole room reaches something Home Assistant does not list there has not been checked against a real Home Assistant.

## The owner's rules

The owner can set what a tool, a device, or a tool on one device needs: `allow`, `confirm`, `owner` or `refuse`. A device is named as in the device list. When several rules apply to a device, the strictest counts.

- A rule can always make things stricter, for every device with that name.
- A `refuse` rule is the whole answer. A call to a refused tool, or a device action of Home Assistant that Pebbo knows and that names a refused device, gets "Das darf ich nicht." and the reason `rule` in the log, whatever else is true of it: whether such a device is listed, in which room the call looks for it, whether it is available and whether the device list can be read. A rule for a device is found by the name the call asks for. A call that reaches the device only through its room or another of its names is refused the same way once the device list shows that; while the list cannot be read, such a call is treated like any other without a list. For any other tool, such as a script or a device action Pebbo does not know, Pebbo cannot tell what a name in the call means. A rule for a device does not apply to it, so it needs what it needs without that rule. A rule for that tool can refuse it.
- A rule relaxes only the one thing it was made for: a tool as it was defined then, and one device of the same integration, kind and room that is the only one with its name. When another kind of device takes the name, the device moves to another room, a second device gets the same name, the name belongs to a device of another integration, or the integration gets another address or name or is removed, the rule stops relaxing anything until the owner sets it again. The rule list marks such a rule as not current.
- A rule for a name that no device or several devices have when the rule is made relaxes nothing.
- No rule lets a lock, an alarm, a valve or a cover that does not just shade a room act without an approval. The owner can relax these to `confirm`, so adults confirm on their own phone, but a voice alone never moves them.
- A rule relaxes no device action whose devices Pebbo cannot work out, because a lock may be among them. That is so for a server that is not named as the home's Home Assistant, for a Home Assistant that offers no device list, while the list cannot be read, and for a device action of Home Assistant that Pebbo does not know. Each such call needs the owner, also with an `allow` rule for the tool. A request to play something at the home's Home Assistant is refused then, with or without a rule.
- What a script or a tool of another server does, its name does not tell. An `allow` rule for one is the owner's own statement that it may run on a spoken sentence, also if it moves a lock.

When upgrading from a version that saved only a shortened MCP name, Pebbo checks [which server offered the tool](smart-home.md#other-mcp-servers). It carries a rule for that tool over once, at the first unambiguous match, only if the recorded definition still fits. Until then, and if it does not fit, the rule can make things stricter but relaxes nothing.

What a rule knows of a tool is its name, description, parameters, permission and the settings of its server (never the token), as of the last time the server listed its tools. Pebbo does not see what a tool does. A script that is changed in Home Assistant while all of this stays the same is still the tool the rule was made for. An `allow` rule for a script is therefore also the owner's trust in whoever can edit that script.

Rules are set in the control centre API. They are part of the owner's settings and can only be changed on the computer that runs the core.

## Who approves

- With `owner`, the owner approves: on their paired phone, or in the control centre.
- With `confirm`, the person who asked confirms on their own paired phone, if they are the owner or an adult and the call uses their own permissions. Otherwise the owner approves: for children and colleagues, for someone without a paired phone that has [confirmed its pairing](phone.md#when-the-connection-breaks-off-while-pairing), and for a call that runs with someone else's permissions.
- Only the person the request was meant for can approve it. The owner cannot confirm for an adult, but can turn the request down.
- The person who asked, the intended approver and the owner can each end a waiting request. When the person who asked does it, the request counts as withdrawn, or as turned down if they were also the one to approve it.
- Without an owner nobody can approve, and the call is refused.
- A person can have five requests waiting. Further ones are refused until some are decided. Held steps of a routine count for the person who taught it.

An approval belongs to a person, not to one of their phones: any phone paired for the approver can decide, also one paired after the request was made. The phone a decision comes from must be paired at the moment the decision takes effect. If a request went to the owner because the person who asked had no phone to confirm on, and such a phone is paired and confirmed while the request waits, the owner's yes is refused and nothing runs. The person asks again and then confirms it themselves.

Some tools select an entry when the person asks, such as the appointment or the reminder to cancel. A request stores the words of a call and not that selection, so an approval could later reach another entry. If a rule asks for `confirm` or `owner` for such a tool (`Tool.prepare`), Pebbo makes no request. It refuses the call and says where it can be done: "Diesen Termin kannst du nur im Kontrollzentrum löschen." or "Diese Erinnerung kannst du nur in der App oder im Kontrollzentrum absagen." The rule stays in force, and `refuse` still refuses.

The same applies to `forget`. A request has neither the sentence that authorised forgetting nor the exact version of the fact. Pebbo asks you to delete it in the app yourself. It stores no extra sentence and shows no request to anyone else. Forgetting in the same turn still follows the [usual checks](forgetting.md) when no rule requires approval.

What a person told one of Pebbo's own tools, such as the text of a reminder, is shown only to that person. If the owner made a rule that holds such a tool, the owner decides whether it runs without reading what it was given.

## Deciding in the control centre

The section **Freigaben** (`#/control/approvals`), in German and English, acts for the owner on the computer that runs the core.

- **Every section** says when requests wait for the owner's yes, also to screen readers. It gives only how many there are, and says so when nobody knows whether something waits. Following the link, opening a request or changing the section decides nothing.
- **The list** gives each request a number that counts on this page only, and shows the tool, the state and the times, without people, devices or arguments. What expires first comes first, so a new request never moves the others.
- **The details of one request** show who asks, whose permissions the call uses if that is someone else, where the request came from, the tool and its integration, the devices with their kind and room, the exact arguments, why it needs an approval, who can say yes and until when. All of it is shown as text, with invisible characters and characters that change the direction of writing spelled out. Arguments the core withholds are called withheld, which is not the same as a call without arguments. A browser rounds whole numbers beyond 2^53, so the page says when one may not be shown exactly.
- **Yes and no** appear only while the core says that the owner may decide this way. For a request that an adult confirms on their own phone, only the no is there, and the page says that the yes has to come from the [phone app](phone.md#approving-on-the-phone). When the time is up or the right is gone, so are the buttons, and the focus stays in the details. While the core does not answer, they do nothing.
- **One click sends one decision.** For 0.7 seconds after a button appeared or changed, or after a note, a request or a new voice above moved it, the buttons do nothing, and each click in that time starts the wait again. A key that is held down counts once. Another request can be decided while a slow call still runs.
- **What came of it:** carried out, not sent, error reported, result unknown, turned down, withdrawn, expired and no longer valid are told apart, for the requests of the last 24 hours. After a tool error or an unknown result, check the device yourself before acting again. A request that is no longer valid says why, in the list as well: its routine was changed, paused or deleted, a voice it relied on was deleted, a device is no longer paired, a rule or a tool changed, and so on. A reason that this version of the page does not know gets a general sentence.
- **Without a clear answer** to a decision (no connection, an error in the core, an answer that does not fit), the page claims nothing and sends nothing again. It reads the list and shows what the core has stored. If the request is still open, yes and no come back only after a press on **Neu entscheiden**, also after a refusal.
- **Each message names its request** by number and time, never by its content. Warnings about several requests stand side by side in every section, until someone closes them or the core says what holds. A success about one request does not remove the warning about another, and the successes of several requests stand below each other, each for five seconds. A result that the core gives only later is announced too.
- **A request that disappears after a yes** may have run: the core removes requests together with a person they name, also while the call runs, and then answers 404. The page says that the result is unknown.
- **A request from a routine** says that a yes is for this one step, and that the core first checks whether the routine is still active exactly as it was for the request ([a held step](#a-held-step-of-a-routine)).
- **Held steps in the run log:** the log says that a step was held during the run. It adds whether a request of this routine is open, running or ran after a yes in the last 24 hours, whether one ended with a restart, or that this is not known. It names neither the step a request belongs to nor claims that nothing happened afterwards.

The page keeps requests in memory only. Nothing of them is written to the browser's storage, its log or the address.

When something goes by itself that has the focus, such as the hint after the last request expired or a warning whose result has come, the focus goes to the title of the section or to the request, never to the start of the page. That holds while another window is in front, too. Whoever has left the button or the link before is not moved.

## What an approval is bound to

A request stores the exact tool and arguments, the devices they reach, the person whose permissions the call uses, the person who asked, the intended approver, the roles of all three, where the request came from, the pairing of the phone or body it came from, the version of the routine whose run asked, the people whose recognised voice caused it, and the definition of the tool with the settings of its source.

When the approver says yes, Pebbo checks the tool, the people and their roles, the rules, the deciding phone and the phone or body that asked. Both pairings are recognised by the hash of their token, never by their number, which a later one can get. If anything differs, the approval is invalid and nothing runs: a rule that changes what the call needs, a device that was added, removed, moved or replaced, a tool that changed, disappeared or was registered again in the meantime, a changed server setting, a changed role, a new owner, a requesting phone or body that is no longer paired, a voice that was deleted ([a request a voice caused](#a-request-a-voice-caused)), or a routine that is no longer active as it ran ([a held step](#a-held-step-of-a-routine)). The log says why. The person then asks again and gets a request for what is true now. Only a tool that by now selects an entry (`not approvable`) gets no new request: that is done in the control centre. A phone removed before its decision counts cannot decide. If it is removed after the yes counts but before dispatch, that yes is spent and no action is sent.

If nothing changed, the approval is used up in one database step and the stored call runs once, at that moment. Connecting to an integration takes a moment too. So all of this, except the device list, is read once more when the connection stands, right before the head and right before the content of the call are sent, with nothing waited for in between: both pairings, the people and their roles, the rules, the routine a held step belongs to, the voices behind the request, and the tool with the settings of its source. The five minutes of the request are checked there as well: a yes that came in time sends nothing once they are over. For an approved Home Assistant device action, Pebbo first loads the tool schemas in the sending connection. It then reads the inventory once and sends the action with no other request in between. The last checks judge the exact targets and current policy by this reading. The home can still change after that reading. The list cannot distinguish two devices with identical names, rooms and kinds. The same holds when the server redirects the call to another path on the same host, or from `http` to `https` on the same host with the default ports. A redirect to another host is not followed. If something ended by then, the call goes no further: the address that would carry it out gets no complete call. If the first address already received the action, the approval ends as `failed` with result `unknown`. A redirect cannot prove that the first address did nothing. Check the device before asking again. A step of a routine that needed no new approval shows this in the run log as `effect unknown`. Reading the devices has a time limit of its own, so a slow list leaves the action its full six seconds. Once the call was sent, the approval ends as `done` or `failed`, whatever ends while the server carries it out. Two decisions at the same instant cannot both win. Whatever a client sends along with its decision is ignored: a decision names a request, and what runs is what the core stored.

- A request ends at its displayed deadline or after five minutes of elapsed time, whichever comes first. After that it has expired, also for a call that was approved in time but has not been sent yet.
- A request does not outlive the core that made it. When the core starts, every request that was still waiting is invalid. Its result is unknown because a backup can predate a decision. Check the device before trying again.
- Pebbo draws a random number between 1 and 2^53 − 1 and reserves it in the same database step as the new request or rule. A collision or a failed draw stops the change, including replacing a rule. No previous decision or rule changes. The API answers 503 for a rule it cannot number. Pebbo keeps just the numbers in `approval_ids`, even after removal, so that table grows by one number per new request or rule. An upgrade remembers all the numbers still in requests, rules and the log. A restored copy keeps the numbers it knows. Numbers lost before an upgrade or issued after a backup are protected only by chance, with one chance in 2^53 − 1 per draw of matching any particular missing number.
- A call that fails is not tried again. Its approval is used up. That includes a call whose answer got lost: it ends as `failed`, and nobody knows from that whether it took effect. The log distinguishes `not_sent` (the action body never started), `rejected` (the tool reported an error) and `unknown` (the body may have left and no usable reply arrived). Sending headers or reading the list of devices does not send the action.
- A call that was sent is not taken back. If the phone is unpaired, a rule changes or the routine is paused after that, the approval ends as `done` or `failed`, as the integration answered.
- A call that is cut off, or that was running when the core stopped, is marked as failed and never repeated, because nobody knows whether it took effect.
- Removing a person also removes their approvals. If a device already accepted a call, it may still act. The decision then returns 404 and both clients warn that the action may have happened. A replacement profile with the same number sees no such request.

A call that needs no approval is checked the same way right before it runs: the tool must still be the one that was checked, the phone still paired and the person still allowed. Otherwise Pebbo says "Das hat sich gerade geändert. Sag es bitte noch einmal." or does nothing. For an integration this is checked again right before the call is sent, together with the rules and settings that let it run without an approval, and with the same device list used to judge the call. An ordinary action such as turning on a lamp can use a list less than 30 seconds old. Its targets can change during that interval or while Pebbo connects. Otherwise Pebbo reads once in the sending connection. Playback, a call after waiting for speech and a step covered by an earlier approval always need this fresh reading. If a rule forbids the call by then, Pebbo says "Das darf ich nicht." as for every forbidden call, and if no single player is available any more, it says why.

## Routines

A routine is not a way around this. Its tool actions pass the same check on every run.

- When the owner approves a routine, on their phone or in the control centre ([safety rules](routines.md#safety-rules)), Pebbo remembers each step it spelled out, together with the devices the step reaches in a device list read at that moment, what they need and the rules that apply to them.
- Only a routine that the clock starts is covered: a time, sunrise or sunset, with no other conditions than weekdays, a time window and quiet hours. Pebbo notices that someone arrives, leaves or is at home by their voice, and a device that starts a routine may be one that anyone can switch by voice. A voice never approves anything, so steps that need an approval wait on every such run, also when the owner approved the routine. Steps that need none run as always.
- The approval is for exactly the version of the routine that the owner was shown or read ([which version a decision is for](routines.md#which-version-a-decision-is-for)). Pebbo reads the devices first. If the routine was changed, deleted or replaced meanwhile, if the owner is another person by then or if the phone the yes came from is no longer paired, nothing is approved. Otherwise the routine becomes active, and the steps and the log entry are stored in the same step, or none of it is.
- An approval counts for what comes after it. A time that had passed when the owner approved does not start the routine later.
- A run that started before the routine was paused, approved again or replaced is not covered by an approval given since. Its remaining steps that need one are not carried out and ask for nothing, see [a held step](#a-held-step-of-a-routine).
- A run is covered by that approval only while all of it is the same: the routine is active, what starts it and its conditions are what they were, the person who approved it is still the owner, the tool is defined as it was, and the step reaches exactly the same devices under the same rules. The read-back alone is not enough. "Alles im Flur ausschalten" reads the same after a new device moved into the hall, but the step then waits for a new approval.
- Before sending the step, Pebbo checks whether the routine, the owner, the tool and the rules still allow it. This check uses the device list already read for the call. A device change during connection setup may go unnoticed. A request to play something on Home Assistant has a separate check of the player in that connection.
- A rule the owner sets later for a device or tool of an approved step makes the step wait again, also when the rule would relax it.
- Everything else a routine calls is held like any other call. Approving a routine does not give it the owner's rights.
- A script, a tool Pebbo does not know and a call without a current device list are never covered by a routine's approval.
- A request from a routine names the person who taught it as the one who asked, and the person whose permissions it runs with separately.
- To renew an ordinary approval, pause the routine and resume it in the control centre. For an older routine marked for review, follow the steps below instead.

### Reviewing an older routine

An update leaves each routine's status unchanged. The control centre and chat show notices based on the last known devices. Resuming a routine that needs no owner decision also uses this list without waiting for a service. Resuming does not approve an unknown target. Before a run, Pebbo refreshes its device context. If an older step that Pebbo can read back now reaches a protected device without a record of that check, the routine waits for the owner's review. The same goes for a step whose read-back names a protected device in the same room, for example a garage door beside the blinds it closes. Even the last known list can show this when the service is offline. If the list is missing or no longer contains the device, the control centre says that it cannot check the step yet.

Some actions always need their own approval when they reach a protected device. For example, Pebbo cannot read back Home Assistant's `HassCloseCover` action for a garage door. It asks for approval each time the step comes up and lets independent steps run. A preview for another step in the routine also shows which actions will ask each time. Approving the routine gives these actions no standing permission.

1. Choose the integration that is your home's Home Assistant. In the control centre, open **Routines** and choose **Review devices** (**Geräte prüfen**).
2. Read the schedule and each current step. Check every device, including its room and kind. The earlier wording alone can be out of date. If a step cannot be checked, check the connection and rules. If the target remains unclear, create the routine again.
3. Choose **Approve these steps** (**Diese Schritte freigeben**) only if they are right. Pebbo reads the devices again. A different tool, rule, target, owner or version invalidates the decision. If the step did not record which MCP server it meant, this approval also ties it to the tool shown. A step tied to another tool stays blocked: teach that routine again. Review the new preview before deciding again.

Approval starts no action. The next scheduled run still has to pass the usual checks. A routine that depends on presence or a device still asks separately for each protected call. After a pause or a restore the same review is required again.

The preview includes reminders, speech and other steps without a device. A timer saved in an older routine still needs a conversation to announce its end. Ordinary light and heating steps can specify just a brightness on one floor or a temperature. A protected step that Pebbo can approve in advance needs an unambiguous selection by name, room or device type. If a field such as a floor or label cannot be checked against the device list, the preview identifies it and blocks that approval.

Pebbo compares the names, room, type and device class in the integration's overview. Only the new review of older steps also binds any `unique_id`, `device_id` and `entity_id` the integration supplies. Earlier grants keep their original checks. If the integration provides no distinguishing identifier, a replacement with the same details looks identical. An entity name can itself be reused. A check can only reflect what the integration reported when Pebbo read the list.

### A held step of a routine

A step that is held belongs to the run that asked for it, not to the number of the routine, which the database gives out again after a routine was deleted (decision 130).

- The request names the [version](routines.md#which-version-a-decision-is-for) of the routine that ran. It can be approved only while the routine with that number is active in exactly that version.
- Pausing the routine ends the request, and resuming it does not bring it back, because the routine then has another version. So does every change, approving it again, deleting it and replacing it by another routine, also by one with the same number, time and step. If the routine runs again later, its approval decides whether the step asks again. Resuming it in the control centre approves it anew, resuming it on the phone, in the chat or in the list of routines, does not ([safety rules](routines.md#safety-rules)). A routine that was deleted never asks again.
- Pebbo checks this three times: when the request is made, when the yes arrives and right before the call is sent. A step of a run whose routine has already changed is not carried out and opens no request; the run log shows it as `refused`.
- Such a request is closed as `invalid` the next time anyone asks for, lists or decides an approval, or when the next request expires. Nobody has to turn it down. A yes for it answers 409, and a yes that arrives while the routine changes answers 200 with the status `invalid` and the outcome `routine`.
- A request of a routine that names no version cannot be checked and approves nothing. That is so for one stored before versions were kept. It ends with the start of the core anyway.
- Everything else stays as it is: a request from a conversation or a phone's chat is not touched by any of this, and a request of a routine that did not change is approved and run once like any other.

## A request a voice caused

Some requests exist only because Pebbo recognised someone's voice: they asked aloud, or a routine ran because they were heard. The second kind is a routine that starts when they come or go, or one with the condition that they or someone are at home.

- When that voice is reset, its recognition is paused or switched off or the profile is removed, the request ends as `invalid` with the outcome `voice`, in the same database step. Neither the outcome nor its log entry names the person. A request the person made themselves is removed with their profile, and only the log entry stays.
- For the condition that someone is at home, everyone who was at home when the routine ran is enough alone. The request stays valid while one of these voices is left and ends with the last one. Whoever comes home later does not count. Every condition of a routine, and the voice that started it, needs a voice of its own: "Jonas is at home" ends with Jonas' voice, whoever else is there.
- Voices that were stored in a way Pebbo cannot read count as gone.
- A yes that already counted does not help: the last check before the call is sent finds the voice gone, and nothing is sent. A call that was sent stays sent.
- A voice that is stored again, or someone new with the same number, does not bring the request back.
- A request from a phone's chat does not rest on a voice, and neither does one of a routine that the clock starts without such a condition. Both stay valid, and so do requests that another voice caused.

## The log

Every request, decision, refusal, expiry, run, rule change and routine approval is logged with the time, the tool, the names of the devices, the person and the channel. The log never contains arguments. Neither do the lines the approvals write about a request, at any log level: they name it by its number, the tool and a code. A call to an integration is logged as made, never with what it was given or what the server answered ([smart home](smart-home.md#troubleshooting)). A request that became invalid says why in a word or two: `pairing` (the phone or body it came from), `approver` (the phone or the person the yes came from), `routine` (the routine whose step was held is no longer active as it ran), `voice` (the recognised voice that caused the request was deleted), `person`, `tool`, `permission`, `restart` (the core started again), `no overview` (the device list could not be read), `expired` (the five minutes ended after the yes, before the call was sent), `not approvable` (the tool selects an entry or needs the sentence it was asked with, which a request cannot store), or `changed` for a role, a rule, a device or a setting. If the call was stopped after the yes, right before it was sent, this entry follows the one for the approval. A call that was sent is logged as `executed` or `failed`. Pebbo clears the stored arguments when a request closes. While an approved call runs, both screens still show them. They go when it ends, or at the next start if the core was stopped. While requests wait, a timer checks for clock changes every second. Expiry and its log entry share one database transaction. If any cleanup step fails, the timer retries after one second. Shutdown closes open requests. Startup also closes them after a crash. Run only one core per data directory. Removing a profile clears its person number from the log. An upgrade does the same for profiles removed before. If such a number already belongs to someone new, older entries can still name that person, because nothing tells the two apart. If a request disappears with a participant while the call runs, the log keeps the result without attributing it to another person. It holds the newest 5000 entries, so many refusals in a row can push older entries out.

## After restoring a backup

A backup holds the approvals as they were when it was made. Whatever was denied, withdrawn, used or tightened since is missing in it. So [`pebbo backup restore`](backup.md#restore-a-backup) takes out what must not count any more, and the owner reviews the rest before the instance can start (decision 120):

| What the backup holds | After the restore |
| --- | --- |
| Waiting requests | Invalid and logged, without their arguments. Their result is unknown. The core does the same when it starts. A request of a routine would not count either way, because the versions of the routines are drawn again. |
| Calls that were running | Failed and never repeated. |
| Numbers of requests and rules | Numbers recorded in the backup stay reserved. Rules get new numbers. A backup cannot exclude a chance match with a number issued after it was made. Close old screens and open the list again. |
| Approved routines (`approval_grants`) | Deleted, and every routine is paused, because the owner may have paused or changed one since. The owner must [review older routines](#reviewing-an-older-routine) again. Other routines that need approval get it with **Freigeben und fortsetzen** (**Approve and resume**) in the control centre. |
| Versions of routines | Drawn again, so no page or question from before the restore can decide about a routine. |
| Rules, and which server is Home Assistant | Come back as they were in the backup. The review shows each of them, because a stricter rule made since is lost, and the owner can leave out what is not right. |
| Paired phones | Ended, because a phone that was removed since would be back. Every phone is paired again. |

This holds for `pebbo backup restore`. Whoever puts a copy of the database in place by hand gets back everything in it, except open requests and running calls, which the core ends when it starts.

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

The number of a request or a rule is a random whole number below 2^53. It says nothing about the order; the lists are sorted. A number the database cannot hold answers 422. A request someone may not see answers 404, one they may see but not approve 403, and one that is no longer waiting 409. An approval that turned out invalid answers 200 with the status `invalid`, also when the yes had counted and the call was stopped right before it was sent. The `arguments` of a request are `null` for someone who may not read them.

The types for the app and the control centre are in [`packages/contracts/src/approvals.ts`](../packages/contracts/src/approvals.ts). `reason` and `outcome` are codes. A client must expect codes it does not know, and an empty `outcome`: only a request that ran or became invalid has one. For an invalid request it is the word from [the log](#the-log). An answer that does not arrive says nothing about whether the decision counted, so a client asks for the list and does not send the decision again.

Both routes include `dispatch`. It is `null` while waiting or running, `completed` on success, `not_sent` if the action was stopped before dispatch, `rejected` on a tool error and `unknown` if the result cannot be established. A request voided on restart stays `invalid` in the log. Both routes report `status: "failed"`, `outcome: "restart"` and `dispatch: "unknown"` because older clients promise that an invalid request never ran. For a failed call, a missing or unrecognised value also means unknown. Earlier clients can still read `status` and `outcome`.

Whether a server is the home's Home Assistant is the field `home_assistant` of `/api/control/integrations`. A change of an entry names the address it was shown with in `shown`. If the entry has another one by now, the answer is 409 and nothing changes.

The implementation is in [`core/src/pebbo/approvals`](../core/src/pebbo/approvals): `policy.py` judges a call, `service.py` holds and decides, `storage.py` keeps requests, rules and the log, `api.py` serves the routes. The service only acts when it is set as the registry's guard, which the core does at start. A registry built without it, as in some tests and tools, runs every call.

## What is still open

- **Rules and the log** have no screen, neither in the control centre nor in the phone app. Rules can be set only through the API above.
- **What a call does, in words.** The API gives the tool, the devices and the arguments, but no effect. The phone app words the actions it knows by itself. The control centre shows the tool as it is, such as `HassTurnOff`, with a general note that this unlocks a lock.
- **Which request belongs to a held step.** The run log stores that a step was held, but not the number of its request. The control centre can only say what is known about the requests of this routine.
- **Telling the approver.** Only an open phone app or an open control centre announces a waiting request. A request lasts five minutes, so one that is made while both are closed often expires. Push notifications are not built ([phone app](phone.md#what-is-still-open)).
- **Teaching routines** does not look at the owner's rules or at what starts the routine yet. A routine can be saved, and approved, whose step is then held on every run, for example "unlock the door when Jonas comes home". Pebbo does not say so when it asks.
- **Reading out routines** names what guards the home. A device of a kind Pebbo does not know, such as a siren in a room that is switched as a whole, is part of what the owner approves but is not named.
- **Other integrations.** Only the device tools of the home's Home Assistant are judged by device. Tools of other MCP servers need the owner unless the owner makes a rule for them.
- **Messages to other people and handoffs between instances** do not use this service yet.
- **A real Home Assistant.** Everything is tested against local fakes with synthetic devices.

## Tests

`apps/web/src/control/Approvals.test.tsx` tests the control centre against a synthetic core: that the shared types have the fields, states and refusals of `api.py` and `storage.py`; that every reason for a request and for its end has a text, and codes of a later core a general one; what is shown and withheld in both languages; double clicks, two decisions at the same time and lists that arrive late; every kind of unclear answer, held keys and repeated clicks after it, several at once, in another section and with a late result; requests that are gone after a yes; refusals, expiry and rights that end while someone looks at a request; the hint in other sections; the focus, also when the hint or a warning goes by itself; and that nothing reaches the browser's storage or log.

`core/tests/test_app_contracts.py` holds the shared types against real answers of the app routes and of the routes of the control centre. The tests of the tab are listed under [phone app](phone.md#tests).

`core/tests/test_routine_upgrade.py` upgrades an earlier routine table with two paired phones and a local home, checks the preview through a change of room and a new approval, counts calls at scheduled times across a restart, then restores a backup and pairs both phones again. It also changes rules, tools, the owner and the version, tests an ambiguous device and an interrupted approval, and checks that presence never gives a standing approval.

`core/tests/test_approvals.py` runs offline with the network guard, against a synthetic home whose read-backs come from the real code: what is held, refused and allowed; guests; expiry; denial and withdrawal; one run for two decisions at the same moment; every change that makes an approval invalid, also while Pebbo is reading the devices; phones that are removed or replaced; a call that is cut off; a tool that waits before it acts; rules per tool and device and what they cannot relax, also while the devices are not known; routines whose room, devices, rules or start changed, and routines that a voice, a device or a hand starts; a late decision after a person was removed, a restart or a restored database; a log and database without arguments; and both APIs with their person checks. `core/tests/test_last_check.py` changes a pairing, a person, a role, a rule, a tool, a server, a routine or a player, or lets the time of a request run out, while the real client connects to a fake server, and checks that the call never arrives there. `core/tests/test_held_steps.py` runs the real core against a stand-in MCP server on this computer that counts what reaches it: a routine that was paused, resumed, changed, deleted or replaced under the same number before the yes, while the devices are read and while the core connects, through the control centre and a paired phone; exactly one call for a request that did not change; a call that is on its way; a lost answer; a phone that is unpaired and an owner who is replaced while the core connects; a voice that is reset, switched off or removed with its profile before the yes, while the core connects and while its routine runs, one or all of several people at home, and the requests that stay valid then; another start of the core; a database from before requests named a version; and the lines the core writes at `DEBUG` for a call that worked, was refused while connecting, was not sent, failed or got an answer nobody can read. `core/tests/test_players.py` checks the choice of a player and the one answer to a forbidden call at a synthetic home. `core/tests/test_mcp.py` checks the device list of a fake Home Assistant MCP server, that it counts only once the owner named the server, and that an old list is not used after a failed reading. `core/tests/test_routine_chat.py` runs an approved routine in a simulated home and checks that it waits after its room changed.
