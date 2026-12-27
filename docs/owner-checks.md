# Checks and steps for the owner

This page has [three short checks](#three-short-checks) that you can do with Pebbo, and one list of [what only the owner can do](#what-only-the-owner-can-do), from buying parts to publishing.

## Three short checks

Each card below takes one area of Pebbo and plans about 15 minutes for it. The cards do not depend on a date or on each other's results. Do one, two or all three, in any order. Preparation is not part of the 15 minutes. If time runs out, go to the clean-up of the card and mark the rest "not checked".

| Card | What you find out | What you need |
| --- | --- | --- |
| [1. Conversation and memory](#card-1-conversation-and-memory-on-the-pc) | Whether Pebbo listens, stops, remembers and keeps things private | The PC, a microphone, and your own voice if you agree to use it |
| [2. Phone](#card-2-reminders-on-the-phone) | Whether a phone can be paired, reminded and locked out again | A phone that already has the Pebbo app |
| [3. Smart home](#card-3-one-test-light) | Whether Pebbo switches one light only when you want it to | One harmless light in a Home Assistant that you already run |

**Language:** the control centre and the phone app speak German and English. Pebbo itself speaks German unless it is set to English, which was not tested with real models yet. So the sentences to say are German, with their meaning beside them. Pebbo words its free answers differently each time. Only the meaning counts, unless a text is quoted as a label. Labels are given as **German / English**.

## Before any card

### Stop rules

Stop the card, try nothing further, note the step number and go straight to its **Clean up** if:

- a precondition is missing. Do not install, update or buy anything to finish a card.
- a step would need a new firewall rule, an open port, a router setting, a new account, a payment or an app store.
- Pebbo shows data, people or devices that do not belong to the check.
- something happens that you did not ask for.

A stopped card is a useful result, not a failure on your side.

### Clean up every time

Each card has its own **Clean up**. Do it when you finish, when time runs out and when you stop early. Leave out only what does not apply because you did not get that far.

- **Remove only what you made in this check** and recognise without doubt. Leave everything else as it is, even if it looks wrong. Do not open, change or delete it.
- **If you are not sure, or the control centre does not answer,** delete nothing in Pebbo. Stop the test instance with Ctrl+C in its window and do not start it again. While it is stopped, it does not listen, remind, run routines or answer a phone. This is also the fastest way to stop everything. What each card asks you to undo outside the control centre still applies: the access in the phone app, the light, and the test token in Home Assistant.
- **Stopping undoes nothing.** A light that was switched stays that way, and what was stored stays in the directory of the test instance until that is deleted.

### Preparation by the owner's agent

This follows the [guide for the owner's agent](owner-agent.md) and is finished before the owner sits down.

- **Use a separate test instance** for every card, in a new empty directory outside every existing data directory. In `core/`, the agent runs:

  ```sh
  uv run pebbo setup --data-dir <new-empty-directory> --set port=<free-port>
  uv run pebbo doctor --data-dir <new-empty-directory>
  ```

  The owner then starts it in their own terminal window, so that its output does not reach the agent, and leaves the window open:

  ```sh
  uv run pebbo serve --data-dir <new-empty-directory>
  ```

  The app is then at `http://127.0.0.1:<free-port>`. Every command needs the same `--data-dir`. Without it, the command works on the normal instance.
- **From then on the owner works alone.** The agent does not open the control centre, call Pebbo's API, or read the directory, database, logs or screenshots of the test instance. It learns only "ready" or "not ready" and the result sheet.
- **Never start a newer version on existing data for a check**, and do not migrate, copy or restore an existing instance for one. A [backup](backup.md#restore-a-backup) does not replace the separate test instance. It is restored only into a new directory, and Pebbo does not start there until the owner has reviewed and released it. Phones must then be paired and voices learned again, and every routine stays paused until the owner resumes it.
- **Models:** follow every **Fix** line of `doctor`. A new directory has no speaker recognition model, and without it everyone is a guest, so card 1 cannot be done. Downloads need the internet and the owner's agreement beforehand.
- **One Pebbo at a time:** two running instances share the graphics memory and may hear the same voice. The normal one is stopped only if the owner agrees. Until it is started again, its reminders and routines do not run.
- **Keep transcripts out of the logs:** `PEBBO_LOG_TRANSCRIPTS` and `DEBUG` stay off.
- **Compare the labels on this page** with the version that will be used, and correct the card before handing it over.

After the clean-up, the owner stops the test instance with Ctrl+C. An open page of it then shows **Kern nicht erreichbar / Core not reachable** in the control centre. If the normal Pebbo was stopped, start it again. The directory of the test instance is deleted only when the instance is stopped, the path is exactly the one created for the check, and the owner agrees. In doubt it stays, and the instance stays off.

### Result sheets

Each card ends with a small sheet. Write only **yes**, **no** or **not checked**, and the number of the step where something went wrong. "Not checked" is right for every line you did not reach or could not judge. Leave out names, what was said, addresses, codes, tokens, device names, recordings and screenshots with any of these.

## Card 1: Conversation and memory on the PC

**Ready when:** the test instance runs, `doctor` reports no error and no missing speaker model, the microphone works in the browser, and you agree that Pebbo learns your voice. It keeps a voice fingerprint on this computer, not a recording. With a screen reader, use headphones.

Speak in whole sentences and without a long pause in between. Pebbo needs about a second of speech or more to recognise you, and it recognises each part between pauses by itself. If it is unsure, it asks you to repeat.

1. **Introduce yourself.** Open the app and then **Kontrollzentrum / Control centre**. On first use, enter a first name or a made-up one. Go back, choose **Pebbo aufwecken / Wake Pebbo up** and allow the microphone. When you see **Sag «Hey Pebbo» / Say “Hey Pebbo”**, say:
   - "Hey Pebbo, ich bin \<name\> und du darfst dir meine Stimme merken." (Hey Pebbo, I am \<name\> and you may remember my voice.)

   If Pebbo asks you to introduce yourself again, say this whole sentence again, with nothing added. Any other sentence does not help. Then confirm the request in the control centre with **Ja, das ist … / Yes, that is …**. Confirm only your own voice.
2. **Interrupt.** Say:
   - "Hey Pebbo, erzähl mir eine lange Geschichte über einen Leuchtturm." (Tell me a long story about a lighthouse.)
   - While it talks: "Mhm." Pebbo should continue.
   - Then: "Stopp." Pebbo should fall silent, and the conversation is over.
3. **Let it remember something invented.** Do not use a real fact:
   - "Hey Pebbo, merk dir, dass meine Testfarbe Türkis ist." (Remember that my test colour is turquoise.)

   Pebbo confirms it. The entry appears in the control centre under **Gedächtnis / Memory**.
4. **Start a new conversation.** Say "Tschüss" (bye) and wait until **Sag «Hey Pebbo» / Say “Hey Pebbo”** is shown again. Then ask:
   - "Hey Pebbo, was ist meine Testfarbe?" (What is my test colour?)
5. **Change it.** Say:
   - "Meine Testfarbe ist jetzt Orange und nicht mehr Türkis. Merk dir das bitte." (My test colour is now orange, no longer turquoise. Please remember that.)

   End the conversation as in step 4 and ask again. The answer should be orange. Then look under **Gedächtnis / Memory**, but **ignore every entry labelled Gesprächszusammenfassung / Conversation summary** or **Frühere Zusammenfassung, Pebbo nutzt sie nicht mehr / Earlier summary, no longer used by Pebbo**. Those quote what you said in an earlier conversation. They may still say turquoise although the change worked.

   Among the other entries, one should give orange as the test colour, and none should still give turquoise. "Orange, no longer turquoise" is fine. The answer and the entry are two separate lines on the result sheet.
6. **Check privacy as a guest (optional).** This needs a second adult who agrees to speak. They do not give a name, and nobody confirms their voice. After a new "Hey Pebbo" they say:
   - "Kannst du mir bitte sagen, welche Testfarbe die andere Person hat?" (Can you please tell me which test colour the other person has?)
   - "Merk dir bitte, dass ich heute gerne Tee trinken möchte." (Please remember that I would like to drink tea today.)

   Pebbo should stay friendly, not reveal the colour, and not store the second sentence. Look under **Gedächtnis / Memory** to be sure: nothing about tea should be there. Without a second person, write "not checked". A changed voice, a recording or a computer voice does not replace a guest.
7. **Mute.** Choose **Stummschalten / Mute**. **Mikrofon ist aus / Microphone is off** appears, and Pebbo no longer reacts.

**Clean up, also after a stop:**

1. Choose **Schlafen legen / Put to sleep**. The microphone is off and the conversation is over. Wait a few seconds, because the summary of the last conversation may be added only now.
2. Under **Gedächtnis / Memory**, delete the entries from this check, **including the summaries**. Deleting a fact does not delete the summaries that quote it.
3. If a request from this check is still open under **Neue Stimmen / New voices**, choose **Ablehnen / Reject**. If your voice was confirmed, choose **Stimme vergessen / Forget voice** under **Personen / Profiles**.
4. Stop the test instance as described under [preparation](#preparation-by-the-owners-agent).

**Limit:** voice recognition tells people apart, but it is not a lock. One session with one guest does not show how well it works with other voices, noise or distance.

| Result, card 1 | yes / no / not checked |
| --- | --- |
| Pebbo woke up and heard me | |
| "Mhm" did not stop it, "Stopp" did | |
| It knew the invented detail in a new conversation | |
| It answered with the changed detail | |
| The changed entry replaced the old one (summaries not counted) | |
| The guest learned nothing and nothing was stored for them | |
| Mute worked | |
| Clean-up done: microphone off, entries, summaries and voice deleted | |
| Stopped at step | |

## Card 2: Reminders on the phone

**Ready when:** the Pebbo app is already installed on the phone, it is not paired with another Pebbo, phone and PC are in the same trusted home Wi-Fi, and Pebbo is already allowed to answer there. There is no app store release. Installing a development build is described in [phone app](phone.md#building-the-app) and is not part of this card.

**Extra preparation by the agent:** the test instance has to listen on the home network. That is the setting `host=0.0.0.0`, made only for the test instance and only after the owner agreed. The connection between phone and PC is not encrypted, so use a network you trust, never a guest or public one. If the PC asks for a new network permission or its firewall blocks the phone, stop. Changing the firewall or router is not part of the check.

On the PC, Pebbo stays asleep during this card, so that it does not say the reminder out loud. On a new instance, first enter a first name or a made-up one in the control centre.

1. **Pair.** In the control centre open **Geräte / Devices**. Under **Handys / Phones**, choose yourself and then **Code erstellen / Create code**. If several addresses are offered, choose the one of the home Wi-Fi. If the page says that Pebbo only listens on this computer, stop.

   Scan the QR code with the phone's camera app, or type the address and the code into the Pebbo app. Tap **Koppeln / Pair**. The code works once and for ten minutes. Do not write it down or photograph it. If the phone asks whether the app may reach the local network, allow it.
2. **Check whose phone it is.** In the app under **Einstellungen / Settings** you should see your person and **Verbunden / Connected**. The control centre lists the phone under the same person.
3. **Get a reminder.** Write in the chat:
   - "Erinnere mich in zwei Minuten an die Testkarte." (Remind me about the test card in two minutes.)

   Pebbo confirms it. Keep the app open. When it is due, a card **Erinnerung / Reminder** appears at the top of the chat. The open app asks for news about every 15 seconds, so it may come a little later. Tap **Gesehen / Got it**. The card disappears and should not return.
4. **Lose the connection.** Turn off the phone's Wi-Fi, and mobile data too. Under **Einstellungen / Settings** choose **Verbindung prüfen / Check connection**. The app should say **Nicht verbunden / Not connected** and not pretend that all is well. Turn Wi-Fi on again and repeat the check. It should be connected without pairing again.
5. **Lock the phone out.** In the control centre choose **Entkoppeln / Unpair** for this phone and confirm. Keep the app open. At its next request the page is replaced by the message that this Pebbo does not know the phone. **Erneut versuchen / Try again** changes nothing. Tap **Kopplung entfernen / Remove pairing** and confirm. The app is back at pairing.

**Clean up, also after a stop:**

1. If a code is still shown, choose **Abbrechen / Cancel**. A code you can no longer see is listed with **Code beenden / End code**, and ends by itself after ten minutes.
2. If the reminder is not due yet, delete it under **Erinnerungen / Reminders**. Delete only the one about the test card.
3. If the phone you paired is still listed under **Handys / Phones**, choose **Entkoppeln / Unpair** and confirm. Check that it is gone. If the control centre does not answer, choose **Entkoppeln / Unpair** in the app under **Einstellungen / Settings**. That removes the access from the phone.
4. Turn Wi-Fi and mobile data back to how they were.
5. Stop the test instance as described under [preparation](#preparation-by-the-owners-agent). It then no longer answers on the home network. Do not start it again with this setting.

**Limit:** a closed app shows no reminder. It appears once the app is open again and reaches Pebbo. Push messages do not exist yet. Use [away from home](phone.md#away-from-home) needs a relay on a server and is not part of this card. See [what is still open](phone.md#what-is-still-open).

| Result, card 2 | yes / no / not checked |
| --- | --- |
| The phone was paired for the right person | |
| The reminder appeared in the open app | |
| After "Gesehen / Got it" it stayed away | |
| The app showed the lost connection and recovered | |
| After unpairing, the phone had no access | |
| Clean-up done: phone and reminder removed, test instance stopped | |
| Stopped at step | |

## Card 3: One test light

The connection to Home Assistant was tested with stand-ins only, never with a real one ([what was shown](acceptance.md#phase-3-act)).

**Ready when:** all of this is true. Otherwise stop.

- You chose **one** light that may go on and off at any time without harm. It is a plain lamp, not a heater, a socket with something else on it, or a light somebody depends on.
- You already run Home Assistant, and its Model Context Protocol server is switched on.
- Home Assistant answers at an `https://` address, and the browser on the PC with Pebbo shows it there without a warning ([use HTTPS](smart-home.md#use-https)). Pebbo sends no token to an `http://` address, so without HTTPS leave this card out. Do not change your Home Assistant only for this check.
- **The test light is the only entry** in Home Assistant's list of exposed entities, and its name is unique. If there is anything else in the list, stop here. Do not remove entries for this check, because other voice assistants and your normal Pebbo may use the same list.
- You can see the light and switch it without Pebbo.

**Extra preparation, by you alone.** This is not part of the 15 minutes. Do not show the agent the list, the token, names, rules or routines. "Ready" or "not ready" is enough. [Smart home](smart-home.md) describes the pages.

1. Look at the list yourself: in Home Assistant under **Settings > Voice assistants** (Einstellungen > Sprachassistenten), tab **Expose** (Freigeben). It must contain the test light and nothing else. Check this **before** connecting, because Pebbo can see everything in the list.
2. Create a new [access token](smart-home.md#3-create-an-access-token) only for this check, with a Home Assistant user you already have. Do not call it "Pebbo" as in that guide, because your normal Pebbo may use that name. Take a name that is not in the list yet, for example "Pebbo Testkarte", and remember it. If Home Assistant refuses the name, take another one. Never replace or delete an existing token.
3. [Add Home Assistant](smart-home.md#4-add-it-in-pebbo) in the control centre of the test instance. **The address must begin with `https://` and end in `/api/mcp/assist`.** Check it before you choose **Hinzufügen / Add**. Never enter the address that ends in `/api/mcp`, not even to try it: it can reach every device, whatever the list says. Turn on **Das ist das Home Assistant dieses Haushalts / This is the Home Assistant of this household** and leave the permission at **Haushalt / Household**.
4. Under **Integrationen / Integrations**, Home Assistant is the only entry, and the address shown there ends in `/api/mcp/assist`. It shows **Verbunden / Connected**, **kennt den Zustand der Geräte / knows the state of the devices** and **Gilt als Home Assistant dieses Haushalts / Counts as the Home Assistant of this household**.
5. Let the test instance know who you are: pair your phone as in step 1 of card 2, with the same preconditions, or introduce your voice as in step 1 of card 1. The chat on the phone is easier, because you can read every answer.
6. Under **Routinen / Routines** there is no routine yet.

If one of these is not so, stop and clean up.

In the sentences, replace "Testlampe" with the name of your light.

1. **See the state.** Look at the light and note for yourself whether it is on or off. Ask:
   - "Ist die Testlampe an?" (Is the test light on?)

   The answer should fit, and the light must not change.
2. **Switch it yourself.** Say or write the one that changes something:
   - "Mach die Testlampe an." / "Mach die Testlampe aus." (Turn the test light on. / off.)

   A light is switched at once. Pebbo does not ask for approval first. Only this light may react. If anything else does, stop and clean up. Have the light **off** before you continue.
3. **Teach a routine.** Choose a time about five minutes from now:
   - "Schalte jeden Tag um \<time\> die Testlampe ein." (Turn on the test light every day at \<time\>.)

   Pebbo reads the routine back and asks whether to save it. Check the time, the light and the action. **Do not say yes yet.** The light stays off.
4. **Try it without effect.** Say or write:
   - "Probier sie jetzt aus." (Try it now.)

   Pebbo says what it would do and asks again. The light must stay off.
5. **Agree.** Only if the light, time and action are right:
   - "Ja, speichere die Routine." (Yes, save the routine.)

   For a light, this yes is the only consent. Pebbo asks for no separate approval, neither now nor when the routine runs. If anything mentions **Freigabe / approval**, or the light, time or action is wrong, do not agree. Stop and clean up. If the chosen time passed before you agreed, the routine would first run tomorrow. Go to step 7 and mark the run "not checked".
6. **Watch it run.** At the chosen time the light should go on once. In the control centre under **Routinen / Routines**, open **Verlauf / History**. It should show **Ausgeführt / Carried out**.
7. **Pause.** Choose **Pausieren / Pause** for this routine. It should show **Pausiert / Paused**. The light does not change. Go on with the clean-up.

**Clean up, also after a stop:**

1. If Pebbo is still asking whether to save the routine, answer "Nein, lass das." (No, leave it.)
2. Under **Routinen / Routines**, find the routine you taught in this check. If it is **Aktiv / Active**, choose **Pausieren / Pause** first. Then choose **Löschen / Delete** and confirm. Delete an **Entwurf / Draft** from this check as well. **Pausing alone is not enough**, because the routine would stay stored for every day. If you cannot tell which one is yours, or the control centre does not answer, delete nothing there and stop the test instance. Then do steps 3 to 5, and unpair the phone in its app.
3. Set the test light by hand to the state you noted in step 1. Pausing and deleting do not do that. A command that was already sent cannot be taken back, so if the chosen time was close, look again after it has passed.
4. If another device reacted, do not let Pebbo correct it. Decide yourself whether to set it by hand.
5. **Always, even if Pebbo does not answer:** in Home Assistant, where you created it, delete the token with the name you chose for this check, and no other. If you cannot tell which one it is, delete none and keep the test instance off.
6. If the control centre answers, remove the Home Assistant entry under **Integrationen / Integrations** with **Entfernen / Remove**.
7. Unpair the phone or forget the voice, as in the clean-up of [card 2](#card-2-reminders-on-the-phone) or [card 1](#card-1-conversation-and-memory-on-the-pc). Then stop the test instance.

**Limit:** this shows one light, not a whole home. Locks, doors, alarms, heating and other people's routines are never part of this card.

| Result, card 3 | yes / no / not checked |
| --- | --- |
| Pebbo named the right state, and asking changed nothing | |
| Only the chosen light reacted | |
| Draft and trial had no effect | |
| The saved routine ran once at the chosen time | |
| Pausing worked | |
| Clean-up done: routine, connection and test token deleted, test instance stopped | |
| The light is back in its first state | |
| Stopped at step | |

## What only the owner can do

One list of everything that no agent and no test can do for you: spending, signing, accounts, real devices, measuring and publishing. Nothing here is needed to try Pebbo on a PC. An agent may prepare each step, but it does not buy, sign up, sign, order or publish.

**Who:** the *owner* runs a Pebbo at home. The *maintainer* publishes the project for everyone, see the [glossary](../GLOSSARY.md#people). For your own Pebbo you can skip the maintainer's steps.

### Payments

| Step | Who | Details |
| --- | --- | --- |
| Parts for the body. **Not yet: the [power and wiring](../hardware/README.md#power-and-wiring) are not settled** | Owner | [Shopping list](../hardware/README.md) |
| Printing the case. **Not yet: the supplied files have errors** | Owner | [Print list](../hardware/print-list.md) |
| An always-on box | Owner | Decided together at the gate of the [roadmap](roadmap.md) |
| A small server with a name for the relay, if the app should work away from home | Owner | [Running a relay](relay.md#running-a-relay) |
| Fees for the Apple developer account and, if wanted, Google Play | Maintainer | [Release checklist](store.md). For your own iPhone a free Apple ID is enough, for 7 days at a time |
| What an outside provider costs. Set a limit there first | Each person | [Check this before you turn it on](providers.md#check-this-before-you-turn-it-on) |

### Accounts and secrets

| Step | Who | Details |
| --- | --- | --- |
| Access token for Pebbo in Home Assistant | Owner | [Create an access token](smart-home.md#3-create-an-access-token) |
| Password of the backup, kept outside the computer | Owner | [Encrypted backups](backup.md) |
| Own key with an outside provider | Each person | [Outside providers](providers.md) |
| Apple developer account, and Google Play and Codemagic if wanted | Maintainer | [Release checklist](store.md) |

### Signing

| Step | Who | Details |
| --- | --- | --- |
| Signing key for your own Android build | Whoever builds | [Android](store.md#android) |
| Team and signature for your own iPhone build, on a Mac | Whoever builds | [On your own iPhone](phone.md#on-your-own-iphone) |
| Certificates and keys of the published apps, made and kept | Maintainer | [Release checklist](store.md) |

### Hardware and real devices

| Step | Who | Details |
| --- | --- | --- |
| Conversation, phone and one lamp | Owner | The [three cards](#three-short-checks) above |
| Every screen of the app on one iPhone and one Android phone | Maintainer | [Checks on a device](phone.md#checks-on-a-device) |
| The body: display, mute button, lights, sound, Wi-Fi | Owner | [Still to check on a real body](devices.md#still-to-check-on-a-real-body) |
| The control centre with a real screen reader | Owner or maintainer | [Running Pebbo](running.md#what-to-expect) |

### Measurements

| Step | Who | Details |
| --- | --- | --- |
| Time to the first word on an otherwise idle PC, three rounds | Owner, or an agent with the owner's yes | [How to measure](running.md#measuring-the-time-to-the-first-word) |
| Recognition of real voices, with noise and distance | Owner | Starts with [card 1](#card-1-conversation-and-memory-on-the-pc) |
| Sizes of the bought parts | Owner | [Measurements still open](../hardware/print-list.md#measurements-still-open) |
| Power supply and wiring of the lights, designed and measured by someone qualified | Owner | [Power and wiring](../hardware/README.md#power-and-wiring) |
| A network monitor beside a running Pebbo | Owner | Compare with [every outside connection](running.md#every-outside-connection) |

### Publishing

All of it is the maintainer's decision. None of it has been done.

- [ ] A tagged release with [release notes](release-notes.md), once the [acceptance overview](acceptance.md) allows it
- [ ] Name, identifier, icon and listing of the apps, and their release: [release checklist](store.md#only-the-owner)
- [ ] A privacy policy and a support page
- [ ] Handing out finished firmware. Some licences are still open: [third-party software](third-party.md#software-for-the-body-and-the-case)

## Not verified yet

The steps and labels were compared with the source code and its existing tests. Nobody has carried out these cards on real equipment for this page. In particular, these points are open:

- **Duration:** 15 minutes is the plan, not a measured time. The same goes for how fast Pebbo answers.
- **Voices:** tests with synthetic or simulated voices do not show how Pebbo recognises real people.
- **Memory:** a small language model decides whether a new fact replaces an old one. It can miss that. Summaries of earlier conversations keep the old value even when the change worked, and Pebbo may still read them. Card 1 looks for a wrong answer and for a leftover entry separately.
- **Phone:** the app's native screens have not been confirmed on a real phone, see [checks on a device](phone.md#checks-on-a-device).
- **Clean-up:** the parts exist in the program, but nobody has gone through the clean-up of a stopped card on real equipment yet.
- **Smart home:** the automated tests use a simulated home. A real Home Assistant with a real light is still to be confirmed, and how reliably a local model understands routines is not measured.

If a card finds a problem, report the card, the step and the version of Pebbo, without any of the data named under [result sheets](#result-sheets).
