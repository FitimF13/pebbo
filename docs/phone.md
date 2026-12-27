# Phone app

The phone app is the daily companion to Pebbo (decision 42): chat with Pebbo, see and cancel your reminders, see, pause and delete your routines, approve or turn down what Pebbo may only do after a yes, see, change and delete what Pebbo knows about you, tick off and change your lists, set how Pebbo reaches you, and get due reminders while the app is open. It is a native iOS and Android app built with Expo and React Native (decision 29) in [`apps/mobile`](../apps/mobile). Everything else stays in the web control centre.

This is the first part of phase 4 of the [roadmap](roadmap.md). The app speaks German and English and uses the platforms' own tab bar, headers and buttons (decision 102). It works on the home network without any external account, and [away from home](#away-from-home) through a relay of your own. Push notifications and the App Store release are still open, see [what is still open](#what-is-still-open). One phone can be paired with [several Pebbos](#several-pebbos-on-one-phone), such as home and office. Without a Pebbo, the app can be tried in a [demo](#trying-the-app-without-a-pebbo).

## Pairing a phone

Every phone belongs to exactly one person. Only the owner pairs phones, in the control centre on the computer that runs Pebbo.

1. Start the core so that it listens on the home network: `PEBBO_HOST=0.0.0.0` (see [running Pebbo](running.md#settings)). The control centre still answers only on this computer.
2. Open the control centre, go to **Geräte**, and under **Handys** choose the person and click **Code erstellen**. Pebbo shows a six-digit code and a QR code. If the computer has several addresses on the network (for example a virtual network of Docker or WSL), pick the one of the home Wi-Fi.
3. On the phone, scan the QR code with the camera app. It opens the Pebbo app with the address and the code filled in. Without a camera, open the app and type the address (for example `192.168.1.20`, the port 8100 is added) and the code.
4. Give the phone a name and tap **Koppeln** (**Pair**). The phone is now listed in the control centre under the person.

How it works:

- The QR code contains a link `pebbo://pair?address=http://192.168.1.20:8100&code=123456`, and `&identity=` with the fingerprint of the Pebbo if it has an [identity](#identity-for-encrypted-connections). It is drawn in the browser by [uqr](https://github.com/unjs/uqr). No QR service is contacted.
- The code is valid for ten minutes and only once. Creating a new code for the same person ends the earlier one. After five wrong codes every open code ends, so the six digits cannot be guessed. See [when a code ends](#when-a-code-ends).
- The phone exchanges the code once at `POST /api/app/pair` for its own random token (256 bit). The token is kept in the Keychain on iOS and the Keystore on Android (expo-secure-store, only on this device and not in backups). The core stores only a SHA-256 hash of the token and of the code.
- The app forgets a token only for the pairing it belongs to. An answer that arrives after unpairing, for example from a chat that took long, does not touch a new pairing.
- Every request of the app carries the token. The core looks it up on every request, so **Entkoppeln** in the control centre ends the phone's access at once. Removing a person removes their phones. [Restoring a backup](backup.md#restore-a-backup) ends every pairing. **Entkoppeln** in the app's settings removes the phone on the core too.
- A chat belongs to the pairing it was written in (decisions 138 and 151). Unpairing, removing the phone or removing its person drops the chat at once, and a new pairing starts with an empty one, whichever phone and person it is for. If the pairing ends while Pebbo is still answering a message, no further action starts, the chat keeps no record of the exchange and the answer is `401` like any other request without a pairing.
- The app connects only to a Pebbo on the local network, for a typed address as well as for a scanned one. It accepts private and loopback addresses (`192.168.x.x`, `10.x.x.x`, `172.16.x.x` to `172.31.x.x`, `127.x.x.x`, IPv6 `fc00::/7` and `::1`), names without a dot such as `pebbo`, and names ending in `.local`, `.lan`, `.home`, `.home.arpa`, `.internal` or `.localhost`, with `http://` or `https://`. It refuses everything else before it sends anything, does not follow redirects, and drops a stored address that does not fit. The rule is `localAddress` in [`packages/contracts/src/phone.ts`](../packages/contracts/src/phone.ts).
- iOS allows plain HTTP only to IP addresses, names without a dot and `.local` names. Under another local name, such as `pebbo.lan`, an iPhone needs HTTPS or the IP address.
- A phone acts only for its person. It sees only that person's memories and reminders, and Pebbo answers it with that person's context. The person and the permissions are checked by the core, never by the app.

### When a code ends

The core alone decides whether a code is valid and how long it still is (decision 163). The control centre shows the remaining time the core reports and asks again every three seconds. The clock of the browser or the phone plays no part.

A code that is over never becomes valid again: not after a refresh, a lost connection or a restart, and not when the computer's clock is changed. The ten minutes are measured by the time that really passes. A clock set forward past the end can end a code early, a clock set back gives it no more time. There is one exception: if the computer sleeps and its clock is set back meanwhile, the time asleep may not count. The code then lasts longer, but never more than ten minutes in which the computer runs. If the core restarts, every open code ends, because the core cannot tell how long it was off.

The control centre says in German or English for whom a code was and why it is over, and has the form for a new one below. It never creates one by itself. The core names an end for ten minutes, counted from when it notices it, for example when a page asks. So the message is there on every page of the control centre that is open or opened in that time, and goes by itself. It can be closed earlier. Only the end of each person's newest code is named: once there is a newer one, open or used, an earlier end is no news, also if a phone that used the earlier code is removed only later. People with the same reason share one message. If the core no longer knows why the code on the page ended, for example because the page could not reach it for a while, the page says only that the code is not valid any more, also for ten minutes at most.

| Reason | Meaning |
| --- | --- |
| `used` | A phone used the code. |
| `expired` | The ten minutes are over. |
| `replaced` | There is a newer code for this person. Only the page that showed the earlier code says so, until the newer one ends as well. |
| `locked` | Five wrong codes were entered. Every open code ended. |
| `cancelled` | Someone ended it in the control centre. |
| `restarted` | The core was restarted. |
| `unfinished` | A phone used the code but did not confirm its pairing in time. It is not paired. |

- **After loading the page again** the digits are gone, because the core gives them out only once. The control centre then names the person, the remaining time and **Code beenden** (**End code**).
- **While the core does not answer** the code stays on the screen, with a note that it is not known whether it is still valid.
- **The reasons** are kept in memory, at most the latest 50. After a restart the core names the codes that were open and the phones that had not confirmed their pairing, again only for each person's newest code. It no longer knows what ended before.
- **Removing a person** ends their code as well, without a reason: there is nobody left to name.
- **Trying a code again** that ended in the last ten minutes does not count as a wrong code, so someone who taps **Koppeln** several times after a lost answer does not end the codes of others. After that, or after a restart, it counts like any wrong code.

The phone is told less: a code is wrong or no longer valid, in the same words whatever became of it, and no remaining time. Before pairing, anyone on the home network can ask, and an exact reason would tell them that a code existed, or that someone is pairing a phone right now. The core does not even out how long its answer takes, so someone who measures it exactly might still notice that a code is open. It does not help to guess the code.

### When the connection breaks off while pairing

A pairing stands from the first request the phone makes with its token. The app makes it right after storing the token. Without it, the core removes the phone after two minutes, or when it restarts. Until then the control centre lists the phone as not confirmed yet, and the phone does not count as one to [confirm a request](approvals.md) on. If the core removes it, the control centre says for whom the pairing was not completed, unless that person has a newer code by then.

| What got lost | What the app says | What is left |
| --- | --- | --- |
| The code never arrived | Not paired, try again | The code is still valid |
| The answer with the token | Not paired, try again. The code is then refused, with the hint to create a new one. | Nobody has the token. The core removes the phone. |
| The answer to the confirmation | That the pairing is not confirmed, with **Nochmals prüfen** (**Check again**) | The phone keeps its token. The check completes the pairing or finds out that it stands. After two minutes without a confirmation the app says that the phone is not paired, and forgets the token. |

If the app is closed before the check, it opens as usual next time. Its first request completes the pairing, or the app says that this Pebbo [does not know the phone](#when-a-pebbo-does-not-know-the-phone). Pairing with another code gives up the unconfirmed pairing first. If Pebbo cannot be reached at that moment and had already counted the phone as paired, it stays listed and has to be removed in the control centre. Its token is gone.

A phone that was paired with an earlier version and has never made a request since counts as unconfirmed too, and has to be paired again.

## Several Pebbos on one phone

A phone can be paired with up to four Pebbos, for example at home and at the office (decision 170).

- **Pairing another one:** scan its QR code and confirm the question, or use **Einstellungen > Weiteres Pebbo koppeln** (**Settings > Pair another Pebbo**). The existing pairing stays. A phone from an earlier version keeps its pairing and needs nothing.
- **Which one is shown:** with two or more, the name stands above the chat, and a bar at the bottom of every tab names all of them. A tap there changes to another. The app opens with the one that was shown last. The name is the one the owner gave the instance (`PEBBO_INSTANCE_NAME`). Until the app has learnt it, or if the core does not tell it, the address stands there. A pairing from an earlier version learns the name when the settings are opened. Equal names get their address added.
- **Kept apart:** each pairing has its own access in the phone's secure storage, and every request carries only the access of the Pebbo it goes to. Changing starts every screen anew, in the chat. Nothing of the other one stays, also no answer that arrives later. The messages on the screen are gone then, as after a restart of the app, while Pebbo keeps its [last ten](#how-the-chat-answers).
- **Decisions stay where they were made:** an approval, an acknowledged reminder, a cancelled reminder, a deleted memory or a change to a routine goes only to the Pebbo that showed it. A question that is still open when you change has no effect any more. What was already sent still counts there. If its answer is lost, the list tells when you change back.
- **Only the one shown is asked.** The due reminders and approvals of the others wait there. Reminders stay in the outbox until you look. An approval expires after five minutes, and nothing runs.
- **One that cannot be reached** does not hold up another. The bar works all the time, and the app asks again by itself.
- **Unpairing** ends the one that is shown. If there is another, the app changes to it and says so. If a Pebbo no longer knows the phone, the app [says so](#when-a-pebbo-does-not-know-the-phone) when that one is shown, and changes to no other by itself.
- **The same address twice:** two home networks can give their Pebbos the same address. The app asks before it pairs with an address it knows, because it cannot tell that case from pairing the same Pebbo again. In the wrong Wi-Fi the Pebbo there [does not know the phone](#when-a-pebbo-does-not-know-the-phone), and the pairing stays. The same Pebbo paired under two addresses is not recognised as one.
- **An access that cannot be read** leaves the others alone. The settings say so, and the name of the one shown stays visible.
- **Going back to an app from before this:** it knows only the first place, which holds the pairing it had. The others stay in the secure storage and are there again after the next update.

### When a Pebbo does not know the phone

A Pebbo refuses a phone that was removed in its control centre. In another Wi-Fi a different Pebbo can have the same address, and it refuses the phone as well. On the home network the app cannot tell the two apart, so it never deletes its access because of a refusal there, also with a single pairing. If you allowed the use [away from home](#away-from-home), the app asks over the relay, where your Pebbo proves who it is, and goes on. If your Pebbo itself says that the pairing has ended, the app deletes the access and tells you.

It says: "Dieses Pebbo kennt das Handy nicht (mehr). Vielleicht bist du in einem anderen WLAN." (This Pebbo does not know the phone (any more). You may be on another Wi-Fi.) Chat, lists and settings are gone from the screen, and the app asks this Pebbo nothing more by itself.

- **Erneut versuchen** (**Try again**) asks once. Back in the right Wi-Fi, that is enough. After a restart the app asks once by itself.
- **Weiteres Pebbo koppeln** (**Pair another Pebbo**), or scanning a QR code, pairs the one that is here. The first pairing stays.
- **Kopplung entfernen** (**Remove pairing**) deletes the access after a question. Use it if the phone was removed in the control centre. The phone tells the Pebbo that answers. If that one does not confirm it, the app says to look in the control centre too.

The Pebbo in the other Wi-Fi receives the phone's access with each such question, over plain HTTP. It cannot use it itself, but whoever runs it could read it. Where you do not trust that network, remove the phone in your control centre and pair it again.

## Using the app

- **Chat:** write to Pebbo. Pebbo answers with the same personality and the same knowledge as when you talk to it, and its face at the top shows its feeling. It acts the same way: "Merk dir, ich trinke Kaffee ohne Zucker" stores a fact, "Erinnere mich morgen um acht ans Paket" plans a reminder, and before Pebbo forgets a fact, it names it and asks, unless your message names the whole fact ("Vergiss, dass ich Kaffee trinke"). After a plain "Vergiss das" it always asks ([forgetting](forgetting.md)). What Pebbo did appears as small confirmations under its answer. Routines are taught, confirmed, tried, paused and deleted here as well, see [routines](routines.md#teaching-a-routine). When the owner's yes also approves a routine, for example for a door lock, Pebbo says so in the question ([safety rules](routines.md#safety-rules)). The chat shows the saved status and a separate notice for [older routines that need review](approvals.md#reviewing-an-older-routine). Only the owner in the control centre can renew that approval. If Pebbo cannot check the devices yet, the usual rules for resuming still apply. Resuming never authorises a lock that turns up later.
- **Erinnerungen:** your open reminders. Swipe down to refresh, tap the bin to cancel one. **Routinen** (**Routines**) at the top of the same tab shows [your routines](#routines-on-the-phone).
- **Freigaben** (**Approvals**): what waits for a yes, see [approving on the phone](#approving-on-the-phone). The number on the tab counts the requests you can approve.
- **Gedächtnis:** what Pebbo knows about you and where it comes from. Summaries Pebbo no longer uses are marked. Deleting a fact also stops the use of earlier summaries. Tap the bin to delete an entry, or **Ändern** (**Change**) to correct a fact. If the fact was changed elsewhere meanwhile, nothing is overwritten: the app shows how it is now and keeps what you typed. **Listen** (**Lists**) at the top of the same tab shows [your lists](#lists-on-the-phone).
- **Einstellungen:** who this phone belongs to, the Pebbo it talks to and whether it answers, [how Pebbo reaches you](#how-pebbo-reaches-you), the language, and **Entkoppeln**. If Pebbo does not confirm the unpairing, the phone still forgets its access, and the app says to remove the phone in the control centre too.
- **Due reminders:** while the app is open, it asks Pebbo every 15 seconds for its person's outbox: the due reminders Pebbo could not say out loud, and those it said a few minutes ago (see [delivering reminders](delivery.md)). They appear at the top of the chat, the phone vibrates, and **Gesehen** acknowledges the reminders that are shown, for all phones of the person. They wait in the outbox until then, also while the app is closed, because push notifications are not built yet.
- Light and dark mode follow the phone's setting.

### Routines on the phone

**Erinnerungen > Routinen** (**Reminders > Routines**) lists the [routines](routines.md) you taught, and for the owner those of everyone, with who taught them. Each shows what it does in Pebbo's words, whether it is active, paused or waiting for the owner, and when it last ran with what came of it.

- **Pausieren**, **Fortsetzen** and the bin (**Pause**, **Resume**, **Delete**) act at once, the bin after a question. The rules are those of the chat: everyone may pause and delete their own, and a routine that needed the owner is resumed [only by the owner](routines.md#safety-rules) while its approval is valid. An [older routine that needs review](approvals.md#reviewing-an-older-routine) waits for the owner in the control centre here too. Where resuming is not possible, the app says why instead of offering it.
- **Only what you see is changed.** If the routine was changed or deleted meanwhile, nothing happens, and the app says so and shows how it is now. After a lost answer it does not send the tap again. It asks for the list, which shows whether it counted.
- Teaching, changing and trying a routine stay in the chat. The complete run log is in the control centre.

### Lists on the phone

**Gedächtnis > Listen** (**Memory > Lists**) shows your own [lists, tasks and plans](features.md#lists-tasks-and-plans), what is open first. Nobody else sees them, not even the owner.

- **Abhaken** (**Tick off**) marks an entry as done, **Wieder öffnen** (**Open again**) takes that back. **Ändern** (**Change**) opens its text and its day, and the bin removes it after a question.
- **Only what you see is changed.** If an entry was changed meanwhile, for example by voice, nothing is overwritten. The app shows how it is now and keeps what you typed, so you can save it again or leave it.
- New entries are made in the chat or by voice, not in this view.

### Approving on the phone

The tab **Freigaben** lists the [requests](approvals.md) you asked for or are to decide, in the order of the core: what waits first, then what was closed in the last 24 hours, each with what became of it (decision 164).

- **What a request shows:** the action in plain words, every device it reaches with its room and what happens to it, who asked and how, whose permissions it uses if they are someone else's, who has to decide if it is not you, until when it holds, why it waits, and the call as the core stored it, word for word. Plain words such as "Haustür aufschliessen" appear only where the core names the devices. Any other tool is shown by its name, because nobody can tell what it does. What someone told one of Pebbo's own tools is shown only to them.
- **Deciding:** **Freigeben**, **Ablehnen** or, for your own request that someone else decides, **Zurückziehen**. The core says which of them you may use and checks it again. Each asks once more in a dialog that names the request, and why it waits if nobody can tell what it sets off. Only the answer to that dialog is sent, once.
- **While you tap:** the app asks for the list every 15 seconds. When something on the screen has moved, the buttons rest for 0.7 seconds, so a tap meant for what was there before reaches nothing. A dialog stays about the request it names. If that one was closed meanwhile, nothing is sent, also when a newer request asks for the same thing.
- **What became of it** stands at the top until you close it: carried out, turned down, withdrawn, expired, no longer valid with the reason (Pebbo was restarted, a rule, a device or the routine that asked changed, a voice it relied on was deleted, the approver's phone is no longer paired), no longer open, or not yours to approve. If the request is gone, the app does not claim that nothing happened, because one of its people may have been removed while the call ran. It asks for the list, as after a lost answer. A reason this version of the app does not know gets a general sentence. The app distinguishes a call that never went out from a tool error or an unknown result. A failed call from an older core has an unknown result. The same goes for a request that ended on restart because the core may have loaded a backup made before the action. Check the device before acting again.
- **No answer:** if the connection breaks, the core fails or 45 seconds pass, the app says that it does not know whether the decision arrived. It never sends it again by itself. It asks for the list instead and says what became of the request as soon as the list tells. Until a new list from Pebbo shows that the request still waits, its buttons stay off and the request says so. Then the message changes to say so, and you can decide again, although the first decision may still take effect. If a later list shows that the call is running or how it ended, the message says that instead. If that second decision is refused, the first one may have counted after all, so the app names what the list says and never that nothing was set off. The app remembers a lost answer only while it runs. After a restart of the app, a refused second decision is said to have set nothing off, also if the first one did. The list shows what became of the request.
- **New requests** that arrive while the app is open are announced and the phone vibrates. What waited already when the app opened is only the number on the tab. While the app is closed, nothing tells you, because push notifications are not built yet.

### How Pebbo reaches you

**Einstellungen > Wie Pebbo dich erreicht** (**Settings > How Pebbo reaches you**) holds your own [delivery settings](delivery.md#settings-per-person): **Ich bin weg** (**I am away**), on request for 8 hours only, whether Pebbo may say your reminders out loud, after how long a spoken reminder also comes to the phone, and the quiet hours of the household, your own or none. It also says where Pebbo thinks you are. The app shows what the core answered, and asks again each time you open the settings or come back to them from another app. If a change fails, it says so, asks the core for the state and shows that, and the change can be made again. Quiet hours you typed stay in their fields.

### Away from home

**Einstellungen > Von unterwegs** (**Settings > Away from home**) lets the app reach your Pebbo from anywhere, through a [relay](relay.md): a small server that passes on encrypted messages and cannot read them (decision 171). It is off until you allow it, for each Pebbo separately.

**Before:** the owner has created the identity, entered a relay and switched it on in the control centre ([switching it on](relay.md#switching-it-on)). The phone was paired with the QR code after that identity existed. A phone paired earlier, or by typing the address, cannot recognise its Pebbo from elsewhere. The app says so, and you pair it again.

1. At home, tap **Von unterwegs erlauben** (**Allow from elsewhere**). The app asks your Pebbo for its relay and shows the address.
2. Look at the address and tap **Erlauben** (**Allow**). Whoever runs this relay sees when and from which internet address your phone is connected and how much it sends, but not what.

After that the section shows the relay and which way the app uses right now. **Ausschalten und zurücksetzen** (**Switch off and reset**) ends it at once, and the phone forgets the relay. If the phone cannot store that, the app says that the relay can be on again after a restart or a change of Pebbo.

- **At home directly, otherwise over the relay.** The app first asks the home address, without its access, whether a Pebbo is there. If one answers, everything goes there. The page or the sign-in of a router does not count. If not, it goes over the relay. The app looks again when you come back to it, and every now and then.
- **No weaker way.** Over the relay goes only what your Pebbo alone can open, and only after it has proved that it is the one of your QR code. If it cannot, the app says so and sends nothing.
- **Another relay:** if the owner enters another one, the app names the new address and asks you again. Until then it does not use it.
- **What you can do from there:** everything the app can do, except pairing and deleting a routine. For Pebbo you are then away, so it does not say your reminders out loud at home. If another phone of yours is at home at the same time, Pebbo does not know where you are.
- **If the connection breaks,** the app asks again for what it only reads. Everything else it never sends twice by itself, and says that nobody knows whether it counted. A chat message can be [sent again](#sending-a-message-again).
- **Unpairing** works from there too. If the owner removes the phone while it is connected, its access ends at once, and the app says so within 15 seconds. A phone that was not connected at that moment only sees that it cannot reach Pebbo, and learns the reason at home.

### Your own voice

**Einstellungen > Deine Stimme** (**Settings > Your voice**) shows what Pebbo may do with your voice and since when you agreed. You read what is stored and agree there, pause recognition, resume it, or take it back, which asks once more and deletes the stored voice. After agreeing, say the sentence the app shows to Pebbo once, so it can learn your voice. This is about your own voice only: nobody can decide for you, and you cannot decide for others. After an update from a version that recorded no consent, the app asks you to agree or to delete the stored voice. A child cannot agree, but can delete a voice that is still stored. See [consent](voices.md#consent-to-voice-recognition).

### Updating Pebbo and the app

Update Pebbo on the computer first, then the app. With several Pebbos, update each of them before the app. The app speaks to each by what that one can do, so one that is not updated yet does not disturb the others.

| Combination | What happens |
| --- | --- |
| Newer app, Pebbo without these routes | **Freigaben**, **Routinen**, **Listen** and the section in the settings say that Pebbo has to be updated. Everything else works, and due reminders stay in the outbox until they are acknowledged. After the update, opening the tab is enough. |
| Newer app, Pebbo from before the [outbox](delivery.md#app-api) | **Gesehen** closes nothing, because that Pebbo expects a time instead of the entries. The app never sends it that, since it would also close reminders nobody saw. The reminders stay on the screen, and the app says that Pebbo has to be updated. |
| Newer app, Pebbo from before facts could be changed | **Gedächtnis** shows the facts without **Ändern** |
| Newer app, Pebbo that does not tell its name | With several Pebbos, the address stands in place of the name |
| Newer app, Pebbo that does not know the ids of [messages](#sending-a-message-again) | The chat works. If nobody knows what became of a message, the app does not send it again but says where to look. If it certainly did not count, it can be sent again. |
| Older app, newer Pebbo | The app works as before and shows no requests, so they expire after five minutes. Nothing runs without a yes. An app from before the [outbox](delivery.md#app-api) can no longer acknowledge reminders and keeps showing them. |

### Trying the app without a Pebbo

**Ohne Pebbo ausprobieren** (**Try it without a Pebbo**) below the pairing form opens a demo with made-up data (decision 162). It is there for curious people and for [store reviews](store.md#notes-for-the-review).

- **What it shows:** chat, reminders, routines, approvals, memory and settings. The three suggestions in the chat have prepared answers, marked as examples: one says what is on today, one adds a reminder and one a memory. They stay at hand below the conversation. To anything else the chat says that no language model runs in the demo. A first reminder becomes due about 15 seconds after the start, to be acknowledged with **Gesehen** (**Got it**). One made-up request to unlock a door can be approved or turned down, which does nothing but show the result. It is there again when the demo is started again.
- **What it leaves alone:** it sends nothing, asks for no permission and uses neither the stored pairing nor the stored language. The demo is offered on the pairing screen: to a phone without a pairing, and also when the phone's secure storage cannot be read. In that case a pairing may still be stored, and the demo leaves it as it is.
- **Leaving:** a bar at the bottom of every tab says that the data is made up and has **Demo beenden** (**Leave demo**). The settings have it too. A scanned pairing code also ends the demo and leads to pairing. A code that cannot be used does the same and says why.
- **Afterwards** everything from the demo is gone, also a language chosen in it. It does not survive a restart of the app.
- **Screen readers** hear that the demo has started, that nothing in it is real and where to leave it, and that it has ended. After a pairing code they hear only what became of the code, so that two sentences do not interrupt each other. Why the phone is back at pairing still stands there after a visit to the demo, but is not said again.

### Languages

The app follows the phone's language: German for German (Swiss German and Low German included), English for English, and otherwise the next of the phone's languages it knows, or English. **Einstellungen > Sprache** (**Settings > Language**) sets it to German or English. The change applies at once, also to an error that is on the screen, and is kept on the phone. Dates and times follow the phone's region if it fits the language.

Pebbo itself answers in the language of its core, German unless the owner chose English (decision 192). Its answers, its confirmations and the texts of reminders and memories are shown as they are. The app shows its own texts for errors, never the core's German messages.

### Every state has a screen

| State | What the app shows |
| --- | --- |
| Pebbo is older than the app | What does not work yet says that Pebbo has to be updated |
| Nothing there yet | Pebbo's face, one sentence on how to start and a button to the chat |
| Pebbo cannot be reached, or answers too late | The reason and **Nochmals versuchen** (**Try again**), which shows that it is loading and asks only once at a time. A list that was loaded before stays, marked as the last state. |
| The connection is checked in the settings | That it is connecting, then the result. **Verbindung prüfen** (**Check connection**) is off while a check is under way. An answer that has not arrived completely after 15 seconds (45 for a decision, 90 in the chat) counts as too late, also if it had begun. |
| A message was not answered | The reason under the message and **Nochmals senden** (**Send again**), which has no [second effect](#sending-a-message-again) |
| Nobody knows whether a message had its effect | That it is unclear and where to look, and **Neu schreiben** (**Write it again**) |
| The language model is not running | What to check on the computer |
| No way over the relay, or a Pebbo there that is not the one of the QR code | The reason. The pairing stays, and at home everything works. |
| Pebbo ended the pairing, and the app heard it over the relay | That it has ended, and pairing or the next Pebbo |
| A Pebbo refuses the phone, because it was removed or because this is another Pebbo | That it does not know the phone, with three ways on, see [above](#when-a-pebbo-does-not-know-the-phone). The pairing stays. |
| A code is wrong or no longer valid | One sentence for both, with the hint to create a new code in the control centre |
| The connection breaks off while pairing | Whether the phone is paired, and what to do, see [above](#when-the-connection-breaks-off-while-pairing) |
| The phone's secure storage fails | Pairing, with what to do |
| A QR code with an address outside the home network | Pairing, with the hint to choose the address on the home Wi-Fi in the control centre or to type it. Nothing is sent. |
| A QR code that is incomplete | Pairing, with the hint to create a new one |
| A QR code while the phone is already paired | A question whether to pair another Pebbo. A code that cannot be used gets its reason in the same dialog, and so does a phone with four Pebbos. |
| One of several pairings ended | A dialog with its name and, if the app changed, which Pebbo it shows now |
| A routine was changed or deleted meanwhile | That nothing happened, and the list as it is now |

### Sending a message again

If the answer to a chat message gets lost, Pebbo may have done what it asked for all the same. **Nochmals senden** (**Send again**) therefore sends the same message, and Pebbo carries it out at most once, at home and over the relay (decision 200):

- **If Pebbo is still at it,** the phone gets that answer once it is there. If it is done, the same answer comes again.
- **If Pebbo never got the message,** it carries it out now.
- **If nobody can tell,** Pebbo does nothing. That is so if it was restarted in between, if something unexpected failed, if five or more messages were answered since, or if it dropped the message from its list. It is also so at once if Pebbo did something but its language model failed before the answer. The app says that it is unclear and where to look. **Neu schreiben** (**Write it again**) puts the words into the field below, above what you have begun to write there. Sent from there, they are a new message.
- **If something changed meanwhile,** such as a list entry the person edited, ticked off or deleted, their role or an integration, also while Pebbo was still writing the answer, Pebbo says only that it has dealt with the message, without the earlier answer.

Writing the same words again is always a new message. An id counts only for the pairing it came from, and ends with it. For each phone the core stores at most 100 ids for seven days, as hashes that do not give away the words. An older one goes with the next message. The answers are only in memory, the last five per phone, and go with the pairing. Whether an id was dropped is told by numbers that only go up, not by the clocks of the phone or the computer, so setting a clock repeats nothing.

**Limit:** an app from before this version sends every message as a new one, so there **Nochmals senden** can still do something twice. Update the app as well.

The other buttons have no second effect: a decision about an approval counts once, a change of a routine only for the version that was shown, and removing, acknowledging and the settings lead to the same state however often they arrive. "I am away" for some hours starts its time anew.

### Late answers

An answer can take up to 15 seconds, for a decision about an approval up to 45, in the chat up to 90. Meanwhile the language, the tab or the pairing may have changed.

- **Language:** what the app shows follows the current language, and what it has the screen reader say is in the language of the moment the answer arrives, whether the language was changed in the app or on the phone. This covers pairing, unpairing, removing an entry, the chat, errors, the connection check and due reminders. Pebbo's own words are never translated.
- **Another tab:** the result of something the person started is said once, also if they have moved to another tab. The exception is an [unpairing that fails](#when-unpairing-fails).
- **Coming back to a tab:** the settings, the reminders, the approvals and the memories ask again each time they are opened. Until the new answer arrives, the previous status or list stays on the screen, also a previous error. **Verbindung prüfen** shows **Verbinde …** instead. The good result of such a refresh is not said, an error is. The result of a check someone tapped is said.
- **Coming back to the app:** it asks for due reminders and approvals at once, and for the delivery settings and the state of your voice if they are open. An older question that ends after a newer one changes nothing.
- **After unpairing or a refusal:** nothing that was still on its way is shown, said or signalled by vibration, neither on the screen that follows nor in the next pairing. The only messages left are that the phone was unpaired, that Pebbo ended the pairing or that Pebbo does not know it, each said once. A confirmation to unpair that was still open does not end the next pairing.
- **After changing to another Pebbo** the same holds for the one before. If that one refuses the phone meanwhile, the app says so once it is shown again.
- **While pairing:** if a QR code with another address or another code is scanned before an attempt has failed, the error of that attempt is neither shown nor said, because the form holds the new one. If the same QR code is scanned again, the error still applies and appears as usual.

The app cannot close a dialog of the phone that is already open. It keeps its language, and a question about removing an entry keeps the entry's text until someone answers it, even if the phone is removed meanwhile. The app also cannot take back a sentence the screen reader has already been given.

#### When unpairing fails

From the confirmation on, the app says nothing from the pairing that is about to end. If the phone's secure storage then refuses to delete the access, the app says that it did not work and stays on the settings. What arrived in between is treated like this:

- An answer in the chat, the result of a removal, of a decision or of a connection check, and their errors are on the screen, but they are not read out, also not later.
- The result of the automatic question for due reminders is dropped, whether it is a list or an error. The next question shows and says due reminders once, and a lost connection only if it still lasts. While the app is in the foreground, it asks every 15 seconds, and also at once when someone comes back to it. The answer can take longer.
- If Pebbo had already heard of the unpairing, it refuses the phone from then on. After the next question the app says that this Pebbo does not know the phone, and no reminder arrives any more. The pairing can be removed there.

### Accessibility

- **Screen readers** (VoiceOver, TalkBack): every control has a label and a role. A message is read as one, with who wrote it and what Pebbo did. New answers, due reminders, errors, a lost connection, finished actions, the result of a connection check someone asked for and the reason for being back at pairing are announced, except for what arrives during an [unpairing that fails](#when-unpairing-fails). Pebbo's face says its feeling. The app's own texts carry their language, so German is not read with an English voice.
- **Large text:** all text follows the phone's text size without a limit, except the step numbers on the pairing screen. From 1.35 times the normal size on, the values in the settings move below their labels.
- **Reduced motion:** Pebbo does not blink, the glow line does not breathe and lists jump instead of gliding.
- **Contrast:** every text colour has at least 4.5 to 1 on its background, in light and dark, also in the native buttons. Tests check it. Buttons that are switched off get the system's paler colours.
- **Touch and keyboard:** buttons and fields are at least 48 points high. The chat stays above the keyboard, and Return sends the message.
- **Safe areas and tablets:** content keeps clear of the notch, the home indicator and the tab bar, and stays in a column of at most 600 points on wide screens.

### How the chat answers

When cancelling a reminder, the core puts the confirmed cancellation in `actions` once. The `answer` can be empty. If Pebbo needs details or cannot cancel the reminder, the tool's explanation goes in `answer` instead. For a question where the tool stays silent, the ordinary answer still goes through the same speech filter. See [cancelling a pending reminder](delivery.md#cancelling-a-pending-reminder).

Pebbo writes its answer while the action agent decides, as in a voice conversation. In the app, the answer is cleaned like speech (no stage directions such as "*Das System hat …*", emojis or markdown), does not repeat a confirmation that is shown under it, and is replaced by the tool's result when a tool read what was asked, such as "Was habe ich morgen?", "Was steht heute an?" or "Welche Routinen habe ich?".

The chat thinks on the same compute device as a new voice conversation (see [compute](compute.md)). It keeps the last ten messages per pairing in the core's memory, so "das" in "vergiss das" refers to the right thing. They are not stored in the database and are gone when the core restarts. Text chats are not summarised yet.

The core checks the original token and reloads the person with their role and voice after waiting for an earlier message and again after reading device states (decision 138). If the role changed during that reading, the core discards those states. Both model requests check the pairing and role when a worker becomes available and after connecting, including any TLS handshake, before sending HTTP data. If the role changes during model work, the chat drops that exchange and the phone gets a notice instead of the answer: "Deine Rolle hat sich geändert. Ich kann die Antwort nicht zeigen. Was ich schon getan habe, bleibt bestehen." (Your role has changed. I cannot show the answer. What I have already done still stands.)

A request already sent to a model cannot be recalled. If the pairing ends while the model is working, the core discards the result, starts no further action and returns `401`. An action already carried out still stands even if the unpaired phone sees only `401`. Even if the next pairing gets the same phone number, its chat stays separate.

Pebbo is asked to keep everyday answers to one or two short sentences, as when it speaks. Only closing phrases such as "Wie kann ich dir helfen?" are removed from longer answers, nothing else is cut (decision 101).

A question Pebbo asked, such as "Soll ich die Routine so speichern?", also belongs to one phone and its person and waits ten minutes ([when a yes counts](routines.md#when-a-yes-counts)). Removing a phone ends its conversation at once, also while Pebbo is still thinking about a message. When Pebbo could not decide whether to do something, or only did part of it, the reply says what was not done. If only the written answer fails after a tool ran, the reply still tells what the tool did.

## App API

All routes are under `/api/app/` and, except pairing, need `Authorization: Bearer <token>`. The types are in [`phone.ts`](../packages/contracts/src/phone.ts), [`approvals.ts`](../packages/contracts/src/approvals.ts), [`routines.ts`](../packages/contracts/src/routines.ts), [`lists.ts`](../packages/contracts/src/lists.ts) and [`delivery.ts`](../packages/contracts/src/delivery.ts) of `packages/contracts/src`, the implementation in [`core/src/pebbo/phones.py`](../core/src/pebbo/phones.py).

| Route | Purpose |
| --- | --- |
| `POST /pair` `{code, name}` | Exchange a pairing code for a token. Returns `{token, phone, person}`. The first request with the token completes the pairing. `404` for every code that cannot be used, without the reason. |
| `GET /me` | The phone's person, the phone, the core's version and the name of the instance. `chat_count` is how many messages with a `message_id` this phone has sent, and never goes back; an older core, which does not know `message_id`, leaves it out. |
| `DELETE /me` | Unpair this phone |
| `GET /relay` | What the phone needs to reach this Pebbo over the [relay](relay.md), only on the home network |
| `GET /reminders`, `DELETE /reminders/{id}` | The person's open reminders, cancel one |
| `GET /memories`, `DELETE /memories/{id}` | The person's memories, each with its `version`, delete one |
| `PUT /memories/{id}` `{text, version}` | Change a fact or a preference as it was shown. `409` if it has another version by now, `404` if it is gone or someone else's, `422` for a summary. |
| `GET /lists` | The person's own lists, tasks and plans, each with its `version` |
| `PUT /lists/{id}` `{version, text?, due?, done?}`, `DELETE /lists/{id}` `{version}` | Change or remove an entry. What is left out stays, and `due: null` takes the day away. `409` if it has another version by now, `404` if it is gone or someone else's. |
| `POST /chat` `{text}` | Pebbo's answer `{answer, emotion, actions, chat_count}`. `actions` are the confirmations of what Pebbo did. `text` has 1 to 1000 characters after trimming. With `message_id` (16 to 64 letters, digits or hyphens, new for every message) the message is carried out at most once, see [sending a message again](#sending-a-message-again). A repeat has the same id and text, and in `repeated_after` the `chat_count` the phone knew before it first sent the message. `409` if nobody can tell whether it was carried out, or what an attempt that broke off had done; a repeat then did nothing. `503` if the language model is not there and nothing was done. `422` for an id that came with another text. Both fields are optional. |
| `GET /notifications` | The person's outbox of due reminders |
| `POST /notifications/ack` `{ids}` | Acknowledge the entries with these numbers, as far as this phone was given them |
| `GET /voice`, `POST /voice/agree`, `POST /voice/pause`, `POST /voice/resume`, `DELETE /voice` | What Pebbo may do with the person's own voice, with the types in [`voice.ts`](../packages/contracts/src/voice.ts). `agree` names the text the person read; the core refuses any other. `DELETE` takes the consent back and deletes the voice. Every change checks the pairing again as it is stored. |
| `GET /delivery`, `PUT /delivery/settings`, `PUT /delivery/away`, `PUT /reminders/{id}/urgent` | The person's delivery settings, place, away switch and urgent reminders, see [delivering reminders](delivery.md#app-api) |
| `GET /routines` | The person's routines, for the owner everyone's, with `version`, state, who may resume it and the last run |
| `POST /routines/{id}/status` `{status, version}` | Set `active` or `paused`. `409` if the routine has another version by now, `403` if this person may not resume it, `404` if it is gone or someone else's. |
| `DELETE /routines/{id}?version=` | Delete it, with the same refusals |
| `GET /approvals` | The [approvals](approvals.md) the person asked for or is to decide |
| `POST /approvals/{id}` `{approve}` | Approve, turn down or withdraw one. The core checks this pairing, the person and their role again, also right before the call starts, and runs only the call it stored. |

The control centre manages phones with `GET /api/control/phones`, `POST /api/control/phones/pairings` `{person_id}`, `DELETE /api/control/phones/pairings/{id}` and `DELETE /api/control/phones/{id}`. The first lists the phones, the open codes with `seconds_left` and the `ended` ones with their [reason](#when-a-code-ends). The number of a code is random and never given to another one, so a page that was left open cannot end a newer code. These routes, like the rest of the control centre, answer only on the computer that runs the core.

Ids that no database row can have and an `until` that is not a finite number are refused with `422`.

### Network access

The core answers `/api/app/` and the body endpoints `/xiaozhi/` from private addresses of the home network (`192.168.x.x`, `10.x.x.x`, `172.16.x.x` to `172.31.x.x`, IPv6 `fc00::/7`). Public addresses and link-local addresses are refused, as are paths with `.` or `..` segments and requests with an `Origin` header, so a web page in a browser cannot speak for a phone. From the computer itself the app API is always reachable, also under another host name such as `10.0.2.2` from the Android emulator. Everything else, the control centre and the PC app included, answers only on the computer itself (`pebbo.access`).

`PEBBO_APP_ADDRESS` overrides the address put into the QR code, for example `http://pebbo.local:8100`. The app accepts only [local addresses](#pairing-a-phone). With any other address here, it refuses the QR code and says why.

On the home network the app talks to the core over plain HTTP. The Wi-Fi encryption protects it from outside, but other devices on the same network could read the traffic, including the token. Connections over the [relay](relay.md) are encrypted from the phone to the core, those at home are not yet. So pair phones only on a home network you trust. In another Wi-Fi, a device at the same address that answers like a Pebbo would be sent the token, also with the relay allowed. Within ten seconds of the last answer from home the app does not ask first, so right after a change of Wi-Fi any device at that address could be sent it once.

### Identity for encrypted connections

At home it is not in use yet: the app and the core still talk as described above. The [relay](relay.md) is its first use: a phone gets the fingerprint with the QR code (`identity=` in the pairing link, as soon as the instance has an identity) and accepts only a session that this identity signed (decision 169). By it a phone can recognise its own instance before it sends a code or a token, also in a foreign Wi-Fi where another device has the same address, and behind a relay that only passes bytes on (`pebbo.identity`, decision 143).

An instance's identity is a certificate of its own, the anchor. A paired phone trusts exactly this certificate, for this instance only. Below it the core issues the certificates its servers answer with. Connections are standard TLS 1.3, and the usual check of the chain, the validity and the name stays in force.

| Part | Lasts | Renewed |
| --- | --- | --- |
| Anchor | 10 years | Only by the owner, with a code. Every phone is paired again. |
| Server certificate | 30 days, starting a day early for clocks that differ, never longer than the anchor | By the core, from 10 days before its end or when its addresses and names change, each time with a new key. Phones notice nothing. The last one of an anchor is kept until the anchor ends. |
| Code for a new identity | 10 minutes and one attempt | By requesting the change again. |

- **Where it is.** In `identity/` of the data directory, for the instance's user only. The place is fixed, and no setting names another. A server certificate's key is never stored: it reaches the disk only encrypted, for the moment in which the TLS library loads it. If the system refuses to remove that file, for example while another program has it open, the certificate is used all the same and the file stays: nobody can read its key, because the password no longer exists. Every later loading tries to remove it once it is an hour old. Before each loading the directory is checked as before a change: a certificate is not loaded through a link, in a directory that is open to others, or where there is no identity directory, and nothing is written or removed there.
- **Only the instance's own files.** The directory is always `identity/` next to the instance's database. If the database or that directory is a link, also a junction on Windows, Pebbo refuses it before it reads, uses up, writes or removes anything there: the link could lead into another instance or into the directory of another program. This one check stands before every use of the directory. A link in the place of the identity file counts as a damaged identity and is not read.
- **Not in a backup.** `pebbo backup` does not contain the identity, so an instance built from a backup has none and its phones are paired again. While a [restored instance waits for its release](backup.md#restore-a-backup), it uses no identity and gets none, also if someone puts the earlier one into its directory. After the release an identity file that is there counts, without a code. Whoever copies the data directory itself copies the identity file with it, like the key for the stored credentials.
- **Only in a directory closed to others.** The directory is created for the instance's user only. If the file system does not keep it that way, or if it takes its rights over from the directory above, as a copy on Windows does, the identity in it is not used, none is written there, and no request in it is used up or removed. A directory that Pebbo has just created and that turns out not to be private is removed again. Pebbo never changes the rights of a directory that exists: close it to other users or remove it, then request a new identity.
- **Never on its own.** The core creates no identity by itself and replaces none, also not a missing or damaged one: it reports that and stays without. A new identity needs a request, which returns a code for exactly what is in place then, and the code. There is one request at most: a new one first withdraws the one before it, so the earlier code is worth nothing also if the new request cannot be stored. A request file that was changed by hand so that it never ends, or ends later than ten minutes from now, is refused.
- **One change at a time.** A request and its confirmation hold the write lock of the instance's database, as a change of the key for the stored credentials does. Two changes therefore happen one after the other, and nothing is written to the database. An instance that has never run has no database and gets no identity.
- **What a failure leaves.** A change that fails says so: the identity is as it was. Only if the new identity is already in place and the disk did not confirm it, the message says exactly that, and which identity the instance has must be checked before a phone is paired. If the new identity is in place and only the file it was written to could not be removed, the message says that as well: on systems where a first identity takes its place under a second name, that file leads to the key of the identity in use until the next request or confirmation removes it. An attempt that was refused before it could use the directory (the database in use, missing or a link, the instance not released, the directory a link or open to others) leaves an open request valid. A request whose file cannot be removed or taken, for example while another program has it open, is not reported as withdrawn or missing: the message says that its code can still be used until it is ten minutes old. Files that a failed or killed step began are removed. If one cannot be removed either, for example the key of a new identity that could not take its place, the message says that as well: the file stays in the identity directory, for the instance's user only. Every later request or confirmation tries to remove it before anything else, also a confirmation with a code that is used up. As long as that fails, because another program still keeps the file open, the attempt ends there, changes nothing, and says again that the file is there, whether it can hold a key and whether a request stays open; where nobody can tell whether a request is open, it says that and counts it as open. No message names the file or its path.
- **After a power failure.** The identity file is replaced in one step, so the instance has the earlier identity or the new one and never half of one; if the disk did not confirm the new one, the message says so. After what a request or a confirmation wrote or removed, Pebbo asks the disk to confirm it, but Windows cannot do that for a directory, and the file a server certificate was loaded from is not confirmed: a request that was withdrawn or used up shortly before a power failure can be open again afterwards, until its ten minutes are over, and a file that had been removed can be back and is then removed by the next request or confirmation. Where the disk refused to confirm a withdrawal, the message says that too.
- **Withdrawing.** There is no list of withdrawn certificates and no service to ask, because checking a certificate must not send a request anywhere. To withdraw an identity, change it. A copied server certificate is accepted by phones for 31 days at most, and by no phone that was paired after the change.
- **Addresses and names.** A server certificate is issued for addresses a computer at home can have, by the same list as requests to services at home (decision 152): this computer, the private and link-local ranges and the range of private VPNs. No other address gets one, and host names only without wildcards.

The control centre has a button that creates a missing identity, with a request and its confirmation in one step (see [relay](relay.md#switching-it-on)). It never replaces one that is there.

Still to come, each as a step of its own: the command for the owner to change an identity, a listener for the home network, and the check of its certificates in the app on iOS and Android, which has to be proved on devices.

## Building the app

The app is plain Expo with these native modules: expo-secure-store, expo-haptics, expo-localization, expo-status-bar, expo-system-ui, @expo/ui, react-native-svg, react-native-screens and react-native-safe-area-context. Always start the Expo CLI through the package scripts. They run `scripts/expo.mjs`, which sets `EXPO_NO_TELEMETRY=1` (no usage data to Expo) and `EXPO_OFFLINE=1` (no requests to Expo's servers).

```sh
pnpm install                              # once, at the repository root
pnpm --filter @pebbo/mobile typecheck
pnpm --filter @pebbo/mobile test          # the whole app against a synthetic Pebbo, offline
pnpm --filter @pebbo/mobile build         # bundles the app for iOS and Android offline into apps/mobile/dist
```

`pnpm build` at the root runs the same offline export. It checks that the app bundles for both platforms. It is not an installable app.

### On your own iPhone

Building for an iPhone needs a Mac with Xcode. There is no way to build or sign an iOS app on Windows or Linux without a cloud build service, and none is set up yet (see [cloud builds](#release-builds)).

1. On the Mac: install Xcode from the App Store, open it once, and add your Apple ID under **Xcode > Settings > Accounts**. A free Apple ID is enough; the app then has to be reinstalled every 7 days. A paid Apple developer account makes it last a year.
2. Get the repository on the Mac and run `corepack enable` and `pnpm install` at its root.
3. On the iPhone: connect it with a cable, tap **Vertrauen** (Trust), and switch on **Einstellungen > Datenschutz & Sicherheit > Entwicklermodus** (Developer Mode). The iPhone restarts.
4. Build and install a release build, which carries the app's code inside, so it runs without the Mac afterwards:

   ```sh
   cd apps/mobile
   pnpm ios --device --configuration Release
   ```

   Pick the iPhone when asked. If Xcode reports a signing problem, open `apps/mobile/ios/Pebbo.xcworkspace`, select the target **Pebbo**, tab **Signing & Capabilities**, choose your team, and with a free Apple ID change the bundle identifier `org.pebbo.app` to one of your own (for example `ch.<yourname>.pebbo`). Then run the command again.
5. With a free Apple ID, trust yourself on the iPhone once: **Einstellungen > Allgemein > VPN und Geräteverwaltung**, select your Apple ID, **Vertrauen**.
6. Start the core on the PC with `PEBBO_HOST=0.0.0.0`, create a code in the control centre (**Geräte > Handys**) and scan the QR code with the iPhone's camera. Allow **Lokales Netzwerk** when the app asks; without it, iOS blocks every connection to the core. The iPhone must be in the same Wi-Fi as the PC.

Which hosts this contacts: the first build downloads CocoaPods from the CocoaPods CDN and GitHub, and Xcode contacts Apple to sign the app and register the iPhone with your Apple ID. Expo's servers are not contacted, because the package scripts set `EXPO_OFFLINE=1` and `EXPO_NO_TELEMETRY=1`; call the Expo CLI only through them (`pnpm ios`, `pnpm android`, `pnpm start`, `pnpm native`), never through `npx expo`. The installed app contacts only the paired cores. Expo Go is not used: it is Expo's own app and loads code through Expo's servers.

### Other development builds

Android builds need Android Studio. The first build downloads Gradle dependencies, which needs internet once.

```sh
cd apps/mobile
pnpm ios        # expo run:ios, a debug build in the simulator or on a connected iPhone
pnpm android    # expo run:android, the same for an emulator or a connected Android phone
pnpm start      # only the Metro bundler, for an already installed debug build
```

A debug build loads its code from Metro on the computer, so the phone and that computer must be on the same network.

### Release builds

- **Android:** `pnpm native --platform android`, then `cd android && ./gradlew assembleRelease`. The generated project signs with a debug key everyone has, so [put in your own](store.md#android) before you pass the APK on. The app allows plain HTTP (`usesCleartextTraffic`), because the core on the home network has no TLS yet.
- **iOS:** `pnpm ios --device --configuration Release` as above, or `pnpm native --platform ios` (expo prebuild), open `ios/Pebbo.xcworkspace` in Xcode, choose your team and archive. The app may use plain HTTP only to local addresses (`NSAllowsLocalNetworking`) and asks once for access to the local network.
- **Cloud builds:** decision 29 chose Codemagic. EAS Build works as well. Both need an account and are not set up yet.

The steps for a store release, and what is known about building on the development PC, are in the [release checklist](store.md#build-and-sign).

### What the app contacts

The list for all of Pebbo is [every outside connection](running.md#every-outside-connection). The app connects only for the Pebbo that is shown: to the address stored when it was paired, and, once you [allowed it](#away-from-home), to the one relay you agreed to. In a foreign Wi-Fi another device can have that address, see [network access](#network-access). It has no analytics, no crash reporting, no update service (expo-updates is not included) and no in-app camera. The QR code is read by the phone's own camera app, which opens the `pebbo://pair` link. An in-app scanner was left out because expo-camera scans codes on Android with Google ML Kit, which according to Google's terms may contact Google's servers and send usage metrics.

## How the app is built

| Part | Where | Notes |
| --- | --- | --- |
| Tabs and headers | `src/navigation.tsx` | The platforms' own: `UITabBarController` and `UINavigationBar` on iOS, Material's bottom navigation and toolbar on Android, through React Navigation and react-native-screens. A new area is one more entry in `TABS`, but both platforms show five at most, and there are five now. React Navigation still exports its native tabs as `unstable`, so `@react-navigation/bottom-tabs` stays on 7.21.x until someone checks a newer version. |
| Buttons, and choices such as the language | `src/components/NativeButton.*.tsx`, `src/components/Choice.tsx`, `@expo/ui` | SwiftUI on iOS, Jetpack Compose (Material 3) on Android. `NativeButton.tsx` is a stand-in that only the tests use. |
| Icons | `src/components/platformIcons.ts` | SF Symbols on iOS. On Android, images in `assets/icons/` drawn from the paths in `Icons.tsx`. |
| Lists from the core | `src/components/RefreshedList.tsx` | Reminders, routines, memories, lists and approvals: asking when the tab is opened or pulled, the error with a new try, and the empty state |
| Safe area of a tab | `src/components/Screen.tsx` | Every tab is built in it. It carries the bar at the bottom (`Bars.tsx`): which Pebbo is shown if there are several, or that this is the demo. |
| Texts | `src/i18n/` | `de.ts` defines which texts exist and `en.ts` must have the same ones, or the type check fails. `locales/` holds the system's own question for access to the local network. |
| Errors | `src/errors.ts` | Codes that are translated when they are shown |
| Services | `src/App.tsx` | `Services` is everything the app needs from outside: `fetch`, the WebSocket, random numbers and the clock for the relay, and the stores for the access to each Pebbo, the last choice and the language |
| Away from home | `src/relay/` | `way.ts` decides for each request between home and relay, and the client does not notice. `line.ts` keeps the connection, `session.ts` and `hpke.ts` seal and check, `away.ts` holds the person's consent. |
| Several Pebbos | `src/pebbos.ts`, `src/App.tsx` | The places in the secure storage and the names. `Paired` is one session with its own client. It is keyed by the token, so another Pebbo gets new screens. |
| Session | `src/session.tsx` | The Pebbo the screens talk to: the client for the core with its pairing, or the made-up one of the demo |
| Asking again | `src/polling.ts` | Every 15 seconds while the app is open, for due reminders and approvals. An older answer never replaces a newer one. |
| Approvals | `src/approvals.tsx`, `src/approvalText.ts` | The list, the one way to decide, and the words for what the core sends as codes |
| Demo | `src/demo/` | `client.ts` answers in place of the core, from memory. It gets nothing of `Services`. |

Later parts of phase 4 connect here: push notifications feed `NotificationsProvider` (`src/notifications.tsx`).

## What is still open

These parts of phase 4 need external accounts or services and are not built yet:

- **Push notifications while the app is closed:** the push gateway for the App Store app, Apple Push Notification service, UnifiedPush or Firebase Cloud Messaging, and the end-to-end encryption of notifications (see [architecture](architecture.md#network-and-outbound-policy)). The gateway's own rules exist as a separate package that is checked against stand-in providers only and is not used by the core or the app (see [push gateway](push-gateway.md)). Until then, due reminders reach the phone only while the app is open.
- **A relay on a server:** the app, the core and the [relay](relay.md) work together on one computer. None is deployed, and it was not tried on a phone.
- **App Store release** and signed builds, also through Codemagic (decision 29). The texts, the notes for the review and the list of what is missing are in [store listing and release checklist](store.md).
- **Urgent reminders.** You can [ask for one in chat](delivery.md#urgent-reminders). Changing the priority later requires the app API.

Also not in this first version: talking to Pebbo by voice in the app, the owner's rules and the log of approvals, teaching and changing routines outside the chat, asking several Pebbos at once, widgets and quick actions, and summaries of text chats.

## Tests

- Core (`core/tests/test_phones.py`, offline with the network guard): pairing, single-use and expiring codes, wrong-code limit, hashed storage, token checks, immediate revocation, the access policy (app API from the home network yes, from public addresses no, control centre from the home network no), chat with a fake model including tools, history and model errors, and scoping of one person's data. The outbox, acknowledgements and delivery settings are covered in `core/tests/test_delivery.py`.
- Codes and broken pairings (`core/tests/test_phone_invitations.py`): the remaining time, a clock set forward and back before and after the end, restarts, every reason, that a phone hears the same for all of them, numbers of old codes, and a phone that never got or never confirmed its access.
- Core (`core/tests/test_chat_pairing.py`, offline with a fake model): a chat ends with its pairing however it ends, reused phone and person numbers start an empty chat, a pairing that ends while Pebbo decides or answers stops the action and the answer, routine drafts, the chat's own check of the pairing, and invalid tokens, messages, and ids.
- Routines in the chat (`core/tests/test_routine_chat.py`, against a scripted model on 127.0.0.1 and a simulated home): teaching to deletion, questions and unclear answers, several phones and people, stale questions, approvals, and failures of every model request.
- Approvals (`core/tests/test_approvals.py`): which phone may see, approve, turn down or withdraw a request, also after a role changed or the phone was removed.
- Routines in the app (`core/tests/test_app_routines.py`): whose routines a phone sees and changes, an outdated version, who may resume, and a pairing or role that ends at the same moment.
- The app's types (`core/tests/test_app_contracts.py`): real answers of the routes for approvals, routines and delivery settings against the types in `approvals.ts`, `routines.ts` and `delivery.ts` of the contracts package, field by field, with every status the core knows and the error codes the app reads.
- Control centre (`apps/web/src/control/Phones.test.tsx`): creating a pairing with code and local QR code, the warning when the core only listens locally, every reason for the end of a code in both languages, a wrong browser clock, a core that does not answer, a page that was loaded again, the end of a code this page never showed, and removing a phone.
- App (`apps/mobile/src`, offline with the network guard and synthetic data):
  - The whole app on react-native-web with a synthetic Pebbo (`App.test.tsx`): pairing, switching the language, chat, reminders, memories, settings and signing out, with their empty, error and offline states and what a screen reader is told. The stand-in for the native buttons must take a tap as soon as it looks free. A `Pressable` of react-native-web does not, because it learns about `disabled` only in an effect after the render, and tests then fail on a busy computer. `onceShown` in `test/phone.tsx` acts in exactly that moment.
  - Pairing that breaks off (`App.pairing.test.tsx`): a lost answer to the code or to the confirmation, a pairing the core has dropped, another code after it, and an app closed in between, in both languages.
  - Several Pebbos (`App.pebbos.test.tsx`), two synthetic ones at two addresses: taking over an earlier pairing, pairing and leaving a second, changing with late answers, refusals and decisions on their way, the same numbers at both, unpairing during a request, one that does not answer, an access that cannot be read, and a core from before the outbox. Refusals from one pairing on: two Wi-Fis with the same address, a scan there and a second pairing, back in the first Wi-Fi, a restart, a phone that really was removed, and that nothing is asked again by itself.
  - Away from home (`App.relay.test.tsx`, `src/relay/`), and the same app against real cores and a real relay (`App.stage.test.tsx`), see [the tests of the relay](relay.md#tests).
  - Routines (`App.routines.test.tsx`): the list, pausing, resuming and deleting, several taps, a version that changed, refusals, a lost answer and an older core.
  - Late answers (`App.late.test.tsx`), held back until the test releases them: a change of language in both directions, another tab, the background, unpairing, also when it fails, removal, a new pairing and a QR code scanned during an attempt, with what is shown, what a screen reader is told and how the phone vibrates.
  - Approvals (`App.approvals.test.tsx`, `approvalText.test.ts`): what a request shows, the order of the core, only the allowed buttons, the second question, double taps, a list that moves or is replaced while someone decides, every refusal and reason, answers that are lost and made up for later, a second decision after a lost answer, unpairing during a decision, and an older core.
  - Delivery settings (`App.delivery.test.tsx`): away, saying out loud, waiting time and quiet hours, each also after an error, with an answer that was lost and with a late one. A stand-in keeps what was tapped, as the picker on iOS does.
  - The own voice (`App.voice.test.tsx`, and `core/tests/test_voice_contract.py` for its types): agreeing, pausing, resuming and deleting, a voice from before an update, a child, a text this app does not know, an older core, and answers that are lost. With two Pebbos (`App.pebbos.test.tsx`): the state, a late answer and an open question stay with the one they came from. Over the relay (`core/tests/test_relay_channel.py`): every decision, and none after the pairing ended.
  - The demo (`App.demo.test.tsx`, `demo/client.test.ts`): what it says on every tab, that it makes no request and uses no store, leaving, a restart, pairing codes during it, late answers of an earlier pairing, and what is said on the way back to pairing after signing out.
  - The [store listing](store.md) (`store.test.ts`): the length of its texts, the question for the local network, and that the permissions switched off in `app.json` are those the page lists.
  - What the native buttons hand to SwiftUI and Compose (`NativeButton.test.tsx`), with stand-ins for the native views.
  - The API client, stored credentials, the choice of language, dates, complete texts in both languages and the contrast of the colours.
- Contracts (`packages/contracts/src/phone.test.ts`): the pairing link and which addresses count as local.
- `pnpm build` bundles the app for iOS and Android. This proves that the code and its imports fit together, not that a phone draws them correctly.

### Checks on a device

The tests do not compile or run any native view. The native tab bar, headers, buttons and language switch have not been built and checked on a device or simulator yet. Before a release, go through this list with synthetic data on one iPhone and one Android phone, in German and in English:

1. Pair with the QR code from the camera app and with a typed address. Allow access to the local network; the question appears in the phone's language. On Android 17, check that a release build reaches Pebbo when pairing and when it connects again, without a question for the local network ([why](store.md#switched-off), [issue 150](https://github.com/FitimF13/pebbo/issues/150)).
2. All five tabs: the bar and the headers look like the platform's own, every label fits, content scrolls clear of both, and the badges show a due reminder and a waiting approval.
3. Chat with the keyboard open: the input stays visible, there is no gap above the keyboard, and Return sends.
4. Turn off Wi-Fi: every tab says so, and works again afterwards.
5. Change the language in the app and in the phone's settings.
6. VoiceOver and TalkBack: every control is reachable and named once, answers are announced, and the dialogs for deleting and unpairing can be used. Under **Your voice**, the text about what is stored is read before the button to agree.
7. The largest text size: nothing is cut off or overlaps, also in the native buttons.
8. Reduced motion, dark mode, and a tablet or landscape window.
9. Unpair with Pebbo running and with Pebbo off.
10. Change the language with VoiceOver and TalkBack on while an answer in the chat is on its way, and unpair during another one: the first is announced in the new language, the second not at all.
11. The demo in flight mode, on a freshly installed app: no question for a permission appears. The bar stands between the content and the tab bar on every tab, without a gap, at the largest text size too, and the last entry of a list can be scrolled above it. In the chat it stays between the input and the open keyboard.
12. VoiceOver and TalkBack on the way back to pairing, one after the other: unpair, unpair with Pebbo off, remove the pairing after a refusal, and leave the demo. The reason is heard completely, once, and before or after the new screen is read, not cut off by it. Only a device shows this: the tests see what is handed to the screen reader, not what it says. The same for the sentence when the demo starts.
13. Approvals: approve, turn down and withdraw with one finger, with VoiceOver and with TalkBack. Each button is read with the action it belongs to. The dialog names every device, also with ten of them and at the largest text size. Turn off the Wi-Fi between the dialog and its answer: the app says that it does not know the outcome.
14. How Pebbo reaches you: turn off the Wi-Fi and change each setting. Each shows the earlier value again and can be changed once the Wi-Fi is back. With VoiceOver, check where the focus is after such an error, because the choices are built anew. Also the switches, both choices and the fields for own quiet hours, above the open keyboard and at the largest text size.
15. Two Pebbos: update an app of the version before that is paired, and it still is. Pair a second Pebbo from the camera app and change between them on every tab, also with VoiceOver and TalkBack, and with long names at the largest text size: the bar stands between the content and the tab bar and says which one is shown. Turn one Pebbo off: the other works as before. Unpair one, then close and open the app. Remove the phone in the control centre: the app says that this Pebbo does not know it, and the pairing goes only with **Kopplung entfernen**.
16. Routines: the choice at the top of the reminders tab, and pausing, resuming and deleting one, also with VoiceOver and TalkBack. Lists: the choice at the top of the memory tab, ticking off, and changing an entry with both fields above the open keyboard.
17. Away from home, with a relay that has a real certificate: allow it, turn off the Wi-Fi and use every tab over mobile data, then come back into the Wi-Fi. The settings name the way each time. Measure how long the first answer takes, with one new and one old phone. Put the app into the background for ten minutes and come back. Remove the phone in the control centre while the app is open. The question with the address and the section with VoiceOver and TalkBack, and at the largest text size.
