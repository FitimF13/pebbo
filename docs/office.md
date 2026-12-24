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

1. In the home control centre, section **Büro & Zuhause**, click **Code erzeugen**. The code is valid for ten minutes and disappears once the other instance is connected. After five wrong codes in a row, every open code is withdrawn, so nobody on the network can guess it; just create a new one.
2. In the office control centre, same section, enter the home address (for example `http://192.168.1.10:8100`) and the code, then **Verbinden**.

Each instance now holds its own token for the other. **Trennen** on either side revokes it at once. The token for calling the other instance is stored encrypted with the instance's own key, and the token the other instance calls with only as a hash (see [stored credentials](running.md#stored-credentials-and-their-key)).

## Handoffs

- At the office, say for example "Pebbo, mach mir eine Übergabe für zuhause: Offerte für Müller morgen nachfassen." Pebbo prepares the handoff and says that it waits for approval.
- The office control centre shows the exact content and destination. **Freigeben und senden** sends it, **Ablehnen** discards it. Nothing is sent without this approval. If the other instance does not confirm it, the control centre says so and lists it as "Empfang nicht bestätigt". Pebbo does not send it again, so ask whether it arrived before you prepare a new one.
- At home the handoff becomes a reminder that is due at once for the person with the same name, so Pebbo says it the next time it can speak. Without a matching person it is kept as a household note.
- Both control centres list every handoff with its direction and status as an audit log.
