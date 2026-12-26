# Relay

The relay lets a paired phone reach its own Pebbo away from home, without an open port on the home router (decisions 12, 38 and 169). The core and the phone both connect outwards to it, and it passes frames between them that it cannot read.

**It is off until the owner enters a relay and switches it on.** In the app, each person agrees to it as well. None is deployed.

| Exists | Follows |
| --- | --- |
| Version 1 of the protocol between phone and core, and the way between relay and core | A deployment on a server |
| The relay service `pebbo.relay` and a [guide to run it](#running-a-relay) | A check of the app on real phones |
| Types, limits and bytes in [`packages/contracts/src/relay.ts`](../packages/contracts/src/relay.ts) | |
| Fixed examples in [`packages/contracts/vectors/relay-v1.json`](../packages/contracts/vectors/relay-v1.json), checked by the core and by the contracts package | |
| The core's side in `pebbo.remote`: the owner's switch, the connection, the sessions, what may pass and the end of a pairing | |
| The app's side in `apps/mobile/src/relay`: the person's consent, the choice between home and relay, the sessions (decision 171) | |

## Switching it on

In the control centre under "Devices", "Pebbo away from home":

1. **Create the identity.** By it a phone recognises this Pebbo. The button exists only while there is none. It never replaces one, also not a damaged one. From then on the QR code for pairing contains its fingerprint. Phones that were paired before are paired again with the QR code if they should work away from home.
2. **Enter the address** of the relay, such as `wss://relay.example.org`. A port may follow, a path may not. The relay is stored switched off.
3. **Give the operator the line** that the control centre shows, `route:hash`. It admits this Pebbo and lets nobody sign in.
4. **Switch it on.** The state says whether the connection stands, and if not, why.
5. **Allow it on each phone,** at home, in the app's settings. See [away from home](phone.md#away-from-home).

While it is off, the core makes no connection and no attempt, and the network guard does not let the host through. While it is on, the core connects to this one host only: with the usual check of the certificate, with no proxy and no redirect. Another address gets a new route, a new key and new accesses, so none of them works at two relays. Two operators who compare what they see can still tell that they serve the same Pebbo: the [anchor certificate](#what-the-relay-still-sees) is the same at every relay. A change holds only for the relay the control centre showed: if another window changed it meanwhile, nothing happens and the owner looks again. When a relay is switched off, replaced or removed, the core first lets no new phone in, then ends the sessions and its own connection, and then closes the host in the network guard. The key is stored encrypted like every credential. A [restored backup](backup.md) has no relay, because two instances with one key would push each other out.

**If the identity is damaged,** phones cannot use the relay, and at home everything goes on. The identity is in no backup. To start anew, the owner stops Pebbo, moves the folder `identity` out of the data directory, starts Pebbo and creates a new one. Every phone is then paired again.

## Who trusts whom

- **The relay is not trusted.** It may read, drop, delay, change, repeat and swap frames and send its own. The worst it can do is to keep a phone and its Pebbo apart.
- **The phone trusts one instance,** by the SHA-256 of its [identity](phone.md#identity-for-encrypted-connections) (decision 143). It gets this fingerprint only from the pairing link in the QR code (`identity=`, 64 hex digits), which it reads from the owner's own screen. A fingerprint that came over the network would prove nothing. A phone that was paired by typing the address, or before this existed, has none and cannot use a relay until it is paired again with the QR code.
- **The core trusts a phone's token,** as at home. The token travels only inside the encryption, and only after the phone has checked the instance.

## The way to the core

1. At home the phone gets its `RelayAccess` from the core with `GET /api/app/relay`, or `null` while the owner has no relay switched on: the relay's address, a random name for the instance (`route`) and a random key of its own (`access`). The core never gives it out over the relay. The access admits the phone at the relay and opens nothing in Pebbo by itself. It belongs to this pairing and this relay, so the phone asks again whenever it is at home.
2. Away from home the phone opens a WebSocket to `<address>/v1/phone`. The address begins with `wss://`. `ws://` is allowed only for this computer itself, for tests. The certificate is checked as usual, and no redirect is followed.
3. Its first frame is text: `{"v":1,"route":"…","access":"…"}`. Both values stay out of the address and the headers, which servers often log.
4. The relay fetches the core and answers with the text frame `{"v":1,"ready":true}`, or closes the connection. From here on every frame is binary and passes unchanged.

The relay closes with one of the codes in `RELAY_CLOSED`. For an unknown route, a wrong access and a core that is not connected it is the same one. **A close code comes from the relay, so it is only a hint.** Whatever it says, the phone keeps its pairing.

## Between relay and core

The core opens every connection itself, to the same address. A Pebbo has a route (16 random bytes as base64url, 22 characters) and a key (32 random bytes, 43 characters). The operator of the relay admits it with the route and the SHA-256 of the key, so the relay's settings contain nothing anyone could sign in with. The first frame of each connection is text and arrives within 5 seconds.

| Path | Purpose | First frame | Then |
| --- | --- | --- | --- |
| `/v1/core` | One connection that stays open | `{"v":1,"route":"…","key":"…"}` | The relay answers `{"v":1,"ready":true}` |
| `/v1/channel` | One connection for one waiting phone | `{"v":1,"ticket":"…"}` | The relay answers `{"v":1,"ready":true}` here and to the phone. From then on everything is binary |

On `/v1/core` two kinds of text frames follow:

- **Core to relay:** `{"phones":["…"]}` with the SHA-256 (64 hex digits) of the `access` of every phone that may come, at most 32. If more are paired, the core names those it heard from last. Each list replaces the one before. A phone that is no longer in it is cut off at once.
- **Relay to core:** `{"open":"…"}` when a phone waits. The core opens a `/v1/channel` with this ticket within 10 seconds. A ticket works once and only for this phone.

**Pieces.** On a channel the core sends a frame of the session in pieces: a byte `00` if more follow or `01` for the last one, then 1 to 65 536 bytes. The relay puts them together and gives the phone the frame as one. So no connection can make the relay hold a message larger than 65 537 bytes before it is known. Frames from the phone reach the core unchanged.

**Ends.** If one side of a channel goes, the relay closes the other. The core's close code `4406` (another version of the protocol) reaches the phone, every other one becomes `4410`. If the core's `/v1/core` connection ends, all its phones are closed with `4404`. A newer connection with the same route takes over, and the earlier one gets `4409`. A core that is not admitted gets `4401`, whether its route or its key is wrong.

Each phone has a connection of its own from the relay to the core, not a share in a common one. So there is no numbering of our own to get wrong, and a phone that does not read holds up only itself.

## A session

One connection carries one session.

| Step | Frame | Content after the version (`01`) and the kind |
| --- | --- | --- |
| 1. Phone | Hello, `01` | The phone's public key for this session, 65 bytes |
| 2. Core | Offer, `02` | How long the session takes requests, in seconds (2 bytes, big-endian), the core's public key for this session (65), the signature (64), the anchor certificate as DER (the rest) |
| 3. Both | Sealed, `03` | `enc` (65) and the ciphertext with its tag, as HPKE returns them |

Both keys are new P-256 keys for this one session, as uncompressed points. Both sides forget theirs when it ends.

**What is signed.** The transcript is the version (1 byte), the SHA-256 of the anchor certificate (32), the phone's key (65), the core's key (65) and the seconds (2). The SHA-256 of the transcript is the name of the session. The anchor's key signs 64 spaces, `Pebbo relay v1, core offer`, a zero byte and that name, with ECDSA, P-256 and SHA-256. The signature is r and s with 32 bytes each. s can be in the upper half, so a library that insists on a low s must be told not to.

**What the phone checks, in this order.** One failure ends the connection, and nothing was sent but the hello.

1. The frame is an offer of version 1 and lasts at most 600 seconds.
2. The SHA-256 of the anchor certificate is the fingerprint from the pairing.
3. The signature is valid for the key in that certificate and for the transcript with **the phone's own** key. `relayAnchorKey` takes the key out of the certificate. It needs no parser for certificates, because step 2 has already shown that every byte comes from the owner's Pebbo.

**Messages.** Each one is sealed by a single call of HPKE (RFC 9180) in base mode with DHKEM(P-256, HKDF-SHA256), HKDF-SHA256 and AES-256-GCM, without `aad`, for the other side's key of this session. `info` is `Pebbo relay v1, phone` or `Pebbo relay v1, core` for the side that sends, a zero byte, the name of the session (32 bytes) and the number of the message (8 bytes, big-endian). Each side counts its own messages from 0. The number is not sent: the receiver uses the one it expects.

The plaintext is JSON in UTF-8, filled up with spaces to a multiple of 256 bytes.

| From | Message | Content |
| --- | --- | --- |
| Phone, always first | `open` | `token`, the `access` that belongs to it, and a `secret` of 32 random bytes as base64url that is new for this session |
| Core | `opened` | The token is valid and the access belongs to it |
| Phone | `request` | `method`, `path` below `/api/app/`, `body` as JSON text or `null` |
| Core | `answer` | `to`, the number of the phone's message that asked, `status` and `body`. Answers may come in another order than their requests |
| Core | `ended` | `reason`: `unpaired`, `expired` or `stopped`. Nothing follows |

**Every message of both sides repeats the `secret`.** A message without it is refused like one that does not open.

**Any mistake ends the session.** Whoever receives a frame that does not fit closes the connection. Nothing is skipped, asked for again or sent in the clear instead.

### What may pass

A phone may do away from home what it may do at home, with its own token and as its own person. The core decides this, whatever the phone or the relay say:

- **Only the phone API.** The path is `/api/app/` and then parts of letters, digits, `-` and `_`, without a query. Anything that could be read in two ways (`..`, `//`, `%`, a backslash) does not match and gets status 403, as do `/api/app/pair` and `/api/app/relay`: pairing and the way to the relay exist only at home. Behind this check stands an application that has the phone API and no other route, so the control centre is not only refused, it is not there.
- **Also the decisions about one's own voice.** A person can agree, pause, resume and take it back away from home ([decision 183](decisions.md)). The core checks the pairing once more in the step that stores it.
- **The token counts again each time.** It is checked before the session is opened, right before a request is carried out, and once more right before every answer.
- **Token and access belong together.** The core works out the access of this token itself and compares it with the one in `open`. What the relay says about who came does not count. If the token is valid and the access is another phone's, the core closes the connection without a word, because no pairing has ended.
- **The end of a pairing is the end of the session.** If the phone or its person is removed, the phone gets `ended` with `unpaired` at once, also in the middle of a request. The answer to that request is not sent. If a part of an answer is already on its way, no further part follows. The phone could then read nothing that comes after it, so the core closes the connection without a word, and the phone hears `unpaired` or finds no way in when it connects again. What the request itself may still do follows its own checks, as at home: the chat, for example, uses no tool any more. Only then does the core take the phone from the relay's list.
- **It counts as "away".** A request over the relay says that the phone is not at home (see [delivery](delivery.md#the-relays-part)). It is never a sign that someone is near.
- **At most 4 requests of one phone at the same time,** over all its connections. A request keeps its place until the relay has taken the whole answer. More wait, and only that phone notices. If the relay does not take a frame within 30 seconds, the session ends.

An answer that does not fit into a frame becomes status 500, and the session goes on. If the owner switches the relay off or Pebbo stops, the phone gets `ended` with `stopped`, or only a closed connection if a part of an answer was on its way.

### Rules for the phone

- It forgets its pairing only after an `ended` with `unpaired`, or an `answer` with status 401, that opened and repeated the secret. Never after a close code, a timeout or a broken session.
- If it unpairs itself with `DELETE /api/app/me`, it gets no `answer` but `ended` with `unpaired`. **That is the success.** If the connection breaks before, it asks again: a token that is no longer valid gets the same `ended`.
- Before the session's time or its messages are used up, it connects anew, with new keys and a new secret. It counts the seconds from the arrival of the offer with a clock nobody can set.
- If a connection breaks, nobody knows whether an open request was carried out. The phone may ask again for something it only reads. It never repeats anything else by itself.

### Limits

| Limit | Value |
| --- | --- |
| Time in which a session takes requests | 600 seconds |
| Messages per direction and session | 1000 |
| Largest frame from the phone | 65 536 bytes |
| Largest frame from the core | 1 048 576 bytes |

An answer to a request that was accepted in time may still arrive after the 600 seconds.

The relay has limits of its own (`pebbo.relay.limits`). They are made so that neither a phone nor a stranger can take a place from anyone else:

| Limit | Value |
| --- | --- |
| Connections that have not said yet who they are | 8 per address (an IPv6 /64 counts as one), 256 in total, 5 seconds. They have places of their own. If all are taken, a newcomer gets one from the address that holds the most |
| Phones per instance | 32 |
| Connections per phone | 2. The newest ends the oldest |
| New connections per phone | 20 in 60 seconds, then `4429` |
| Rate per phone, plus 1024 bytes for every frame | To the core 256 KiB per second after 1 MiB at once, to the phone 1 MiB per second after 4 MiB. Faster is slowed down, not refused |
| Length of a connection of a phone | 900 seconds |
| Time for the other side to take a frame | 20 seconds |
| Frames held per direction and connection | 1 |

A connection that no longer answers is noticed within 40 seconds.

## Why this way

The parts are standards from libraries: HPKE seals, ECDSA signs, and the signature covers both session keys as in TLS 1.3. What Pebbo adds is what RFC 9180 leaves to the application, and each addition answers one attack.

| Attack by the relay | What stops it |
| --- | --- |
| It pretends to be the instance, or puts its own key in between | The signature of the pinned anchor covers both keys |
| It repeats an offer from earlier | The offer is valid only for the phone's key of this connection |
| It repeats, swaps, drops or reflects frames, or moves them to another session | Number, direction and session are part of `info`, so the frame does not open. This is the order that HPKE's own contexts keep with their counter (RFC 9180, sections 5.2 and 9.7) |
| It seals a message of its own. The public keys pass through its hands, and base mode does not say who sealed (RFC 9180, section 9.1) | It does not know the secret, which was only ever sent inside the encryption |
| It learns a key later | The session keys are gone. The identity only signs, so a stolen identity opens no recorded session. It would let someone pretend to be the instance from then on, until the owner changes it |

**Why one call per message and not a context.** RFC 9180 also has contexts for many messages, an export of keys for answers, and modes that prove the sender. The core's library, `cryptography` 50, offers none of them, only the single call. Building them from smaller parts would be cryptography of our own. The single call is also what a notification needs later ([issue 72](https://github.com/FitimF13/pebbo/issues/72)), under a purpose of its own in `info`. The price is one key agreement per message. On a PC that takes about 0.1 ms. On a phone it was not measured.

**Why not TLS inside the relay's connection.** It would be the first choice, but React Native lets an app neither run TLS over a WebSocket nor trust a certificate of its own without native code for each platform.

## The relay as a service

`pebbo.relay` stands alone like the [push gateway](push-gateway.md): it imports the standard library, Starlette and itself, nothing else of Pebbo, and nothing in the core imports it. `python -m pebbo.relay` serves it with uvicorn. It keeps everything in memory, writes no file and connects to nobody.

| Variable | Default | Meaning |
| --- | --- | --- |
| `PEBBO_RELAY_INSTANCES` | none, required | The admitted instances as `route:hash`, separated by spaces. The hash is the SHA-256 of the key |
| `PEBBO_RELAY_HOST`, `PEBBO_RELAY_PORT` | `127.0.0.1`, `8443` | Where it listens |
| `PEBBO_RELAY_CERTIFICATE`, `PEBBO_RELAY_KEY` | none | Files with a certificate for the relay's name and its key |
| `PEBBO_RELAY_PROXY` | none | The IP address of a reverse proxy in front of it. Only this one may say in `X-Forwarded-For` where a connection comes from. Without the setting every connection through a proxy counts as the same address, so strangers could use up the places of others |

Without a certificate or a proxy it answers on loopback addresses only. `GET /v1/health` returns `{"status":"ok"}` and nothing about who is connected.

The log (`pebbo.relay`) says that a core connected or went, and the type of an unexpected error. It contains no route, key, access, ticket, address or frame. There is no access log.

## Running a relay

For whoever has a small server with a public name and wants to run the relay on it. It needs about as much as a small web server, no database and no Pebbo of its own. **This was not done on a real server yet:** the program, its settings, TLS and the limits were tried on one computer, the examples for nginx and systemd were not.

1. **Get the program.** Clone this repository on the server at the same version as the Pebbo that will use it. The relay needs Python 3.12 and three packages with what they need themselves, in the versions of `core/uv.lock`. In `core/`, as a user without other rights:

   ```sh
   uv venv --python 3.12 /opt/pebbo-relay
   uv pip install --python /opt/pebbo-relay starlette==1.10.0 uvicorn==0.54.0 websockets==17.4
   PYTHONPATH=src /opt/pebbo-relay/bin/python -m pebbo.relay
   ```

   The second line loads the packages from the Python package index, once. The relay itself connects to nobody, also not when it starts.
2. **Admit each Pebbo.** Its owner gives you the line from the control centre. Put all lines into `PEBBO_RELAY_INSTANCES`, separated by spaces. The relay reads them when it starts, so restart it after a change. Connected phones are cut off for a moment, and every core comes back by itself.
3. **Put TLS in front, one of two ways.** Without it the relay answers on this computer only. The certificate must be one that computers and phones trust anyway, for the name in the address. Pebbo accepts no other.
   - **A web server such as nginx** that already has the certificate. The relay stays on `127.0.0.1`, and `PEBBO_RELAY_PROXY=127.0.0.1` lets it believe the address the web server names. The web server must set `X-Forwarded-For` itself and not pass on what a client sent.
   - **The relay itself:** `PEBBO_RELAY_CERTIFICATE`, `PEBBO_RELAY_KEY` and `PEBBO_RELAY_HOST=0.0.0.0`. Restart it when the certificate is renewed.
4. **Bound the connections in front of it.** The relay counts a connection only once it asks for a WebSocket. One that opens and says nothing, or never finishes the TLS handshake, is invisible to it and holds a place in the operating system. So the web server or the firewall has to limit connections per address and the time for the first request. This is not optional on the internet.
5. **Open one port,** the one of the web server or the relay, and no other.
6. **Look whether it runs:** `https://<name>/v1/health` answers `{"status":"ok"}`. Whether a Pebbo is connected is shown in its own control centre.

An example for nginx. The two `zone` lines belong into `http`, the rest into the `server` with the certificate:

```nginx
limit_conn_zone $binary_remote_addr zone=relay:1m;
limit_req_zone $binary_remote_addr zone=relay_new:1m rate=2r/s;

client_header_timeout 5s;
location /v1/ {
    limit_conn relay 40;
    limit_req zone=relay_new burst=40 nodelay;
    proxy_pass http://127.0.0.1:8443;
    proxy_http_version 1.1;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_read_timeout 120s;
    proxy_buffering off;
    access_log off;
}
```

A household counts as one address, with its core, one more connection of the core for each phone, and the phones that are in the same network. `limit_conn` starts to count when a request was read, so the firewall should also limit how many connections one address may open.

An example for systemd. `relay.env` holds the settings and belongs to root only:

```ini
[Service]
User=pebbo-relay
WorkingDirectory=/opt/pebbo/core
Environment=PYTHONPATH=src
EnvironmentFile=/etc/pebbo/relay.env
ExecStart=/opt/pebbo-relay/bin/python -m pebbo.relay
Restart=always
NoNewPrivileges=true
ProtectSystem=strict

[Install]
WantedBy=multi-user.target
```

**To end it for one Pebbo,** remove its line and restart. **After a break-in on the server** nobody read a message, but someone may know the routes and when which address was connected. Install the server anew. Each owner removes the relay in the control centre and adds it again, which makes a new route, a new key and new accesses. Pairings and identities stay valid.

## What the relay still sees

- Which route and which phone's access are connected, from which network address, when, and how many frames of which size. The spaces hide small differences only.
- The anchor certificate and the public keys. The certificate has a random name that says nothing about the instance, but it is the same in every session and at every relay. By it operators who compare notes recognise the same Pebbo.
- It can refuse service at any time. At home nothing depends on it.

## Tests

- `core/tests/test_relay_session.py`: the fixed examples, and sessions between two made-up instances and made-up phones in which the relay changes, repeats, swaps, drops and makes up frames. No network is involved.
- `core/tests/test_relay_service.py`: the relay served on this computer's loopback address, with two made-up instances, made-up phones and strangers: a whole session through it, who may come, the end of a phone's access, wrong first frames, limits, and that nobody takes a place from another.
- `core/tests/test_relay_link.py`: a whole core and a relay on the loopback address: the switch, a change that nobody saw, the open host, who comes while it ends, which phones are named, coming back after an interruption, and the button for the identity.
- `core/tests/test_relay_channel.py`: made-up phones that use whole cores over a relay on the loopback address: the phone API, what may not pass, presence, the end of a pairing in the middle of a request and of an answer, a relay that takes answers slowly, the token of one phone with the access of another, the end of a session, a greedy phone next to another one, and two instances at one relay.
- `core/tests/test_relay_tls.py`: `python -m pebbo.relay` as a program of its own with a made-up certificate: a session over TLS, and that the core refuses a certificate nobody vouches for and one for another address.
- `packages/contracts/src/relay.test.ts`: the same examples against the bytes of `relay.ts`. They are opened there a second time, step by step as in RFC 9180 with Web Crypto, so the examples do not rest on one library alone.

`refused_offers` and `refused_frames` in the examples are what a client has to refuse. All keys in them are made up. They are written with `uv run python tools/relay_vectors.py ../packages/contracts/vectors/relay-v1.json` in `core/`. The numbers change each time, so this is done only to add a case, never to make a failing test pass. A change of the bytes is a new version.

- `apps/mobile/src/relay/`: the app's side. `hpke.test.ts` checks its seals against the example in RFC 9180, appendix A.3.1, and against the fixed examples. `session.test.ts` goes through every offer and frame that has to be refused. `line.test.ts` puts connections against a relay in memory: a wrong Pebbo, made-up frames, close codes, breaks, repeats and the end of a pairing. `way.test.ts` is about which way a request takes and what the token never reaches.
- `apps/mobile/src/App.relay.test.tsx`: the whole app with a relay in memory, in both languages: consent, another relay, switching off, home and away, refusals and unpairing.
- `core/tests/test_relay_app.py` with `apps/mobile/src/App.stage.test.tsx`: **the real app code against two whole cores and a real relay,** all on the loopback address, with made-up people. Pairing, chat, approval, reminders and memories; a due reminder that is acknowledged from there; leaving home and coming back; a broken connection, which does not change where Pebbo thinks the person is; another Pebbo at the same address; a second phone that stays at home; two Pebbos kept apart; a phone the owner removes; the relay switched off and on; unpairing from there; and a Pebbo with the wrong identity. Only the phone's native parts and the language model are stand-ins. It needs Node and the installed app, and is skipped without them.

## Limits of this part

- The relay was tried only on one computer, not on a server, not behind a proxy and not under load. Connections that open and never send a WebSocket request are not counted by it, so [something in front of it](#running-a-relay) has to bound them. No relay can keep out an attack from very many addresses.
- Nobody outside the project has reviewed the protocol.
- It was not tried on a phone. The app's part is tested in Node and compiled with the Hermes compiler, but how long a session takes on a phone was not measured.
- The relay learns of a removed phone up to a few seconds later than the phone itself, so that the phone still hears why. In this time its token already opens nothing.
- A [routine](phone.md#routines-on-the-phone) can be paused and resumed away from home, but not deleted: that route has a query, which does not pass. The app says that it works only at home and sends nothing.
- React Native does not let the app forbid a redirect when it opens the connection. A relay that redirects could so hand the phone's `route` and `access` to another host. They open nothing in Pebbo, and the session still proves who answers.
- A removed phone that was not connected cannot learn it over the relay, which no longer admits it. It keeps trying until it is at home.
