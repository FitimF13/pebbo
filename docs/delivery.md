# Delivering reminders

When a reminder becomes due, Pebbo decides whether to say it out loud or to hand it to the person's phone. This page describes the rules, the signals behind them, the phone outbox and the settings each person has (decision 108). The code is in `core/src/pebbo/delivery/`.

## The rule

A reminder is private. Pebbo says it out loud only when it has just heard the person it is for, was sure about the voice and heard nobody else. Everything else it hands to the person's phone outbox.

Only a fresh, confirmed voice lets Pebbo speak. Every other signal can only stop it:

| Situation | What Pebbo does |
| --- | --- |
| The person was heard and recognised in the last minutes, and nobody else was | Says the reminder in the conversation where it heard them. Without an answer it also goes to the phone after the waiting time. |
| An unknown voice, another person of the household, or speech Pebbo could not assign was heard | Says nothing personal, on any body. The reminder goes to the phone. |
| The person is at home but was not heard recently | Phone |
| The person is away, or the place is unknown or contradictory | Phone |
| Quiet hours | Phone, unless the reminder is urgent and the person is near |
| The person turned speaking off | Phone |

A reminder that went to the phone because Pebbo could not say it is still said once if the person is recognised later while it is unacknowledged. A reminder is never said twice.

## Where a person is

Pebbo tells four places apart:

| Place | Meaning |
| --- | --- |
| Near | The person's voice was confirmed within the last `PEBBO_PRESENCE_NEAR_MINUTES` (10 by default) |
| Home | The person was heard within `PEBBO_PRESENCE_AWAY_MINUTES` (60 by default), or their phone app reached the core from the home network in the last 10 minutes |
| Away | The person's away switch is on, or their phone app came in through a trusted relay and nothing says they are at home |
| Unknown | No fresh signal, or signals that contradict each other, for example a voice at the desk while the phone reports from outside |

The signals:

- **Voice:** each stretch of speech is checked on its own. From the moment someone starts speaking until Pebbo knows who it was, nothing personal is said. A clear match counts for that person. A voice that matches nobody counts as a guest and blocks personal speech for everyone for the near window. Speech that is too short or uncertain, or whose check failed, blocks the person it might be until their voice is next confirmed cleanly. Another person of the household who was heard blocks it for the near window as well.
- **Phone app:** every authenticated request of a paired phone counts. From a private address of the home network it means "at home". Requests from the computer itself say nothing. "Away from home" will be reported by the relay (decision 38), which is not built yet. A phone that is asleep sends nothing, so a silent phone never means "away".
- **Away switch:** the person sets it in the app, optionally with a time after which it turns itself off. It beats every other signal.

Signals live in memory only. Pebbo keeps the newest signal of each kind, no history and no locations, writes none of it to the database or the log, and forgets it on restart. After a restart every place is unknown until a new signal arrives. The away switch is a setting and survives a restart.

Turning voice recognition off for a person removes their voice signal, so their reminders go to the phone. Removing a phone removes its signal and what it was shown. Removing a person removes their signals, settings and outbox.

This is separate from the presence that routines use for "when I leave" (see [routines](routines.md#presence)), which still follows the voice alone.

## The phone outbox

Each person has an outbox in the core's database. A due reminder enters it right away when Pebbo may not say it, or after the waiting time when Pebbo said it and nobody answered. It stays there until it is acknowledged, also across restarts and while the phone is offline. Acknowledged entries are deleted, so the outbox is not a history.

Every phone of the person sees the same outbox. A phone can acknowledge only entries the core has shown to it, so a reminder that arrives between reading and acknowledging is not lost. One acknowledgement closes the entry for all phones of the person. A second acknowledgement changes nothing.

Pebbo also takes a spoken answer as an acknowledgement: the person's own confirmed voice in the same conversation, after Pebbo finished the reminder and within the waiting time. A guest's voice or an unclear one does not count.

The waiting time is 3 minutes by default and can be set per person between 30 seconds and 1 hour.

### Restarts and failures

The core records each step before it acts on it. A reminder is marked as said before Pebbo speaks, so a crash in between can cost the spoken announcement, but never repeat it: the reminder then reaches the phone after the waiting time. If speaking fails, it goes to the phone at once. Reminders that became due while the core was off are picked up at the next start and handled by the same rules. A reminder that was cancelled before it became due is never delivered.

## Urgent reminders

An urgent reminder is said during quiet hours too, and it reaches the phone after at most one minute without an answer. Urgency never overrides privacy: an urgent reminder is still not said in front of others, when the person is away or when they turned speaking off.

For now a reminder is marked urgent through the app API. Marking it by voice is not built yet.

## Settings per person

Each person has their own delivery settings:

| Setting | Default | Meaning |
| --- | --- | --- |
| Speak | on | Whether Pebbo may say this person's reminders out loud at all |
| Quiet hours | the household's | The household's quiet hours (`PEBBO_QUIET_HOURS`), the person's own hours, or none |
| Waiting time | 180 seconds | How long Pebbo waits for an answer before a spoken reminder also goes to the phone |
| Away | off | The away switch, optionally with an end |

Only the person's own paired phone can read and change them. The control centre has no route for it, because it has no sign-in and whoever sits at the computer must not redirect someone else's reminders. The core checks the token on every request.

## App API

All routes are below `/api/app` and need the phone's token (see [phone app](phone.md#app-api)). The types are in `packages/contracts/src/delivery.ts`.

| Route | Purpose |
| --- | --- |
| `GET /notifications` | The person's outbox: `[{id, kind, text, due_at, due_text, urgent, spoken, queued_at}]` |
| `POST /notifications/ack` `{ids}` | Acknowledge these entries. Entries this phone was not shown are ignored. `{until}` (Unix time) still works and acknowledges what this phone was shown and was due by then. |
| `GET /delivery` | `{settings, presence, urgent_reminders}`: the settings, the place with the kind and age of its signals in minutes, and the open reminders marked urgent |
| `PUT /delivery/settings` `{speak?, quiet?, escalate_seconds?}` | Change the given settings. `quiet` is `{mode: "household" \| "own" \| "off", start?, end?}` with times as `HH:MM`. |
| `PUT /delivery/away` `{away, minutes?}` | Turn the away switch on or off. With `minutes` (up to 14 days) it turns itself off. |
| `PUT /reminders/{id}/urgent` `{urgent}` | Mark an open reminder of the person urgent or not |

## Contract for push

Push notifications are not built yet. The router reports every change of an outbox to listeners (`DeliveryRouter.subscribe`): `queued` when a reminder enters it and `closed` when it is acknowledged, each with the reminder's number, the person's number and whether it is urgent. An event carries no text. A push service subscribes, wakes the person's phones and lets them fetch the outbox over the authenticated API. Listeners must not block and their errors do not stop a delivery.

## Limits

- The phone gets due reminders only while the app is open, until push is built. The app shows the outbox and acknowledges it, but has no screens for the settings, the away switch or urgency yet.
- No relay exists yet, so nothing reports "away from home" except the away switch.
- Urgency cannot be set by voice yet, and Pebbo's spoken confirmation of a new reminder does not say how it will be delivered.
- A very short answer such as "ok" is often too short to recognise the voice. It then does not count as an acknowledgement, and the reminder also goes to the phone.
- Pebbo's own voice from a loudspeaker, a television or a radio can count as an unknown voice and keep reminders on the phone.
- A person without a paired phone gets a reminder that could not be said only when Pebbo next recognises them. Outbox entries do not expire, and the control centre does not show them.
- Checking each stretch of speech on its own costs one more voice comparison in the background when several stretches belong to one sentence. Its effect on a slow computer is not measured yet.

## Tests

`core/tests/test_delivery.py` runs offline with the network guard, a fake clock and synthetic people: the four places, guests, uncertain voices and another person on every body, results that arrive out of order, contradicting signals, the away switch, quiet hours per household and per person across both daylight saving changes, urgency, the waiting time, spoken and phone acknowledgements, two phones at once, a sleeping phone, removed phones and people, a failing loudspeaker, concurrent runs, a crash between marking and speaking, a core that was off, the settings API and its scoping, and the path from the voice pipeline's speaker check to the router.
