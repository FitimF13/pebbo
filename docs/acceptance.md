# Acceptance overview

What was shown for each phase of the [roadmap](roadmap.md), with what, and what is still missing. State: 2026-12-26.

**Pebbo stays an alpha.** Apart from the foundation, no phase has passed all of its acceptance checks. A test with a stand-in shows that Pebbo's own part behaves as intended. It does not show that a real voice, phone, lamp or server works with it.

| Word | Meaning |
| --- | --- |
| **Shown** | An automated test in this repository checks it, or the named measurement was made |
| **Stand-ins** | Shown, but with a made-up counterpart: a scripted model, synthetic voices, a simulated home, body or phone |
| **In review** | Being checked or reworked now. Do not rely on it yet |
| **Open** | Not built, not measured or not tried |
| **Real** | Needs a real device, voice, account or server. The steps are in the [owner's list](owner-checks.md#what-only-the-owner-can-do) |

## Repeating the checks

Prepare the checkout as described in [development](development.md#setup). The tests work without the internet and refuse to reach it.

| What | Command |
| --- | --- |
| Everything, as before every merge | `pnpm check` in the repository root |
| One test file named below | `uv run pytest tests/<file>` in `core/` |
| App and control centre | `pnpm --filter @pebbo/mobile test`, `pnpm --filter @pebbo/web test` |

File names without a folder are in `core/tests/`. The tests run in continuous integration on Linux for every change, with these exceptions, which are skipped there: the [body simulator](development.md#body-simulator) (needs `PEBBO_BODY_SIMULATOR`), the browser test of the home stack (needs `PEBBO_TEST_BROWSER`), `test_relay_app.py` (needs the installed phone app beside the core), and the few tests that only make sense on Windows.

## Phase 0: Foundation

| Check | State | Evidence |
| --- | --- | --- |
| Type checks and tests run in continuous integration | Shown | `.github/workflows/ci.yml`, two jobs |
| A test that opens an outside connection fails | Shown | `test_network_guard.py`, `test_netguard.py` |

## Phase 1: Talk

| Check | State | Evidence and limits |
| --- | --- | --- |
| "Hey Pebbo" wakes it | Stand-ins | `test_voice_logic.py`. Measured with six synthetic voices: 33 of 36 calls recognised on the PC, 31 of 36 with a body's compressed sound, none of 30 other sentences taken for a call ([decisions 52 and 59](decisions.md)). No noise, distance or real voices, and no script in the repository repeats it |
| "Mhm" does not stop Pebbo, "Stopp" does | Stand-ins | `test_conversation_flow.py`, `test_floor.py`, `test_words_after_a_stop.py` |
| Median under 1.5 s to the first word | **Not reached** | 2.21 s in one short series, see [measured on the reference PC](running.md#measured-on-the-reference-pc). The current state is not measured |
| Ten-minute conversation without a click | Open, real | [Card 1](owner-checks.md#card-1-conversation-and-memory-on-the-pc) is a shorter first step |
| No connection leaves the PC | Stand-ins | The guard of the core: `test_netguard.py`, `test_home_requests.py`. It covers the core only, see [other programs](running.md#other-programs). A recording with a network monitor is open |

## Phase 2: Remember

| Check | State | Evidence and limits |
| --- | --- | --- |
| Two voices are told apart | Stand-ins | `test_store_and_people.py`, `test_turn_speakers.py`, `test_turns_on_stage.py`. How well it works with your household is a real check |
| A fact survives a restart | Shown | `test_fact_corrections.py` closes and opens the database. Facts per person: `test_store_and_people.py` |
| A guest gets no personal answers | Stand-ins | `test_private_speech.py`, `test_turns_on_stage.py`. Nor whether Pebbo knows a name: `test_same_answer.py` |
| A voice is stored only with consent | Stand-ins | `test_voice_consent.py`, `test_voice_claims.py` |
| "In two minutes" is said on time | Stand-ins | `test_reminder_time.py`, `test_delivery.py`, with a clock the test moves |
| Lists, tasks and plans of one person | Stand-ins | `test_lists.py`, also in English and from the phone. How often a real model picks the right entry was not measured. The control centre does not show lists |
| Backup and restore | Shown | `test_backup.py`, `test_restore.py`, with made-up instances. An update with one command does not exist |

## Phase 3: Act

| Check | State | Evidence and limits |
| --- | --- | --- |
| Connecting an existing Home Assistant | Stand-ins | Only over HTTPS once a token is stored, with the name checked on every connection: `test_mcp.py`, `test_assist_address.py`, `test_https_integrations.py`, `test_encrypted_only.py`, `test_reconnect.py`. During an outage the language model is told about it, except in the first seconds after a start. Whether a real model then says so was not tried. Never tried with a real one |
| Installing Home Assistant and Music Assistant | Open | Prepared as the [home stack](home-stack.md), not available. `test_homestack.py` uses made-up containers |
| A taught routine runs in a simulated home | Stand-ins | `test_routines.py`, `test_routine_chat.py`. How reliably the local model understands routines is not measured. Device changes do not start routines yet |
| Music starts on the chosen player | Stand-ins | `test_players.py`, with simulated players. No default player per person, no quieter music while someone speaks |
| Today's appointments are in a briefing | Stand-ins | `test_calendar_briefing.py`, `test_calendar_times.py`. Other calendars only read through an ICS address; no real one was tried |
| Sensitive actions wait for one approval | Stand-ins | `test_approvals.py`, `test_last_check.py`, `test_held_steps.py` |

## Phase 4: Reach

| Check | State | Evidence and limits |
| --- | --- | --- |
| Pairing, chat, reminders, approvals and routines in the app | Stand-ins | `test_phones.py`, `test_phone_invitations.py`, `test_app_contracts.py`, and `apps/mobile/src/App*.test.tsx`. The same message sent again takes effect once, known by its identifier: `test_send_again.py`. The native screens were never built or seen on a device |
| Reminder to the phone when away, spoken when near | Partly, stand-ins | `test_delivery.py`, `test_presence_lifetime.py`. The phone shows it only while the app is open |
| Push to a closed app | Open | Only the rules of the [push gateway](push-gateway.md) exist: `test_pushgateway.py` |
| The app away from home | Stand-ins | Real core, relay and app code on one computer: `test_relay_app.py`, `test_relay_session.py`, `test_relay_tls.py`. No server, no phone |
| Adding and removing a computer for the model | Stand-ins | `test_model_router.py`, `test_stored_addresses.py`. A worker with its own pairing does not exist |
| Outside providers stay off without consent | Stand-ins | `test_providers.py`, `test_provider_privacy.py`, `test_provider_safety.py`. No real provider was tried |

## Phase 5: Two Pebbos

| Check | State | Evidence and limits |
| --- | --- | --- |
| Approved handoffs arrive once, rejected ones do not | Stand-ins | `test_instances.py`, `test_private_handoffs.py`, with two made-up instances on one computer |
| End of the day, tasks on the PC | Open | [Issue 69](https://github.com/FitimF13/pebbo/issues/69) |

## Phase 6: Always-on box

Open. The fallback to another computer is shown with stand-ins (`test_model_router.py`). No box was bought, and speech recognition and the small model were not measured on one.

## Phase 7: Body

| Check | State | Evidence and limits |
| --- | --- | --- |
| Pairing, removal and conversation of a body | Stand-ins | `test_devices.py`, `test_body_sessions.py` |
| Firmware | Stand-ins | It was built from pinned sources on 2026-12-26 ([last checked build](devices.md#building-the-firmware)); `test_firmware_build.py` checks the rules for that. Its own code runs in a simulator: `test_firmware_simulator.py`. Never on a device, see [still to check](devices.md#still-to-check-on-a-real-body) |
| Case | **Not ready** | `test_case_print.py` and the [print list](../hardware/print-list.md) name the errors. Do not print or order it |

## Phase 8: Open source release

| Check | State | Evidence and limits |
| --- | --- | --- |
| Licences of parts, models and voices | Partly | [Third-party software](third-party.md). Some firmware parts are open, so no image is given away |
| Privacy and access review across the core | Stand-ins | [Security and privacy review](security-review.md): scope, evidence and the risks that remain |
| All phases on a freshly installed PC | **In review** | [Issue 76](https://github.com/FitimF13/pebbo/issues/76) |
| English | Stand-ins | `test_both_languages.py`, `test_english_sentences.py`, `test_english_scenes.py`. Never run with real models, see [speech language](running.md#speech-language) |
| Installable apps, store release | Open, real | [Release checklist](store.md) |

## Per part: outside hosts, licences and secrets

- **Outside hosts:** [every outside connection](running.md#every-outside-connection), with its default and who switches it on.
- **Licences:** [third-party software](third-party.md).
- **Secrets:** tokens of integrations, calendar addresses, provider keys, the relay key and the token of a second Pebbo are [stored encrypted](running.md#stored-credentials-and-their-key). Of phones and bodies only a hash is kept. The signing keys of the apps belong to whoever builds them and never into the repository.
