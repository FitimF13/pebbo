# Outside providers

Pebbo thinks at home. This page is about the one exception you can allow: a question about the world may go to a language model of a provider on the internet, when you ask for it ("Frag draussen, warum der Himmel blau ist"). Everything about this is off until you turn it on.

If you do nothing, nothing changes: without a provider, a switch that is on and a person's consent, Pebbo sends no request and contacts no new host.

## What it takes

All three, in the control centre under **Rechner** (Computers), **Anbieter ausserhalb** (Outside providers):

1. **A provider you added:** a name, its `https://` address and the model. A new provider is off.
2. **The switch "Erlaubt"** (Allowed) for this provider.
3. **The consent of each person** who wants to use it, with their own key from the provider. First they look at a preview of exactly what would be sent. Pebbo refuses a consent without that preview, or if the provider was changed since.

Children cannot consent, and guests or a voice Pebbo is not sure about never reach a provider.

The consent has a second switch, **Schwere Fragen auch von selbst** (Hard questions also by itself). It is off. See [when a question goes out](#when-a-question-goes-out).

**Limit:** the control centre has no sign-in. Pebbo cannot check who sits in front of it, so only the person themselves should consent, with their own key.

## Check this before you turn it on

Pebbo has checked **no** provider. It makes no statement about anyone's terms, prices or data protection. Find out yourself, from the provider's own current pages:

- **Terms:** may you use a key this way, in a private assistant at home? What age does the provider require?
- **Costs:** what does a question cost, and can you set a spending limit on the provider's side? Do that first. Pebbo's own limit counts questions, not money.
- **Your questions:** are they stored, for how long, and are they used for training? Can you object?
- **Place:** in which country are they processed, and does that fit you?
- **The key:** create one key per person, only for Pebbo, so it can be withdrawn on its own.

## What goes out

Only this one question, a fixed instruction to answer briefly, the name of the model and the largest length of an answer. The preview shows this content character by character. The person's key goes along in the header of the request.

**Never:** the conversation before it, names of the household, memories, reminders, appointments, device states, recordings or voices. The provider does see the internet address of your connection and when you ask, like every site you visit.

## When a question goes out

**Only when you ask for it, in the same sentence.** The sentence begins with one of these, after "Hey Pebbo" if you like, and a question follows:

| German | English |
| --- | --- |
| "Frag draussen, warum der Himmel blau ist" | "Ask outside why the sky is blue" |
| "Kannst du draussen fragen, warum …" (also "könntest") | "Can you ask outside why …" (also "could") |

"Bitte", "mal", "doch", "nach" and "please" may be in it: "Frag bitte mal draussen nach, warum …". Nothing else counts as asking. The question has to begin like one ("warum", "wie", "wer", "ob", "erklär", "why", "how", "who", "whether", "explain" and so on), so "Frag draussen den Nachbarn" is no request. The words you ask with are not sent. The provider gets only "Warum der Himmel blau ist?".

**One sentence.** If another sentence follows the question, or stands before it, everything stays at home, also if you pasted the text. A semicolon and a new line begin another sentence too. Only "Danke", "Bitte" and "Hey Pebbo" may stand beside the question, and they are not sent. The full stop in a number such as "3.5", in "im 5. Jahrhundert" (also "Jahrtausend" and "Weltkrieg") and in a few abbreviations ("z. B.", "d. h.", "bzw.", "ca.", "vgl.", "vs.", "Dr.", "Prof.", "Nr.", "e. g.", "i. e.") ends no sentence. Any other one does, so the question stays if in doubt. Without a full stop, for example because speech recognition left it out, Pebbo cannot tell two sentences apart.

**Hard questions also by themselves**, if you turn on the second switch of your consent. Then a question that asks for a reason, an explanation or a comparison goes out without being asked to. **Pebbo does not recognise everything private.** Word lists cannot, so with this switch a private question can go out without you noticing. Turning it on or off counts at once, also for a question under way.

If you asked for a provider and the question stays, the model at home answers and Pebbo adds one short sentence: "Diese Frage habe ich zu Hause behalten." It says so only to a person whose consent holds, and only if the request stands at the beginning ("Ich habe eine Frage. Frag draussen, warum …" is no request). For anyone else the model at home just answers.

## Which questions stay at home

Whichever way you choose, Pebbo checks each question with fixed word lists, not with a model. If in doubt, the question stays at home:

| Question | What happens |
| --- | --- |
| Contains a street address, an e-mail or web address, a day with its month ("1. August", "am ersten August", "May 3", "am 3.5.") or a number from four digits, also in groups ("079 555 01 23", "12'500", "12,500") or said digit by digit, such as a phone number, a code or a year | Stays at home |
| Is more than one sentence | Stays at home as a whole |
| Asks Pebbo to do something as well ("… Schalte bitte das Licht aus.") | Stays at home as a whole |
| Is about the person or someone they know ("ich", "mein", "sie", "gestern") | Stays at home |
| Touches health, money, law, love, work, passwords, family, or things and rooms in the home, also inside a longer word ("Brustkrebs", "Schwiegermutter") | Stays at home |
| Contains a name Pebbo knows, also when it was slightly misheard, or something written like a name ("Peter Meier", "Frau Beispiel") | Stays at home |
| Shares a telling word with something Pebbo has stored: a memory, an entry of a list, a reminder, an appointment, a routine, a handoff, or the name of a computer, a phone, an integration or a Pebbo body | Stays at home |
| Shares a telling word with any device or room of the home, whoever may see it | Stays at home |
| Pebbo has no current list of the devices, because an integration that is switched on does not answer, answers with something else than a list, or can switch devices but does not list them | Every question stays at home |
| Longer than 500 characters | Stays at home |
| Is no question of the kind that can follow "Frag draussen" ("Ist die Erde rund?", "Nenne drei Planeten") | Does not go when you ask for it |
| Everyday questions and everything that does not ask for a reason, an explanation or a comparison ("Wer hat Hamlet geschrieben?") | Only when you ask for it |
| "Warum ist der Himmel am Tag blau und am Abend rot?" | When you ask for it, or by itself with the second switch |

The preview uses the same check and shows both: what happens when you ask for a provider, and what happens by itself.

Actions, memory, reminders, timers, routines, voices and everything with devices in the home are always decided on your own computer, also when the answer to a sentence comes from a provider.

**Limits:**

- A word list does not understand a question. It cannot know the first name of someone who is not in Pebbo, a full name that speech recognition wrote in small letters, or a private matter in ordinary words. It also keeps many harmless questions at home, for example about famous people and places, because their names look like any other.
- Pebbo knows the devices an integration tells it about. Home Assistant only lists what is released for Assist. An integration that is connected and has no list of devices is taken to have none, unless you named it as the Home Assistant of the home or it offers one of Home Assistant's actions for devices (`HassTurnOn`, `HassTurnOff`, `HassSetPosition`, `HassLightSet`). Then every question stays at home.
- A day with its month is only known in common forms such as those in the table. "Der erste August" and "the third of May" are not recognised.
- Whoever wants to be sure does not consent.

## What Pebbo does with the answer

A provider knows nothing about your home and does nothing in it. So Pebbo passes on at most three sentences of an answer, the same when it speaks and in the chat. It leaves out every sentence that speaks as "ich" or "I", that says something was done or is on, off, open or locked at home, that asks something, or that wants you to say yes. If nothing is left, the model at home answers.

**Limit:** these are word lists as well. They do not recognise every sentence that claims something about your home, for example "Die Kaffeemaschine ist eingeschaltet." Such a sentence is still only the provider's claim: nothing was switched.

What is left stays marked in the conversation as the words of a provider. The part of Pebbo that chooses tools, checks consent and remembers never gets it. If you only say "Ja" or "Mach das" after such an answer, no tool runs and nothing is remembered. Say in a whole sentence what you want.

## When something goes wrong

- **No answer, an error, an empty or a refused answer:** the model at home answers instead. You get one answer, never two. After it Pebbo adds one short sentence that the provider gave no useful answer, in the app chat and aloud.
- **It takes too long:** Pebbo waits at most 12 seconds and is silent meanwhile. That includes reading the list of the devices at home. If the time is over before the question was sent, it stays at home. Then the model at home answers.
- **Limit per day:** 10 questions per person and day unless they choose another number (1 to 200). Every attempt counts, also one that got no answer or was stopped before anything was sent. After that everything stays at home until midnight.

## Withdraw

**Widerrufen** (Withdraw) next to the person ends the consent at once and deletes the key in Pebbo. A question under way is cut off, and an answer that still arrives is thrown away. What the provider already received cannot be taken back. The same happens when you turn the provider off, remove it or remove the person. Turning a provider off keeps the consents and keys, so turning it on again uses them again. Turning off only the second switch cuts off a question that went out by itself.

Delete the key on the provider's side as well if you do not need it any more.

## What Pebbo writes down

One line per attempt to send a question, also if it was stopped before anything was sent: who, when, which host, how long and how it ended. Never the question, the answer or the key. The lines are kept for 90 days. Older ones are deleted when Pebbo starts, when the log or the list of providers is read and with the next question. They are shown under **Protokoll** (Log).

Keys are stored encrypted like other credentials (see [architecture](architecture.md#data-and-separation)). No page, log line or message shows one again. After [restoring a backup](backup.md) every provider is off, and every consent and key is gone. Each person consents again.

## Which addresses are allowed

- Only `https://` with the full name of a server on the internet, checked against the normal certificates. No address made of numbers, no user name or password and no additions with `?` or `#`.
- A name that leads to a computer at home is refused, a redirect is not followed, and proxy settings of the computer are ignored.
- Pebbo's network guard lets exactly this host through, only until the last question to that host ends, even if another provider is still answering. The exception is a host that a calendar, an integration or the relay of yours uses as well, which stays allowed for them. While it is open, the whole Pebbo process can reach the host. Features share permissions within one store, so run separate instances in separate processes. Closing another host can clear a lookup before the connection opens. Pebbo can look up the address once more for that question. It never repeats a sent question.

The service must offer an interface compatible with OpenAI's `chat/completions`. Pebbo adds that path itself, so the address usually ends in `/v1`.

## Not available: named providers and subscriptions

There is no ready entry for any particular company, and no way to use a chat subscription. Whether the terms of such a subscription allow a personal assistant is **not verified**, so this stays off. Pebbo never reads the sign-in of another program and never shares one person's access with another.

So far all of this was tested only against a stand-in on the test computer, never with a real provider.
