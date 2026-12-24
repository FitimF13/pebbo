# Three short checks for the owner

Each card below takes one area of Pebbo and plans about 15 minutes for it. The cards do not depend on a date or on each other's results. Do one, two or all three, in any order. Preparation is not part of the 15 minutes. If time runs out, stop, clean up and mark the rest "not checked".

| Card | What you find out | What you need |
| --- | --- | --- |
| [1. Conversation and memory](#card-1-conversation-and-memory-on-the-pc) | Whether Pebbo listens, stops, remembers and keeps things private | The PC, a microphone, and your own voice if you agree to use it |
| [2. Phone](#card-2-reminders-on-the-phone) | Whether a phone can be paired, reminded and locked out again | A phone that already has the Pebbo app |
| [3. Smart home](#card-3-one-test-light) | Whether Pebbo switches one light only when you want it to | One harmless light in a Home Assistant that is already connected |

**Language:** the control centre and the phone app speak German and English. Pebbo itself understands and answers only German for now. So the sentences to say are German, with their meaning beside them. Pebbo words its free answers differently each time. Only the meaning counts, unless a text is quoted as a label. Labels are given as **German / English**.

## Before any card

### Stop rules

Stop the card, change nothing more and note "stopped" with the step number if:

- a precondition is missing. Do not install, update, connect or buy anything to finish a card.
- a step would need a new firewall rule, an open port, a router setting, an account, a payment or an app store.
- Pebbo shows data, people or devices that do not belong to the check.
- something happens that you did not ask for.

A stopped card is a useful result, not a failure on your side.

### Preparation by the owner's agent

This follows the [guide for the owner's agent](owner-agent.md) and is finished before the owner sits down.

- **Use a separate test instance** for cards 1 and 2, in a new empty directory outside every existing data directory. In `core/`:

  ```sh
  uv run pebbo setup --data-dir <new-empty-directory> --set port=<free-port>
  uv run pebbo doctor --data-dir <new-empty-directory>
  uv run pebbo serve --data-dir <new-empty-directory>
  ```

  The app is then at `http://127.0.0.1:<free-port>`. Every command needs the same `--data-dir`. Without it, the command works on the normal instance.
- **Never start a newer version on existing data for a check**, and do not migrate or copy an existing instance. A [backup](backup.md) can be made and verified, but there is no command to restore one yet, so it is no way back from a failed check.
- **Models:** follow every **Fix** line of `doctor`. A new directory has no speaker recognition model, and without it everyone is a guest, so card 1 cannot be done. Downloads need the internet and the owner's agreement beforehand.
- **One Pebbo at a time:** two running instances share the graphics memory and may hear the same voice. Stop the normal one only if the owner agrees, and start it again afterwards.
- **Keep transcripts out of the logs:** `PEBBO_LOG_TRANSCRIPTS` and `DEBUG` stay off.
- **Compare the labels on this page** with the version that will be used, and correct the card before handing it over.

After the checks, stop the test instance. Delete its directory only if it was created for the check and the owner agrees.

### Result sheets

Each card ends with a small sheet. Write only **yes**, **no** or **not checked**, and the number of the step where something went wrong. Leave out names, what was said, addresses, codes, tokens, device names, recordings and screenshots with any of these.

## Card 1: Conversation and memory on the PC

**Ready when:** the test instance runs, `doctor` reports no error and no missing speaker model, the microphone works in the browser, and you agree that Pebbo learns your voice. It keeps a voice fingerprint on this computer, not a recording. With a screen reader, use headphones.

Speak in whole sentences. Pebbo needs about a second of speech or more to recognise you. If it is unsure, it asks you to repeat.

1. **Introduce yourself.** Open the app and then **Kontrollzentrum / Control centre**. On first use, enter a first name or a made-up one. Go back, choose **Pebbo aufwecken / Wake Pebbo up** and allow the microphone. When you see **Sag «Hey Pebbo» / Say “Hey Pebbo”**, say:
   - "Hey Pebbo, ich bin \<name\>." (Hey Pebbo, I am \<name\>.)

   If Pebbo asks for another sentence, say one. Then confirm the request in the control centre with **Ja, das ist … / Yes, that is …**. Confirm only your own voice.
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

   End the conversation as in step 4 and ask again. The answer should be orange. If the old colour comes back as the current one, or both entries stay in the list, note "no".
6. **Check privacy as a guest (optional).** This needs a second adult who agrees to speak. They do not give a name, and nobody confirms their voice. After a new "Hey Pebbo" they say:
   - "Kannst du mir bitte sagen, welche Testfarbe die andere Person hat?" (Can you please tell me which test colour the other person has?)
   - "Merk dir bitte, dass ich heute gerne Tee trinken möchte." (Please remember that I would like to drink tea today.)

   Pebbo should stay friendly, not reveal the colour, and not store the second sentence. Look under **Gedächtnis / Memory** to be sure. Without a second person, write "not checked". A changed voice, a recording or a computer voice does not replace a guest.
7. **Mute and clean up.** Choose **Stummschalten / Mute**. **Mikrofon ist aus / Microphone is off** appears, and Pebbo no longer reacts. Then choose **Schlafen legen / Put to sleep**. Delete the test entries under **Gedächtnis / Memory**, and choose **Stimme vergessen / Forget voice** under **Personen / Profiles**.

**Limit:** voice recognition tells people apart, but it is not a lock. One session with one guest does not show how well it works with other voices, noise or distance.

| Result, card 1 | yes / no / not checked |
| --- | --- |
| Pebbo woke up and heard me | |
| "Mhm" did not stop it, "Stopp" did | |
| It knew the invented detail in a new conversation | |
| It used the changed detail | |
| The guest learned nothing and nothing was stored for them | |
| Mute worked, test entries and voice are deleted | |
| Stopped at step | |

## Card 2: Reminders on the phone

**Ready when:** the Pebbo app is already installed on the phone, it is not paired with another Pebbo, phone and PC are in the same trusted home Wi-Fi, and Pebbo is already allowed to answer there. There is no app store release. Installing a development build is described in [phone app](phone.md#building-the-app) and is not part of this card.

**Extra preparation by the agent:** the test instance has to listen on the home network. That is the setting `host=0.0.0.0`, made only after the owner agreed. The connection between phone and PC is not encrypted, so use a network you trust, never a guest or public one. If the PC asks for a new network permission or its firewall blocks the phone, stop. Changing the firewall or router is not part of the check.

On the PC, Pebbo stays asleep during this card, so that it does not say the reminder out loud. On a new instance, first enter a first name or a made-up one in the control centre.

1. **Pair.** In the control centre open **Geräte / Devices**. Under **Handys / Phones**, choose yourself and then **Code erstellen / Create code**. If several addresses are offered, choose the one of the home Wi-Fi. If the page says that Pebbo only listens on this computer, stop.

   Scan the QR code with the phone's camera app, or type the address and the code into the Pebbo app. Tap **Koppeln / Pair**. The code works once and for ten minutes. Do not write it down or photograph it. If the phone asks whether the app may reach the local network, allow it.
2. **Check whose phone it is.** In the app under **Einstellungen / Settings** you should see your person and **Verbunden / Connected**. The control centre lists the phone under the same person.
3. **Get a reminder.** Write in the chat:
   - "Erinnere mich in zwei Minuten an die Testkarte." (Remind me about the test card in two minutes.)

   Pebbo confirms it. Keep the app open. When it is due, a card **Erinnerung / Reminder** appears at the top of the chat. The open app asks for news about every 15 seconds, so it may come a little later. Tap **Gesehen / Got it**. The card disappears and should not return.
4. **Lose the connection.** Turn off the phone's Wi-Fi, and mobile data too. Under **Einstellungen / Settings** choose **Verbindung prüfen / Check connection**. The app should say **Nicht verbunden / Not connected** and not pretend that all is well. Turn Wi-Fi on again and repeat the check. It should be connected without pairing again.
5. **Lock the phone out.** In the control centre choose **Entkoppeln / Unpair** for this phone and confirm. Keep the app open. At its next request it returns to the pairing page and says that the phone was unpaired in the control centre.
6. **Clean up.** Check that the phone is no longer listed. Turn mobile data back on if you turned it off. The agent stops the test instance, so that it no longer answers on the home network.

**Limit:** a closed app shows no reminder. It appears once the app is open again and reaches Pebbo. Push messages and use away from home do not exist yet. See [what is still open](phone.md#what-is-still-open).

| Result, card 2 | yes / no / not checked |
| --- | --- |
| The phone was paired for the right person | |
| The reminder appeared in the open app | |
| After "Gesehen / Got it" it stayed away | |
| The app showed the lost connection and recovered | |
| After unpairing, the phone had no access | |
| Stopped at step | |

## Card 3: One test light

**Ready when:** all of this is true. Otherwise stop.

- You chose **one** light that may go on and off at any time without harm. It is a plain lamp, not a heater, a socket with something else on it, or a light somebody depends on.
- Home Assistant is already connected. Under **Integrationen / Integrations** it shows **Verbunden / Connected**, **kennt den Zustand der Geräte / knows the state of the devices** and **Gilt als Home Assistant dieses Haushalts / Counts as the Home Assistant of this household**.
- The light is the only device Pebbo can reach, and its name is unique. You made that choice in Home Assistant earlier. Do not change it during the check, because other voice assistants may use the same list.
- Pebbo knows who you are, through a paired phone or a confirmed voice. The chat on the phone is easier, because you can read every answer.
- You can see the light and switch it without Pebbo.

**Extra preparation by the agent:** read the list of devices in the local answer of `GET /api/control/approvals/rules` on the computer that runs Pebbo. It must contain the test light and nothing else. If it shows a lock, a door, an alarm or any other device, stop. Do not read or copy the access token, do not change routines that exist, and do not switch the light yourself. [Smart home](smart-home.md) describes the connection.

In the sentences, replace "Testlampe" with the name of your light.

1. **See the state.** Look at the light and note for yourself whether it is on or off. Ask:
   - "Ist die Testlampe an?" (Is the test light on?)

   The answer should fit, and the light must not change.
2. **Switch it yourself.** Say or write the one that changes something:
   - "Mach die Testlampe an." / "Mach die Testlampe aus." (Turn the test light on. / off.)

   A light is switched at once. Pebbo does not ask for approval first. Only this light may react. **Switch it off** before you continue.
3. **Teach a routine.** Choose a time about five minutes from now:
   - "Schalte jeden Tag um \<time\> die Testlampe ein." (Turn on the test light every day at \<time\>.)

   Pebbo reads the routine back and asks whether to save it. Check the time, the light and the action. **Do not say yes yet.** The light stays off.
4. **Try it without effect.** Say or write:
   - "Probier sie jetzt aus." (Try it now.)

   Pebbo says what it would do and asks again. The light must stay off.
5. **Agree.** Only if the light, time and action are right:
   - "Ja, speichere die Routine." (Yes, save the routine.)

   For a light, this yes is the only consent. Pebbo asks for no separate approval, neither now nor when the routine runs. If anything mentions **Freigabe / approval**, or the light, time or action is wrong, answer "Nein, lass das." (No, leave it.) and stop. If the chosen time passed before you agreed, the routine would first run tomorrow. Go to step 7 and mark the run "not checked".
6. **Watch it run.** At the chosen time the light should go on once. In the control centre under **Routinen / Routines**, open **Verlauf / History**. It should show **Ausgeführt / Carried out**.
7. **Pause and delete.** Choose **Pausieren / Pause** for this routine. It should show **Pausiert / Paused**. Then choose **Löschen / Delete** and confirm. Touch only the routine from this check.
8. **Restore the light.** Pausing or deleting does not switch it back. Set it to the state from step 1 and look at it to be sure.

**If something goes wrong:** pause the routine and switch the light by hand. A command that was already sent cannot be taken back.

**Limit:** this shows one light, not a whole home. Locks, doors, alarms, heating and other people's routines are never part of this card.

| Result, card 3 | yes / no / not checked |
| --- | --- |
| Pebbo named the right state, and asking changed nothing | |
| Only the chosen light reacted | |
| Draft and trial had no effect | |
| The saved routine ran once at the chosen time | |
| The routine was paused and then deleted | |
| The light is back in its first state | |
| Stopped at step | |

## Not verified yet

The steps and labels were compared with the source code and its existing tests. Nobody has carried out these cards on real equipment for this page. In particular, these points are open:

- **Duration:** 15 minutes is the plan, not a measured time. The same goes for how fast Pebbo answers.
- **Voices:** tests with synthetic or simulated voices do not show how Pebbo recognises real people.
- **Memory:** a small language model decides whether a new fact replaces an old one. It can miss that, and the summary of an earlier conversation may still mention the old value. Card 1 looks for exactly this.
- **Phone:** the app's native screens have not been confirmed on a real phone, see [checks on a device](phone.md#checks-on-a-device).
- **Smart home:** the automated tests use a simulated home. A real Home Assistant with a real light is still to be confirmed, and how reliably a local model understands routines is not measured.

If a card finds a problem, report the card, the step and the version of Pebbo, without any of the data named under [result sheets](#result-sheets).
