# Release notes

## 0.1.0 (first public release, in preparation)

Pebbo is a local-first desk companion that talks German, remembers each person in the household and acts through tools it picks from the conversation. Nothing leaves the home network unless the owner turns a feature on.

### Talk

- "Hey Pebbo" or "Pebbo" wakes it. After that the conversation flows without the wake word until Pebbo says goodbye or it goes quiet.
- Speech recognition with Whisper large-v3-turbo on an NVIDIA GPU (Whisper `small` on the CPU without one), answers from Ministral 3 8B through Ollama, a German voice from Pocket TTS.
- The speech models can be set to English per core with `pebbo setup --set language=en`. This is a first step: Pebbo still thinks and answers in German, and English was not tested with real models, see [speech language](running.md#speech-language). A Whisper model from a repository of your own is now written as `https://huggingface.co/<owner>/<name>`; `owner/name` alone is no longer downloaded, and network paths are refused for speech models and voices.
- Pebbo answers while it decides on actions and starts speaking at the first clause of its answer. In a first short series of 7 turns on the reference PC its first word came 2.21 s after the end of a sentence (median); the target of 1.5 s is not reached, and the state as released has not been measured. What it did is said right after the answer. If you say "Stopp" or something new before a device action was sent, it is not started, and Pebbo waits for words you have already begun. "Mhm" or "danke" does not cancel it. What was already sent to a device is not taken back.
- Pebbo aims for one or two short sentences, longer when you ask for more, and leaves out closing phrases.
- Interruptions work, "mhm" and "ja" do not stop Pebbo, "stopp" does.

### Remember

- Memories per person, told apart by voice (CAM++), with guest mode for unknown voices.
- Personal answers and actions need your voice in every part of that very sentence. When Pebbo is not sure who spoke, it answers that sentence on its own, without the conversation before it, and asks you to say a request again.
- Removing a person or their voice also ends their part of a running conversation. Nobody who joins later inherits it.
- Resetting a voice, switching voice recognition off or removing a person also ends the open requests to link a voice to them, for good. Introduce yourself again instead. So do new people without a profile whose request is still open: the control centre says so before you confirm. Requests left from an earlier version can only be rejected. After a rejection Pebbo makes no new request for that name in the same conversation.
- Conversation summaries quote what the person clearly said, so a mistake in an answer does not come back later. After "Vergiss das" earlier quotes are no longer used. Older summaries stay visible but unused.
- A corrected fact replaces the old one even when the two are almost the same text, if Pebbo was told word for word which fact no longer holds or if only a number in digits differs. A new number replaces the fact with the same words and never a similar one. If it fits several facts, or changes most of a short one such as a code, all stay. Facts told together, such as two times of day, do not replace each other unless one is named as outdated. A fact that is almost the same text as a stored one but for a word or a character is kept beside it instead of being dropped, so "Tochter Anne mag Pferde" is no longer taken for "Tochter Anna mag Pferde". A typing error can leave a second entry. When it keeps such a fact beside others, Pebbo says that it changed no earlier entry, except for something mentioned in passing. The old fact is replaced in one step, so it is never lost for a new one that could not be stored. Repeating a fact in the same words stores nothing.
- Reminders in natural language ("in zwei Minuten", "morgen um acht"). Pebbo says a due reminder only to the person it just recognised and when no other or unclear voice was heard, one reminder at a time, without a caption, and it stops when someone starts to speak. Otherwise and during quiet hours it waits in that person's phone app, and a reminder Pebbo said follows there after a few minutes, until it is acknowledged on the phone. See [delivering reminders](delivery.md).
- Pebbo never claims to have done something it has not done: spoken confirmations come from the tools that ran.

### Act

- Short timers for everyone who speaks to Pebbo, also guests: from 5 seconds to 2 hours, up to three per body, kept in memory only and ended with one spoken sentence at the body where they were set. See [timers](features.md#timers).
- Smart home and music through Home Assistant's MCP server (and Music Assistant inside it): Pebbo uses its tools like its own and knows the state of the devices. Any MCP server can be added in the control centre. See [smart home and music](smart-home.md).
- The home's Home Assistant is used only with the devices exposed to Assist. Its address may not be `/api/mcp`, which reaches every entity: the control centre, `pebbo setup` and `pebbo doctor` refuse it and say to use `/api/mcp/assist`. An entry stored like this before stays but is not connected, also when it is no longer named and after a restored backup, until its address is corrected with **Adresse ändern** and it is named again. A stored token stays with its address: another address needs its token typed again. The word **Als Home Assistant führen** and an allowed public address do not go along to another address or host either, and do not come back with the earlier one. An address that can be read as more than one server, for example with a backslash or a host written as an unusual number, is not taken and not used.
- In preparation: a Home Assistant and Music Assistant of Pebbo's own, in containers that only the instance's computer reaches and that have no way to the internet, with a local page that keeps their web pages from loading anything from the internet in the browser. See [home stack](home-stack.md).
- Routines taught in plain language ("Wenn ich gehe und niemand mehr da ist, schalte alle Lichter aus"), read back and saved only after a yes, by voice or in the phone app's chat. They run in the core, even without a language model.
- Limits of a routine are not lost in silence. Pebbo reads back every daily limit or gap that was named, understands words such as "einmal am Tag" or "twice", and says the days of every routine, also of those that start when someone comes or goes. It says so when it cannot do something yet, such as "every second Monday" or "not on public holidays". The control centre lists the days of each routine in German and English.
- A second look before devices are switched or routines change, so a question about a lamp does not switch it.
- Sensitive actions are held instead of carried out: locks, alarms, doors, gates, valves, scripts and anything Pebbo cannot judge wait for a one-time approval, which a voice can never give. The owner can set per device and per tool what needs one. Pebbo judges devices one by one only for the integration the owner named as the home's Home Assistant: an integration added before has to be named once in the control centre, and until then all its actions wait. A routine that reaches such a device is covered by the owner's approval of exactly those steps and devices, so a routine approved before has to be approved again. Only routines that a time, sunrise or sunset starts are covered. One that starts when someone arrives or leaves, or when a device changes, asks for an approval each time it reaches such a device. See [approvals](approvals.md).
- A decision about a routine counts only for the version you were shown or read. When it was changed, deleted or replaced since, also while Pebbo reads the devices for an approval, nothing happens and Pebbo or the control centre says so. A routine that is approved, resumed or replaced just after its time waits for the next one instead of starting at once. A control centre page that was open during the update has to be reloaded before it can change routines.
- A calendar per person with read-only ICS subscriptions, and a short morning overview when Pebbo first hears you on a day. See [routines, calendar and briefing](routines.md).

### Body

- A Pebbo body built from an ESP32-S3-BOX-3 with open xiaozhi-esp32 firmware and Pebbo's board code, a printable case with glowing wings, and a shopping list. The firmware is built from pinned sources and connects only to the core that was named when it was built. It has not been tested on a real body yet. See [hardware](../hardware/README.md) and [Pebbo bodies](devices.md).

### Phone

- A native iOS and Android app (Expo): pair it with a code or the QR code from the control centre, chat with Pebbo by text with the same personality and tools, and see your reminders and memories. Due reminders wait in the app until you acknowledge them, also those from before the update that were not acknowledged yet. Update the phone app together with the core: an older app can no longer acknowledge reminders. The app speaks German and English, uses the platforms' own tab bar, headers and buttons, and works with screen readers, large text and reduced motion. It connects only to a Pebbo on the local network. See [phone app](phone.md).
- The control centre shows how long a pairing code is still valid, as the core says, and why it ended. A code that is over cannot come back, also not after a restart or when the computer's clock is changed. Restarting Pebbo ends every open code.
- If the connection breaks off while pairing, the app says whether the phone is paired, and Pebbo removes a phone that never got its access. Update the phone app together with the core. A phone that was paired before the update and has never reached Pebbo since has to be paired again.
- The app has a tab for approvals: what waits for a yes, with the exact action, its devices, who asked and until when. Approving, turning down and withdrawing ask once more. If an answer is lost, the app says that it does not know the outcome and never sends a decision twice. Update Pebbo first, then the app: with an older Pebbo the tab says so. See [approving on the phone](phone.md#approving-on-the-phone).
- The settings of the app hold how Pebbo reaches you: "I am away", whether it says your reminders out loud, when they also come to the phone, and quiet hours.
- The app can be tried without a Pebbo: a demo with made-up data that sends nothing, asks for no permission and is gone when you leave it. Its chat has a few prepared answers and no language model. See [trying the app without a Pebbo](phone.md#trying-the-app-without-a-pebbo).
- The app no longer declares permissions it does not use: Face ID on iOS, and biometrics, drawing over other apps and shared storage on Android.

### Face and control centre

- Pebbo on the PC is one figure: its light, posture, face and a text all show whether it sleeps, wakes up, waits, listens, thinks, speaks, is muted or has a problem. Every problem says what to do about it.
- The face and the control centre are in German and English, with a switch, dates in the format of your region and light and dark colours. Pebbo itself and the texts it writes, such as routine descriptions, are German for now.
- Made for the keyboard and screen readers, in narrow and wide windows, and without animations if you prefer less motion. Pebbo can be muted from the control centre too, and waking up can be cancelled. The control centre also works in a window of 320 pixels with text at 200 %, and each error names the area it comes from.
- The control centre has an address for each section, says when something is loading, empty, not allowed or out of date, and asks before it deletes or disconnects anything. Nobody is suggested for an unknown voice, and a handoff counts as delivered only when the other instance confirmed it.

### More than one computer

- A second instance for the office with its own data. Handoffs between the two instances need an approval and reach only the person who asked, as a private reminder. Update Pebbo on both sides, disconnect the old pairing at both ends and pair them again: an earlier pairing stays listed but sends and receives no handoffs. See [office](office.md#upgrading-both-cores).
- Compute devices: Pebbo thinks on the best reachable computer and falls back to the always-on box. See [compute](compute.md).
- Outside providers, off by default: a person can allow Pebbo to hand questions about the world to a language model on the internet when they ask for it ("Frag draussen, warum …"), with an own address, an own key and a preview of exactly what goes out. A second switch lets hard questions go by themselves. Private questions, children, guests and everything Pebbo does stay at home, and the model at home answers when the provider does not. No provider was checked or tried, only a stand-in. See [outside providers](providers.md).

### Setup

- `pebbo setup` prepares an instance and can be repeated safely, `pebbo doctor` explains what is missing. Both have JSON output for agents. Nothing is downloaded without `--download-models`. See the [guide for the owner's agent](owner-agent.md).
- `pebbo serve` reads the stored settings and serves the built PC app without environment variables.
- After an update, a computer or setting with an address Pebbo no longer accepts is not used or contacted. You enter the address again in the control centre or with `pebbo setup --set`. `pebbo doctor` says separately whether Pebbo runs and whether its control centre can be opened, and checks no default in place of a setting or variable it cannot use. See [compute devices](compute.md#after-an-update-an-address-pebbo-no-longer-accepts).

### Security and privacy

- A network guard blocks every outbound connection in tests. Third-party software is audited for telemetry, see [third-party software](third-party.md).
- Access tokens of integrations, private calendar addresses and the token for a second instance are stored encrypted with a key that each instance keeps outside its database. `pebbo secrets migrate` encrypts what an earlier version stored, after a backup, and rewrites the database file so that it no longer holds the earlier values. `pebbo secrets rotate` changes the key. See [stored credentials](running.md#stored-credentials-and-their-key).
- `pebbo backup create` writes the database, its key and the settings into one file encrypted with a password, also while Pebbo runs, and `pebbo backup verify` checks such a file. `pebbo backup restore` puts it into a new directory. The restored instance starts only after you have reviewed its rules, services and settings and released it. Phones, bodies and other instances are paired again, routines are paused until you resume them, and voices are not restored: each person agrees again and introduces themselves anew. See [encrypted backups](backup.md).
- Requests to the language model and to another instance use no proxy, follow no redirect and connect only to addresses at home that were checked for that request. This holds for spoken answers, the app chat, decisions and handoffs.
- The control centre answers only on this computer and refuses requests from foreign web pages and requests with forwarding headers. A reverse proxy in front of the core is not supported: one that adds no such headers is not recognised. Validation errors do not repeat what was submitted, and an error attached to a log line shows only its type and code location. Bodies, phones and instances pair with single-use codes; guessing a code withdraws it. On Windows the network guard also covers asyncio connections.

### Known limits

- The body firmware and case are not yet verified on a printed and assembled unit. The supplied STL files should not be printed yet: the [print list](../hardware/print-list.md) names the errors found in them.
- The PC app was tested in jsdom and in a browser with a synthetic core and microphone, not yet with a real screen reader. A screen reader on loudspeakers can wake Pebbo and be taken for a person in an open conversation, so use headphones.
- The token of a Pebbo body is stored in the database as it was issued, not encrypted or hashed. Protecting it is part of the privacy review in [issue 41](https://github.com/FitimF13/pebbo/issues/41).
- The key for the stored credentials is protected by the access rights of its file only. `pebbo secrets migrate` cannot remove earlier values from backups made before it, or from places of the disk the database once used, and it does not look for remains of credentials that were all removed before it ran, see [stored credentials](running.md#after-updating-from-an-earlier-version).
- A backup is restored on the command line only, and moving an instance to another computer this way has been tested with made-up instances only. Models, other services such as Home Assistant and `PEBBO_*` variables are not in it.
- A handoff that was not confirmed cannot be sent again. An invitation code for another instance is no longer shown after leaving the section.
- The iOS app store submission follows later; the texts and the open steps, such as an app icon, are in the [release checklist](store.md). The phone app works only on the home network and has no push notifications yet. Its native tab bar, headers and buttons are not yet checked on a device, and Pebbo's own answers are German in both languages of the app.
- Approvals can be decided in the phone app. The control centre has no screens for them or for the owner's rules yet. Only an open app announces a waiting request, which expires after five minutes.
- Pebbo cannot see what a Home Assistant script or a tool of another server does. A rule for such a tool holds for its name, description and parameters, not for its content. A relay listed as a switch counts as a switch, whatever is wired to it.
- Home Assistant, the routines and ICS subscriptions are tested against local fakes only, not yet against a real Home Assistant or a real calendar feed. Device-state triggers for routines are not yet connected to Home Assistant.
- How often the local model gets the routine dialogues right is not measured yet, see [the routine probe](routines.md#checking-it-with-a-real-model).
