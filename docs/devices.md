# Pebbo bodies

A body is the physical Pebbo on the desk: an ESP32-S3-BOX-3 in the printed case (see [hardware](../hardware/README.md)). It streams sound from its microphones to the Pebbo core on the home network and plays Pebbo's voice, face and lights. Speech recognition, the language model, memory and everything else run in the core, exactly as for the PC app.

## What runs Pebbo

The core needs a computer with an NVIDIA GPU with 8 GB of memory, see [running Pebbo](running.md#requirements). It has to be on whenever Pebbo should listen.

| Stage | Computer | Cost (CHF, November 2026) | Notes |
| --- | --- | --- | --- |
| Now | The existing gaming laptop | 0 | Works today. Set the laptop's battery charge limit to 60 to 80 percent when it stays plugged in. It draws an estimated 20 to 40 W while idle with the models loaded. |
| Always on, no code changes | A used PC with an NVIDIA RTX 3060 12 GB (Ricardo, Tutti) | about 600 | Same software, more GPU memory, faster answers. An estimated 35 to 60 W idle. |
| Always on, lowest running cost | Mac mini M4 or M6 with 16 GB | 600 (used) to 780 (new) | About 3 W idle. Needs a Metal speech recognition backend in the core first (mlx-whisper), which Pebbo does not have yet. |

An N100 mini PC is too slow for the language model and speech recognition. It only makes sense later as the always-on core with a GPU computer as a worker.

## Set up a body

1. **Let bodies reach the core.** Start the core so it listens on the home network:
   `PEBBO_HOST=0.0.0.0 uv run pebbo serve` (PowerShell: `$env:PEBBO_HOST = "0.0.0.0"`). Windows asks once whether Python may accept connections: allow it for private networks only. Bodies can then reach the core, but the control centre and the PC app still answer only on this computer.
2. **Build the firmware** with the core's address, in an ESP-IDF 6.1 terminal:
   `python hardware/firmware/build_firmware.py --core http://<address of the PC>:8100`.
   There is no default: the address must be given, as a numeric IPv4 address on the home network. It becomes part of the firmware, and the body talks to no other server. Give the PC a fixed address in the router first, because another address needs a new image. The image is written to `hardware/firmware/out/pebbo-box-3.bin`, with a record of what it was built from next to it. If there is no record, the build did not finish. See [building the firmware](#building-the-firmware).
3. **Flash it** with the BOX-3 connected by USB, from the same terminal:
   ```sh
   python -m esptool --chip esp32s3 erase_flash
   python -m esptool --chip esp32s3 write_flash 0x0 hardware/firmware/out/pebbo-box-3.bin
   ```
   Both steps remove the saved settings, also those of an earlier Pebbo image: the body then needs the Wi-Fi password and pairing again. If settings survive because only the program was written from the build folder, the firmware ignores every saved server and deletes it at the next start. The Wi-Fi and the pairing with the same core stay.
4. **Wi-Fi.** On first start the body opens a hotspot named `Xiaozhi-XXXX`. Join it with a phone, open `http://192.168.4.1` and enter the home Wi-Fi. The core cannot be chosen there: the field for a server that the stock firmware shows under "Advanced" is hidden. The page belongs to a component that Pebbo does not change, so it still saves a server that someone sends to it directly. The body never uses that server and deletes it at the next start.
5. **Pair it.** The body shows and says a six-digit code. Open the control centre, section **Geräte**, and enter the code. The body connects and Pebbo greets you. A removed body must pair again, and so must every body after [a backup was restored](backup.md#restore-a-backup).
6. **Talk.** Say "Hey Pebbo" as with the PC app. Pressing the cap mutes the microphones. A click on the BOX-3's boot button (left side, under the case) pauses and resumes listening.

## How it works

The body runs the open-source [xiaozhi-esp32](https://github.com/78/xiaozhi-esp32) firmware (MIT) with Pebbo's own board code ([hardware/firmware/](../hardware/firmware/)). Pebbo's core speaks the firmware's protocol itself, so the body never contacts the manufacturer's servers (see [what the firmware can reach](#what-the-firmware-can-reach)):

| Step | Endpoint | What happens |
| --- | --- | --- |
| Boot | `POST /xiaozhi/ota/` | An unpaired body gets a pairing code (valid for ten minutes). A paired body gets the WebSocket address, its own token and the time. |
| Pairing | `POST /xiaozhi/ota/activate` | The body asks every few seconds whether the code was entered. |
| Conversation | `WS /xiaozhi/v1/` | 16 kHz Opus from the microphones, 24 kHz Opus to the speaker, 60 ms packets. Face changes are sent as emotion messages. A body gets no captions. |

- **Listening:** the BOX-3 cancels Pebbo's own voice on the device (acoustic echo cancellation), so its microphone stream stays clean while Pebbo speaks and Pebbo can be interrupted. Pebbo's board code keeps the conversation channel open all the time. The core decides when it hears "Hey Pebbo", as for the PC app, so the body has no wake word of its own.
- **Security:** each body has its own token. The core accepts body connections only from private network addresses, and the control centre only from the computer itself (decision 55). A connection belongs to one pairing, see [connections](#connections).
- **Testing without hardware:** `core/tools/device_sim.py` behaves like a body: it pairs, connects, streams WAV clips as Opus and records Pebbo's answers.

```sh
cd core
uv run python tools/device_sim.py script.json --pair --out reply.wav
```

After a [restore](backup.md#old-answers-at-the-same-address), leave out `--pair`. Enter the new code in a freshly loaded control centre, then start the simulator again. Its automatic pairing request does not carry the mark required after a restore.

## Connections

A body has at most one connection that counts, and it belongs to one pairing in one instance (decision 150, `pebbo.devices.sessions`). The core asks its database whether that pairing still stands before each message it sends and after each one it receives.

- **Removing a body** in the control centre ends its connection at once, also while Pebbo speaks or while the body is still connecting. The core sends no more sound, faces or answers and ignores what the body still sends. A private reminder that was being said counts as not played and goes to the person's phone. The control centre does not wait for the body.
- **What was asked for before that:** the pairing and the session are also the right to have something done. They are asked again after every wait on the way to a tool: after the model decided, after the second look at the sentence, after the approvals check and, for integrations, once the connection to the server stands, right before the call is sent. If the body was removed, its connection ended or was replaced, or the database cannot be asked, the tool does not run. A question to an [outside provider](providers.md) is not sent any more either. So nothing Pebbo remembers about someone is changed, no voice request is made, no yes to a routine counts and nothing is played. A saved routine runs at its time whether or not the body it was taught at is still there. A call that was sent before that cannot be taken back. It stays noted as done in the log, and nobody hears its result. After a removal Pebbo also keeps no summary of the conversation that was still running at the body. When the connection is only replaced or ends, the conversation is summarised as after every other end, but a sentence that was dropped because the connection had ended is never quoted. If that sentence was a wish to forget something, Pebbo also stops quoting that person's earlier conversations. A request that waits for [approval](approvals.md#what-an-approval-is-bound-to) becomes invalid when the body it came from is removed. It outlasts a mere reconnect, because the approver decides about that exact call.
- **Who is speaking:** a voice that is still being compared when the body is removed, or when a newer connection takes over, says nothing any more about where the person is and whether they came home, starts no routine and does not change the stored voice. It counts as an unclear voice, so Pebbo says nothing private aloud for a while. The same holds when the core itself ends the connection, for example because the body takes nothing any more. If the body only hung up, a sentence that was finished before counts as it does at the PC app. Speech that is heard out after the end never counts.
- **Timers** belong to the connection, not to the household or the room (decision 146). When the body is removed, replaced by its next connection or gone, its [timers](features.md#timers) end without a sound, also in the middle of saying that one is over. The next connection starts without timers. "Stopp den Timer" does nothing any more if the connection ended while Pebbo still waited whether the sentence goes on. Timers at other bodies go on.
- **Connecting again:** the newest connection of a body replaces the earlier one, for example after a Wi-Fi failure. The new conversation starts when the earlier one of the same pairing has stopped, after five seconds at the latest. The late end of an earlier connection changes nothing for a later one, also not for another body that got the same number in the database.
- **Restart of the core:** pairings stay, connections do not. The core accepts a paired body again with its token. A body that was removed while it or the core was off is refused and has to pair again.
- **Body without power or Wi-Fi:** the core notices within about 40 seconds and shows it as online until then. If the body connects again earlier, that takes effect at once.

| Limit | Value | What happens beyond it |
| --- | --- | --- |
| Conversations at the same time, with those still stopping | 8 per instance | The body is turned away |
| Time to say hello after connecting | 10 seconds | Disconnected |
| One message with sound, one text message | 8 KiB, 16,384 characters | Disconnected |
| Sound the core has not worked through yet | 60 seconds | Disconnected, so that it does not pile up |
| Time for the body to take a message | 5 seconds | Disconnected |
| What a body says about itself at its start | 32 KiB within 10 seconds | The request is refused |
| Its `Device-Id` and its `Client-Id` | 64 characters each | The request is refused |

The core closes a connection with one of these codes:

| Code | Meaning | Is the body still paired? |
| --- | --- | --- |
| 1000 | The conversation ended in the ordinary way | Yes, connect again |
| 1008 | The body did not keep to the protocol, a time limit or the limit for unprocessed sound | Yes, connect again |
| 1009 | A message was too big | Yes, connect again |
| 1011 | Something failed in the core, it could not check the pairing, or the body did not answer its regular pings | Not known, try again later |
| 1012 | The core is stopping or restarting | Yes, try again later |
| 1013 | The core cannot talk right now: no place is free, or it runs without voice | Yes, try again later |
| 4401 | The pairing is gone | No, pair again |
| 4409 | A newer connection of the same body took over | Yes. Only the newer connection counts, so do not connect again because of this one |

A code reaches the body only on a connection that was open. If the pairing is already missing when a body connects, the core refuses the WebSocket handshake with HTTP status 403 and there is no close code. No other reason is told that way: a paired body is always let in first and then gets one of the codes above, also when a newer connection replaced it before that. The same status refuses a connection from an address that may not reach the core. The body then asks the core at its [start](#how-it-works) whether it is still paired. Without any close code, for example after a Wi-Fi failure, nothing is said about the pairing.

Broken messages below these limits are skipped. The core never calls a body back: after a disconnect it only accepts a new connection, and it does not tell the body when a place is free. When the body tries again is up to its firmware, which waits longer between attempts after several failures. Do not count on endless attempts without a restart: firmware may restart after several refusals in a row, to ask whether it is still paired. Whether a firmware tells the close codes apart is not settled here.

What the core cannot do: take back sound that already left it. If the network was slow, the body may still get and play what was on its way when it was removed. A conversation that hangs keeps its place among the eight until it stops, at worst until the core restarts, and only the log shows it. Two programs that use the token of the same body replace each other again and again.

Other limits that remain:

- **An answer can get lost.** If the connection ends after a tool ran, the light is on but nobody hears so, and the next connection does not say it later. Someone who then asks again has it done a second time.
- **An open approval** of a removed body stays in the list until someone decides it or it expires, after five minutes at the latest. A yes makes it invalid and nothing runs. The app then says that the body is no longer paired.
- **The database is asked for every packet of sound.** A query took 0.16 ms on average (99 % under 0.5 ms) for one body after another on a Windows PC, with eight paired bodies and a database file on an SSD. With several bodies speaking at once and a busy database it was not measured.
- **The limit for unprocessed sound** was tested with stand-ins only, not yet with the real speech recognition and voice. Whether slow recognition can reach it in an ordinary conversation is open.

`core/tests/test_body_sessions.py` covers this offline, with synthetic bodies in two instances and stand-ins for the models, in part through the core's own route and the whole voice conversation. It was not checked with the firmware or a real body yet.

## What the firmware can reach

The stock firmware contacts its manufacturer's server at every start, takes any server from its settings, falls back to an MQTT broker, and downloads firmware, faces and announcements from addresses that a server sends. Pebbo's build removes or refuses all of this (decision 112). The firmware opens connections only to the core that was named when it was built:

| Path in the stock firmware | In Pebbo's firmware |
| --- | --- |
| Default server of the manufacturer | The core's address is built in; the build stops without one |
| Another server from the settings or the setup page | Never used, not even one on the home network. Deleted at start, together with a token from another server. A changed core needs a new image |
| Address of the conversation, as the server names it | Not used. It follows from the core's address |
| MQTT and UDP connection, with a name lookup of the broker | The firmware's MQTT protocol is not compiled in, and every MQTT, UDP or TLS connection is refused. Saved MQTT settings are deleted at start |
| Firmware updates over the air | Every download is refused, also one that the core asks for. New firmware comes by USB |
| Download of faces and announcements, upload of screenshots | Refused: requests go only to the core's two setup addresses |
| Sending sound to a debugging computer, Bluetooth setup, crash dumps | Not compiled in |
| Internet time (NTP), also from the router | Off. The core sends the time |
| Weather, location, usage statistics | None found in the firmware's own code |

The check sits where connections are opened ([core_only_network.cc](../hardware/firmware/pebbo-box-3/core_only_network.cc)): a TCP connection goes to the core's address and port or fails, HTTP requests go only to the two addresses under `/xiaozhi/ota/`, and TLS, UDP and MQTT always fail. A network library that the firmware links still contains code for TLS, UDP and MQTT, but Pebbo's board never hands it out. The body still takes part in the home network as every device does: it joins the Wi-Fi and asks the router for an address (DHCP).

During Wi-Fi setup the body runs an open hotspot with a web page. Someone within range could join it in that time.

## Building the firmware

`build_firmware.py` builds from pinned sources only, so that the same sources give the same firmware. It never writes to a device.

- **Pinned:** the full commits of xiaozhi-esp32 (2.6.0 and 13 commits, 2026-11-19) and of ESP-IDF (v6.1, 2026-08-25), the compiler (`esp-15.2.0_20251204`), and all components with exact versions and checksums ([idf_component.yml](../hardware/firmware/xiaozhi/idf_component.yml), [dependencies.lock](../hardware/firmware/xiaozhi/dependencies.lock)). The build stops if one of them differs, or if git reports changed or additional files in ESP-IDF. Files that ESP-IDF's own `.gitignore` names are not noticed.
- **Pebbo's changes:** a small patch ([pebbo.patch](../hardware/firmware/xiaozhi/pebbo.patch)), settings ([sdkconfig.pebbo](../hardware/firmware/xiaozhi/sdkconfig.pebbo)) and the board code ([pebbo-box-3/](../hardware/firmware/pebbo-box-3/)). The build stops if a setting has no effect.
- **Contacted while building:** `github.com` for the firmware sources, `components.espressif.com` and `components-file.espressif.com` for the components. The build script installs nothing with pip. Components go into a folder of the build, not into the shared cache.
- **Checked afterwards:** every web address inside the program must be the core's, the body's own setup page or the name of the SVG format. This finds addresses that are written out, not ones that are put together while the firmware runs; those are stopped by the check above. The record next to the image (`pebbo-box-3.json`) lists the revisions and SHA-256 sums.
- **Earlier results:** before it starts, the build moves the last image and its record to `hardware/firmware/out/earlier/`, so a build that fails leaves nothing that looks new. Nothing in there is deleted.
- **For checking only:** with `--core http://127.0.0.1:8100` the image is called `pebbo-box-3-check.bin`. A body with it can reach nothing, also no core at home from older settings.
- **Installing ESP-IDF:** Espressif's ESP-IDF Installation Manager sends usage data by default, among them the operating system and redacted error messages ([its own list](https://docs.espressif.com/projects/idf-im-ui/en/latest/general_info.html#privacy-and-data-collection)). Switch that off before installing: untick the box on the first page, or set `EIM_DO_NOT_TRACK=1` for the command line. Pebbo's build never starts the manager.

**Last checked build** (2026-12-24, on Windows, for 127.0.0.1, nothing flashed): about nine minutes, the program fills 65 percent of its partition.

| Part | Bytes | SHA-256 |
| --- | --- | --- |
| Program | 2,691,312 | `35385af04fcd3a7ce2a5d0b4b06624824c8e75e74a99478ed1f2d91e6b5be44d` |
| Faces and font | 1,430,237 | `cfc66f53b19e5a11d5f4028b19aeb4d8d4d12bef2bcbe2aad14e6ac162575853` |
| Image | 9,818,845 | `e3d659f395171ec19cb48f7eddc3e3ca30ce02002c97add0e220005e5565f5bd` |

A second build in another new folder on the same computer gave exactly the same image, byte for byte. Other computers and systems were not compared. The program contains no Bluetooth, NTP or crash dump code. This image has not been started on a real BOX-3 yet.
