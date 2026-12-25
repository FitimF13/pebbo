# Outside providers

Pebbo thinks at home. This page is about the one exception you can allow: a hard question about the world ("Warum ist der Himmel blau?") may go to a language model of a provider on the internet. Everything about this is off until you turn it on.

If you do nothing, nothing changes: without a provider, a switch that is on and a person's consent, Pebbo sends no request and contacts no new host.

## What it takes

All three, in the control centre under **Rechner** (Computers), **Anbieter ausserhalb** (Outside providers):

1. **A provider you added:** a name, its `https://` address and the model. A new provider is off.
2. **The switch "Erlaubt"** (Allowed) for this provider.
3. **The consent of each person** who wants to use it, with their own key from the provider. First they look at a preview of exactly what would be sent. Pebbo refuses a consent without that preview, or if the provider was changed since.

Children cannot consent, and guests or a voice Pebbo is not sure about never reach a provider.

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

## Which questions stay at home

Pebbo decides with fixed word lists, not with a model. If in doubt, the question stays at home:

| Question | What happens |
| --- | --- |
| Everyday talk, short questions, everything that does not ask for a reason, an explanation or a comparison | Stays at home |
| Contains an address, an e-mail, a phone number or another long number | Stays at home |
| Is about the person or someone they know ("ich", "mein", "sie", "gestern") | Stays at home |
| Touches health, money, law, love, passwords, family or things in the home | Stays at home |
| Contains the name of a person in Pebbo, also when it was slightly misheard | Stays at home |
| Shares a telling word with something Pebbo has stored: a memory, a reminder, an appointment, a routine, a handoff or a device | Stays at home |
| Longer than 500 characters | Stays at home |
| "Warum ist der Himmel am Tag blau und am Abend rot?" | May go out |

Actions, memory, reminders, timers, routines, voices and everything with devices in the home are always decided on your own computer, also when the answer to a sentence comes from a provider.

**Limits:** a word list does not understand a question. It cannot know the name of someone who is not in Pebbo, and it keeps many harmless questions at home. The preview judges a question without the names of the home's devices, because only a real turn knows them, so a question can stay at home although the preview would have let it out. If the integrations do not answer at that moment, their device names are not known to the check either. Whoever wants to be sure does not consent.

## When something goes wrong

- **No answer, an error, an empty or a refused answer:** the model at home answers instead. You get one answer, never two. In the app chat Pebbo adds one short sentence that the provider did not answer. Aloud it says nothing about it.
- **It takes too long:** Pebbo waits at most 12 seconds and is silent meanwhile. Then the model at home answers.
- **Limit per day:** 10 questions per person and day unless they choose another number (1 to 200). Every question that went out counts, also one without an answer. After that everything stays at home until midnight.

## Withdraw

**Widerrufen** (Withdraw) next to the person ends the consent at once and deletes the key in Pebbo. A question under way is cut off, and an answer that still arrives is thrown away. What the provider already received cannot be taken back. The same happens when you turn the provider off, remove it or remove the person. Turning a provider off keeps the consents and keys, so turning it on again uses them again.

Delete the key on the provider's side as well if you do not need it any more.

## What Pebbo writes down

One line per question that went out: who, when, which host, how long and how it ended. Never the question, the answer or the key. The lines are kept for 90 days and are shown under **Protokoll** (Log).

Keys are stored encrypted like other credentials (see [architecture](architecture.md#data-and-separation)). No page, log line or message shows one again. After [restoring a backup](backup.md) every provider is off, and every consent and key is gone. Each person consents again.

## Which addresses are allowed

- Only `https://` with the full name of a server on the internet, checked against the normal certificates. No address made of numbers, no user name or password and no additions with `?` or `#`.
- A name that leads to a computer at home is refused, a redirect is not followed, and proxy settings of the computer are ignored.
- Pebbo's network guard lets exactly this host through, only while a question is on its way.

The service must offer an interface compatible with OpenAI's `chat/completions`. Pebbo adds that path itself, so the address usually ends in `/v1`.

## Not available: named providers and subscriptions

There is no ready entry for any particular company, and no way to use a chat subscription. Whether the terms of such a subscription allow a personal assistant is **not verified**, so this stays off. Pebbo never reads the sign-in of another program and never shares one person's access with another.

So far all of this was tested only against a stand-in on the test computer, never with a real provider.
