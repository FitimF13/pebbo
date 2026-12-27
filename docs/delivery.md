# Delivering reminders

When a reminder becomes due, Pebbo decides whether to say it out loud or to hand it to the person's phone. This page describes the rules, the signals behind them, the phone outbox and the settings each person has (decision 108). The code is in `core/src/pebbo/delivery/`. The sentences of a [short timer](features.md#timers) and what a [routine](routines.md) says use the same path to the loudspeaker (`pebbo.voice.announce`), one after the other, but none of these rules about people: they are nobody's and never go to a phone.

## When a reminder is due

A person gives a delay ("in 75 minutes") or a date and time. Either way the core stores one instant and confirms it in the household's time zone (`PEBBO_TIMEZONE`, decision 133).

- **A delay** is real elapsed time. If the clocks change in between, the reminder still comes after 75 minutes.
- **If the model gives both**, Pebbo uses one reading of the clock. The delay must end in the minute given, or in the stated second or fraction of a second if supplied. A thirty-second delay at 12:10:20 thus agrees with 12:10 and sets the reminder for 12:10:50. Otherwise Pebbo asks again and stores nothing.
- **A date and time** is the household's local time, unless it carries an offset such as `+01:00` or `Z`. A date alone prompts for a time. To set a reminder for midnight, give the time explicitly. A valid offset identifies one instant, whatever zone the offset belongs to. Offset minutes and seconds must be between 00 and 59. Fractional offset seconds are accepted when they can be represented exactly in whole microseconds.
- **A local time that does not exist or happens twice** because the clocks change is not guessed. Nothing is stored. Pebbo explains why without repeating the submitted time and asks for another time or for the number of hours from now.
- **When a delay or an offset selects a clock time that happens twice**, Pebbo says whether it is before or after the clocks change. It does the same when confirming an existing reminder. Pending reminders on opposite sides of the repeated period are kept separate, even when they fall within the usual ten-minute duplicate window.
- **The range** goes from the next moment to 366 days ahead, measured in elapsed time. Pebbo checks the upper limit before converting minutes into a duration, including the exact value when the minutes are given as decimal text. Anything outside the range, and anything that is no time or number, is refused and nothing is stored.

## The rule

A reminder is private. Pebbo says it out loud only when it has just heard the person it is for, was sure about the voice and heard nothing else. Everything else it hands to the person's phone outbox.

Only a fresh, clean, confirmed voice lets Pebbo speak. Every other signal can only stop it:

| Situation | What Pebbo does |
| --- | --- |
| The person was heard and recognised in the last minutes, and no other speech was | Says the reminder in the conversation where it heard them. After the waiting time it also goes to the phone, where the person acknowledges it. |
| Someone is speaking, or in the last minutes Pebbo heard an unknown voice, another person of the household, or speech it could not assign for sure | Says nothing personal, on any body. The reminder goes to the phone. |
| The person is at home but was not heard recently | Phone |
| The person is away, or the place is unknown or contradictory | Phone |
| Quiet hours | Phone, unless the reminder is urgent and the person is near |
| The person turned speaking off | Phone |

When in doubt, Pebbo stays silent and uses the phone. A reminder that went to the phone before a word of it was said is still said once if the rule allows it later while it is unacknowledged. A reminder that Pebbo began to say is never started again.

## Cancelling a pending reminder

In speech or chat, name the task. If two reminders match, repeat the request with the day or time, for example “Cancel my parcel reminder for January 14 at eight in the morning” or “Sag die Erinnerung ans Paket am 14. Januar um acht Uhr morgens ab.” Only the person's own pending reminders count. Guests and uncertain voices cannot cancel one.

The `cancel_reminder` tool takes `what` (a whole phrase from the task, ignoring case and extra spaces) and, when given, `day` (`YYYY-MM-DD`) and `time` (`HH:MM`) in the household's time zone. All of them must match the same record. An empty task, an unknown field or a wrong day or time leaves everything open. If the task and local minute still match twice, for example when the clocks go back, select the entry by ID in the phone's reminder list or in the control centre.

Punctuation counts as a word boundary. “Milk” matches both “Milk, eggs and bread” and “Buy milk”, but not “Buttermilk”. A few common words such as “the” and “und” cannot identify a task on their own. They still count inside a longer phrase. This is literal matching, so repeat the wording of the task if a paraphrase fails.

Pebbo checks the request a second time for consent. Voice and phone chat keep the pending list from the start of the request, before anything is waited for. Under the write lock the core checks the unique match again, and that the phone's pairing still stands or that the voice which asked was not deleted since. It reads back the change before confirming it (decision 135). A replacement with the same name cannot stand in for a reminder delivered in the meantime. In the phone chat, a change made by an earlier message that is still being handled also stops the cancellation. Nothing is cancelled for a body that was removed while Pebbo decided, or because of a mere “yes” to an answer from an outside provider or to a question Pebbo itself asked about something else.

One gap remains. Whether the body is still there, the person's role and the rules are checked right before the write, not in the same step. A change that arrives between the two no longer stops the cancellation. The phone's pairing or the voice, and that the reminder is unchanged, are checked in the write itself.

The confirmation names the task, the day and the time, for example “Erinnerung gelöscht: Paket, am Donnerstag, 14. Januar um 08:00.” So you hear it if Pebbo understood the wrong one, and can set it again.

Only the tool confirms a cancellation. The [chat](phone.md#how-the-chat-answers) and speech filters drop what the model says about it itself, with the same rule as for [appointments](routines.md#calendar): if in doubt, the sentence goes. They use wording patterns, so they can miss other phrasings or suppress a similar statement. They do not verify how the model interpreted the person's words.

If a rule makes `cancel_reminder` wait for [approval](approvals.md#who-approves), Pebbo asks for none, cancels nothing and refers to the app and the control centre.

## Where a person is

Pebbo tells four places apart:

| Place | Meaning |
| --- | --- |
| Near | The person's voice was confirmed within the last `PEBBO_PRESENCE_NEAR_MINUTES` (10 by default) |
| Home | The person was heard within `PEBBO_PRESENCE_AWAY_MINUTES` (60 by default), or their phone app reached the core from the home network in the last 10 minutes |
| Away | The person's away switch is on, or their phone app came in through a trusted relay and nothing says they are at home |
| Unknown | No fresh signal, or signals that contradict each other, for example a voice at the desk while the phone reports from outside |

The signals:

- **Voice:** each stretch of speech is checked on its own, from its first sound to its end. From the moment Pebbo notices that someone is speaking until it knows who it was, no reminder is started on any body, and one that is playing is stopped (see [from the decision to the loudspeaker](#from-the-decision-to-the-loudspeaker)). Only a whole stretch that clearly matches one person counts as that person being near, from the moment the speech ended, not from the moment the check finished. Every other stretch blocks personal speech for everyone, on every body, for the whole near window: a voice that matches nobody, another person of the household, a stretch too short or too uncertain to tell, one that was longer than Pebbo keeps, during which Pebbo handled a turn, whose audio did not arrive or that ended with the connection, and one whose check failed or did not finish within 30 seconds. A check that finishes later than that counts as unclear, whether or not anything asked in between. A clean sentence of the person afterwards does not lift the block, because the other voice may still be in the room. The same check of the stretch decides what Pebbo does for a person in a conversation (decision 151), so a stretch is compared at most twice: together with the stretches just before it, and on its own.
- **Phone app:** every authenticated request of a paired phone counts. From a private address of the home network it means "at home". Requests from the computer itself say nothing. "Away from home" is reported by the relay (decision 38), see [the relay's part](#the-relays-part). A phone that is asleep sends nothing, so a silent phone never means "away".
- **Away switch:** the person sets it in the app, optionally with a time after which it turns itself off. It beats every other signal.

Signals live in memory only. Pebbo keeps the newest signal of each kind, no history and no locations, writes none of it to the database or the log, and forgets it on restart. After a restart every place is unknown until a new signal arrives. The away switch is a setting and survives a restart.

Turning voice recognition off or on for a person, pausing or resuming it, or resetting their voice, removes their voice signal, so their reminders go to the phone until Pebbo recognises them again. Speech that was still being checked at that moment cannot count for them any more. A voice signal belongs to the stored voice it matched and not to the person's number, which an earlier version gave to the next person. Pebbo compares the two every time it asks the rule, so a deleted voice lets nothing be said from that moment on (decision 160). For the rest of the near window it silences Pebbo like any other voice, also towards the next person with that number and towards the same person after a reset, because whoever spoke may still be there. Removing a phone removes its signal and what it was shown. Removing a person removes their signals, settings and outbox, also for speech whose check finishes afterwards.

This is separate from the presence that routines use for "when I leave" (see [routines](routines.md#presence)), which still follows the voice alone.

## The phone outbox

Each person has an outbox in the core's database. A due reminder enters it right away when Pebbo may not say it or could not finish saying it, and after the waiting time when Pebbo said it to the end. It stays there until it is acknowledged, also across restarts and while the phone is offline. Acknowledged entries are deleted, so the outbox is not a history.

Only a phone acknowledges a reminder, and only by naming the entries it means. Every phone of the person sees the same outbox. A phone can acknowledge only entries the core has given to it, so a reminder that arrives between reading and acknowledging stays open. One acknowledgement closes the entry for all phones of the person, and stops the reminder if Pebbo is saying it at that moment. A second acknowledgement changes nothing.

Something the person says is not an acknowledgement. Pebbo cannot tell an answer to the reminder from any other sentence, so every spoken reminder also reaches the phone after the waiting time. An explicit spoken "got it" is not built yet.

The waiting time is 3 minutes by default and can be set per person between 30 seconds and 1 hour.

### From the decision to the loudspeaker

Between the decision to say a reminder and its first sound, an answer may still be playing, speech synthesis takes time and someone may start to speak. So a conversation handles one reminder at a time, in three steps:

1. Before speech synthesis it asks the rule. If the rule says no, nothing is synthesised.
2. The finished audio is held back in front of the audio output until everything Pebbo was saying before has left the output. Then the rule is asked again, and only if it still allows speech the audio is released.
3. At each block the output checks that this reminder may still go out. After the audio output the conversation counts what the PC app or the body took.

The next reminder starts at step 1 only when the one before it is settled, so a reminder that waits is never audio that is already on its way.

While a reminder is being synthesised, waits or plays, it is stopped when

- the person marks themselves away, turns off spoken reminders, pauses or turns off voice recognition, resets their voice or is removed,
- quiet hours begin or the person switches them on, unless the reminder is urgent,
- someone starts to speak, at any body or PC app, also while Pebbo sleeps and also if it turns out to be the person themself,
- the body reports that it stopped playing,
- the conversation is interrupted or ends, or
- the router stops waiting, 60 seconds after it asked for the reminder.

Stopping a reminder is not cutting Pebbo off. Someone at another Pebbo is enough for it, or a "mhm", so an action the person asked for right before goes on, and what it did is said afterwards. A "Stopp" still stops the action, once it is understood ([speaking again before it is done](smart-home.md)). A cough at the same Pebbo may have been a "Stopp" too: if speech recognition makes nothing of it, an action that was not sent yet waits up to 4 seconds and is then given up, and Pebbo says so. A reminder never counts as the sound of a question or confirmation around it, and after one Pebbo reads an open question about a routine out again before a bare "ja" counts. What Pebbo says about the action is heard once, whether it was ready before the stop, while the stop was still on its way through the conversation or after it. What a routine tells everyone is said once more if such a stop removed it before anyone heard any of it. If some of it was heard, it stays stopped, and the [run log](routines.md) does not call it spoken.

A reminder that is stopped before its first sound goes to the phone and may be said once later. A reminder that is stopped after its first sound goes to the phone and is not said again.

Changing a setting stops just this person's affected reminders. A reply behind one, a timer, music and another person's reminders keep their place. Switching back cannot bring the rest of a cut-off sentence back. A settings change checks its own value even if the speaker is checking the clock at that same moment. Each attempt has its own permission in memory (decision 197). The core checks the voice counter, any change to the settings and the clock without reading the database for the reminder at each block. A body still has its separate pairing check.

Removing a person deletes their reminders and stops the one Pebbo is saying. An earlier version gave the freed numbers to the next person and the next reminder (decision 203), so an announcement is tied to its own reminder and not to the number: nothing of it is said to the next person, and nothing it or a phone still reports counts for the next reminder.

Even the task and both timestamps can repeat. Each time a reminder becomes due the core distinguishes that delivery from earlier ones with the same number. The mark lasts only as long as someone can still report back about it. A phone acknowledgement ends the permission for that delivery in the same database step. Resetting a voice leaves phone pairings intact.

A reminder counts as played only when the conversation counted all of its audio at the output: every piece was taken by the PC app or the body, and nothing stopped it. A piece that was refused, an output that hangs, audio that was dropped by an interruption and synthesis that gave no audio or failed all count as not played. The core never guesses it from the length of the text.

| What happened | What Pebbo does |
| --- | --- |
| Played to the end | The reminder follows into the outbox after the waiting time |
| Held back before the first sound | Phone at once. It may still be said once later. |
| Stopped after the first sound, speech synthesis failed, the conversation ended, or no confirmation within 60 seconds | Phone at once. It is not said again. |

"Played" means the core handed over the whole audio. Whether the loudspeaker was on, whether the body played what it took, or whether anyone listened, the core does not know, which is why the phone still gets the reminder.

A body that does not answer never delays the reminders of other people or bodies.

### Where the text of a reminder goes

A reminder is said to one person, and whoever speaks next may be someone else. So its text leaves the core as audio only. What a microphone picks up of it is kept out in the same way while Pebbo can tell that it is an echo, which has [limits](#limits). In detail:

- It is not added to the language model's context, so no later turn can quote or summarise it. The same holds when it was stopped or failed.
- It is not shown as a caption in the PC app and not kept as something Pebbo said in the conversation. The PC app is sent words only for a turn Pebbo took up and for a sentence it said (see [what the PC app is told](#what-the-pc-app-is-told)), so what the microphone heard of a reminder is not sent to it either, unless Pebbo takes the echo for speech ([limits](#limits)).
- It is not written to the log. Speech synthesis names the text it works on in its own log lines, also in warnings when it produces no audio. For 15 minutes from the start of an announcement, the core replaces the whole text, in every form it takes on the way to the voice, with `[private]` in every log line and in errors attached to one, whoever writes the line. To do that it keeps the text in memory for those 15 minutes and then forgets it, also when nothing more is logged.
- A part of the text cannot be recognised that way. So whatever is being said, warnings of the speech library keep their numbers but no piece of text, and errors of speech synthesis show only their type and their place in the code, at every log level.
- The microphone can hear the loudspeaker. When someone, or Pebbo itself, was heard while a reminder played, the transcript is dropped if at least 70 percent of its words are the reminder's own, or if it has one of the words that tell what the reminder is about, also if it is a single word and also if it comes after the reminder was stopped. Speech counts as heard while the reminder played if it went on while the reminder played or begins up to 1.5 seconds after it ended: the loudspeaker plays later than the core hands the audio over. A piece of the reminder that was understood shows that the microphone still heard it, so the 1.5 seconds count anew from the end of that speech, but never beyond 3 seconds after the reminder ended. Words that are not the reminder's do not prolong the time. What counts is when speech begins, not when its transcript comes: speech that waits for its transcript stays compared with the reminder, also when the next reminder has begun meanwhile. Such a transcript starts no turn, has no caption and is no yes to anything. It does not wake a sleeping Pebbo either, also when it holds "Hey Pebbo": nobody knows who said the name. What else it does depends on the rest of it:
  - Only the reminder's own words, besides words such as "mhm", "ja" or "das", are an echo and change nothing. If the reminder holds a stop word itself ("Stopp die Maschine"), that word is an echo only within the reminder's very wording. On its own it always stops Pebbo.
  - With any other stop word ("nein", "warte", "stopp"), however long the text is, Pebbo stops what it was doing.
  - With other words nobody knows who said what. Pebbo then gives up an action that was not sent yet, and asks for the whole sentence again if a request follows within 5 seconds.

  Stopping the reminder does not interrupt the handling of what the person says, also if the stop gets through late on a busy computer. A very late one can still cut off an answer that Pebbo has begun by then. The person's words stay in the conversation. What someone says over a reminder without its words is an ordinary turn of theirs. A sound that never gets a transcript keeps the comparison open until the newest speech has one, or until new speech begins after more than 5 seconds of silence.
- A second body or the PC app in the same room hears the loudspeaker too. The conversations of one Pebbo tell each other when a reminder begins and ends, and each sorts what its own microphone heard meanwhile in the same way. While reminders play at two bodies at once, the words of both count at each until the last one has ended.
- When speech synthesis fails, the connected PC app is told "Speech synthesis failed" and, where it is known, the type of the error, never its message.

### Restarts and failures

The core records each step before it acts on it. A reminder is marked as begun before Pebbo speaks, so a crash in between can cost the spoken announcement, but never repeat it: after the restart it goes to the phone at once. Reminders that became due while the core was off are picked up at the next start and handled by the same rules. A reminder that was cancelled before it became due is never delivered.

### Reminders from before the outbox

Earlier versions showed a phone every due reminder since its last acknowledgement. At the first start with the outbox, the due reminders a paired phone had not acknowledged by then are moved into the person's outbox, so none is lost with the update. Pebbo does not say them again. The move and the note that it is done are written in one database step: if the core stops in between, the next start does all of it again, and once it is done it never runs again, so an entry that was acknowledged since does not come back.

## Urgent reminders

An urgent reminder is said during quiet hours too, and it reaches the phone at most one minute after it was said. Urgency never overrides privacy: an urgent reminder is still not said in front of others, when the person is away or when they turned speaking off.

Say or type "Erinnere mich dringend in zwei Minuten an Tee" or "Urgent, remind me about tea in two minutes". Put the priority at the start of the request, even after a greeting or "please". "Dringend: In zwei Minuten an Tee erinnern", "Kannst du mich dringend an Tee erinnern?", "Stell mir eine dringende Erinnerung für Tee" and "Set an urgent reminder for tea" work too. Pebbo checks both the words and the tool's urgency flag. A mention of "urgent" in the task alone leaves quiet hours in place, and so does a correction such as "nein, doch normal" or "no, don't". If the model took a request for urgent and Pebbo did not recognise it as one, the confirmation says "ohne Vorrang" (without priority). The same check in chat and speech filters out a model's own claim that it marked a reminder urgent. Listen for "dringend" with the task and time in the confirmation. If Pebbo finds the same reminder again, it keeps the original time and priority. To change just the priority of a pending reminder, use the [app API](#app-api).

Pebbo checks the voice and the body's pairing, or the phone's pairing for chat, when it saves the reminder and its priority together. That confirmation only means the reminder was scheduled. When it falls due, playback and arrival in the phone outbox are separate events. The reminder stays open until the person acknowledges it on a paired phone.

## Settings per person

Each person has their own delivery settings:

| Setting | Default | Meaning |
| --- | --- | --- |
| Speak | on | Whether Pebbo may say this person's reminders out loud at all |
| Quiet hours | the household's | The household's quiet hours (`PEBBO_QUIET_HOURS`), the person's own hours, or none |
| Waiting time | 180 seconds | How long after a spoken reminder it also goes to the phone |
| Away | off | The away switch, optionally with an end |

The phone app has them under [How Pebbo reaches you](phone.md#how-pebbo-reaches-you) (decision 164). Only the person's own paired phone can read and change them. The control centre has no route for it, because it has no sign-in and whoever sits at the computer must not redirect someone else's reminders. The core checks the token on every request, and looks the pairing up again in the same database step that reads or changes the outbox, the settings or a reminder. A phone that was removed while its request was under way gets `401`, also if another phone was paired in that moment.

## App API

All routes are below `/api/app` and need the phone's token (see [phone app](phone.md#app-api)). The types are in `packages/contracts/src/delivery.ts`.

| Route | Purpose |
| --- | --- |
| `GET /notifications` | The person's outbox: `[{id, kind, text, due_at, due_text, urgent, spoken, queued_at}]`. `spoken` is true only if the reminder was played to the end. |
| `POST /notifications/ack` `{ids}` | Acknowledge these entries, at most 500 in one request (`ACKNOWLEDGE_LIMIT` in the contracts). The app sends a longer list in parts, one after the other, and stops at the first part that fails, so what was not sent stays open. Entries this phone was not given are ignored. |
| `GET /delivery` | `{settings, presence, urgent_reminders}`: the settings, the place with the kind and age of its signals in minutes, and the open reminders marked urgent |
| `PUT /delivery/settings` `{speak?, quiet?, escalate_seconds?}` | Change the given settings. `quiet` is `{mode: "household" \| "own" \| "off", start?, end?}` with times as `HH:MM`. |
| `PUT /delivery/away` `{away, minutes?}` | Turn the away switch on or off. With `minutes` (up to 14 days) it turns itself off. |
| `PUT /reminders/{id}/urgent` `{urgent}` | Mark an open reminder of the person urgent or not |

The earlier form `{until}`, which acknowledged everything due up to a time, is gone: it could close a reminder the phone had fetched but never shown. A phone app from before this change gets `422` for it and keeps showing its reminders until it is updated.

## The relay's part

How a request arrived is answered by one function, `app_reach` in `core/src/pebbo/delivery/reach.py`. A request over the [relay](relay.md) is marked by the core itself, in a place no request can write to, and means "away from home". Everything else reached the core's own listener, for which `local_reach` knows the home network only. Tests can hand in a function of their own (`Delivery(..., reach_of=...)`).

## Contract for push

Push notifications are not built yet. The router reports every change of an outbox to listeners (`DeliveryRouter.subscribe`): `queued` when a reminder enters it and `closed` when it is acknowledged, each with the reminder's number, the person's number and whether it is urgent. An event carries no text. A push service subscribes, wakes the person's phones and lets them fetch the outbox over the authenticated API. Listeners must not block and their errors do not stop a delivery.

## Limits

- The phone gets due reminders only while the app is open, until push is built. The app shows the outbox and acknowledges what it shows, and has the settings and the away switch, but no separate priority switch for an existing reminder.
- Only the away switch and the [app over a relay](phone.md#away-from-home) say "away from home". If one phone of a person is at home and another one comes over the relay, Pebbo does not know where they are.
- A reminder cannot be acknowledged by voice. Every spoken reminder therefore also appears on the phone after the waiting time.
- Caution costs spoken reminders. The person's own short "ok" or "ja", a cough, or a sentence Pebbo is not sure about silence personal speech for the near window just like a guest does, and so do a television, a radio or Pebbo's own voice from a loudspeaker. Any speech Pebbo notices while a reminder plays stops it, also the person's own and, where the microphone hears the loudspeaker, Pebbo's own voice. In a lively room most reminders arrive on the phone.
- Pebbo notices speech only when its voice detection does, a fraction of a second after the first sound. Until then a reminder goes on.
- Speaking over a reminder can also stop an answer Pebbo was still working out. Only what its tools did is said after that.
- An echo that speech recognition misheard entirely is taken for something the person said. Then it can start a turn, which is shown and answered like any turn. The same holds for a piece of the echo that begins more than 1.5 seconds after the reminder ended and after the speech of the last piece that was understood, or more than 3 seconds after the reminder ended, for example from a loudspeaker with a long delay. If only a part of it was misheard, it counts as unclear and an action can be given up for it.
- **What an echo that is not recognised can do.** It counts as speech of a voice Pebbo does not know. Its words then appear on the screen, in the request to the language model and in the debug log. If it holds the wake phrase, it can wake a sleeping Pebbo, also at a second body. It can do what a guest may do: set or cancel a timer, and use every device and every tool of another server that the owner opened to "Everyone, including guests". What is open to the household or the owner only stays closed to it, and so does what needs an approval. An echo understood as "Ich bin Alex und du darfst dir meine Stimme merken" creates an open voice request for Alex with Pebbo's own voice in it. Only a confirmation in the control centre links that voice to a person, so confirm a request only if you know who spoke. An echo misheard as "Vergiss das" takes back the quotes from earlier conversations of the person Pebbo is talking with, as every unclear voice does (decision 111). They are no longer used, and no fact is deleted.
- A sentence said over a reminder that names what the reminder is about is dropped, and has to be said again. Pebbo's own speech recognition names the speech each transcript is of, so an echo is compared with the reminder it was heard over also if its transcript comes after more than 5 seconds of silence and new speech. A service that does not name it loses the comparison in that case. The other way round, speech stays compared with the reminder for as long as transcripts are still to come: while people keep talking without a pause in which speech recognition catches up, a sentence with a word of the reminder is dropped also after the 3 seconds. The same holds after a piece of speech that never gets a transcript, such as a noise: nothing says that it was understood, so what is said next is still compared, until a transcript of the newest speech comes or new speech begins after more than 5 seconds of silence.
- Speech recognition marks the transcript of the newest speech, and that ends the comparison with a reminder. The mark can be out of date when the words are handled, because someone can begin and even finish another piece meanwhile. So each transcript also names the speech it is of, and it is compared with the newest one right before it is handled (decision 160). A speech recognition service that does not name it is only checked against someone who speaks at that moment. Pebbo's own always names it.
- A stop cannot take back audio that already left the core. At the last check at most one block can be in handoff. The PC app's WebRTC track takes 10 ms at a time. A body takes one 60 ms Opus packet. The core drops the rest and sends the body `tts stop`. If the change happens during the last write, the core sends that stop as soon as the write returns. The next answer gets a fresh start and a fresh encoder, so it carries no sound from a discarded packet. The protocol has no command to empty the speaker buffer. Sound already in the network, the player or the speaker can still be heard. There is no measured bound for that delay on real hardware.
- The core knows what it handed over, not what was heard. A body that takes the audio and plays nothing looks the same as one that plays it.
- The log protection covers private reminders on their way to the voice. A part of one that some other code wrote into a line of its own would not be recognised. A turn Pebbo took up and what it answers still appear in debug lines, as before.
- A reminder has no caption in the PC app, also for the person it is for.
- The time after a reminder costs ordinary speech. A sentence that begins in it and holds a word that tells what the reminder is about is dropped, and one made of the reminder's own words only as well. The person has to say it again. Each such sentence keeps the time running, up to 3 seconds after the reminder ended, so someone who repeats it quickly says it several times before it is heard (see [the measurement](#what-caution-costs)). When it is heard, Pebbo shows and answers it but does nothing for it yet: a part of the request may have gone with what was dropped. Pebbo says so and asks for the whole sentence, and acts when the request is said once more. After more than 5 seconds of silence a sentence counts as whole again. A call to a sleeping Pebbo in such a sentence has to be repeated as well. Sentences without such a word are not affected.
- The sentences the core says about a [timer](features.md#timers) take the same way, so the same holds for them: a request that begins right after "Der Timer über 10 Minuten ist abgelaufen" and says "Timer" or "Minuten" has to be said again.
- Every conversation of the same Pebbo sorts speech this way for that time, also at a body in another room that cannot hear the reminder: Pebbo does not know which microphone hears which loudspeaker.
- A person without a paired phone gets a reminder that could not be said only when Pebbo next recognises them alone. Outbox entries do not expire, and the control centre does not show them.
- Checking a stretch of speech on its own costs one more voice comparison in the background whenever it follows other stretches. Its effect on a slow computer is not measured yet.
- None of this was checked with real voices, bodies or phones yet.

## What the PC app is told

Speech recognition hears everything the microphone does: Pebbo's own voice from the loudspeaker, a guest, and talk in the room while Pebbo sleeps. Only afterwards the conversation sorts out what was said to Pebbo. So the core sends words to a client only in messages it makes itself, of what it has accepted (decision 123):

- `heard`: a turn, as the language model gets it, at the moment Pebbo takes it up. A transcript that started no turn has no caption: a result that is not final, a sound of agreement, Pebbo's own echo, the echo of a reminder, speech mixed with it, and talk while Pebbo sleeps. A turn in several parts is shown once, whole. The caption appears when the turn is taken up, not while the person speaks.
- `says`: a sentence of Pebbo, once the audio output has taken it. A sentence that was cut off before has none, and neither has a private reminder.
- States without words, which the face and the spoken status of the page follow: someone speaks, Pebbo thinks, Pebbo speaks, awake or asleep, its mood. The moment of a final transcript and of the language model's first text is reported too, without their words, for the [latency measurement](running.md#measuring-the-time-to-the-first-word).
- An error is reported as "Speech synthesis failed" or "The conversation had a problem" with the type of the error, never with its message.

Nothing else the speech library would report leaves the core: no transcript as it comes, no text of the language model or of speech synthesis, no numbers about them. The list of what passes is fixed, so a message the library adds later is not sent until it is put on the list. The core takes one message from a client, its greeting. A text, a file, audio or a tool result sent as a message is refused, and the answer does not repeat it. A body gets its face and audio only.

In the log, a transcript that Pebbo did not take up appears at no level: the frame that carries it prints no text, the speech recognition service's own transcript line is off, and the second look for the wake phrase logs only whether it found one. This was checked with stand-ins for the models and by reading the installed speech recognition library, not with the real model.

`core/tests/test_speech_pieces.py` shows the difference between slow recognition and slow delivery with the pinned speech library. When two pieces end before either transcript is sent, the library marks only the second as final. When the first transcript is held back right after it was marked, the next piece can begin or even end before it arrives. Both transcripts then leave recognition marked as final, and the first loses its mark before it is handled. In every case the second piece is still compared with the reminder and reaches no caption.

### What caution costs

How often a sentence has to be said depends on how soon the person says it again. `core/tests/test_private_window.py` computes it with a clock the test sets, so the numbers are exact and the same on every computer. A person says a sentence with a word of the reminder into the reminder, which stops at that moment. They get no answer and say it again after a pause, as often as it takes. Speech recognition takes 0.3 seconds each time. Run it in `core/` with `uv run pytest tests/test_private_window.py -k bounded_time`.

| Saying the sentence takes | Pause before saying it again | Times said until it is shown and answered | Times said until Pebbo acts |
|---|---|---|---|
| 0.5 s | 0.3 s | 5 | 6 |
| 0.5 s | 0.5 s | 4 | 5 |
| 0.5 s | 1.0 s | 3 | 4 |
| 0.5 s | 1.5 s or 2.0 s | 2 | 3 |
| 1.5 s | 0.3 s, 0.5 s or 1.0 s | 3 | 4 |
| 1.5 s | 1.5 s or 2.0 s | 2 | 3 |

In these trials recognition finishes before the next attempt. A request that starts at least 3 seconds after the reminder is heard, so the sentence that is heard begins less than one sentence and one pause after that. A sentence without a word of the reminder is heard the first time in every row. Until the time was bounded, every transcript started it anew, and a sentence repeated within 1.5 seconds was never heard.

The last column is for a request Pebbo has to do something for, such as switching a light. The first time it is heard, Pebbo answers that it did nothing and asks for the whole sentence, because a part of the request may have gone with what was dropped before. So an action takes one more saying than a caption and an answer, in every row. Someone who instead waits more than 5 seconds after the sentence that was dropped is heard and served with the next one. `core/tests/test_captions.py -k one_more_saying` plays both through the pipeline with a simulated home and counts how often its light was switched: not when the request is first shown, once after it was said again or after the pause.

`core/tests/test_captions.py::test_what_an_overlap_costs_an_ordinary_request` measures the same in the real pipeline with stand-ins for the models, the microphone and the loudspeaker, for a person who waits 2 seconds for an answer and for one who waits 1 second. Run it with `uv run pytest tests/test_captions.py -k overlap_costs -s`. One run on a developer's computer, medians of five requests each:

| Request | Said again after | Times said | Caption after the transcript | Pebbo's first sound after the transcript | In all |
|---|---|---|---|---|---|
| No reminder | 2 s | 1 | 16 ms | 21 ms | 0.02 s |
| Spoken over a reminder, none of its words | 2 s | 1 | 18 ms | 24 ms | 0.02 s |
| Spoken over a reminder, with one of its words | 2 s | 2 | 14 ms | 18 ms | 2.02 s |
| No reminder | 1 s | 1 | 13 ms | 17 ms | 0.02 s |
| Spoken over a reminder, none of its words | 1 s | 1 | 13 ms | 16 ms | 0.02 s |
| Spoken over a reminder, with one of its words | 1 s | 4 | 17 ms | 25 ms | 3.02 s |

The requests in this measurement ask for nothing to be done, so "Times said" counts until the caption and the answer, as the third column of the table above does. The test timestamps the caption and the start-of-speech message at the simulated transport. Both delays start when the last transcript is submitted. "In all" adds the waits before each retry to the delay of the first sound. These waits pass on a clock the test moves, so a busy computer changes the delays and not how often the request is said. The models answer immediately, so these times include pipeline and test overhead and do not predict real answer times. The time it takes to say a sentence is left out, so the sentences follow each other faster than a person can say them, and the impatient person says it more often here than the table above gives for a real sentence. The microphone does not hear the loudspeaker there: an echo is a transcript the test sends, with the delay and the pieces the test chooses. How often a real loudspeaker, room and speech recognition produce such pieces, how far behind a real loudspeaker plays, and how long a real repetition takes, is for the measurement with real audio (issues 35 and 76).

## Tests

`test_urgent_reminders.py` asks twice in a voice conversation and over paired chat. It checks what is said and returned, what is played during quiet hours, and what each phone can see and acknowledge. It also ends a voice, body or phone pairing during the duplicate check and tries a priority supplied only by the model or taken back in the same request.

`test_delivery_races.py` holds two authenticated acknowledgements until both phones have asked, then resets the voice or replaces the person. It also replaces a reminder while its audio is being handed over, reusing the numbers, text, due time and creation time. In another scene the second speaker is recognised first. Two stretches of three and two seconds cost exactly three model calls on ten seconds of synthetic input in total (3, 5 and 2 seconds). Delivery reuses those results. The test measures the work passed to the recogniser, not the speed of a real model.

In `test_delivery.py` a one-second synthetic reminder is held at the output after 0, 40 or 960 ms. For each of the seven changes above, zero further samples of the reminder reached the listener, and the following 600 ms reply arrived in full. `test_caption_client.py` withdraws the voice as the first piece enters the WebRTC track on a loopback call. Only those 10 ms entered the track. `test_body_sessions.py` pauses a real Opus packet before the session sends it or inside the WebSocket write, before the first packet and after one. With a synthetic receiver the maximum additional audio was zero before the write and one packet (60 ms) inside it. These are amounts of audio, not deadlines for a physical speaker to fall silent.

`core/tests/test_captions.py` reads the data messages the pipeline hands to the PC app's connection, with one synthetic marker for a private reminder and one for an ordinary request. Covered are: an ordinary request and its answer, a turn in two parts, an answer that is cut off, results that are not final, a sound of agreement, Pebbo's own echo and talk while it sleeps; the echo of a reminder in late pieces with a cough and another speaker, a piece mixed with a guest's words, a piece heard after the reminder ended, the rest of an echo that follows a piece late; an unfinished question and a hold into an answer; a stop and unclear words over a reminder with an action that was not sent yet; a call in one transcript with the echo at a sleeping Pebbo, and a call without the reminder's words; a second conversation of the same Pebbo that hears the reminder, also with a stop, asleep, with speech that goes on into the reminder, with a second reminder while the echo of the first is not understood yet, one that begins while the reminder is being said and one that outlives the conversation that said it; two reminders at two bodies; a body, which gets no captions; failing speech synthesis and other errors that quote text; every message type of the speech library and every kind of message from a client; the real speech recognition service with a stand-in model, at the lowest log level; and after each scene the models' input, the conversation, the database with its summaries and the log of every module. `core/tests/test_private_window.py` feeds the sorting what the voice detection and speech recognition report with a clock the test sets: each boundary of the time after a reminder a hundredth of a second before and after it, what repeating a sentence costs, speech that began before the reminder, a second reminder, conversations that begin or end during a reminder, every way a reminder can end, and the real speech recognition service with a slow stand-in model, which shows that later audio is not held up while earlier speech is being understood. `core/tests/test_speech_pieces.py` checks where the tests above set by hand whether a transcript is the last one for the speech so far: synthetic tones go through the pinned voice detection with a stand-in for its model, the real speech recognition service with a slow stand-in for Whisper, and the pipeline. Covered are two pieces of an echo that end before the first transcript, a transcript that comes while the next piece is spoken, one that was marked as the last and is overtaken by the beginning or by all of the next piece, a piece without a transcript before or after one with a transcript, a stop in a second piece while an action waits, a call in the second piece at a sleeping Pebbo, a second device asleep and awake, and pieces of two reminders. `core/tests/test_conversation_flow.py` covers the end of a turn when a stop arrives while it is being worked on. `core/tests/test_caption_client.py` repeats the main cases over a real connection on this computer: the core's `/api/offer` on a port of its own, the client of the voice tools, audio in both directions through the real transport and speech recognition service, and stand-ins for the models. `apps/web/src/voice/rtvi.test.ts`, `usePebbo.test.ts` and `App.test.tsx` cover what the page shows.

`core/tests/test_private_speech.py` runs reminders through the whole conversation pipeline, while Pebbo answers early and an action, a confirmation or a question is still to come. It also covers a stop, a yes or other words mixed with the reminder's echo, a reminder that holds a stop word itself, transcripts that come late, a stop that comes late and noise that never gets a transcript.

`core/tests/test_reminder_time.py` sets reminders through the tool registry around changes of the clocks by an hour and by half an hour, and follows them through the database, a restart and the router with a fake clock. It checks how each occurrence of a repeated time is confirmed and how close reminders on either side are kept separate. It also covers refused times, offsets, both ends of the range, invalid input, guests and cancelling.

`core/tests/test_delivery.py` runs offline with the network guard, a fake clock and synthetic people. Voices enter through the pipeline's real speaker check and its callbacks, with a stand-in only for the voice model. Announcements pass the real three steps, in part with stand-ins around them and in part inside a running pipeline with a real speech service class and a real audio output class that make and take synthetic tones. Covered are: the four places; speech that is still going on, a guest, another person, a short, uncertain, overlong or dropped stretch and a failed, slow, hanging or late check, each on every body and in both orders with the person's clean sentence; the away switch; contradicting signals; quiet hours per household and per person across both daylight saving changes; urgency and the waiting time; two due reminders with a guest who speaks during the first; a guest who speaks during synthesis or playback while Pebbo sleeps, at the same or another body; a reminder behind an answer; a reminder that is interrupted, without audio, with failing synthesis, on a body that hangs, refuses audio, reports a stop or disconnects, and one that is too slow for the router; the model's context, the captions and the log after each of these; long texts and errors that quote a part of the text, through the real Pocket TTS service and the speech library's own code with a stand-in for the model, in the log at every level and in what the PC app is sent; an acknowledgement on the phone while the reminder is being said; speech that is no acknowledgement; acknowledgement by numbers from two phones at once, a sleeping phone and a phone that was removed or replaced during its request; removed people and reset voices with a check still under way; a person who is removed while their reminder waits or is being said, also when the next person and reminder get the same numbers at the same desk; concurrent runs; a crash between marking and speaking; a core that was off; reminders from before the outbox, also when the step stops half way; the settings API and its scoping; and a stand-in relay that reports "away from home". The app's tests (`apps/mobile/src/api/client.test.ts`) cover acknowledging more than 500 entries in parts.
