# Security and privacy review

What was checked before the first release, with which evidence, and which risks remain. The [security policy](../SECURITY.md) says how to report a problem.

## Scope

The review covers the state of `main` in December 2026 ([issue 41](https://github.com/FitimF13/pebbo/issues/41)). Two reviewers who had not written the code read it in two parts:

- **People, rights and effects:** every way into the core and who may use it, tools, approvals, routines, reminders, calendars, phones, bodies, the relay, a second Pebbo, and what a restored backup may still do.
- **Connections, storage and logs:** every connection the project's own code opens, downloads, encryption and certificates, the network guard, stored credentials, backups, logs and `pebbo doctor`.

After that, every correction and every later change was reviewed twice again, once against what was asked for and once against the rules of this repository.

**Not covered:** the inside of the operating system, of native libraries and of other programs such as Ollama or Home Assistant, real devices, real voices, a relay on a public server, and an attack by an independent security firm. Everything ran with made-up people and stand-ins on one computer.

## Result

No severe finding is open. These areas needed work, and each has tests that failed before:

| Area | What holds now | Evidence |
| --- | --- | --- |
| Entries with reused numbers | A number is never given out twice, so a late change reaches nothing else (decision 203) | `test_number_reused.py`, `test_late_requests.py` |
| Changes from an older page | A change of an integration names the address its page showed. If that is another one now, nothing is stored (decision 198) | `test_shown_address.py` |
| Credentials of integrations | They leave only over HTTPS with a checked certificate, never as a login before `@` or after a `?` or `#` in the address, and never to an address that was changed meanwhile (decision 198) | `test_https_integrations.py`, `test_address_keys.py`, `test_last_check.py` |
| Rights that end while something is stored | They are checked in the same step as storing (decision 206) | `test_ended_askers.py` |
| Messages sent again | The same message from the same phone, known by its identifier, takes effect at most once (decision 200). An older app sends none, so there a repeat counts as a new message | `test_send_again.py` |
| Answers without an end | What Pebbo reads from the language model, from a second Pebbo and when it downloads the model for speaker recognition has a largest size and a longest time (decision 207). The libraries of Whisper and of the voices download those by their own rules | `test_bounded_answers.py` |
| Names nobody entered | The guard refuses them before anybody is asked (decision 201) | `test_name_lookups.py`, `test_netguard.py` |
| What a guest can learn | An unknown voice gets the same answer whoever it claims to be (decision 183) | `test_same_answer.py` |
| Voice recognition | Off until the person agrees. A withdrawal counts at once, also after a restart and a restored backup (decision 183) | `test_voice_consent.py`, `test_restore.py` |
| The end of the program | From the signal on nothing planned and no tool begins. A call already on its way acts once (decision 205) | `test_access.py`, `test_delivery.py`, `test_held_steps.py`, `test_reconnect.py` |

All automated tests run with the [network guard](architecture.md#network-and-outbound-policy) active.

## Risks that remain

| Risk | What Pebbo does | What you can do |
| --- | --- | --- |
| The control centre has no sign-in. Whoever sits at this computer or runs a program on it acts as the owner | It answers only on this computer and only to its own pages | Lock the screen, and use an account of your own |
| A voice is a hint and no proof. A recording or a very similar voice can deceive it | Sensitive actions need an approval on a paired phone or in the control centre | Expose locks and doors only if you need them |
| Whoever holds an unlocked paired phone can do what its person can | Unpairing counts at once | Lock the phone, and unpair a lost one |
| On the home network, phones, bodies and a second Pebbo are reached without encryption. A foreign device at that address receives what is sent there, also the token. In a foreign Wi-Fi too, the app may send the token to the stored address | What goes over the relay is encrypted from the phone to Pebbo | Give guests a network of their own. If something looks wrong, first unpair the phone in the control centre, which ends its token, then pair it again in a network you trust. See [network access](phone.md#network-access) |
| Only single credentials in the database are encrypted. Memories, summaries, reminders and voice fingerprints are not | A backup is encrypted as a whole | Encrypt the disk of the computer |
| A key inside the path of an address cannot be told from a name | The guide says so, and nothing else in an address may hold a key | Use such an address for Pebbo alone and [revoke it](smart-home.md#a-key-belongs-in-the-token-field-not-in-the-address) when in doubt |
| A calendar can answer very slowly without an end, and an integration can send a very long answer | Calendars have a largest size and a longest silence, integrations a longest time | Connect only services you trust |
| What was already sent to a device or service cannot be taken back | If the answer is missing, Pebbo says that the result is unknown and does not send it again | Look at the device before you repeat something |
| A body can play the last moment of sound it already has | Pebbo sends nothing more after a stop | - |
| Libraries and other programs can contact somebody on their own | Pebbo switches off the telemetry it knows of. [Other programs](running.md#other-programs) names what it cannot see | Check the settings of Ollama, Home Assistant and Windows |

## Still to be shown

Only real devices and a real home can answer these: pairing and losing the connection in a real Wi-Fi, how much sound comes out after a stop, how well voices are told apart in a room, a phone that changes between home and the relay, and whether a real lock or door is in the state Pebbo reports. The [acceptance overview](acceptance.md) keeps the state of each.
