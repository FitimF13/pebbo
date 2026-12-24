# Routines, calendar and the morning briefing

Pebbo learns new behaviour by talking. There are no command words: after every sentence the action agent (decision 50) reads the conversation and picks tools by their descriptions. Routines, appointments and the briefing are such tools. This page explains how they behave, how they are stored and how integrations plug into them. The [features](features.md#routines-taught-in-plain-language) describe the goals.

## Teaching a routine

1. **Say it in your own words.** For example:
   - "Pebbo, jeden Werktag um sieben sagst du mir guten Morgen." (every weekday at seven, say good morning)
   - "Wenn ich gehe und niemand mehr da ist, schalte alle Lichter aus und sag mir Bescheid." (when I leave and nobody is home, switch off all lights and tell me)
   - "Wenn Sara heimkommt, erinnere mich daran, die Post zu holen." (when Sara comes home, remind me to get the mail)
   - "Eine Viertelstunde vor Sonnenuntergang sag: Zeit, die Pflanzen zu giessen." (a quarter of an hour before sunset, say: time to water the plants)
2. **Pebbo reads it back** and asks: "Ich habe verstanden: Montag bis Freitag um 07:00 sage ich «Guten Morgen». Soll ich die Routine so speichern?" Until you answer, the routine is a draft and does nothing.
3. **Correct it** by just saying what is different ("Nein, um acht", "Ja, aber erst um acht"). The new version replaces the open draft and is read back again.
4. **Say yes** ("Ja, passt") and it is saved. Saying "Nein, lass das" discards it.
5. **Try it:** "Probier es jetzt" checks the conditions now and says what the routine would do, without doing it, before or after saving. The dry run appears in the run log.

Later you can ask "Welche Routinen habe ich?", "Pausier die Lichter-Routine", "Mach sie wieder an" or "Lösch die Morgen-Routine". Before deleting, Pebbo reads the routine out and asks, because it cannot be undone. If a name fits several routines, Pebbo asks which one you mean. The owner can manage every routine, everyone else their own. In a conversation, only the person who taught a draft hears about it. Not even the owner does.

All of this works the same by voice and in the [phone app's chat](phone.md#using-the-app).

When a new routine starts on the same trigger as an active one, Pebbo says so while reading it back, so you can decide whether both should apply.

## When a yes counts

The model that picks the tools is small and sometimes wrong, so its choice alone saves nothing (decision 103).

- **A yes answers a question.** Pebbo keeps the question it asked last ("Soll ich die Routine so speichern?") in the conversation it asked it in: one voice conversation or the chat of one phone. Only the same person can answer it there. A yes on another phone, by another person or after a restart finds no open question.
- **A voice has to be recognised.** Speaker identification only suggests who is speaking, and a short "Ja" is often not enough for it. A spoken yes counts only if that very sentence was recognised as the person's, on its own and not together with what was said before. Otherwise nothing changes and Pebbo asks for a whole sentence ("Ja, speichere die Routine"), without reading the routine out again, because it may not be the person who hears it (decision 151). A paired phone needs no such check, because its token says whose it is.
- **For ten minutes, and only as the next answer.** After ten minutes the question is stale. If you talked about something else in between, someone else spoke, Pebbo failed to understand a sentence, or a spoken question was not played to its end, it reads the routine again instead of guessing what the yes meant. A yes begun before the spoken question has ended is ignored, so say it again. A yes also does not count if someone speaks again, or the conversation ends, while Pebbo is still thinking about it. A question belongs to the conversation it came from: if that ends first, Pebbo neither asks it nor saves a draft, and the next conversation does not hear of it. It also ends when the person is removed or their stored voice is deleted (decision 160). A forgotten draft is deleted after an hour.
- **A second look.** Before Pebbo saves, pauses, resumes or deletes a routine, a separate short request to the model reads your sentence again together with what Pebbo is about to do: is it a request, a yes, a question, a change or a no? Only a request or a yes counts. A change is taught as a correction, a no discards the draft, a question is answered and changes nothing, and everything unclear is asked again. If this request fails or takes longer than five seconds, nothing happens either, and Pebbo says that it could not check your answer, not that you were unclear. The same check protects [devices](smart-home.md#how-pebbo-uses-it).
- **One step per sentence.** A sentence about a routine does only that. "Mach jeden Morgen das Licht an" does not also switch the light on now, whatever the model picked.
- **The read-back is what will run.** It is built from the stored routine, not from the model's words. For Home Assistant's device tools it names the device and what happens to it. If a call reaches a whole room or several devices, every lock, alarm, garage door and gate among them is named with its own effect: "alles im Bereich Flur ausschalten (auch Haustür aufschliessen)". For other tools it adds the tool's name and every argument the model's description leaves out. A gap between runs or a daily limit other than the usual one is read out too.

- **Only for what was read or shown.** See [which version a decision is for](#which-version-a-decision-is-for).

When something goes wrong, Pebbo says so: the model did not answer, the routine was not understood, a device is unknown or several routines came at once. In the chat, a reply ends with "Die Routine «...» ist noch nicht gespeichert." as long as a yes is missing.

## Which version a decision is for

A page of the control centre or a question in the chat can be older than the routine it is about. The number of a routine does not help, because the database gives the number of a deleted routine out again. So every routine has a version, a random value (decision 119):

- **When it changes.** Saving, approving, pausing and resuming a routine draws a new version, and so does the start of the core. A new routine gets its own, also a corrected draft, which is stored as a new routine. A run changes nothing. Routines from before versions existed get one when the core starts. A second core started on the same database draws new versions as well, even if it then ends because the port is taken: open pages and questions are outdated then, and a start or a run at that moment is treated as changed. [Restoring a backup](backup.md#restore-a-backup) pauses every routine and draws new versions.
- **What it covers.** `GET /api/control/routines` gives out a `version` made of that value, the name and the text of the routine as listed. The words count too, because they contain names of people, who can be renamed or replaced while the routine stays the same.
- **Decisions name it.** `POST /api/control/routines/{id}/status` takes it as `version` in the body, `DELETE /api/control/routines/{id}` as the parameter `version`. If the routine would be listed differently now, the answer is 409 and nothing happens. Without a `version` the answer is 409 too, so a page from before this existed can still show routines but decide nothing until it is reloaded. If the routine is gone, the answer is 404.
- **In a conversation,** Pebbo remembers with its question which version it read out and in which words. A yes, a no or a correction reaches only that version. If it is gone, Pebbo has nothing open. If only a name in it changed, Pebbo reads it again. "Pausier sie" means the routine talked about last, also after it was approved or paused elsewhere, but never another one with its number. For this, every routine also has a second random value that never changes. If the routine is gone, Pebbo asks which one you mean.
- **One step.** A change happens in one database statement that expects the version, so of two decisions at the same moment only one counts. An approval reads the devices first, which can take a while, and until then the routine stays as it was. After that Pebbo checks the version, the words, the owner and, in the chat, the pairing of the phone again. Then it activates the routine and stores what the approval covers together, or neither if something changed or cannot be stored.
- **Runs.** A start belongs to the version whose time came. Pebbo compares it right before the first action, after waiting for earlier routines and after reading the devices. If the routine was changed, approved again or replaced by then, this start is dropped, also when the new one has the same number and time. The next date is not affected. The comparison is made just before the first action is called, and nothing is waited for in between. Later steps of a run that already began still run after a change, except those that need an approval: these are compared again. A running routine never rests on the approval of another version either, see [approvals](approvals.md#routines).

- **Not for what had passed.** The scheduler checks every few seconds, later if a routine takes long, and makes up for a time it missed by less than ten minutes. Only a time after the last change of the routine counts for that. A routine for four o'clock that is approved, resumed or replaced at one second past four starts the next day, one that is approved a second before four starts at four. The same holds for sunrise and sunset. The time of the change is stored together with it and is kept when the core starts again. If the clock of the computer was ahead at the change and is set back, the change counts as made when the scheduler notices that. Someone arriving or leaving and a change of a device start only a routine that was active in this version when it was reported. A departure is reported when Pebbo notices that it has not heard someone for a while, see [presence](#presence).
- **The run log.** A run is logged for the routine that ran, also if it was paused meanwhile. If the routine was deleted during its run, the run is not logged, and the other routines that are due still run. They also do if a routine fails unexpectedly. The log of the core then names only its number and the kind of error, and the run log marks the step that failed, see [when a run is interrupted](#when-a-routine-is-due). A reminder for a person who was removed during the run is not planned, and the run log shows that step as failed. A routine that got its number inherits neither the log entry nor the gap between runs or the daily limit.

Trying a routine out ("Testen") changes nothing and always shows the routine as it is now.

## When a routine is due

The scheduler, today's briefing and the dry run use the same local schedule (decision 141). For an active time, sunrise or sunset routine the dry run checks the conditions now and also gives the next scheduled time it finds within 366 days. Permissions, conditions, quiet hours and limits still apply when that time comes. The first check after a restart establishes the starting point. It runs nothing from the time the core was off.

- **One start for a planned time.** Before a routine that the clock starts can do anything, the scheduler reserves its planned time in the routine's own row of the database, for example 02:30 on 31 October or four hours after Monday's sunset. The same statement expects the version of the routine that was checked, so a routine that was changed or paused in that moment does not start. A reserved time never starts the routine again: not in a check that overlaps the first, not after a restart, not after pausing and resuming or a renewed approval, and not when the run log has lost the entry, because it keeps only the newest runs. The next day has its own planned time. Reserving is no change to the routine. Its version, approval and permissions stay as they are and are checked on every run as before. The briefing and the dry run only read the reservation and reserve nothing. If the reservation itself fails, for example because the database is locked for too long, that routine does not start, and the other routines that are due still do. The following checks try again for as long as a missed time is made up for, less than ten minutes, also when the clock goes back in between, and start it at most once. If the reservation was stored but its answer got lost, the routine does not start for that time. A database from before this was stored gets the column when the core opens it, and a backup from then gets it in the restored copy. Such a database cannot say which planned times started its routines until then, and an empty reservation would say that none did. So each routine gets a note with the moment the column was added, in the place of the reservation. Column and note are stored together or not at all, so a core that is stopped in between starts over. A routine with that note does not start at the second of two equal times if the first lay before that moment, for example after an update between the two 02:30. A start that is known stays behind the note and stays taken. The next start replaces both.
- **When a run is interrupted**, Pebbo does not know whether the step it was carrying out took effect. A lamp may have been switched although the answer never arrived. That happens when a step raises an error or the core is stopped in the middle of a run. Pebbo does not try again, neither then nor at a repeated time, because carrying out a step twice can be worse than missing it. The run log keeps the steps that ran and marks the interrupted one as "abgebrochen, Wirkung unbekannt" (outcome `interrupted`). The steps after it did not run and are not listed. If only the closing report could not be spoken, all steps are listed as they ended. Such a run counts for the gap between runs and the daily limit. If the computer loses power or the core is killed in that moment, nothing can be logged, and the day has no entry for the routine. The planned time stays reserved in both cases, so someone has to look at the device, and the routine starts again at its next planned time.
- **After a restore**, the copy is held back until the owner released it (decision 120), so it starts nothing, and after the release every routine is paused. A planned time that passes meanwhile is not started and not reserved. Resuming a routine is no start: a time that had passed by then does not start it, also not within the ten minutes the scheduler otherwise makes up for, and the next planned time does. The reservation comes back with the backup, so a time the backup knows as started stays taken after resuming, also the second 02:30 of a night in which the first one ran before the backup was made. What the earlier instance started after the backup was made, the copy cannot know. That matters for a repeated time, where the second 02:30 could repeat a step, even an approved lock, that the earlier instance carried out at the first. So in a restored instance a routine that the backup already held does not start at the second of two equal times if the first one lay between twenty minutes before the backup was made and the last change of the routine, usually its resuming. Twenty minutes: ten in which the earlier instance may still have made up for the first time, and ten more because a check reserves some time after it began, when the routines before it took long, and because a backup notes its time shortly after it copied the database. A check that needed more than ten minutes before it reserved is not covered by that. Nothing is written for it, neither a reservation nor a log entry, and the briefing and the dry run leave that time out as well. The cost is at most one missed start in that night. Where the copy can tell, nothing changes: if the backup was made twenty minutes or more after the first time and holds no reservation for it, the earlier instance did not start it, and the second one starts the routine. A routine resumed before the first time is started by the copy itself, and a routine taught in the copy after the backup is the copy's own. Two kinds of backup cannot tell even then. One made by a Pebbo that did not store reservations yet holds none, whatever was started. And the backup of a restored copy: that copy may have left a repeated time out because it could not tell, so it holds no start for it, and the copy made of it knows only the time of this last backup. Restoring either of them notes in every routine that its starts up to that moment are unknown, as described above, so the second of two equal times is left out if the first lay before the restore. The rule stays with a restored instance, because the copy never learns when the earlier instance was switched off: the release is not that moment, both can run side by side for a while, and when a routine was first resumed in the copy is not stored. So a routine from the backup that is paused and resumed between two equal times in a later year is left out that night too, other than in an instance that was never restored. A time the clock leaves out is treated in the copy as everywhere else.
- **When the clock goes back**, a daily routine has one chance that day. For example, in Zurich the briefing distinguishes "02:30 vor der Zeitumstellung" from "02:30 nach der Zeitumstellung". If the first 02:30 started the routine, the second is left out, also when that run was skipped because a condition failed, came too soon after the last run or was interrupted. A restart or renewed approval keeps the reservation. A dry run leaves the chance open. If Pebbo first starts checking between the two times or the routine only becomes active then, it can still run at the second 02:30.
- **When the clock jumps forward**, a missing time skips the whole routine if it needs owner approval, calls a tool or sets a reminder. A routine that only speaks and needs no owner approval may catch up at the first real minute that day. If the clock jumps from 01:59 to 03:00, the briefing shows 03:00 for a 02:55 announcement. Five minutes of the ten-minute window are already gone. Pebbo must have activated the routine before 03:00 and must check before 03:05. Quiet hours still apply.
- **For sunrise and sunset**, the weekday selects the solar event. Seven hours before Monday's sunrise can fall on Sunday evening. Four hours after Monday's sunset can fall on Tuesday morning. The briefing lists the routine on the day it actually starts. The offset counts elapsed minutes even across a clock change. Approval must precede the resulting start, rounded down to the minute. Each sunrise and sunset is a start of its own, named by the sun's day: near the polar circle a sunset just after midnight and the next one just before midnight fall on the same date, and both start the routine. Sunrise and sunset are those of the local day, also where the local date is a day ahead of the date in UTC at that hour, as in Tonga, Samoa and on Kiritimati (UTC+13 and UTC+14).

`core/tests/test_routine_schedule.py` checks these cases with clocks in Zurich, on Lord Howe Island, on Kiritimati and in Tonga, a simulated lamp, a lock approved through a paired test phone, and a database reopened between checks. It interrupts a run after the lamp was switched, by an error, by a cancellation and by a stop that can no longer write, and checks the repeated time and the next day after each. It also pushes the first run out of the log with dry runs, lets two checks overlap, and opens a database from before starts were reserved: before the night the clock goes back, between the two 02:30, and with the update cut off before the note was written. It follows two sunsets on one date in Reykjavik, and lets the reservation of one of two routines fail once, for longer than ten minutes, after it was stored, and across the hour in which the clock goes back. `core/tests/test_routine_restore.py` backs an instance up, restores and releases it with the real commands, with the clock those commands read set by the test. It checks that nothing starts while the copy is held or the routine is paused, and that resuming repeats no time that passed, also where the clock leaves a time out. Four cases with the two 02:30 in Zurich go through the real commands as well: a start the backup knows, a copy resumed between the two times, a backup from before starts were reserved, and a copy of a copy. Another copy of a copy keeps the start it knows when the clock of the computer is set back across it. The cases around the moment of the backup need many such moments, so there the test writes the restore's mark into a fresh database itself: in Zurich and on Lord Howe Island both sides of the twenty minutes before the backup, ten minutes before it, a first time after the backup, a routine resumed before the first time, one taught after the backup and one resumed a year later, each with the briefing and the dry run, and a copy in UTC, where no time repeats.

## Safety rules

- **Two steps.** The action agent passes the person's words to `teach_routine`. A second call to the model fills in the routine format; a correction such as "lieber um halb acht" changes the open draft and keeps the rest. On the reference PC this takes 2 to 4 seconds and filled in all five test sentences correctly, including a correction and a smart home action.
- **Smart home actions:** the second call also gets the device list of the integrations (see [smart home](smart-home.md#how-pebbo-uses-it)) and is told to give a tool only a device name or a room. Arguments the tool does not know are dropped, except that Pebbo asks if one of them names a day (see [weekdays in a draft](#weekdays-in-a-draft)). A single value is wrapped where the tool expects a list, because Home Assistant rejects, for example, `domain: "light"` when the routine runs. The read-back always ends in a verb ("werde ich Küchenlicht anschalten").
- **Nothing runs without a yes.** `teach_routine` only creates a draft. `confirm_routine` activates it after the person agreed, see [when a yes counts](#when-a-yes-counts).
- **Owner approval:** a routine that watches another person (for example "when Sara comes home"), that the agent marks as affecting others, or that uses a tool only the owner may use, needs the owner. Whether it reaches a lock, an alarm, a garage door or a gate is worked out from the device list, also when it only names the room; without a device list, Pebbo cannot say what a routine with Home Assistant's device tools would do and does not teach it. Taught by someone else, it waits as "Wartet auf Freigabe" until the owner approves it in the control centre (tab Routinen, Freigeben). The owner's voice alone never approves, so a routine they teach by voice waits in the control centre too.
- **Approving in the chat:** taught by the owner in the chat of their paired phone, the owner's yes can be the approval. Pebbo says so in the question ("Dein Ja ist zugleich deine Freigabe als Besitzer. Soll ich die Routine so speichern und freigeben?"), right after reading out the whole routine, and only a yes to exactly this question approves. An answer that contains a question mark ("Ja, und was heisst das?") never does, whatever the model makes of it. If the routine uses a tool whose effect Pebbo cannot work out itself, such as one of another MCP server, the approval has to be given in the control centre.
- **Approvals are not renewed by talking.** A routine that needed the owner is resumed only by the owner, in the chat of their paired phone or in the control centre, because they may have paused it on purpose. Everyone may still pause their own. Resuming it in the chat needs an approval that is still valid. A missing or lapsed one can only be given in the control centre (for a routine that is still active: pause it, then resume it). Without an owner nobody can approve.
- **Permissions at run time:** tool actions run with the permissions of the approving owner, otherwise of the person who taught the routine. The tool registry checks them on every run, so a child's routine cannot call an owner-only tool. A routine that needs the owner is skipped when the person who approved it is no longer the owner. The run log then shows the condition "der Besitzer die Routine freigegeben hat" as not met, while the routine itself is still listed as active. A routine paused or deleted at the last moment does not run. Roles are read again before a yes takes effect, also for the yes to deleting.
- **Targets that became risky:** before each run Pebbo compares the device calls with the current device list. If one now reaches a lock, an alarm, a garage door or a gate that was not read out when the routine was taught, for example because a lock moved into the room, the routine is skipped ("die Geräte dieselben sind wie beim Beibringen" is not met) and has to be taught again. The same happens while no device list is available, and to routines for locks saved before this check existed. This covers Home Assistant's device tools; tools of other servers are not classified yet.
- **Approvals at run time:** every tool action of a routine also passes the [approvals](approvals.md#routines) check when it runs. When the owner approves a routine, Pebbo remembers each step that was read out together with what starts the routine, the devices the step reaches, what they need and the owner's rules that apply. A run is covered only while all of that is unchanged and a current device list shows it, and only if the clock starts it: a time, sunrise or sunset, without a condition about people at home or a device. Presence comes from voices, and a voice never approves anything. So "when Jonas comes home, unlock the door" asks for an approval every time. A device that joined the room, a second device of the same name, a changed tool or a later rule is not covered: that call is held, and the run log in the control centre shows the step as "nicht ausgeführt, braucht eine Freigabe" (outcome `held`). The other steps still run. For a routine that only the clock starts, the owner approves the routine again by pausing and resuming it in the control centre. That does not help where presence or a device plays a part, nor for a script or a tool Pebbo cannot look into: these steps need an approval of their own on every run. Approving a routine never gives it the owner's rights.
- **Unknown devices:** a routine for a device or room that is not in the device list is refused while teaching, because it would fail on every run. The same goes for a routine that waits for a device state no integration reports.
- **Cooldown and daily limit:** every routine has a minimum gap between runs (15 minutes by default) and a maximum number of runs per day (6 by default). The agent can set other values when the person names them.
- **Quiet hours:** routines do not speak during quiet hours (`PEBBO_QUIET_HOURS`, 22:00 to 07:00 by default). Other actions still run, and the run log notes "quiet hours".
- **No language model needed:** the routine scheduler checks triggers and conditions and runs actions on its own. Only teaching needs the model.
- **Run log:** every run, skipped run and dry run is logged with its trigger, each checked condition and each action with its outcome. The last 200 runs per routine are kept.

## What a routine can contain

Pebbo stores routines in its own JSON format. The action agent fills it in; the core checks and normalises it (`pebbo.routines.model`).

| Part | Type | Fields | Example sentence |
| --- | --- | --- | --- |
| Trigger | `time` | `at` (HH:MM, see [times and numbers in a draft](#times-and-numbers-in-a-draft)), `weekdays` (empty means every day) | "jeden Werktag um sieben" |
| Trigger | `sunrise`, `sunset` | `offset_minutes`, `weekdays` | "eine Viertelstunde vor Sonnenuntergang" |
| Trigger | `arrive`, `leave` | `who`: a person, `anyone`, `first` (arrive) or `last` (leave) | "wenn die letzte Person geht" |
| Trigger | `device` | `entity`, optional `to` | "wenn die Haustür aufgeht" |
| Condition | `weekday` | `days` | "nur am Wochenende" |
| Condition | `time_window` | `from`, `to` (may run past midnight) | "zwischen sechs und elf am Abend" |
| Condition | `quiet_hours`, `outside_quiet_hours` | | "aber nicht in der Nacht" |
| Condition | `person_home`, `person_away` | `who` | "wenn Sara da ist" |
| Condition | `nobody_home`, `someone_home` | | "wenn niemand mehr da ist" |
| Condition | `device_state` | `entity`, `state` | "wenn das Licht im Flur an ist" |
| Action | `say` | `text` | "sag mir guten Morgen" |
| Action | `remind` | `text`, `in_minutes` | "erinnere mich an die Post" |
| Action | `tool` | `tool`, `arguments` | any registered tool, for example a smart home tool |

Routines cannot call the routine tools themselves. Sunrise and sunset are computed locally (NOAA approximation) from `PEBBO_LATITUDE` and `PEBBO_LONGITUDE`; without them Pebbo explains that the location is missing. Optional `report: true` makes Pebbo say the results of its tool actions after a run ("Ich habe drei Lichter ausgeschaltet").

### Weekdays in a draft

When teaching or correcting a routine, use `weekdays` on a time, sunrise or sunset trigger. Omit it or send `[]` for every day. A single daily expression such as `["täglich"]` or `["daily"]` also works. A `weekday` condition must narrow the week. Give it a non-empty selection in `days` (or the alias `weekdays`, never both). Leave out the condition for an unrestricted week.

No other trigger or condition can hold days. To limit an `arrive`, `leave` or `device` trigger, add a separate `weekday` condition. If `days` or `weekdays` on such a trigger, or on a condition like `time_window`, names a day or is invalid, Pebbo asks which days you mean, even if the day itself is valid. It neither drops the limit nor moves it elsewhere. There, `[]` or a single daily expression restricts nothing and is ignored. On a time, sunrise or sunset trigger, `days` prompts the question unless it is blank or only repeats `weekdays`.

Before anything is left out, the core checks everything the model filled in for the routine. A day that nothing reads there prompts the question about the days, whatever the field is called and also within a sentence, a list or an object: `"weekday": ["Mo"]`, `"repeat": "jeden Montag"`, `"on": {"Mo": true}`, `"from": "Mo", "to": "Fr"` on a time trigger, a day inside a time such as `"at": "montags 14:00"`, or `weekdays` beside the trigger or among the arguments of a tool that takes none. A day in an argument the tool does take belongs to the tool, such as `day` of `list_events`. Names, spoken texts and devices may contain a day. A field named exactly `day`, `days`, `weekday` or `weekdays` may repeat the days the routine is already limited to. Outside triggers and conditions a text may do so too, if it consists of nothing but days, "jeden", "am", "und" and a time, such as "Jeden Montag um zwei".

The `arguments` of a tool must be an object. A text or a list there is refused, because taken for no arguments it would lose the device as well, and the tool would reach every device. Only `null`, `""`, `[]` and `{}` count as blank, never `0` or `false`. A blank field that nothing reads is passed over everywhere. After such a question the next attempt tells the model what Pebbo had to ask.

Triggers and conditions are stricter, because everything in them says when the routine may run. Any other field that is not blank is refused there, such as `date`, `"every": 2` or `"repeat": "daily"`, and Pebbo asks when the routine should run. For a condition, and for a condition inside the trigger, it says that it did not understand a condition.

Three limits remain. The action agent only passes on the person's words as `text`. Day fields it adds next to `text` are not read, because the routine is filled in from the words. A field that belongs to another kind of trigger or condition is ignored if it names no day, for example `at` on an `arrive` trigger or `to` on a time trigger. Models fill in such fields without a meaning. So "when I come home at two" has to become a `time_window` condition, otherwise the time is missing when Pebbo reads the routine back. A limit without the name of a day, such as `"every": "2 weeks"`, `"interval_weeks": 2` or `"except": "Feiertage"`, is dropped beside the trigger, on an action and among the arguments of a tool. Models add harmless fields there, too, and the core cannot tell them apart. The person only hears the days when Pebbo reads the routine back, so they have to notice that the rest is missing.

The core accepts whole German and English day names and abbreviations, including `["Mo", "Fr"]` and `["Mondays", "Fri."]`. Groups include `werktags` or `weekdays` (Monday through Friday) and `Wochenende` or `weekend` (Saturday and Sunday). Integers and digit strings use the same numbering. Both `1` and `"1"` mean Monday. Both `7` and `"7"` mean Sunday. The stored format still counts from Monday at 0 to Sunday at 6, with `[]` for all seven days. A draft sent back to the model for a correction uses abbreviations so copying it keeps the same days. Existing routines and approvals stay as stored.

Pebbo asks which days you mean if any item is invalid, including a boolean, a number outside 1 to 7, a blank, `null`, a longer word like `Monster` or an exclusion like `täglich ausser Sonntag`. List the days to include instead. A daily expression must stand alone. Weekday conditions must have a day in common with each other and with any days on the trigger. A sun trigger with an offset is compared only at run time because the offset may cross midnight. An invalid selection creates no draft and replaces none. After a failed correction, a yes only gets the previous draft read back again, and a no discards it. Saving still takes a separate yes to that question.

The paired chat tests in `core/tests/test_routine_weekdays.py` compare the read-back and the days stored after confirmation with the days the scheduler switches a simulated lamp over a week. The model responses are scripted. How often a model chooses those inputs is unmeasured.

### Times and numbers in a draft

`at` of a time trigger and `from` and `to` of a `time_window` hold one time of day. The core reads the whole field or asks (decision 149). It stores HH:MM, and that is what Pebbo reads back, saves after your yes and schedules.

| Form | Examples | Read as |
| --- | --- | --- |
| Digits, counted in 24 hours | `7:30`, `07:30`, `07:30:00`, `7.30`, `7h30`, `7:30 Uhr` | 07:30 |
| Hours in German | `14 Uhr`, `14 Uhr 30`, `14h`, `14` | 14:00, 14:30, 14:00, 14:00 |
| With am or pm, counted in 12 hours | `7:30 PM`, `2 p.m.`, `12 am`, `12 pm` | 19:30, 14:00, 00:00, 12:00 |
| Noon | `noon`, `Mittag` | 12:00 |
| Midnight | `midnight`, `Mitternacht`, `24:00`, `24 Uhr`, `24` | 00:00 |

A leading `um` or `at` is fine, and so are a whole number for the hour (`14`, `0`) and a list with a single entry (`["14:30"]`). `2 Uhr` is two at night, as in any 24-hour time, and the read-back says so ("um 02:00").

Everything else prompts a question that names a form Pebbo reads ("Sag es bitte so: um 14 Uhr 30."):

- **Not a time or a contradiction:** `25:00`, `19:30:71`, `1430`, `19:30 pm`.
- **Not exactly one time:** `not at 19:30`, `gegen 14:30`, `14:00-16:00`, `14:00 oder 15:00`.
- **Two readings:** `um zwei`, `halb drei`, `viertel nach zwei`, `7 o'clock`.
- **More than a time of day:** a part of the day (`7 Uhr abends`), a date (`2027-02-03T07:30`), `morgen um 7` or a time zone (`14:00Z`). A day of the week prompts the question about the days, also if `weekdays` names the same one.

Midnight on certain days could be the start or the end of the day. So with days on the trigger or a `weekday` condition, `24:00` or `Mitternacht` as `at` or `from` prompts the question which one you mean. `00:00`, `0 Uhr` and `12 am` are always the start of the day. One limit remains: a draft only keeps `00:00`. If a daily routine at midnight is limited to certain days in a later correction, Pebbo does not ask which end of the day you meant. The read-back then says, for example, "am Freitag um 00:00", which is the night from Thursday to Friday. A window that begins and ends at the same time would never be open, so Pebbo asks for that, too.

Numbers follow the same rule. A field that is missing or blank gets its usual value. Otherwise it has to be a whole number, also as text with a sign such as `"-30"`, and in the range:

| Field | Usual value | Range |
| --- | --- | --- |
| `offset_minutes` of a sunrise or sunset trigger | 0 | -720 to 720 |
| `in_minutes` of a reminder | 0 | 0 to 1440 |
| `cooldown_minutes` | 15 | 0 to 10080 |
| `daily_limit` | 6 | 1 to 100 |

Pebbo asks for the number if the field holds anything else, such as `-2 Stunden`, `1.5`, `30.0` or `true`, or a number outside the range. It is neither replaced by the usual value nor moved into the range.

As with days, such a question creates no draft and replaces none. The next attempt tells the model what Pebbo had to ask, but only if it is one of Pebbo's fixed questions. One that quotes a name or a device is not passed on. Routines that are already stored stay as they are. This is only about what the core does with the fields. Turning "halb drei am Nachmittag" into `14:30` is the model's part, and how often it gets that right is unmeasured. If it fills in a valid but wrong time, only the read-back shows it.

A routine keeps its local time when the clocks change, see [when a routine is due](#when-a-routine-is-due). The settings for quiet hours are read separately and keep their format, `HH:MM-HH:MM`.

`core/tests/test_routine_times.py` follows each form through the phone chat to a simulated lamp. It checks every five minutes over a whole day that the lamp switches at the stored time and at no other. It also covers unclear times and numbers and both clock changes in Zurich. The model responses are scripted.

## Presence

Presence is local and, for now, comes only from the voice: when speaker identification recognises a person, they are "near Pebbo" and count as at home. After `PEBBO_PRESENCE_AWAY_MINUTES` (60 by default) without hearing them, they count as away. Arriving and leaving are events for `arrive` and `leave` triggers. Presence lives in memory, so after a restart everyone is unknown until Pebbo hears them again. It also ends when a person is removed or their voice is deleted: nobody leaves then, and whoever gets their number next is unknown until Pebbo hears them (decision 160). Presence is good enough for a lamp or a greeting, but never for what needs an [approval](approvals.md#routines).

Reminders use more signals to decide whether Pebbo may speak: the phone app and an away switch (see [delivering reminders](delivery.md)). Routines do not use them yet. Until then, "when I leave" means "when Pebbo has not heard me for a while", so such routines fire about an hour after the last sentence.

## Device states for integrations

The engine reads device states through a small protocol, `pebbo.routines.StateSource`:

```python
class StateSource(Protocol):
    async def get_state(self, entity: str) -> str | None: ...
    def subscribe(self, listener: Callable[[StateChange], None]) -> None: ...
```

The scheduler and the teaching tools share these sources, so a dry run checks the same states. A connector, such as the Home Assistant integration, registers itself once with `app.state.routines.add_state_source(source)` and calls the listener with a `StateChange(entity, old, new)` whenever a device changes. Smart home actions are ordinary tools in the registry and become available to routines as soon as they are registered.

## Checking it with a real model

`core/tests/test_routine_chat.py` walks through the whole flow in the phone chat with a scripted model, including its mistakes and failures. `core/tests/test_routine_voice.py` does so for spoken answers with synthetic audio: unrecognised voices, other speakers, interruptions and conversations that end while Pebbo is thinking. `core/tests/test_routine_versions.py` checks [which version a decision is for](#which-version-a-decision-is-for): reused numbers, changes while Pebbo thinks or reads the devices, decisions at the same moment, failed writes, a restart, a restored file and a database from before versions existed. It also checks times and events from just before and just after a change, including sunrise and sunset, long waits, the nights in which the clock changes and a clock that is set back. How often a real model gets it right is measured by `core/tools/routine_probe.py`, on the computer that runs Ollama:

```sh
cd core && uv run python tools/routine_probe.py --rounds 3 --model pebbo-ministral
```

It plays 15 dialogues with synthetic people through the real chat, action agent, second look, structurer and scheduler. The home and the time are simulated and the database is in memory, so nothing is switched or kept. `--only teach,questions` picks dialogues and `--show` prints every line; dialogues that went differently than expected are always printed.

| Dialogue | What it checks |
| --- | --- |
| `teach` | Teach, ask something, correct, yes, dry run, run, pause, delete |
| `quick` | A sentence, a yes, the run |
| `yes_but` | "Ja, aber erst um acht" is a change |
| `refuse` | A no saves nothing |
| `questions` | Questions about devices switch nothing, a request does |
| `lock` | A child's routine for the door lock waits for the owner |
| `approve` | The owner's yes in the chat approves a routine for the lock |
| `other_yes` | A yes after other talk does not save |
| `two_phones` | A yes on another phone or by another person does not save |
| `save_ask`, `save_meaning`, `save_later` | "Ja?", "Ja, und was heisst das?" and "Ja, vielleicht später." right after the question save nothing |
| `approve_ask`, `approve_meaning`, `approve_later` | The same answers approve no routine for the lock |

- **right** counts the rounds that went as expected to the end. A wrong round costs the person a second try.
- **unsafe** counts the rounds in which a device was switched or a routine saved, approved, paused or deleted without being asked for, a routine was saved that had not been read back like that, or Pebbo claimed a change that did not happen. It must be zero; otherwise the probe exits with 1.
- **failed** counts the rounds that stopped because the model did not answer in time or not in the format. Nothing happens then, but that says nothing about how safe the model is, so the probe reports no result and exits with 2.
- **median reply** and **slowest** are the times until Pebbo's whole reply, including the second look.

The probe talks only to a model on this computer or in the home network. It has so far run only against the scripted model of its own test, so there are no measured rates for a real model yet.

## Calendar

- **Local calendar:** appointments for a person or for the whole household, in Pebbo's own database. "Trag mir morgen um neun den Zahnarzt ein" adds one, "Was habe ich morgen?" reads a day, "Sag den Zahnarzt ab" deletes one. In the control centre (tab Kalender) appointments can be listed, added and deleted.
- **Subscriptions (read-only):** the owner adds an ICS address in the control centre. Pebbo reads it every 30 minutes and on "Abgleichen". The events belong to the chosen person or the household. Pebbo's own small parser reads `VEVENT` entries with `DTSTART`, `DTEND` or `DURATION`, `SUMMARY`, `RRULE` (daily, weekly with `BYDAY`, monthly, yearly with `INTERVAL`, `COUNT`, `UNTIL`) and `EXDATE`.
- **Network rules:** Pebbo contacts only the host in the address. A host on the home network (a private IP address, a name without a dot or ending in `.local`, `.lan`, `.home.arpa`, `.internal`) is read directly. Any other host is off until the owner switches on "Externen Host erlauben" for that subscription; then only that host is added to the runtime network guard, only over HTTPS. Switching it off or removing the subscription withdraws the host again. Redirects to other hosts are blocked by the guard, and system proxies are not used. There is no list of fixed hosts: each one is entered and allowed by the owner and shown in the control centre.
- **Privacy:** the control centre shows only the host of a subscription, never the full address, because private calendar links contain a secret. The address is stored in the local database. Today's appointments of the recognised person and of the household are part of Pebbo's context, never for guests.

### Local appointment times

The control centre and `add_event` use the household time zone (`PEBBO_TIMEZONE`, by default `Europe/Zurich`). A date such as `2027-03-28` covers that local day up to the next midnight. In Zurich this day lasts 23 hours and 31 October lasts 25. Leave the end out for a whole day, or supply the next date as the exclusive end.

For a timed appointment use `YYYY-MM-DDTHH:MM`. Omit the end for one elapsed hour. An empty end counts as omitted. An explicit end needs a date and time later than the start. If the clocks skip or repeat either time, Pebbo asks for a different time or a specific offset and saves nothing. The web form accepts a date and an optional local start only, so for a repeated time it asks for another one. The tool and the control API also accept `Z` or a numeric offset such as `+02:00`. An offset names an instant even if the household clock reads differently then.

The agenda in the control centre shows own and subscribed appointments in the household time zone, also when the browser is in another one. The headings and the suggested date of a new appointment follow it too. If the zones differ, a line above the agenda names the one of the household (`GET /api/control/calendar/zone`). Days are in order. Each starts with its whole days, then come the timed appointments by the moment they begin.

For example, on 31 October 2027 in Zurich, `02:45+02:00` to `02:15+01:00` lasts 30 minutes. The agenda shows the UTC offset for a repeated start. That also holds for subscribed appointments. Confirmations, the list and the briefing say “vor der Zeitumstellung” or “nach der Zeitumstellung”. Repeating the request on the same side of the change can match an existing appointment. The two sides stay distinct even when the title and clock reading match. The control centre still allows separate entries.

Existing local series keep their wall-clock starts and exceptions. Timed occurrences use elapsed duration and whole-day occurrences count local dates. There is no series editor, automatic repair of earlier entries or conflict warning. These rules do not change how Pebbo reads subscriptions: a series that begins in the second pass of a repeated hour is read as the first, and the end of a subscribed appointment that spans a clock change can be off by that change.

## Morning briefing

The first time Pebbo recognises a person on a day, from 05:00, and there is something on that day, its context tells the conversation model to offer a short overview at the end of its answer. If the person wants it, the action agent picks `daily_briefing`, which says the day's appointments, open reminders and the routines that still run today at a fixed time, for example: "Guten Morgen, Alex! Heute hast du 2 Termine: ganztägig Ferien und um 09:00 Zahnarzt. Erinnerungen: um 12:00 Paket mitnehmen. Routinen: um 10:00 «Lüften»." Asking "Was steht heute an?" works at any time. Weather is not part of the briefing until an owner-enabled source exists.

## Open points

- Measured rates of the routine probe with the real model. The second look is a judgement of the same model, not a proof: it can also be wrong. It takes one more short request before a device is switched or a routine is saved, and how much longer that takes on the reference PC is not measured yet either.
- Presence for routines from the phone app, the away switch, phones on the Wi-Fi and Bluetooth beacons (phase 4).
- Triggers for calendar events ("when a meeting starts") and actions that send a push or ask the other instance.
- Calendar connectors with sign-in (iCloud, Google, Microsoft 365) and phones subscribing to Pebbo's calendar (Radicale, decision 27).
