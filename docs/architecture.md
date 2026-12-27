# Architecture

Status: this page describes the core as it is built, and the target where something is not built yet. Such places say so. What is shown by tests and what still needs real devices is in the [acceptance overview](acceptance.md).

## Overview

A Pebbo instance consists of an always-on **core** at home, optional **compute workers**, one or more **bodies** (desk devices or the PC app), **phones**, and an optional **relay** on a VPS. A second instance (for example at the office) has its own core and talks to the first one only through approved handoffs.

```mermaid
flowchart LR
  subgraph Home["Home network"]
    Body["Pebbo body or PC app<br/>mic, speaker, face, LEDs"]
    Core["Core on the always-on box<br/>dialogue, memory, people,<br/>reminders, routines, settings"]
    Worker["Compute worker (optional)<br/>gaming PC: model, speech"]
    HA["Home Assistant<br/>+ Music Assistant"]
    Cal["Local calendar"]
  end
  Phone["Phone app"]
  Relay["Relay on the VPS<br/>remote access<br/>no plain-text data"]
  Office["Office instance<br/>own core and data"]
  Ext["Opt-in external services<br/>calendars, music accounts,<br/>model providers"]

  Body <--> Core
  Core <--> Worker
  Core <--> HA
  Core <--> Cal
  Phone <--> Relay <--> Core
  Phone <-. home Wi-Fi .-> Core
  Core <-. approved handoffs .-> Office
  Core -. only if enabled .-> Ext
```

## What runs where

| Component | Always-on box (about 150, N100 class) | Gaming PC worker (optional) | VPS relay (optional) | Body |
| --- | --- | --- | --- | --- |
| Microphone, speaker, wake word, face, LEDs | | Phase 1 test bench (PC app) | | Yes |
| Speech recognition and synthesis | Small models | Fast models on the GPU | | |
| Language model | Small fallback model | Main local model | | |
| Dialogue, memory, people, reminders, routines, settings | Yes, single source of truth | | | |
| Home Assistant, Music Assistant, local calendar | Yes | | | |
| Remote access | | | Encrypted only | |

This is the target. Today everything runs on one PC, and no always-on box or relay server has been set up. A second computer can already do the thinking through its own Ollama, see [compute devices](compute.md); speech runs in the core. The core has no container of its own yet, so moving it means installing it anew and [restoring a backup](backup.md).

## Core components

| Component | Responsibility |
| --- | --- |
| **Session gateway** | Connects bodies, the PC app and phones. Streams audio in both directions and carries face, LED and control events. The PC app also gets captions, only of turns Pebbo took up and of sentences it said (decision 123). The PC app uses WebRTC, bodies the xiaozhi WebSocket protocol with Opus (see [Pebbo bodies](devices.md)). A body's connection belongs to one pairing and ends with it (`pebbo.devices.sessions`, decision 150). |
| **Voice pipeline** | Wake word, voice activity, turn detection, speech recognition, speaker identification, speech synthesis, interruption and backchannel handling. |
| **Dialogue agent** | Builds the prompt from personality, person, memory and context, calls the model router, executes tools and returns text with an emotion tag. |
| **Model router** | Chooses the computer at home that thinks and falls back when one is offline (`pebbo.models_router`). In front of it sits the one switch for [outside providers](providers.md) (`pebbo.providers`): a question goes out only for a person who consented and asks for it in that sentence, or by itself if it is *hard* and they turned that on, and never if it looks *private*. |
| **Memory service** | Facts, preferences and conversation summaries per person, with origin and deletion. Lists, tasks and plans are kept beside them in one table (`pebbo.lists`, decision 182). They are in no prompt: `pebbo.tools.lists` reads them when asked, and `pebbo.lists_api` serves the phone. When a tool reads a list aloud, only that part of the reply is replaced in later prompts. Other confirmations stay in the conversation. |
| **People and permissions** | Profiles, roles, voice fingerprints, guest mode, approvals and the audit log. The approvals service (`pebbo.approvals`) is asked by the tool registry right before a tool runs and holds sensitive calls for a one-time approval, see [approvals](approvals.md). |
| **Scheduler** | Reminders, routine triggers, proactive behaviour, quiet hours and rate limits. The reminder scheduler (`pebbo.reminders`) and the routine scheduler (`pebbo.routines.engine`) start with the core. Short timers are no part of it: the conversation of a connected body keeps them in memory and says their end itself (`pebbo.timers`, decision 146). |
| **Presence service** | Combines voice, app and away-switch signals into "near Pebbo", "home", "away" or "unknown" per person, in memory and without history (`pebbo.delivery.whereabouts`, decision 108). Arrive and leave events for routines still follow the voice alone (`pebbo.presence`). |
| **Delivery router** | Decides between speaking and the person's phone outbox and escalates unacknowledged reminders (`pebbo.delivery`). See [delivering reminders](delivery.md). |
| **Routine engine** | Stores routines in Pebbo's own format, translates them to Home Assistant automations or runs them itself, logs each run. Today it runs them itself (`pebbo.routines`): taught through tools, confirmed by the person in the same conversation (`pebbo.routines.talk`), device states through the `StateSource` protocol. See [routines](routines.md). |
| **Calendar** | Pebbo's own appointments per person or household and read-only ICS subscriptions from hosts the owner allowed (`pebbo.calendars`), feeding the context and the morning briefing (`pebbo.briefing`). |
| **Integrations** | Home Assistant, Music Assistant, calendars and optional providers, each as a connector that declares its actions, inputs, permissions and outbound hosts. MCP servers (`pebbo.tools.mcp`) are configured in the control centre; credentials leave for them over HTTPS only, checked in one place right before each request (decision 198); their tools are registered in the tool registry with the server's permission, and Home Assistant's device states feed the per-turn context. See [smart home and music](smart-home.md). |
| **Pairing service** | Short-lived codes for phones, bodies and the second instance. Pairing compute workers is planned: today a compute device is only an address and a model. Revocation takes effect immediately. |
| **Setup and diagnostics** | `pebbo setup` prepares an instance and `pebbo doctor` checks it (`pebbo.setup`). Settings live in `settings.json` in the data directory (`pebbo.settings`), credentials only in the database, encrypted with the instance's key (`pebbo.vault`). `pebbo secrets` encrypts credentials from earlier versions and changes the key. A managed Home Assistant plugs in through the `HomeStack` protocol in `pebbo.setup.home`. |
| **Settings and app API** | Serves the phone app (`/api/app/`, see [phone app](phone.md)) and the settings pages. |

## Voice pipeline

```mermaid
flowchart LR
  Mic["Microphone<br/>+ echo cancellation"] --> VAD["Voice activity"]
  VAD --> STT["Speech recognition"]
  VAD --> SID["Speaker identification"]
  STT --> Wake["Pebbo's name in the text<br/>(only while asleep)"]
  Wake --> Turn["Turn detection"]
  Turn --> Agent["Dialogue agent"]
  SID --> Agent
  Agent --> TTS["Streaming speech synthesis"]
  TTS --> Speaker["Speaker + lip sync"]
  STT -. while speaking .-> Barge["Interruption vs. backchannel"]
  Barge -. stop .-> TTS
```

- The pipeline is built on Pipecat with local services: Silero VAD, a turn detection model, faster-whisper on the GPU, and a speech synthesis model for the language of the core, German unless the owner chooses English (decision 125). A speech model or voice is a name the library knows, a file or folder on this computer, or a repository the owner names by its full address. A network path or another address is refused by its text, before a file is looked for. A folder that is missing on this computer is refused once Pebbo has looked for it there, and no server is asked for it. A Whisper model written as `owner/name` is loaded only from a complete copy in the local model cache and is never downloaded under that name.
- **There is no separate wake word model.** While Pebbo sleeps, voice activity detection cuts out each stretch of speech, Whisper transcribes it on this computer, and Pebbo looks for its name in the text (`pebbo.voice.wake`, decisions 36 and 52). So talk near a sleeping Pebbo is transcribed locally. What does not wake it is not shown, stored or logged. A trained acoustic model such as openWakeWord stays a plan for the always-on box ([issue 78](https://github.com/FitimF13/pebbo/issues/78)).
- Speech recognition keeps running while Pebbo speaks. Short backchannels are ignored, stop words and real content interrupt. The same holds while an action or its confirmation is still to come; what was begun to be said and is not understood yet is kept in one place (`pebbo.voice.floor`), and nothing is sent to a device before it is.
- Each stage sits behind an interface, so a future full-duplex speech model can replace recognition, model and synthesis in one step.

## Data and separation

- **One SQLite database per instance** on the always-on box. Backups are encrypted. Feature modules such as routines and calendars keep their own tables in the same file (`Store.extension`).
- **Every record belongs to a person or to the household.** Queries are always scoped to the identified person, so personal data cannot leak into a guest or another person's answer.
- **The conversation context belongs to one person.** When another voice speaks during a conversation, the turns so far are summarised for the person who spoke them and removed from the language model's context (decision 98). A summary only quotes turns in which the person's own voice was recognised. The voices heard are tied to each turn, separately from the quick guess Pebbo answers with (decision 101). What Pebbo knows about a person and does for them also needs their voice in that turn, known when the turn is handled: every stretch of speech between two pauses must match them on its own, except for a short stretch at the start that was transcribed as nothing but "Hey Pebbo". That holds for all speech whose words may be in the turn, also if Pebbo spoke in between or the transcript came late (decision 160, [whose words count](voices.md)). The language model and the action agent get a list made for each turn instead of the shared context: a person's own turns and Pebbo's answers to them, or the turn alone when it is nobody's for sure. Such a turn is acted on as for a guest and appears in no later list (decision 151). Which sentences stop the use of quotes is decided in `pebbo.voice.forgetting`. It never chooses an action. The `forget` tool deletes a fact only if the sentence asks to forget it or says that it is no longer true, whatever the action agent chose ([forgetting and quotes](forgetting.md)). Tools go by the sentence they were chosen for, which `ToolContext` keeps from the start of the turn, never by the latest one. `pebbo.voice.sentences` keeps the last sentences in the order they were said, with the facts each one stored, so "Vergiss das" finds the fact stored before it, and Pebbo asks about that one (decisions 111 and 167).
- **A conversation lasts as long as the person and voice it belongs to.** When a person is removed, or their stored voice is deleted, what they said, their open question and running decisions are dropped at once and nothing of it is summarised. A new person never inherits it, even if it has the same number, which an earlier version gave away again (decisions 160 and 203).
- **Voice fingerprints** are numeric embeddings. Recordings are never stored.
- **A voice is used only under the consent that holds then.** `voice_consents` holds who agreed, when, how and to which text. The store checks it before it hands out a voice and in the transaction of every write (`pebbo.voice_consent`, decision 183). Two triggers end a consent when an earlier version, which knows only the switch in the profile, turns it. Resetting a voice, pausing or switching recognition off and removing a profile delete, in the same database step, every open request that could be confirmed for that person, so what is still open was made after it, also after a restart. The same step closes the waiting [approvals that voice caused](approvals.md#a-request-a-voice-caused) (decision 130). A confirmation is one step under the write lock of the database (`Store.confirm_voice_claim`, decision 129).
- **Credentials** that Pebbo must use again are encrypted in the database with a key that each instance keeps outside it, in `keys/` of its data directory (decision 109, `pebbo.vault`): access tokens of integrations, addresses of calendar subscriptions, each person's key for an outside provider, the key for a relay and the token for another instance. Tokens that are only checked are stored as hashes. Storing a credential, encrypting earlier ones and changing the key all happen under the write lock of the database, with the key file read under that lock. None of them is sent to the relay except its own key, with which the core signs in there. Without its key an instance keeps running, but uses and stores no credential and never makes a new key while a stored one depends on the old.
- **Backups need the database and the keyring together.** `pebbo backup` reads both into memory under the write lock of the database and writes them with the settings into one encrypted file; `pebbo.archive.read()` opens and checks such a file (decision 117), and `pebbo.setup.restore` builds a new data directory from it, without anyone's voice. The restored database carries a mark, and `Store` refuses to open it until the owner has reviewed and released it (decision 120, `pebbo.restored`, [encrypted backups](backup.md#restore-a-backup)). `pebbo.vault` is the interface for that: `export_keyring()` returns the checked keyring for an encrypted archive, `install_keyring()` writes it into a fresh data directory for this user only and never replaces a different one, and `inspect()` tells, without changing anything, whether every stored credential can be read before a restored instance goes live. `pebbo.setup.credentials.snapshot()` makes a consistent, checked copy of the database, which holds unencrypted whatever the database holds unencrypted and has the ending `.unfinished` until it is complete. A database whose last change was interrupted (`was_interrupted()`) must be opened for writing once before it can be read or copied, and it is only complete together with its journal. These functions accept relative paths.
- **The relay** stores nothing. It holds the frames it passes on, which it cannot read, and who is connected in memory only (see [relay](relay.md)).

## Security model

- **Pairing:** every phone, body and second instance pairs with a short-lived, single-use code and gets its own revocable credential. A phone is bound to one person, and the core stores only a hash of its token (see [phone app](phone.md#pairing-a-phone)). A phone paired with several Pebbos keeps a separate credential for each (decision 170). A phone's chat belongs to that pairing and ends with it, also while an answer is in the making (decision 151). Whether the pairing or the recognised person still stands is checked again directly before a tool runs, after the second look and the approvals check (decision 160). A body's connection ends with its pairing in the same way, a newer connection replaces an earlier one, and the same check covers both, so no tool starts any more for a connection that ended ([connections](devices.md#connections), decision 150).
- **Approvals:** device actions marked as risky, messages to other people, routines affecting others and every handoff between instances need an explicit approval in the app. For tool calls this is enforced where the call runs: the registry holds a sensitive call, and it runs once, when the intended approver says yes on a phone whose pairing is still valid or in the control centre and nothing it was bound to has changed ([approvals](approvals.md)). Device tools are judged by device only for the server the owner named as the home's Home Assistant. Messages and handoffs between instances do not use this service yet.
- **Handoffs** use the owner's local control centre and the separate [instance service](office.md) (decision 137). Each side keeps its own list of people eligible under a pairing. The sender claims the immutable draft in SQLite before network I/O. Only the matching delivery identifier with a positive receipt changes the outcome from unconfirmed to sent. The receiver verifies the token and stores a unique delivery identifier, a digest for comparing repeats and the result in the same transaction as the person's reminder. Replaying the same request returns the recorded outcome. Reusing the identifier with another pairing or payload is refused. No acknowledgement carries message text.
- **A model's choice is not consent:** before a tool of an integration runs in a conversation, an appointment or a reminder is cancelled, or a routine is saved, paused or deleted, a second, separate request to the model checks that the person wants exactly that now. If in doubt nothing happens. The registry enforces it for every tool with `consent` (`pebbo.tools.registry`). A tool that is `revocable`, for a reminder, a fact or forgetting one, reads only what was said since: a no stops it. In doubt nothing is forgotten, while a reminder or a fact is stored (decision 176).
- **Voice is not authentication:** voice identifies who is speaking for personalisation. Sensitive actions always need confirmation in the app. For routines this means: the owner's voice never approves one, and a spoken yes counts only if all of that sentence was recognised as the person's. Two people who speak without a pause between them cannot be told apart.
- **Least privilege for integrations:** each connector declares the actions it can perform and the hosts it may contact. The core enforces both.
- **Who may connect:** the control centre and the PC app answer only on this computer, and only to pages whose Host names this computer and whose Origin is that same host, so a web page on another site cannot drive them through the owner's browser (cross-site requests, DNS rebinding) or frame them. Bodies may connect from the home network and other instances from the home network or a private VPN; neither accepts requests from browser pages. The core judges a request by the address of its network connection only: it ignores forwarding headers and refuses requests that carry them. A proxy that adds none is not recognised and makes every request look local, so the core must not be put behind a reverse proxy (decision 106).
- **Errors:** validation errors do not repeat submitted values. An error attached to a log line is reduced to its type and code location, without its message or any variable (see `PEBBO_LOG_LEVEL` in [running Pebbo](running.md#settings)). The text of log lines is not changed, except for private reminders and what speech synthesis reports (see [delivering reminders](delivery.md#where-the-text-of-a-reminder-goes)), and a transcript appears only once Pebbo took it up as a turn (see [what the PC app is told](delivery.md#what-the-pc-app-is-told)), so an error that a library or a module writes into its message still appears in full, for example when the application fails to start.
- **Audit log:** approvals with the actions they allowed, routine runs, handoffs and questions to outside providers are logged per instance, the last ones without their content. There is no complete log of all outbound requests. A connection the network guard refuses is a warning in the log of the core.
- **Identity for encrypted connections:** an instance can have an identity of its own, by which a paired phone is to recognise it before it sends anything: a self-signed anchor certificate in `identity/` of the data directory, below which the core issues short-lived server certificates for standard TLS 1.3 (`pebbo.identity`, decision 143). It is in no backup, database or setting, and nothing creates or replaces it without a code that only the owner's request returns. Its key signs the offers of [relay](relay.md) sessions (decision 169), and the QR code for pairing contains its fingerprint. No TLS listener uses it yet, and the app uses it only over the relay: at home phones still connect as decision 82 describes.

## Network and outbound policy

- Bodies, workers and phones on the home network talk to the core directly. The core accepts the body endpoints (`/xiaozhi/`) and the phone app API (`/api/app/`) from private addresses, each with the device's own token. The control centre answers only on the computer the core runs on.
- Away from home, the phone reaches the core through the [relay](relay.md): both connect outwards to it, and it passes on frames that only the two can read (decisions 38 and 169). The home router needs no open ports. The relay is a program of its own (`pebbo.relay`), and the core's side (`pebbo.remote`) is off until the owner enters a relay and switches it on. Only the phone API can be reached this way. The app (`apps/mobile/src/relay`) uses it only after the person agreed, and only while no Pebbo answers at home (decision 171). No relay is deployed. A private network with Headscale stays the fallback.
- **Push notifications:** the core encrypts each notification for the receiving phone. Only the phone can decrypt it (on iOS in a notification service extension). Delivery uses the platform push services: Apple Push Notification service on iOS, and UnifiedPush (for example with ntfy, self-hostable) or Firebase Cloud Messaging on Android.
- **Push gateway for the App Store app:** Apple only accepts pushes for an app signed with the publisher's key, so self-hosted Pebbos cannot reach the published iOS app directly. The planned open-source gateway will forward encrypted notifications to Apple. It sees routing metadata, the device token and ciphertext. Grants, counters and hashed notification ids live only in memory. Self-hosters who build their own iOS app can use their own key instead. Its rules exist as a package separate from the core and are checked against stand-in providers only; nothing is deployed and no provider is contacted (see [push gateway](push-gateway.md)).
- **Outbound allowlist:** the Python process of the core refuses connections to public addresses by default. Each integration, calendar, provider or relay the owner allows adds only its own host, and the control centre shows that host at the entry it belongs to. There is no page with all hosts yet; [running Pebbo](running.md#every-outside-connection) lists them. Other programs, such as Ollama, a Home Assistant of the owner, the browser and the operating system, are outside this guard. Tests run with the network blocked.
- **Answers have an end:** what Pebbo reads from the language model, another instance or a download is limited in size and in total time, and the connection is closed at the limit (decision 207). Of the downloads this holds for the model for speaker recognition; the libraries of Whisper and of the voices follow their own rules. A service may still be silent as long as before, so a model that loads or thinks for minutes is no error.
- **Names:** the guard also refuses to look up a name nobody entered, before a resolver is asked (decision 201). `localhost`, this computer's own name, hosts that are allowed in public and the names of services at home that the owner entered can be looked up. A name at home opens no address: if it leads outside, the connection stays blocked. The guard sees what Python code asks through the `socket` module. It does not see native libraries with sockets or a resolver of their own, a library that sends its own DNS packets to a resolver in the home network (Pebbo uses none that way), other programs such as Ollama, Docker or the browser, and what runs before the guard is installed. When a browser hides its address in a WebRTC offer behind a random `.local` name, the WebRTC library asks for that name with a multicast in the home network, not through the resolver. Whether the look-up of this computer's own name stays on the computer is up to the system; Linux can ask the DNS server if the name is missing in `/etc/hosts`.
- **Outside providers** (`pebbo.providers`, decision 166, [guide](providers.md)) are off by default. The question goes over `https` to the one host the owner entered, whose addresses must all be public, with no redirect and no proxy. The guard lets that host through only while a question is on its way, except where a calendar, an integration or the relay needs the same host. Whether the consent still stands is checked again right before sending and before the answer is used. The choice of tools, memory, reminders, summaries and voices never take this way. They do not get what a provider answered either: `providers/foreign.py` cleans an answer and keeps it marked in the conversation.
- **Home stack (prepared, not available yet):** a Home Assistant and Music Assistant of Pebbo's own (`pebbo.homestack`, decision 107). `pebbo setup` cannot install them, and they were never started with the real images. By design they run in containers on an internal Docker network without a route or a resolver to the outside, and answer only on the loopback address of the computer. Pebbo starts them only on the Docker engine of the same computer. Their images are downloaded from `ghcr.io` and `pkg-containers.githubusercontent.com` when the owner installs the stack, and at no other time. This covers the containers. The browser that shows their web pages is outside it, so the gateway in front of them sends policies that keep those pages on this computer, and shows them only in the frames of a local page of its own (`http://127.0.0.1:8124`, decision 155). See [home stack](home-stack.md).

## Technology stack

| Area | Choice | Licence |
| --- | --- | --- |
| Core service | Python with [FastAPI](https://github.com/fastapi/fastapi) | MIT |
| Voice pipeline | [Pipecat](https://github.com/pipecat-ai/pipecat) | BSD-2 |
| Dialogue agent | Pipecat context with a per-turn personal context, an action agent that picks tools from a registry with permissions after every sentence (decision 50), and tools from MCP servers as further tool sources | MIT |
| Phone apps (iOS and Android) | React Native with Expo: the platforms' own tabs, headers and buttons, SF Symbols and haptics. Built from the repository; a cloud build through Codemagic is not set up. | MIT |
| PC app (face and voice) and web settings | TypeScript with React and Vite | MIT |
| Shared TypeScript packages | API contracts and client logic shared by the phone apps and the web app | |
| Face | A parametric face definition shared by the web renderer (SVG or canvas) and the device renderer (LVGL) | |
| Storage | SQLite per instance. Memory search compares texts in Python; sqlite-vec is not used | Public domain |
| Stored credentials | Fernet from [cryptography](https://github.com/pyca/cryptography), with a keyring per instance | Apache-2.0 or BSD-3-Clause |
| Packaging | The core runs from a checkout with uv. Docker Compose is prepared for the [home stack](home-stack.md) only. A container for the core and an installer for workers do not exist yet | |
| Quality | Type checks, tests without network access and continuous integration from the first commit | |

## Component map

What Pebbo reuses and what it builds itself.

| Purpose | Component | Status |
| --- | --- | --- |
| Smart home hub | [Home Assistant](https://github.com/home-assistant/core) (Apache-2.0), fully local, reached through its built-in MCP server | Decided, connected through MCP |
| Tools from MCP servers | Official [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) (MIT), Streamable HTTP client, one session per call | Decided |
| Music (Spotify, YouTube Music, speakers) | [Music Assistant](https://github.com/music-assistant/server) (Apache-2.0), through its Home Assistant integration and Home Assistant's media tools | Decided, current provider status *to verify* |
| Own calendar | Tables in Pebbo's own database (`pebbo.calendars`) | Built. Other programs cannot subscribe to it yet. [Radicale](https://github.com/Kozea/Radicale) (GPL-3.0, separate process) was the plan for that and is not used |
| Remote access | Pebbo's own [relay](relay.md) (decisions 38 and 169) | Built, tried on one computer, not deployed. [Headscale](https://github.com/juanfont/headscale) (BSD-3) with Tailscale stays the fallback |
| Turn taking, interruptions, streaming | Pipecat with Silero VAD and Smart Turn | Decided |
| Wake word "Hey Pebbo" | Pebbo's own search for its name in the Whisper transcript (decision 36) | Built. [openWakeWord](https://github.com/dscripka/openWakeWord) (Apache-2.0) is planned for the always-on box and not part of Pebbo today |
| Speech recognition | faster-whisper (MIT) | Decided, model size per device by benchmark |
| Speaker identification | CAM++ embeddings through [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) (Apache-2.0) on the CPU | Decided, see decision 44 |
| Speech synthesis, German by default | [Pocket TTS](https://github.com/kyutai-labs/pocket-tts) (MIT, CC BY 4.0 weights), on the CPU | Decided, see decisions 34 and 125. English can be chosen for the speech models; it has not been run with the real models yet |
| Model runtime | [Ollama](https://github.com/ollama/ollama) (MIT). Pebbo sends it only requests for the local model you chose. What Ollama itself contacts follows its own settings, see [other programs](running.md#other-programs) | Decided |
| Local model | Ministral 3 8B (Apache-2.0) through Ollama | Decided, see decision 33 |
| Always-on box | N100-class mini PC or Raspberry Pi 5 | Open, chosen by benchmark in phase 6 |
| Built by Pebbo | Dialogue agent, memory, people and voice onboarding, scheduler, presence, delivery router, routine engine, pairing, settings, phone app, face | |

### Optional subscription adapters

**Not built, and off (decision 166).** Whether any provider's terms allow this is not verified. What exists is an own address with an own key, see [outside providers](providers.md). The rest of this section is the plan from before.

Decision 24 planned to reach models through Pydantic AI. It is not a dependency of the core today, so the outside provider uses a small `https` client of its own. Subscriptions would be reached the way [T3 Code](https://github.com/pingdotgg/t3code) does it: Pebbo never handles subscription tokens itself, it drives the official client that the person installed and signed in to on their own machine.

- **Codex subscription:** an adapter drives the official Codex app server, signed in with the person's ChatGPT account through `codex login` or OpenAI's "Sign in with ChatGPT" plan sharing. *to verify* that the terms cover a personal assistant.
- **Claude subscription:** an adapter runs the official Claude Code CLI in headless mode (`claude -p` with streaming JSON output), signed in through `claude auth login`. Anthropic's terms restrict subscription sign-ins to Claude Code and Claude.ai and forbid them in other tools and the Agent SDK. Driving the Claude Code CLI itself is how T3 Code works, but whether it is acceptable for an assistant is not confirmed. *to verify* Otherwise Claude works through an Anthropic API key, which Pydantic AI supports directly.
- **Limits of this path:** each request starts or reuses a separate CLI process, which adds seconds of latency. Subscription adapters are therefore meant for hard questions and longer tasks, not for the realtime conversation, which stays on the local model. While waiting, Pebbo says it needs a moment to think.
- **Rules:** off by default, one sign-in per person on that person's machine (usually as a paired compute worker), never shared with other household members, and the settings link to the provider's current terms.
