# Pebbo

A whimsical desk AI assistant: a small, expressive robot that talks, remembers and helps at home and in the office. Local first, self-hosted and open source.

![Pebbo concept](lieferung-fm/70b13974-37a8-4e82-83be-da007dccf95b.png)

## Status

**Alpha.** Pebbo is public early so that people and their agents can try it. It has not yet been tested on real hardware in everyday use, and anything may change until version 1 (see the [roadmap](docs/roadmap.md)).

Pebbo holds spoken conversations on a PC, in German or English, recognises household members by voice, remembers facts per person, speaks reminders and acts through tools it picks from the conversation. A second instance for the office and several compute devices are supported. Speech, memory and answers are worked out on your own computers. The firmware for its own body and the phone app exist, but neither has been checked on a real device yet. The [acceptance overview](docs/acceptance.md) says what was shown and how. See also [running Pebbo](docs/running.md), the [release notes](docs/release-notes.md) and the [roadmap](docs/roadmap.md).

## Highlights

- Hands-free conversation in German: "Hey Pebbo", speak, get an answer, interrupt naturally. English is built in but was not tested with real models yet.
- Memory, reminders, lists and routines per person, learned in plain language.
- Recognises household members by voice and treats unknown voices as guests.
- Smart home and music through a Home Assistant you already run, and Music Assistant inside it. Pebbo connects to them; it cannot install them yet.
- A home and an office Pebbo that exchange information only with approval.
- A phone app for chat, reminders and approvals, also away from home through a relay you run yourself.
- In daily use Pebbo contacts nothing outside the home unless the owner turns it on. Installing it and downloading the models needs the internet. [Every outside connection](docs/running.md#every-outside-connection) is listed.

## Documentation

| Document | Content |
| --- | --- |
| [Vision](docs/vision.md) | What Pebbo is, its personality and guiding principles |
| [Features](docs/features.md) | What each capability does and the rules it follows |
| [Architecture](docs/architecture.md) | Components, what runs where, data, security and network policy |
| [Whose words count](docs/voices.md) | Which voice evidence a request needs, and how long it is good for |
| [Decisions](docs/decisions.md) | What was decided and why |
| [Roadmap](docs/roadmap.md) | Phases and acceptance checks |
| [Acceptance overview](docs/acceptance.md) | Per phase: what was shown, with which test, and what still needs real devices or accounts |
| [Checks and steps for the owner](docs/owner-checks.md) | Three short checks, and one list of what only the owner can do |
| [Research](docs/research.md) | Evaluated components and projects, open checks |
| [Guide for the owner's agent](docs/owner-agent.md) | Setting up your own Pebbo step by step, with hardware selection |
| [Running Pebbo](docs/running.md) | Setup, start, settings and measured response times |
| [Phone app](docs/phone.md) | Pairing, using and building the app |
| [Routines, calendar and briefing](docs/routines.md) | Teaching routines, appointments and the morning overview |
| [Delivering reminders](docs/delivery.md) | When Pebbo says a reminder and when it goes to the phone |
| [Forgetting and quotes](docs/forgetting.md) | What is deleted or no longer used, and how to take a request back |
| [Smart home and music](docs/smart-home.md) | Connecting Home Assistant and Music Assistant through MCP |
| [Home stack](docs/home-stack.md) | In preparation, not available yet: a Home Assistant and Music Assistant of Pebbo's own |
| [Approvals](docs/approvals.md) | Which actions wait for a one-time approval, who gives it and what it is bound to |
| [Encrypted backups](docs/backup.md) | Making, checking and restoring a backup, what is in it and the file format |
| [Development](docs/development.md) | Repository layout, setup, checks, network guard and dependency safety |
| [Third-party models](docs/third-party.md) | Models and voices with their licences and attribution |
| [Pebbo bodies](docs/devices.md) | Pairing and running an ESP32-S3-BOX-3 body |
| [Hardware](hardware/README.md) | Shopping list, printed case, firmware and assembly |
| [Relay](docs/relay.md) | The protected way for a phone to its Pebbo from outside the home network, off by default, with a guide to run a relay |
| [Push gateway](docs/push-gateway.md) | The separate gateway for encrypted notifications, so far checked against stand-in providers only |
| [Office](docs/office.md) | A second instance with approved handoffs |
| [Compute devices](docs/compute.md) | Where the language model runs and the fallback |
| [Outside providers](docs/providers.md) | Optional, off by default: a question to a model on the internet when a person asks for it, what goes out and what to check first |
| [Store listing and release checklist](docs/store.md) | Texts, permissions, data use and open steps for the app stores |
| [Release notes](docs/release-notes.md) | What each release contains |

## Contributing

Read the [contribution guide](CONTRIBUTING.md), the [code of conduct](CODE_OF_CONDUCT.md) and the [security policy](SECURITY.md).

## Licence

Code is licensed under [Apache-2.0](LICENSE), hardware designs under [CERN-OHL-P v2](hardware/LICENSE) and documentation under [CC BY 4.0](docs/LICENSE).
