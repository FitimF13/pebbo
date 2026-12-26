# Two Pebbos: home and office

A second Pebbo, for example at the office, is its own instance: its own people, memories, reminders, devices and database. The two instances never read each other's data. The only thing that travels between them is a **handoff** that a person prepared and the owner approved, such as the end-of-day summary from the office to home.

## Run a second instance

On the office computer (or a second core on the same computer for testing), give the instance its own data, port and name:

```sh
cd core
uv run pebbo setup --data-dir ~/pebbo-office --set instance_name=Büro --set port=8101 \
  --set host=0.0.0.0 --set public_url=http://<address of this computer>:8101
uv run pebbo serve --data-dir ~/pebbo-office
```

Setup stores these values for this instance only. As environment variables they are:

| Variable | Meaning |
| --- | --- |
| `PEBBO_INSTANCE_NAME` | Name shown to the other instance and in handoffs, default `Zuhause` |
| `PEBBO_PUBLIC_URL` | Address the other instance uses to reach this one. Default `http://<host>:<port>`; with `PEBBO_HOST=0.0.0.0` the detected home network address of this computer, as for the phone QR code |
| `PEBBO_HOST` | `0.0.0.0` so the other instance can reach this one |

The instances reach each other on the same network or over a private VPN such as Headscale or Tailscale (addresses 100.64.0.0/10). Pebbo accepts instance calls only from private addresses, never from the public internet, and the control centre stays reachable only on its own computer. It also sends the pairing code and approved handoffs only to an address at home or in that VPN range, directly: without a proxy and without following a redirect. If the address of the other instance is a name, everything the name resolves to must be such an address.

## Pair them

Give each instance a distinct name and a stable address. Use a trusted network or private VPN. Plain HTTP relies on that network for confidentiality. Only pair cores you trust to enforce approvals. The local control centre has the owner's authority, so protect access to both computers.

Before pairing, set up the owner and the people who will use handoffs on each instance. Use the same full name for the same person on both sides. Check that each name belongs to one person only. The owners must verify the correspondence themselves. A name alone cannot establish that two people in different places are the same person.

1. In the home control centre, section **Büro & Zuhause**, click **Code erzeugen**. The code is valid for ten minutes and disappears once the other instance is connected. After five wrong codes in a row, or when Pebbo restarts, every open code is withdrawn; just create a new one. The database holds only its hash.
2. In the office control centre, same section, enter the home address (for example `http://192.168.1.10:8100`) and the code, then **Verbinden**.

Each instance now holds its own token for the other. The token for calling the other instance is stored encrypted with the instance's own key, and the token the other instance calls with only as a hash (see [stored credentials](running.md#stored-credentials-and-their-key)). Each side remembers which local people had unique names at pairing. No list of people travels between instances.

**Trennen** immediately ends the pairing on that computer and closes its pending drafts for that peer. A request already on its way cannot be recalled. Disconnect on both computers before pairing again. Do this after adding, renaming or replacing a person who needs handoffs, changing their role or changing the owner, instance name or address. A replacement cannot inherit the earlier person's handoffs, even with the same name and number.

## Handoffs

1. At the office, say for example "Pebbo, mach mir eine Übergabe für Zuhause: Morgen die Offerte prüfen." Give the full instance name. Only when exactly one peer is paired can you leave it out. An unknown or ambiguous name stops preparation. A message can have up to 2,000 characters.
2. In **Büro & Zuhause**, check the text, person and destination. The person who asked is also the intended recipient. **Ablehnen** closes the draft. **Freigeben und senden** uses the decision once. A second click or a restart cannot send it again. A draft still waiting for a decision survives an ordinary restart.
3. At home, Pebbo creates one [private reminder](delivery.md) due immediately for the matching person. A similar name, a missing person or an ambiguous match fails. No household note is made. A receipt confirms that the reminder was saved. It says nothing about whether the person has heard or seen it.

**Empfang nicht bestätigt** (**Not confirmed** in English) means that the sending core has no matching receipt. It does not mean that nothing arrived. The connection could have failed after the reminder was saved. A draft that an upgrade or a restore closed can also have been delivered: an earlier core could stop after sending and before noting it, and a backup can be older than the approval. Check the receiving control centre before preparing a new message. The list says so below its entries. Pebbo never retries automatically. If the receiver refused the person, check both names and pair again. Both control centres show the latest 100 handoffs with their direction and status. Entries closed since private handoffs omit the message and the person. The list then shows **Text nicht gespeichert** (**Text not stored** in English) in place of the text. Entries from an earlier version keep both. A refused recipient leaves no name or text at the receiving end.

## Upgrading both cores

Upgrade both sides, disconnect the old pairing at both ends, then pair again. Pairing and delivery use only `/api/peer/v2/pair` and `/api/peer/v2/handoff`. Older cores cannot confirm a delivery by its identifier and could turn private content into a household note. There is no fallback. Earlier pairings remain listed but cannot authorise new handoffs. Earlier drafts are closed as unconfirmed and keep their text and person for review, also a draft whose pairing was removed before the upgrade. This core never sends them, not even after pairing again with the same name. Check the history and the receiving end before preparing a new draft. The upgrade preserves previous records, reminders and notes, including any household notes created by older versions. Check those separately.

An ordinary restart uses the same database. [Restoring an older backup](backup.md#what-is-in-it) needs additional steps because it can predate a receipt or a revocation. A restore closes all pending handoffs, gives their number in the report of `pebbo backup restore`, removes their draft text and recipient, and retires the pairings. It does this itself, checks the result and stops if anything is left. Handoffs that were closed before the backup stay as they are, including earlier drafts that an upgrade closed with their text. Delivery identifiers stay in the history so that pairing again cannot repeat an earlier delivery.

The core keeps the original history table readable. It stores delivery identifiers separately in `handoff_ids` and revocable links to local people in `handoff_people`. Only the running core installs temporary database triggers on its connection. An archive containing persistent triggers must be refused, except for the two that end a [consent to voice recognition](voices.md#consent-to-voice-recognition). Those stay in the live database, and a backup leaves them out. If an earlier version copied them into its backup, a restore removes them when they match word for word. If you ran an early development build of v2 that stored triggers, open the original instance with the updated core to migrate it, then make a fresh backup.

Automatic task summaries, office applications and desktop actions are outside this flow.
