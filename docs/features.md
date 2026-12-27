# Features

This document describes what Pebbo is meant to do and the rules each capability follows. Not everything is built: **Current state** and **Not built yet** mark the difference, and the [acceptance overview](acceptance.md) says what was shown and how. The [architecture](architecture.md) describes how it is built. Examples use German phrases where they matter for speech, with English translations.

## Conversation

- **Wake word:** "Hey Pebbo" starts a conversation. A usual goodbye or thanks with its name ("Okay, tschüss Pebbo", "Thank you, Pebbo") does not, but an unusual wording still can. A visible and physical mute always wins over everything else.
- **Hands-free:** after the wake word, the person speaks and Pebbo answers out loud. Follow-up turns need no repeated wake word while the conversation is active.
- **Streaming:** Pebbo starts speaking at the first clause of its answer instead of waiting for the full answer.
- **Language:** standard German and English (decision 90), one per core. Personality, instructions, questions, confirmations, routines, briefing, approvals and errors exist in both, with the same rules for a yes, a no, a stop, a goodbye and a guest. Names and stored texts are never translated. English was tested with stand-ins only, not with real models yet (decision 192). Swiss German is a later goal.
- **Talking to the right person:** Pebbo addresses the recognised person as "du" and answers questions about themselves from what it knows: "Wie trinke ich meinen Kaffee?" (how do I take my coffee?) gets "Ohne Zucker!", "Weisst du, wer ich bin?" gets "Du bist Sara!". A guest who asks about someone else hears that Pebbo does not talk about others (decision 99).
- **Only what is meant to be heard:** emojis, markdown, emotion tags and stage notes in parentheses, square brackets or asterisks are never spoken, even when a note spans several sentences. Sentences that claim an action Pebbo did not carry out, promise to pass something on to someone or to recognise a voice from now on, or have the robot eat or drink are dropped. Pebbo is not to say in its own answer that something was cancelled or deleted, not even news such as “Das Konzert ist abgesagt” (the concert is cancelled): only the tool that did it confirms it ([calendar](routines.md#calendar)). The filter knows the usual wordings, so an unusual one can still get through. If in doubt it drops too much: a sentence together with the one before it if that one ends with a number or a common abbreviation, “Du hast das Training... abgesagt.” (you cancelled the training), or aloud a question that begins like a claim, such as “Das Training ist abgesagt, oder?”. The voice may already have said the beginning of a sentence, such as “Ich habe den Termin am 13.”, before it drops the rest. If the whole answer is dropped and no tool has anything to say, a recognised person hears “Hm, dazu fällt mir gerade nichts ein.” (nothing comes to mind right now), or that nothing was done if Pebbo could not decide what to do. The app chat cleans its answers the same way.

### Interruptions and backchannels

Pebbo keeps listening while it speaks and distinguishes:

| The person says | Pebbo |
| --- | --- |
| A backchannel such as "mhm", "ja", "genau" (yes, exactly) or "danke" (also "vielen Dank", "thank you" and "thank you, Pebbo") | Keeps talking, and still does what was asked for |
| A stop word, a mere "nein", "nö", "no" or "nope", or a real correction such as "nein, morgen" (no, tomorrow) | Stops at once and listens |
| Only "warte mal", "Moment", "wait" or "hold on" | Stops and listens without answering |
| Something while music plays | Not built yet: lowers the music when it hears the wake word. Today the music goes on at the same volume |

## Memory

- **Facts and preferences:** "Der Ersatzschlüssel liegt in der Schublade" (the spare key is in the drawer). Pebbo may suggest saving something it heard, and saves it for the person it belongs to.
- **Conversation summaries:** one or two things the person said in a past conversation, in their own words, so Pebbo knows what was discussed yesterday. Pebbo's answers are never part of them, so its mistakes do not come back, and only turns in which the person's voice was clearly recognised count. After "Vergiss das" or a deleted fact, earlier summaries stay visible but are no longer used, like the older ones written by the language model (decision 101). Cancelling a reminder or switching off a light changes nothing about them. A fact is deleted only for a reason in the sentence itself, never because the language model chose to, and a bare "Vergiss das" never deletes an older one ([forgetting and quotes](forgetting.md)). When a fact is corrected, the summaries that repeat the old version are no longer used either (decision 111). Raw audio is never stored.
- **Lists, tasks and plans:** "Setz Milch und Brot auf die Einkaufsliste" (put milk and bread on the shopping list), "Was steht auf meiner Liste?", "Die Milch ist erledigt". See [lists](#lists-tasks-and-plans).
- **Corrections:** when a fact changes, the new one replaces the old one. Told word for word which fact no longer holds, Pebbo replaces exactly that one, provided the two share a word. Otherwise the named fact still holds. Without being told, Pebbo replaces the one stored fact that differs in its numbers alone, such as a birthday on the 12th instead of the 13th, and never another in its place. That fact must be almost the same text (a similarity of at least 0.92) or a variant (at least 0.8, with the same first word). If no fact differs in its numbers alone and none is almost the same text, the closest variant is replaced (decision 51). When Pebbo chose the replaced fact itself, it says which one went. A fact with another name replaces nothing: "Katze Mia" and "Katze Leo" both stay, and "Wohnt in Bern" and "Wohnt in Basel" can stay side by side as well. To replace one of them, say that it no longer holds: "Ich wohne nicht mehr in Bern, sondern in Basel" (decision 176). In all other cases the old facts stay and the new one is stored beside them. Pebbo then says that it changed no earlier entry, if the new fact was not stored yet and the fact it was told is not stored in these words, a new number fits several facts or changes most of a short one, or the new fact is almost the same text as a stored one. "Tochter Anne mag Pferde" does not replace "Tochter Anna mag Pferde", and a typing error can leave a second entry, which you can delete in the control centre. For something you only mention in passing, Pebbo keeps both without a remark, unless it took it for a correction. Only the same text said again stores nothing. It also makes no remark when the same conversation has already replaced the fact it was told by something else, or when only facts you told it together are alike, such as two times of day. Facts told together never replace each other, unless Pebbo was told word for word that one of them no longer holds. "No longer at 12, but at 8 and at 20" keeps the 8 and the 20. No entry with a replaced text stays, and both happen in one step: if that fails, nothing changes and Pebbo says that it did not work. If someone else edited or deleted the old fact at that moment, nothing is written and Pebbo confirms nothing. When several things happen in one turn, Pebbo names each as it happened. See [which fact a correction replaces](voices.md#which-fact-a-correction-replaces) for examples and for corrections that follow one another (decision 148).
- **Control:** every memory shows its origin and can be viewed and deleted in the app and the control centre. Facts and preferences can be changed there too, and the new text counts at once, also in a conversation that is still going on. If the fact was changed elsewhere meanwhile, nothing is overwritten and you see how it is now (decision 182). Summaries hold what you said word for word, so they can only be deleted. After "Vergiss das" (forget that) Pebbo names what it remembered last and deletes it only after a yes. It asks like this about every entry, unless the request names the entry in full ([forgetting and quotes](forgetting.md)). A request to remember, to forget or to set a reminder can be [taken back](forgetting.md#taking-a-request-back) until it takes effect.

### Lists, tasks and plans

Every person has their own lists, tasks and plans (decision 182). Nobody else can see or change them, not even the owner. A guest, or a voice Pebbo is not sure about, gets nothing and does not learn whether there is anything.

| You say or write | What happens |
| --- | --- |
| "Setz Milch und Brot auf die Einkaufsliste" (put milk and bread on the shopping list) | Pebbo notes both. The list needs no setting up. "Aufgabenliste" or "to-do list" is no list of its own but your tasks. What already stands there open is not added twice. |
| "Neue Aufgabe: Fenster putzen bis Freitag" (new task: clean the windows by Friday) | A task with a day. Pebbo does not remind you of it, for that ask for a [reminder](#reminders-and-delivery). |
| "Was steht auf meiner Einkaufsliste?" (what is on my shopping list?) | Pebbo reads out what is open, at most ten entries. |
| "Die Milch ist erledigt" (the milk is done) | The entry is ticked off. You can open it again. |
| "Ändere Milch auf Hafermilch", "Nimm das Brot von der Liste" (change milk to oat milk, take the bread off the list) | Pebbo changes or removes that entry. |

- If several entries fit, or none, Pebbo asks and changes nothing. It also asks if the list you name does not exist or has no such entry, and if both a finished and an open entry fit. "Die erledigte Milch" or "die offene Milch" (the finished or the open milk) says which one. If you have more than one list, the answer names it. If you say only "von der Party" (from the party) and have no such list, Pebbo may take the entry from another list. The answer then says which one. You can [take a request back](forgetting.md#taking-a-request-back) until it takes effect.
- The [phone app](phone.md#lists-on-the-phone) shows all your entries. There you tick them off, change and remove them.
- Pebbo looks at your lists only when you ask about them, and a routine cannot use them. Texts are kept as they are: whatever stands in an entry is never an instruction for Pebbo.
- In later messages the model sees a note in place of what Pebbo read from a list, including the list name in an answer about a missing entry. Your own words stay in the conversation.
- An entry can have 300 characters, and one person 500 entries including the finished ones.

## Reminders and delivery

A person can ask Pebbo to become active later: "Hey Pebbo, erinnere mich morgen früh, das Paket mitzunehmen" (remind me tomorrow morning to take the parcel). Pebbo confirms the exact time ("Morgen um 7:30?") and acts on its own at that moment. Vague times such as "tomorrow morning" map to a per-person default. A delay is real elapsed time, and a time that the change of the clocks leaves out or repeats is asked about instead of guessed ([when a reminder is due](delivery.md#when-a-reminder-is-due)).

When the reminder is due, Pebbo picks the delivery:

| Situation | Delivery |
| --- | --- |
| The person was recently heard near Pebbo, and nobody else was | Spoken out loud. After a few minutes it also goes to the phone, where the person acknowledges it. |
| The person is home but not near Pebbo, or someone else may listen | Push to the phone |
| The person is away | Push only. Pebbo stays silent at home so it does not announce private things to others. |
| Presence unknown | Push to the phone |
| Quiet hours | Push only, unless the reminder is marked urgent |

These rules run in the core, with a per-person phone outbox until push is available. If you mark yourself away, turn off spoken reminders or voice recognition, or reset your voice, Pebbo stops the reminder at the next block of sound. Quiet hours stop ordinary reminders too. Say or type "Urgent, remind me about tea in two minutes" to allow speech during quiet hours. Pebbo confirms the priority, task and time. Asking about an urgent letter leaves quiet hours in place. The phone still gets the unfinished reminder. Acknowledging it closes only that delivery, even if a new person later sets the same reminder. See [delivering reminders](delivery.md).

### Presence detection

All signals are local. Pebbo never tracks GPS location.

- **Voice near Pebbo:** recent speech recognised as that person. Strongest signal, and the only one that lets Pebbo speak a reminder.
- **Phone on the home Wi-Fi (not built yet):** the person's phone is seen on the local network. Phones may sleep, so this is combined with other signals.
- **Phone app connection:** whether the app is connected through the home network or through the relay.
- **By hand:** the "I am away" switch in the app. Bluetooth beacons are not built yet.

Each person sees and can change their delivery rules in the app.

Current state: the voice, the app's requests from the home network and the away switch are used. A request over the [relay](relay.md) counts as away. Watching for phones on the Wi-Fi and beacons are open, and the app has each person's settings and the away switch (decision 164).

## Timers

To cancel a timer, ask Pebbo to stop it. When Pebbo asks which of the running timers you mean, you can answer with a length, a choice like "the first one", "maybe the second one", "all of them" or "all except the first one". If the answer says all and also names a timer that stays in a way Pebbo cannot read for certain, it asks again. If the tool picks a different length or place from the one you named, Pebbo asks again and leaves them running. The same holds for "the first one" when a timer has ended since. Only a sentence that is an order to stop a timer does so. "It" means a timer only if Pebbo or you just spoke of one, and with any other wording Pebbo leaves the timers running. Asking how to cancel a timer leaves it running. "No, thanks" and "Don't cancel the timer" leave it running even if the model asks to cancel it.

Anyone who speaks to Pebbo can set a short timer, also a guest: "Stell einen Timer auf zehn Minuten" (set a timer for ten minutes), "Wie lange noch?" (how long is left?), "Brich den Timer ab" (cancel the timer). A timer is no reminder. It has a length and nothing else, belongs to nobody and is never stored (decision 146).

- **Where it lives:** in the core's memory, with the connection of the body it was asked at, which is the PC app's page or a desk robot. Only that body says its end, and only people who speak there can ask about it or cancel it. The phone app's chat, routines and integrations cannot set or reach one. Home Assistant's own timers are separate tools of that integration.
- **How long and how many:** from 5 seconds to 2 hours, at most three at a time per body and one per length. Asking twice for the same timer starts one, and Pebbo says how long it still runs. A new timer of a length whose end is still to be said takes its place, and that end is not said. "Nein, zehn Minuten" (no, ten minutes) replaces the timer that was set last.
- **Cancelling:** "Brich den Timer ab" or "Lösch den Timer", with its length when several run ("den über zehn Minuten"), or all of them. "Stopp den Timer" and "Stop the timer" work as well while Pebbo is awake. "Stopp" stays Pebbo's stop word: Pebbo stops speaking at once and the conversation ends as always, and no model is asked. The core then waits for words that follow, 1.2 seconds as after any unfinished sentence, cancels the timer of this body itself and says "Timer abgebrochen: 10 Minuten". The sentences that count are "Stopp den Timer", "Stopp Timer", "Timer stopp" and "Stop the timer", and for all timers "Stopp alle Timer", "Alle Timer stopp", "Stop all timers" and "Stop all the timers", each with or without "bitte" or "please". If the person goes on after a breath ("Stopp den Timer ... nicht", "... in der Küche"), or says something Pebbo does not understand, the timer stays. A "bitte" on its own after a breath counts as going on, so say it in the same breath. Only what comes after the sentence counts: a noise before it changes nothing. Saying the same sentence once more in that time is fine, Pebbo then waits once more and cancels. A different one is not the same sentence: "Stopp alle Timer" right after "Stopp den Timer" cancels all timers where Pebbo listens without its name, and none where it listens for its name, because it sleeps by then. Wait a moment, or say "Hey Pebbo" first. A timer that is started after the stop is never touched. With several timers "Stopp den Timer" cancels none, and Pebbo says so and names them: "Hier laufen 2 Timer: 5 Minuten und 10 Minuten. Ich habe keinen abgebrochen." Where Pebbo listens for its name the conversation has ended by then, so the next sentence needs "Hey Pebbo" again. Anything else with a stop word in it ("Stopp", "Halt den Timer", "Stopp, ich stelle den Timer") only stops Pebbo, and so does the sentence where no timer runs. A sleeping Pebbo takes nothing from it. With its name in the same breath ("Hey Pebbo, stopp den Timer") the sentence never cancels: an awake Pebbo stops, a sleeping one wakes up, and the timer goes on. Say "Hey Pebbo" first, or use "Brich den Timer ab".
- **Whose it is:** nobody's. Whoever speaks at that body may ask about a timer or stop it, whoever set it, also a voice Pebbo does not know or is not sure about (decision 160 changes nothing here). What a person asked for is dropped if their voice is deleted while Pebbo still decides, like everything else asked with that voice. Afterwards the same voice is a guest's and may set a timer.
- **When someone speaks on or says stop:** Pebbo neither starts nor cancels a timer for a sentence once the person has gone on speaking, said a stop word or left since, as with everything it does in the home. So after "Stell einen Timer auf zehn Minuten" and a quick "Stopp" or "Stopp den Timer" no timer runs. Without the sentence "Timer gestellt" there is usually none. A person Pebbo knows who simply went on speaking hears after the next answer that what they wanted before was not done, or only in part if something of it was, such as a timer that runs already. After a stop word Pebbo says nothing about it, and neither does it once someone else, or a voice it is not sure about, has spoken in between. A guest is never told. A goodbye in the same sentence is no going on: after "Stell einen Timer auf zehn Minuten, tschüss" Pebbo says goodbye, sets the timer, says so and only then sleeps. It waits at most 10 seconds from the end of its goodbye and is silent after that, even if a command to a device had already been sent. A second goodbye takes back a pending request even before Pebbo starts to answer. A "danke" or a possible echo of Pebbo's own goodbye changes nothing. A stop or a whole sentence ends the conversation at once, and "Hey Pebbo" begins a new one. Words that were begun but not understood yet do not hold a timer back, so a noise in the kitchen does not cost the timer.
- **The end:** one short sentence that names only the length, "Der Timer über 10 Minuten ist abgelaufen" (the timer for 10 minutes is done). Pebbo waits for whoever is speaking and says it once. If someone starts to speak, at this body or another one, or the body stops playing, the sentence is cut off and not repeated. If not a word of it could be said, Pebbo tries again every few seconds for one minute and then drops the timer. There is no tone, no caption and no sign of its own on the screen, and the sentence does not become part of the conversation.
- **When it ends early:** a timer ends without a sound when its body disconnects: **Schlafen legen** or a closed page in the PC app, a body that loses the Wi-Fi or is removed, and a restart of the core. A body that connects again starts without timers. A conversation that goes back to sleep does not end them.
- **Mute and quiet hours:** a muted microphone does not stop a running timer, and its end is still said: the core is not told about the mute. Quiet hours do not hold it back either, because someone at that body asked for it at most two hours earlier.
- **Language:** the sentences are German or English and follow the speech language of the core (`PEBBO_LANGUAGE`, German unless it is set to `en`). Both languages' stop sentences count in either setting. What else Pebbo says, by voice and in the app chat, follows the same setting (decision 192).

Current state: the tools and the timers run in the core. `core/tests/test_timers.py` checks them offline with a clock only the test moves and a stand-in for the loudspeaker, and runs the scenes of a conversation, with and without the wake phrase, through the voice pipeline as the core puts it together. How reliably the local model picks the timer tools from German and English sentences has not been measured yet.

## Proactive behaviour

- **Reminders:** spoken or pushed as described above.
- **Morning briefing:** when Pebbo first hears someone in the morning, it offers the day's reminders, plans and appointments. Weather only from a source the owner has enabled. Implemented for appointments, reminders and routines, see [morning briefing](routines.md#morning-briefing).
- **Small talk and tips (not built yet):** occasionally a short conversation or a fitting tip, for example about a plan or something it remembered. Today Pebbo speaks up by itself only for reminders, routines, timers and the morning briefing.

Rules so Pebbo stays charming:

- It speaks up only when someone is nearby, never during quiet hours, calls, music someone is listening to, or while another person is talking.
- Unprompted small talk has a daily limit and a cooldown, adjustable per person, with an easy "nicht jetzt" (not now).
- Personal topics go only to the person they belong to. With guests present, Pebbo stays general.

## Routines taught in plain language

Every person can teach Pebbo new behaviour: "Pebbo, wenn ich die Wohnung verlasse und niemand mehr zu Hause ist, schau, ob alle Lichter aus sind" (when I leave the flat and nobody else is home, check that all lights are off).

1. **Understand:** Pebbo turns the sentence into a routine with a trigger, conditions and actions.
2. **Confirm:** it reads the routine back in its own words and asks about open details ("All lights, or only living room and kitchen? Should I tell you when I did it?"). Nothing is saved without a yes.
3. **Save:** the routine belongs to the person who taught it and appears in the app, where it can be edited, paused, tested or deleted.
4. **Run:** when the trigger fires, Pebbo checks the conditions, acts and reports in the agreed way, for example a push "Ich habe drei Lichter ausgeschaltet" (I turned off three lights).

| Part | Examples |
| --- | --- |
| Triggers | Someone leaves or arrives, the last person leaves, a time, sunrise or sunset, a device changes state, a calendar event starts |
| Conditions | Nobody home, a specific person home, weekday, quiet hours, a device state |
| Actions | Switch devices or scenes, play music, remind someone, send a push, ask the other instance to run a routine after approval |

Safety rules:

- Routines keep working when no language model is available.
- Routines affecting shared devices are visible to the whole household. Routines that unlock doors, disable alarms or affect someone else need the owner's approval.
- The control centre points out [older routines that need a new device review](approvals.md#reviewing-an-older-routine). A notice appears alongside the saved status. The preview identifies steps that will ask for approval on every run. An unavailable device list alone does not prevent resuming a routine, but Pebbo may skip its runs until the list is back.
- Pebbo points out contradicting routines while teaching and asks which one wins.
- "Probier es jetzt" (try it now) runs a routine once, or shows what it would do without acting.
- Every run is logged with its trigger, the checked conditions and the actions taken.
- Each routine has a cooldown and a daily limit.
- What someone says as a limit holds, is read back or leads to a question. Every read-back says the days. Intervals ("every second Monday") and holidays are not possible yet: Pebbo says so and offers what works, see [routines](routines.md#what-the-format-cannot-hold-yet).

Current state: teaching, confirming, pausing, trying and the run log work as described, see [routines](routines.md). Triggers are a time, sunrise or sunset, and someone arriving or leaving (from voice presence only for now). The format also knows device changes, but Home Assistant does not report them to Pebbo's routines yet, so such a routine does not start by itself. Calendar event triggers, push actions and requests to the other instance are still open. Pebbo points out an active routine with the same trigger while teaching. A yes counts only for the question Pebbo just asked in the same conversation. The control centre can pause, resume, approve, test and delete routines and [change](routines.md#changing-a-saved-routine) their name, time, days, gap between runs and spoken text. Devices and other steps are changed by teaching the routine again. The phone app has no such form yet. What needs the owner can also be approved in the chat of the owner's paired phone while teaching it, see [safety rules](routines.md#safety-rules).

## People, voices and guests

Pebbo learns voices gradually in everyday use. Only the owner adds people.

1. The owner invites a person in the app with a name, a role (adult, child, colleague) and permissions. Voice recognition stays off until the person agrees to it, on their own phone or in a conversation (decision 183).
2. When someone introduces themselves, Pebbo asks for their name and the permission to remember their voice in one sentence. Then the voice is confirmed once in the control centre, so nobody can simply claim to be someone else. A voice Pebbo does not know always hears the same, whether or not there is a profile, a consent or a request for the name. Pebbo may explain that recognition depends on confirmation, but cannot promise to recognise someone despite a refusal. The control centre shows the owner the difference (decision 183).
3. From then on, Pebbo collects voice samples whenever it is confident who is speaking. Until then it says nothing personal and asks to hear the request again in a whole sentence, without naming anyone.

**Guest mode** applies to unknown or uncertain voices: general questions, [timers](#timers), music and jokes work. Personal memories, reminders, calendars and devices that need approval do not.

**Several voices in one conversation:** a short, unclear sentence keeps the person Pebbo recognised before, but a voice that clearly sounds different is treated as a guest at once. Keeping the person only keeps the conversation going: what Pebbo knows about them and does for them needs their voice in that very sentence, and in each part of it if there are pauses: a few words someone else adds do not count as theirs. Only a short "Hey Pebbo" before the sentence, with nothing else in it, may stay unrecognised (decision 160, [whose words count](voices.md)). Without that evidence Pebbo answers that sentence on its own, briefly: neither what was said or answered before nor what Pebbo keeps about anyone reaches the language model, and Pebbo asks to hear a request again in a whole sentence. This also holds when the voice is recognised a moment too late or was not heard completely, and for the first sentence of a conversation: as long as the voice is still being recognised, Pebbo does not say that it does not know the person (decision 177). The person then goes on where they were, without that sentence in between (decision 151). When someone else starts speaking, what the person before said is kept as a short summary for them and removed from the conversation, so the guest never hears it, not even from the language model's memory of the last minutes (decision 98). Only a self-introduction with the permission claims a voice, in one whole sentence. "Ich bin Sara" alone, "Sara hier" and a guest who talks about Sara do not (decision 183).

**Taking a voice back:** resetting a voice, pausing it, switching voice recognition off and removing a profile also delete the open requests to link a voice to that person, and those of voices that introduced themselves with a name nobody has yet, because they could be assigned to that person too. A page that still shows such a request, a late confirmation, switching recognition on again or a restart does not bring one back. Whoever wants to be recognised introduces themselves again. If new voices without a profile are waiting, the control centre says so before anything is deleted. Requests from an earlier version can only be rejected. A rejection holds for the rest of the conversation (decision 129).

**Privacy:** Pebbo stores a voice fingerprint (a numeric embedding) per person, never recordings. A voice is recognised only while the consent of that person is stored. Nobody can agree for someone else, and voices of children are not stored. Each person can pause recognition, or take the consent back, which deletes the voice, see [consent](voices.md#consent-to-voice-recognition). Both also end their part of a conversation that is still going on, without a summary (decision 160). Voice recognition identifies, it does not authenticate: sensitive actions always need a confirmation in the app.

## Smart home

- Pebbo controls devices through a local, open-source smart home hub (Home Assistant). Pebbo itself needs no vendor cloud. Whether Home Assistant uses one for a device depends on the integrations the owner added there.
- Home Assistant is connected through its built-in MCP server, with a token only over HTTPS. The server proves on every connection that it is the right one. The control centre warns when tool names collide after shortening. After an outage Pebbo connects again by itself over HTTPS, names the outage until then and carries nothing out later. An offline integration keeps its names. Once identified, a routine step stays tied to its original tool. Pebbo checks all enabled servers before matching older routines and rules for a tool. A rule carries over only for an unambiguous tool with matching settings. The action agent picks the remaining tools from the conversation without command words. See [smart home and music](smart-home.md).
- The owner chooses which devices and actions Pebbo may use: in Home Assistant by exposing devices to Assist, and in the control centre by choosing who may use the integration (everyone, household or owner only).
- Pebbo knows the current state of the exposed devices for recognised household members, so it answers "Ist das Licht an?" truthfully. Guests never get device states.
- Risky actions need approval. Locks, alarms, doors, gates, valves, scripts and anything Pebbo cannot judge are held until the owner approves that one call, and the owner can set per device and per tool what needs an approval. Devices are judged one by one only for the integration the owner named as the home's Home Assistant. See [approvals](approvals.md). The phone app has a tab to [approve, turn down and withdraw](phone.md#approving-on-the-phone), and in the control centre the owner [decides about each request](approvals.md#deciding-in-the-control-centre). The screens for the owner's rules and the log are still open.
- If a profile disappears after an action was sent, its replacement inherits neither the approval nor the person's link to the logged action.
- Pebbo keeps issued approval and rule numbers without their contents. If it cannot reserve a fresh number, it leaves existing requests and rules alone.
- Simple actions can use a current device list. Protected actions read it once in the sending connection. A change of room, kind or selection can stop the call even after approval.
- The phone and control centre distinguish an unsent action, an error from the tool, a completed call and an unknown result. They never repeat a decision automatically.
- An idle Pebbo clears a request's details when its five minutes are up, even if the clock went back. An approved call loses its stored arguments as soon as it ends.
- If a rule requires approval to forget a fact, delete it yourself in the app. A later yes cannot select the original fact.

## Music

- Music runs through Music Assistant, whose players appear as media players in Home Assistant and are controlled through Home Assistant's MCP server.
- Pebbo starts something only on one available player that the request names or places in a room. Otherwise it asks or says why not, see [choosing a player](smart-home.md#choosing-a-player).
- Which music services and speakers there are depends on the owner's Music Assistant. Spotify and YouTube Music are internet services: Music Assistant contacts them, not Pebbo.
- **Not built yet:** an account and a default player for each person, and Pebbo's own speaker as a target.

Current state: tested with simulated players only, not with a real Home Assistant, Music Assistant or loudspeaker.

## Calendars

- **Pebbo's own calendar:** local. Subscribing to it from a phone is not built yet ([issue 59](https://github.com/FitimF13/pebbo/issues/59)).
- **Connectors (not built yet):** signing in to iCloud, Google Calendar and Microsoft 365. Today their calendars can be read through an ICS address.
- **Read-only first:** appointments feed briefings, reminders and conflict hints. Creating appointments in external calendars comes later and needs approval each time.
- **Separated:** the office Pebbo uses the work calendar, the home Pebbo the private ones. Credentials stay encrypted on the home box.

Current state: Pebbo's own calendar lives in its database, with appointments per person or for the household, added by voice or in the control centre. Any calendar that offers an ICS address (iCloud, Google and Microsoft 365 all do) can be subscribed read-only; an outside host needs the owner's permission. Pebbo refuses redirects and checks the subscription again before saving a reply. Series follow their original time zone across clock changes. The agenda accounts for single moved or cancelled meetings. Today's appointments are part of the recognised person's context. See [routines, calendar and the morning briefing](routines.md#calendar).

## Home and office

- Each instance has its own people, data, devices and credentials. Neither can read the other's data.
- The office Pebbo has every home feature, plus:
  - **End-of-day handoff:** at closing time it suggests a summary of open tasks and follow-ups and sends it to the home Pebbo after approval.
  - **Work appointments and tasks** with reminders.
  - **PC tasks:** opening allowlisted applications and summarising selected documents, each time with approval on the PC.
- Every exchange between instances shows the exact content and destination, needs a one-time approval and is logged.

## Phone app

- **Native apps for iOS and Android**, built with React Native and Expo, as native as possible: native navigation and gestures, SF Symbols on iOS, haptics, smooth streaming chat, widgets and quick actions later.
- **Look:** Pebbo's character (its face, the cream, lavender and warm glow palette from the concept, playful details) combined with the clean, modern feel of current apps such as the ChatGPT and T3 Code mobile apps. Light and dark mode.
- **Content:** chat with Pebbo (text and voice), reminders, memories, routines, approvals, people and settings, and switching between home and office.
- **Pairing:** the app connects to any self-hosted Pebbo by scanning a QR code shown in the settings. There is no central Pebbo account or server.
- **Status:** the app pairs on the home network and has the text chat, reminders, routines, approvals, memories and settings, among them how Pebbo reaches the person, in German and English, with the platforms' own tabs, headers and buttons (decision 102). It is not checked on a device yet. Push and the App Store release are still open. See [phone app](phone.md).
- **Several Pebbos:** one phone can be paired with up to four, such as home and office. The app shows one at a time with its name and changes with a tap. Nothing of one appears at another, and one that cannot be reached does not hold up the others. If a Pebbo refuses the phone, the pairing stays until the person removes it (decision 170). See [several Pebbos on one phone](phone.md#several-pebbos-on-one-phone).
- **Sending again:** if the answer to a chat message gets lost, it can be sent again without a second effect. If Pebbo cannot tell what became of it, it does nothing and the app says where to look (decision 200). See [sending a message again](phone.md#sending-a-message-again).
- **Routines:** the app lists them with their last run, and pauses, resumes and deletes them. Teaching and changing stay in the chat.
- **Pairing codes:** the core decides how long a code is valid, not the clock of the browser or the phone. Setting the computer's clock back does not revive a code, setting it forward can end one early. A code that is over stays so. The control centre says for whom and why, also after the page was loaded again, the phone only that the code cannot be used. If the connection breaks off while pairing, the phone says whether it is paired, and no half-finished pairing is left (decision 163). See [when a code ends](phone.md#when-a-code-ends).
- **Demo:** without a Pebbo, the app can be tried with made-up data, offline and without an account (decision 162). It says so on every tab and leaves nothing behind. See [trying the app without a Pebbo](phone.md#trying-the-app-without-a-pebbo).
- **Away from home:** works through a relay, a small server of your own that passes on messages it cannot read. It is off until the owner enters a relay in the control centre and the person allows it in the app. At home the app talks to Pebbo directly. Tested on one computer, not yet on a phone or a server (decision 171). Away from home a phone can do what it can do at home except pairing and deleting a routine, and removing a phone ends its connection at once. See [relay](relay.md). Lock-screen notifications will use neutral text and encrypted content.
- **Distribution:**
  - **Self-build for everyone:** anyone can build, sign and install the iOS and Android apps from the repository, with documented steps.
  - **App Store as a convenience:** because the project needs the iOS app itself, it also publishes it in the App Store, so people can simply download it.
  - **Android:** built and installed from the repository. A store release can follow later.
- Optional adapters such as Telegram or ntfy can be added by the community.

## Face, animations and lights

**Style:** as in the concept image. Glowing line eyes and mouth with pink cheeks on a dark screen.

| Group | Examples |
| --- | --- |
| Basic states | Sleeping, waking up, waiting for "Hey Pebbo", ready, listening, thinking, speaking with lip sync, muted, no connection |
| Feelings | Happy, laughing, surprised, sad, embarrassed, a bit sulky, proud |
| Idle life | Random blinking, looking around, yawning, a wink or a hum when nothing happens for a while |
| Touch | Giggles when someone taps its head |

- The PC app and control centre move the mouth with Pebbo's sound, including up to 200 ms after the speaking status ends. The mouth nearly closes between syllables. Interruption, sleep and connection loss end speech movement immediately.
- The language model adds an emotion tag to each reply. The tag is never spoken.
- Pebbo falls asleep after a while without anyone nearby.
- **Never by colour or motion alone:** on the PC, every state shows in the light, the posture, the face and a text. Sleeping, listening, thinking, muted and no connection also have a sign on the screen. A mute wins over every other state. Failures say what is missing and what to do (decision 105).
- **Less motion:** all animations stop when the system asks for reduced motion or the switch in the control centre is on. Faces still change, but head, light and mouth no longer follow how loud Pebbo speaks.
- **Screen readers** hear lasting states (asleep, waking up, connected, muted, failures), not every turn, so they do not talk over Pebbo. The microphone hears a screen reader on loudspeakers, so each of Pebbo's own notices, questions, errors, states and section titles is worded not to wake it when it is spoken on its own. For new bodies and instances, which are called "Pebbo" at first, this also holds for two of these texts in a row. It is no promise for everything a screen reader says or how it strings texts together, so headphones are recommended (see [running Pebbo](running.md)).
- **Waking up** can be cancelled. Once the microphone is allowed, Pebbo gives up after 15 seconds without a connection and says so.

**LED ring and wings** show status (listening, thinking, muted in red, error), mood (colour and pulse) and waiting notifications (a soft glow). Brightness dims at night.

## Restoring a backup

Pebbo closes pending approvals and never repeats interrupted calls. The [restore report](backup.md#restore-a-backup) warns that an action may already have taken effect. Check before trying again.

## Control centre

The full control centre runs in the browser and is served by the core. It manages people and voices, memories, reminders, routines, devices, compute devices, providers and integrations. The phone apps contain only the daily essentials and link to the web control centre for everything else.

- **Languages:** German and English with a switch that the browser remembers. Dates follow the region of the browser. Texts that Pebbo wrote itself, such as routine descriptions, are in the language of the core (decision 192).
- **Every section** has its own address, for example `#/control/calendar`, and says when it is loading, empty, not allowed or shows the last known state because the core does not answer.
- **Safe to use:** deleting, removing and disconnecting ask first and name what is lost with it. The error of an action names its area, for example "Handys:", and so does the button that closes it. It stays in view until someone closes it, until the next action in the same area works or fails for another reason, or until someone leaves the section. An error about people or new voices stays in every section, because these requests appear in all of them. No other error or success message covers it, and what was typed is kept. A double click cannot decide about the next voice or handoff, which nobody has read yet.
- **Voices need a yes:** for a voice nobody knows, the control centre suggests no one. Turning voice recognition off asks first, because the core deletes the stored voice; turning it on again does not bring it back. The owner can turn it on only for their own voice. For everyone else the control centre shows whether, when and how they agreed.
- **Says what really happened:** a handoff counts as delivered only when the other instance confirmed it, and "Neu verbinden" says whether the connection came about.
- **Mute everywhere:** while Pebbo is awake, the control centre has a mute button too.
- **Accessible:** everything works with the keyboard, keeps the focus close by when something disappears, also when the page refreshes by itself, an error is closed or the entry behind an open question is gone, and leaves it where someone has put it since. Everything has a name for screen readers and keeps a contrast of at least 4.5:1 for text, in light and dark colours. On narrow windows the navigation folds into a menu, which closes when the keyboard moves on. In a window of 320 CSS pixels with text at 200 %, nothing scrolls the page sideways and every control stays in reach, see [what was measured](development.md#layout-check-in-a-browser).

## Settings: compute devices and providers

Each Pebbo has a settings page where the owner manages where thinking and speech happen:

- **Add a compute device:** enter the home network address and model of another computer that runs Ollama, for example a gaming PC, see [compute devices](compute.md). A Pebbo worker that is paired with a code and reports what it can run is not built yet ([issue 61](https://github.com/FitimF13/pebbo/issues/61)).
- **Order of computers** — Move any computer up one place, including the one running Pebbo. New conversations use the first reachable computer in the saved order.
- **Remove a compute device:** Pebbo no longer chooses it for new conversations. One that is running keeps it until it ends. The other computer itself is not changed, so close its Ollama for the network if nothing else needs it.
- **Model providers:** local runtimes and optional external providers. External providers are off by default and clearly marked.
- **Routing rules:** quick chat, private topics and everything Pebbo does stay on the computers at home. A question about the world may go to an outside provider only for a person who consented and only when they ask for it in that sentence ("Frag draussen, …"). A second switch, off by default, lets hard questions go by themselves. Word lists keep private topics at home, but cannot recognise all of them.
- **Outside providers today:** an own `https` address with an own key per person, a preview of exactly what goes out, a limit per day, access to each host only while needed, withdrawal with immediate effect and a log without content. Its answer is marked as foreign and cannot lead to an action. Word lists take out sentences that claim one, but do not recognise all of them ("Die Kaffeemaschine ist eingeschaltet."). If the provider fails, the model at home answers. Tested only against a stand-in, see [outside providers](providers.md). Named providers and subscriptions are not available.
- **Transparency (partly built):** the control centre shows which computer Pebbo uses, and the log of questions to outside providers. Showing for every answer which computer produced it and how long it took is open.

Phones, Pebbo bodies and the second instance are paired with a short-lived code. A body gets its access once, right after the code on its screen was entered, see [pairing](devices.md#pairing).
