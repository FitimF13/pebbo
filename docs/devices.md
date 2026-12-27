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
   ```sh
   python hardware/firmware/fetch_firmware.py
   python hardware/firmware/build_firmware.py --core http://<address of the PC>:8100
   ```
   The first command is needed once and is the only one that uses the network. The address of the core has no default and must be given, as a numeric IPv4 address on the home network. It becomes part of the firmware, and the body talks to no other server. Give the PC a fixed address in the router first, because another address needs a new image. The image is written to `hardware/firmware/out/pebbo-box-3.bin`, with a record of what it was built from next to it. If there is no record, the build did not finish. See [building the firmware](#building-the-firmware).
3. **Flash it** with the BOX-3 connected by USB, from the same terminal:
   ```sh
   python -m esptool --chip esp32s3 erase_flash
   python -m esptool --chip esp32s3 write_flash 0x0 hardware/firmware/out/pebbo-box-3.bin
   ```
   Both steps remove the saved settings, also those of an earlier Pebbo image: the body then needs the Wi-Fi password and pairing again. If settings survive because only the program was written from the build folder, the firmware ignores every saved server and deletes it at the next start. The Wi-Fi and the pairing with the same core stay.
4. **Wi-Fi.** On first start the body opens a hotspot named `Xiaozhi-XXXX`. Join it with a phone, open `http://192.168.4.1` and enter the home Wi-Fi. To set up another Wi-Fi later, see [changing the Wi-Fi](#what-the-body-shows). The core cannot be chosen there: the field for a server that the stock firmware shows under "Advanced" is hidden. The page belongs to a component that Pebbo does not change, so it still saves a server that someone sends to it directly. The body never uses that server and deletes it at the next start.
5. **Pair it.** The body shows a six-digit code and says it once. Open the control centre, section **Geräte**, and enter the code. The body connects and Pebbo greets you. A body that was removed there goes quiet at once, soon restarts by itself (at the earliest two minutes after it was switched on) and shows a new code. Only a core that refuses the conversation as not allowed has this effect, never one that is off, busy, without its voice or hangs up. Every body must also pair again after [a backup was restored](backup.md#restore-a-backup), and whenever it shows a code by itself, see [pairing](#pairing).
6. **Talk.** Say "Hey Pebbo" as with the PC app. Pressing the cap mutes the microphones. A single click on the BOX-3's boot button (left side, under the case) pauses and resumes listening. The light is red during a pause; two quick clicks do nothing. See [what the body shows](#what-the-body-shows).

## How it works

The body runs the open-source [xiaozhi-esp32](https://github.com/78/xiaozhi-esp32) firmware (MIT) with Pebbo's own board code ([hardware/firmware/](../hardware/firmware/)). Pebbo's core speaks the firmware's protocol itself, so the body never contacts the manufacturer's servers (see [what the firmware can reach](#what-the-firmware-can-reach)):

| Step | Endpoint | What happens |
| --- | --- | --- |
| Boot | `POST /xiaozhi/ota/` | An unpaired body gets a pairing code (valid for ten minutes). After the code was entered it gets its own token, once. A paired body shows its token and gets the WebSocket address. Every answer has the time. |
| Pairing | `POST /xiaozhi/ota/activate` | The body asks every few seconds whether its code was entered. |
| Conversation | `WS /xiaozhi/v1/` | 16 kHz Opus from the microphones, 24 kHz Opus to the speaker, 60 ms packets. Face changes are sent as emotion messages. A body gets no captions. |

- **Listening:** the BOX-3 cancels Pebbo's own voice on the device (acoustic echo cancellation), so its microphone stream stays clean while Pebbo speaks and Pebbo can be interrupted. Pebbo's board code keeps the conversation channel open all the time. The core decides when it hears "Hey Pebbo", as for the PC app, so the body has no wake word of its own.
- **Security:** each body has its own token, which it gets once, see [pairing](#pairing). The core accepts body connections only from private network addresses, and the control centre only from the computer itself (decision 55). A connection belongs to one pairing, see [connections](#connections).
- **Testing without hardware:** `core/tools/device_sim.py` behaves like a body: it pairs, connects, streams WAV clips as Opus and records Pebbo's answers. It only talks to a core on the same computer.

```sh
cd core
uv run python tools/device_sim.py script.json --pair --out reply.wav
```

It keeps nothing and is paired again every time. After a [restore](backup.md#old-answers-at-the-same-address), leave out `--pair` and enter the code in a freshly loaded control centre while it waits. Its automatic pairing request does not carry the mark required after a restore.

## Pairing

The core gives the token of a body only to the body that showed the code (decision 199):

1. For each pairing the body makes up a random secret and sends it along (`Pairing-Secret`). The core stores only its hash and ties the code to it. The body keeps the secret over a restart, until it has its token.
2. The owner enters the code from the screen in the control centre.
3. The body fetches its token with the same secret. This works once and within two minutes. The core makes the token at that moment, sends it and stores only its hash. The body saves the token and forgets the secret.
4. From then on the body shows its token, and the core never names it again. A body's names (`Device-Id` and `Client-Id`) only say which body asks. They give no right to anything.

| What happens | What follows |
| --- | --- |
| The body or the core restarts before the token was fetched | Nothing is lost within the two minutes |
| The core restarts after the token was fetched | The body goes on with its token |
| The two minutes are over, the answer got lost, or the body lost its token | The body shows a new code. When the owner enters it, the body keeps its name in the control centre, and its earlier token ends at that moment. There are never two tokens that count for one body, except for one that an [earlier version paired twice](#pairing) |
| The body's flash was erased, for example to [flash it](#set-up-a-body) again | It comes back with the same `Device-Id` and a new `Client-Id`, and shows a code. When the owner enters it, it takes the place of the earlier pairing: same name, same number, and the earlier token and its connection end |
| The body is removed before it fetched its token | It gets none and shows a new code |
| Someone else asks with the same names | They get a code of their own, which nobody sees on the body. The body, its code and its token are not affected. The control centre says that a waiting device would replace the paired body with this name. **Enter only the code that the body shows.** Entering the other one gives the place of the body away, and the body then shows a new code |
| More than 20 bodies wait to be paired | The next one is refused and tries again by itself. Codes end after ten minutes |

**Update the core and the firmware together.** The firmware is updated by USB.

| Core | Firmware | A body that is paired | A body that is not |
| --- | --- | --- | --- |
| new | older | Goes on with the token it saved. If it lost that token, it cannot connect: remove it in the control centre and give it the new firmware | Shows that its firmware is too old, and no code |
| older | new | Goes on with the token it saved | Shows that the core is too old, and no code |

**Limits:** the body and the core talk over plain HTTP. Whoever can read along in the home network while a body is paired, connects or starts, sees its secret and its token and could use them. A protected Wi-Fi with a good password and a separate network for guests make that harder. Someone in the home network can also keep all 20 places busy, so that no new body can be paired in that time. On the body, the token is in the flash, unencrypted. Removing the body in the control centre ends it.

**What is stored and logged:** the core's database and its backups hold only the hash of a token, as for phones. Tokens that an earlier version stored as they were issued become hashes when the core starts, and the core then rewrites the database file so that no unused place in it holds one. The bodies stay paired. If the file is in use or the disk is full, the core says so in its log and tries again at the next start. Copies and backups of the database from before still hold these tokens. After a restore every body is paired again, so they do not come back. If someone else may have had such a copy, remove the body and pair it again. If you put a copy of the database file back by hand ([going back](running.md#going-back)), a body that you removed since then is paired again in it, whether the copy holds tokens or hashes: remove every body in the control centre and pair it again. If an earlier version paired a body twice, the control centre lists it twice and both tokens count until you pair it again or remove the entry that is not in use. Removing one entry leaves the other as it is. When you pair it again, the entry with the same `Client-Id` keeps its name, otherwise the one that was connected last. The other entry goes together with its name, and the control centre names both before you enter the code. The core's log and the messages of the control centre name no token, secret, code or `Device-Id` and `Client-Id`. Neither does Pebbo's firmware on the serial port of the body: it contains only log lines from the level "warning" up, so the line of xiaozhi-esp32 that names the `Client-Id` at the start is not in it. Pebbo's patch takes the text of messages, which can be a code, out of the one line that has it. One case remains: if the saved flash of one body is put on another chip, ESP-IDF itself names the MAC addresses of both, which are their `Device-Id`, in a line about the calibration of the radio. What is said here about the serial port was checked in the simulator, in the sources and in the texts inside a built image, not on a real body.

## What the body shows

| State | Light | Screen |
| --- | --- | --- |
| Starting | Lavender, running | |
| Wi-Fi setup | Lavender, slow breathing | Name of the hotspot and `http://192.168.4.1` |
| Waiting to be paired | Lavender, slow breathing | The six-digit code |
| Listening | Warm, very low | The face that the core sends, asleep until "Hey Pebbo" |
| Speaking | Warm, breathing | The face that the core sends |
| Paused | Red, steady | Sleeping face and "Pause. Ich höre erst wieder zu, wenn du den Knopf drückst." |
| Core or Wi-Fi out of reach | Lavender, breathing | The error with the address of the core |

- **Pause:** a click on the boot button ends the conversation, also in the middle of a sentence, and the light turns red. The pause lasts until the next click, also over a power cut or a restart right after the click.
  - **What is still sent:** nothing that is said during the pause leaves the body, not even later. The last moments before the click can still reach the core, because that sound may already be on its way, longer so with a poor Wi-Fi. The microphones themselves are switched off within 15 seconds.
  - **When it counts:** about a fifth of a second after you let go of the button, because the body waits for a possible second click. Two quick clicks are a double click, which does nothing: look for the red light.
  - **What you see:** the light turns red with the click. If the body is just connecting to the core, face and text can follow up to half a minute later.
  - **When a click changes nothing:** while the body starts, during Wi-Fi setup, while the code is shown, and after a start until the core has answered for the first time. Nothing would show the pause then.
  - **The mute button** under the cap is separate and belongs to the BOX-3's own hardware. The firmware does not know its state and shows nothing for it. The pause is a function of the software.
- **Changing the Wi-Fi:** hold the boot button for five seconds, at any time after the body was switched on (held while it is switched on, the button starts the chip's own flash mode instead). The body restarts and opens the setup hotspot, also if its saved Wi-Fi is in reach or the core is not. The pairing and a pause stay. Without a saved Wi-Fi, or if it is not found within a minute after the start, for example because the password was changed, the hotspot opens by itself. If you did not mean it, switch the body off and on: it looks for its saved Wi-Fi again.
- **Night:** from 22:00 to 07:00 the light has a quarter of its brightness and the screen 10 percent. The hours are fixed. The body takes the time from the core at every start and then counts on, so it notices a change to summer time only after a restart.
- **Touch:** a tap on the screen makes Pebbo laugh for two seconds. While Pebbo speaks, a tap does nothing. It never starts or ends anything.
- **Language:** the texts on the screen and the announcements of the body itself are German, also if the core's [speech language](running.md#speech-language) is English.
- **Without the core:** the body tries again by itself. It waits two seconds at first, twice as long after each failure, and at most 30 seconds. The same holds if the core is busy, runs without its voice or ends the conversation within 30 seconds. The body neither restarts nor loses its pairing over this. At start it asks at least once a minute until the core answers. It beeps for a missing core only at start; while it is running, only light and screen show it.
- **If the core refuses the conversation as not allowed** although it still knows the body, which should not happen, the body restarts once as if it had been removed. If that did not help, it keeps asking and restarts again after an hour at the earliest.
- **Without the Wi-Fi at start:** if the body does not find its Wi-Fi within a minute after it was switched on, for example because the router starts more slowly after a power cut, it opens the setup hotspot. It then does not look for the saved Wi-Fi again. Switch it off and on once the Wi-Fi is back.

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

Broken messages below these limits are skipped. The core never calls a body back: after a disconnect it only accepts a new connection, and it does not tell the body when a place is free. When the body tries again is up to its firmware, which waits longer between attempts after several failures. Pebbo's firmware does not tell the close codes apart. After any of them it keeps its pairing and tries again, also after 4401 and 4409. Only a refused handshake (HTTP status 401 or 403) says something about the pairing: after three in a row it restarts and asks the core whether it is still paired, see [what the body shows](#what-the-body-shows).

What the core cannot do: take back sound that already left it. If the network was slow, the body may still get and play what was on its way when it was removed. A conversation that hangs keeps its place among the eight until it stops, at worst until the core restarts, and only the log shows it. Two programs that use the token of the same body replace each other again and again, because the body connects again after 4409.

Other limits that remain:

- **An answer can get lost.** If the connection ends after a tool ran, the light is on but nobody hears so, and the next connection does not say it later. Someone who then asks again has it done a second time.
- **An open approval** of a removed body stays in the list until someone decides it or it expires, after five minutes at the latest. A yes makes it invalid and nothing runs. The app then says that the body is no longer paired.
- **The database is asked for every packet of sound.** A query took 0.16 ms on average (99 % under 0.5 ms) for one body after another on a Windows PC, with eight paired bodies and a database file on an SSD. With several bodies speaking at once and a busy database it was not measured.
- **The limit for unprocessed sound** was tested with stand-ins only, not yet with the real speech recognition and voice. Whether slow recognition can reach it in an ordinary conversation is open.

`core/tests/test_body_sessions.py` covers this offline, with synthetic bodies in two instances and stand-ins for the models, in part through the core's own route and the whole voice conversation. [The simulator](#the-simulator) checks with the body's own firmware what it does when it is removed, replaced, refused or asked to come back later. A real body has not been tested yet.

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

- **Pinned:** the full commits of xiaozhi-esp32 (2.6.0 and 13 commits, 2026-11-19) and of ESP-IDF (v6.1, 2026-08-25), the compiler (`esp-15.2.0_20251204`), and all components with exact versions and checksums ([idf_component.yml](../hardware/firmware/xiaozhi/idf_component.yml), [dependencies.lock](../hardware/firmware/xiaozhi/dependencies.lock)). The build stops if one of the commits, the compiler or a component differs, or if git reports changed or additional files in ESP-IDF. Files that ESP-IDF's own `.gitignore` names are not noticed.
- **Fetching, checking and building are separate.** Nothing from a component is run before all files of all components are checked.
  1. `python hardware/firmware/fetch_firmware.py` loads the sources and the components in exactly the pinned versions into `hardware/firmware/sources`, or into the new folder you name. It is needed once, is the only step that uses the network and runs nothing of what it loads. The folder gets its name only when everything in it is right; otherwise it is deleted. If the computer is switched off meanwhile, a folder `sources.partial-...` stays. Nothing uses it, so you can delete it.
  2. `python hardware/firmware/build_firmware.py --core ...` builds from this folder and is set up to use no network. `--from <folder>` names another one, which may also be the work folder of an earlier build. `--work <folder>` says where to build. It must be new or empty: the build never replaces or deletes what is there, and it stops before it starts anything if the folder has something in it, is a link, or lies inside the `--from` folder or around it. **Every further build therefore needs a new folder:** name one with `--work`, or delete `hardware/firmware/build` first.
- **Checked by whom, against what:** both scripts compare every file of every component with the checksums in `dependencies.lock` ([component_files.py](../hardware/firmware/component_files.py)). The build does it before it starts any program, again with its own copies right before ESP-IDF's CMake runs the components' build scripts, after that and before the image is written. A changed, added or missing file, a link, or a folder without an entry in the lock stops it. Git takes xiaozhi-esp32 only at the pinned commit. ESP-IDF's component manager alone does not make sure of this: it compares with the lock only what it takes from its cache, and a download only with a list from the same server. Its own checks stay on, with answers from files.
- **Not covered by the lock:** three files of `78/esp-wifi-connect`. They are named with their own checksums in [not_in_lock.json](../hardware/firmware/xiaozhi/not_in_lock.json), and the build does not use them.
- **Pebbo's changes:** a small patch ([pebbo.patch](../hardware/firmware/xiaozhi/pebbo.patch)), settings ([sdkconfig.pebbo](../hardware/firmware/xiaozhi/sdkconfig.pebbo)) and the board code ([pebbo-box-3/](../hardware/firmware/pebbo-box-3/)). The build stops if a setting has no effect.
- **Contacted while fetching:** `github.com` for xiaozhi-esp32 and `components-file.espressif.com` for the components, only over https, without a proxy and without a login. Git uses none of the settings of the owner or the computer for this, except where the known certificates are. A redirect to another server is refused, sizes and times are limited, and archives with links or with paths that lead outside are refused. **This has not been run against the real servers yet**, only with the components from a stand-in on the same computer, in archives made from an earlier build, and xiaozhi-esp32 from a local clone.
- **Contacted while building:** nothing is meant to be. Git may use only folders, the component manager gets its answers from files, and programs that follow the usual proxy settings end at a closed port of this computer. These are settings, no block by the operating system. Of the variables of the terminal the build takes over only those that the system and the tools of ESP-IDF need to be found. Others could name code or settings of their own, such as `IDF_EXTRA_ACTIONS_PATH` and `SDKCONFIG_DEFAULTS`. Nothing is installed with pip, and the shared cache of the component manager is not used.
- **Checked afterwards:** every web address inside the program must be the core's, the body's own setup page or the name of the SVG format. This finds addresses that are written out, not ones that are put together while the firmware runs; those are stopped by the check above. The record next to the image (`pebbo-box-3.json`) lists the revisions and SHA-256 sums.
- **Earlier results:** before it starts, the build moves the last image and its record to `hardware/firmware/out/earlier/`, so a build that fails leaves nothing that looks new. Nothing in there is deleted.
- **For checking only:** with `--core http://127.0.0.1:8100` the image is called `pebbo-box-3-check.bin`. A body with it can reach nothing, also no core at home from older settings.
- **Installing ESP-IDF:** Espressif's ESP-IDF Installation Manager sends usage data by default, among them the operating system and redacted error messages ([its own list](https://docs.espressif.com/projects/idf-im-ui/en/latest/general_info.html#privacy-and-data-collection)). Switch that off before installing: untick the box on the first page, or set `EIM_DO_NOT_TRACK=1` for the command line. Pebbo's build never starts the manager.

**Last checked build** (2026-12-26, on Windows, for 127.0.0.1, nothing flashed): about ten minutes, the program fills 65 percent of its partition.

| Part | Bytes | SHA-256 |
| --- | --- | --- |
| Program | 2,697,328 | `a16c10fb317e4a9c2c83a64ebc9ee5fe80344980ea4d0e134e9e0f13f64dbf84` |
| Faces and font | 1,430,237 | `cfc66f53b19e5a11d5f4028b19aeb4d8d4d12bef2bcbe2aad14e6ac162575853` |
| Image | 9,818,845 | `14b27e710d5cc358060f939a55e8e529fadebce4814cf7a8b204c23b7f777325` |

This image was built once, from the work folder of the build before. The image before it came out the same, byte for byte, in several builds in different new folders on the same computer. The last one of those took its sources from a folder that `fetch_firmware.py` had filled. For that run the components came over HTTP from a stand-in on the same computer, and xiaozhi-esp32 from a local clone, by git's protocol for folders. The way from fetching to the image was used once like this, but not with the real servers. During the build of the current image, as in the one before, the connections of all its processes were sampled, with at most 63 ms between two looks, and only connections within the computer were seen. This does not rule out short connections, the targets of UDP, or name lookups of native programs and of short Python calls that were not recorded. The name of a GitHub server appeared in the computer's name cache during that time. What was recorded does not show which program asked for it. Other computers and systems were not compared. The program contains no Bluetooth, NTP or crash dump code. This image has not been started on a real BOX-3 yet.

## The simulator

[hardware/firmware/simulator/](../hardware/firmware/simulator/) builds a program for this computer from the same prepared sources as the image (decision 121): the firmware's application, protocol, audio path, HTTP and WebSocket clients, Pebbo's board code and the network guard run unchanged. The build stops if the sources are not the pinned commit with the current patch, if files were changed or added, or if the two components it compiles differ from `dependencies.lock`. It does not look at other folders that git ignores, nor at what the firmware build puts there besides the patch: `sdkconfig.pebbo` and `main/idf_component.yml`, which the simulator does not use, and the board's folder, because it compiles the board code of this repository.

These parts are fakes: ESP-IDF with its tasks, timers and saved settings, the firmware's `Assets` (packed faces and font) and `SystemInfo` (memory and MAC address), the TCP connection below the network guard (`HostTcp` opens a loopback socket instead of the chip's `EspTcp`), the display (it keeps names of faces and texts, no pixels; `lcd_display.cc` does not run), the lights (they keep the colours), the touch panel, the button, the sound chip, echo cancellation and voice detection, the chip's own wake word (`custom_wake_word.h`, switched off in Pebbo's firmware), the conversion between sample rates, Wi-Fi and its setup page. Opus is the real library, in the build that PyAV brings along, not the one for the chip. The few build settings that matter are set by hand in `sim_idf.h` instead of being taken from `sdkconfig.pebbo`, with a message style that needs no LVGL. The address of the core is given when the simulator starts instead of being compiled in. The clock runs 2 to 100 times faster where the body only waits. The simulator opens connections to the one port of its core on this computer and to nothing else, and reports every attempt.

The tests in [test_firmware_simulator.py](../core/tests/test_firmware_simulator.py) connect it to the real core over loopback. Only speech recognition, the language model and the voice are replaced, and all sound is silence or a tone. A core that is busy is imitated by the test. The last run (2026-12-26) had 55 cases on Windows 11, with a simulator built by `zig c++` 0.17.1 (clang 22.1.8, C++23, `-O1`). Linux and other compilers are untested, and CI skips these tests:

| Area | What is tested |
| --- | --- |
| Pairing | Code on the screen, read out once, own token after pairing. Someone else with the same names gets neither the code nor the token, before and after the pairing. A restart of body and core after the code was entered, a token that got lost on its way, and an older core. A body whose flash was erased takes its own place again. A body that is removed while it talks or while it is off goes quiet, gets a new code and a new token, also after a backup was restored. An answer that was still on its way is not played. The firmware's log names neither the code nor the secret nor the token |
| Several bodies | Two bodies with their own tokens: sound, faces and texts reach only the one they are meant for, and removing one does not disturb the other |
| Connection | Core off for longer than two minutes and on again, core started after the body, Wi-Fi lost, restart with a saved pairing, no Wi-Fi at start, also for a body that is already paired. A core that is busy, hangs up or does not answer: growing waits, no restart, same pairing. The same for the real core without its voice (1013). A second connection with the pairing of the body: it ends the first one (4409), the body comes back, and then only its new connection counts. A core that accepts the connection but never greets, and the attempt after it. A core that refuses a body it still knows (401 or 403): one restart, not one after the other |
| Change of the core | An image for another core on the same flash: neither core sees the token of the other, and back at the first one the body is paired again. Servers saved by another firmware or through the setup page are not used, also not for the first question right after the setup |
| Sound | Opus in both directions, microphones on while Pebbo speaks |
| Waking | The core wakes Pebbo and sets every face. That the body has no wake word of its own follows from the setting `CONFIG_WAKE_WORD_DISABLED`, which a test of the build checks, not from the simulator |
| Pause | No sound from a pause reaches the core, not even afterwards, also after a restart, when the button is pressed while the core is still answering, and in the moment in which the body decides to connect. The light answers every click, even while the core does not. A power cut or a restart right after the click does not lose the pause. Sound from just before the click can still arrive if it was already on its way; the rest that was waiting is dropped. A click while the body starts or is set up changes nothing |
| Setup | Holding the button opens it while the body starts, listens, is paused or waits for the core, and only once |
| Display, touch, light, night | Faces, messages, colours while listening, speaking, paused and without the core, a tap, a body without a touch panel, both edges of the night |
| Errors | Broken messages and packets, a core that offers foreign firmware, servers, faces or announcements |
| Network | HTTP, TCP, TLS, UDP, MQTT and WebSocket to anything but the core are refused |

See [development](development.md#body-simulator) for the commands.

## Still to check on a real body

The simulator says nothing about the hardware. A target build shows that the image can be built, not that it runs. None of this has been tested yet:

- The image starts on a BOX-3, with enough memory and stack in long use.
- Everything in the firmware's `lcd_display.cc`: how faces, texts, the code and the pause really look. The simulator replaces this file.
- The mute button really silences the microphones while the firmware runs. The simulator tests only the pause of the software.
- Holding the button for five seconds, and that a click is saved while the flash is in use elsewhere.
- The touch panel answers at one of its two addresses, and how the red circle below the screen behaves.
- The light chain on IO39: order of the colours, brightness, all 27 lights.
- Echo cancellation in the printed case, interrupting Pebbo while it speaks, and how far away "Hey Pebbo" is heard.
- Wi-Fi setup with a phone, range, and coming back after the router was off.
- Readability of the code and texts, screen brightness by day and at night.
- Delay between speaking and hearing the answer.
- Pairing with the real flash: that the body keeps its secret and its token, also if the power fails while it saves them, and that it forgets the secret once it has the token.
- What the serial port really prints during the start, the pairing and a conversation: no code, secret, token, `Device-Id` or `Client-Id`.
