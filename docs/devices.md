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
4. **Wi-Fi.** On first start the body opens a hotspot named `Xiaozhi-XXXX`. Join it with a phone, open `http://192.168.4.1` and enter the home Wi-Fi. To set up another Wi-Fi later, see [changing the Wi-Fi](#what-the-body-shows). The core cannot be chosen there: the field for a server that the stock firmware shows under "Advanced" is hidden. The page belongs to a component that Pebbo does not change, so it still saves a server that someone sends to it directly. The body never uses that server and deletes it at the next start.
5. **Pair it.** The body shows a six-digit code and says it once. Open the control centre, section **Geräte**, and enter the code. The body connects and Pebbo greets you. A body that was removed there goes quiet at once, soon restarts by itself (at the earliest two minutes after it was switched on) and shows a new code. Only a core that refuses the conversation as not allowed has this effect, never one that is off, busy or hangs up. Every body must also pair again after [a backup was restored](backup.md#restore-a-backup).
6. **Talk.** Say "Hey Pebbo" as with the PC app. Pressing the cap mutes the microphones. A single click on the BOX-3's boot button (left side, under the case) pauses and resumes listening. The light is red during a pause; two quick clicks do nothing. See [what the body shows](#what-the-body-shows).

## How it works

The body runs the open-source [xiaozhi-esp32](https://github.com/78/xiaozhi-esp32) firmware (MIT) with Pebbo's own board code ([hardware/firmware/](../hardware/firmware/)). Pebbo's core speaks the firmware's protocol itself, so the body never contacts the manufacturer's servers (see [what the firmware can reach](#what-the-firmware-can-reach)):

| Step | Endpoint | What happens |
| --- | --- | --- |
| Boot | `POST /xiaozhi/ota/` | An unpaired body gets a pairing code (valid for ten minutes). A paired body gets the WebSocket address, its own token and the time. |
| Pairing | `POST /xiaozhi/ota/activate` | The body asks every few seconds whether the code was entered. |
| Conversation | `WS /xiaozhi/v1/` | 16 kHz Opus from the microphones, 24 kHz Opus to the speaker, 60 ms packets. Face changes are sent as emotion messages. |

- **Listening:** the BOX-3 cancels Pebbo's own voice on the device (acoustic echo cancellation), so its microphone stream stays clean while Pebbo speaks and Pebbo can be interrupted. Pebbo's board code keeps the conversation channel open all the time. The core decides when it hears "Hey Pebbo", as for the PC app, so the body has no wake word of its own.
- **Security:** each body has its own token. The core accepts body connections only from private network addresses, and the control centre only from the computer itself (decision 55).
- **Testing without hardware:** `core/tools/device_sim.py` behaves like a body: it pairs, connects, streams WAV clips as Opus and records Pebbo's answers.

```sh
cd core
uv run python tools/device_sim.py script.json --pair --out reply.wav
```

After a [restore](backup.md#old-answers-at-the-same-address), leave out `--pair`. Enter the new code in a freshly loaded control centre, then start `device_sim.py` again. Its automatic pairing request does not carry the mark required after a restore.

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
- **Without the core:** the body tries again by itself. It waits two seconds at first, twice as long after each failure, and at most 30 seconds. The same holds if the core is busy or ends the conversation within 30 seconds. The body neither restarts nor loses its pairing over this. At start it asks at least once a minute until the core answers. It beeps for a missing core only at start; while it is running, only light and screen show it.
- **If the core knows the body but refuses to talk,** for example because it was started without its voice, the body restarts once as if it had been removed. If that did not help, it keeps asking and restarts again after an hour at the earliest.
- **Without the Wi-Fi at start:** if the body does not find its Wi-Fi within a minute after it was switched on, for example because the router starts more slowly after a power cut, it opens the setup hotspot. It then does not look for the saved Wi-Fi again. Switch it off and on once the Wi-Fi is back.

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

**Last checked build** (2026-12-24, on Windows, for 127.0.0.1, nothing flashed): about twelve minutes, the program fills 65 percent of its partition.

| Part | Bytes | SHA-256 |
| --- | --- | --- |
| Program | 2,695,248 | `e8194614b3d87c49d58f4fcbc0c97c9b79d55716aff507271c0ef8b136094a8b` |
| Faces and font | 1,430,237 | `cfc66f53b19e5a11d5f4028b19aeb4d8d4d12bef2bcbe2aad14e6ac162575853` |
| Image | 9,818,845 | `b0c17e730a38cf07a9905e023bb8e7e94064bcb41355938611d0a7da859be590` |

This image was built once. Whether a build can be repeated was checked with the image before it, from the same pinned sources, components and settings: a second build in another new folder on the same computer gave exactly the same image, byte for byte. Other computers and systems were not compared. The program contains no Bluetooth, NTP or crash dump code. This image has not been started on a real BOX-3 yet. It is also older than the current code: the pause that counts from the click on and is saved with it, the growing waits, the stricter rule for a new code and the setup by holding the button are not in it.

## The simulator

[hardware/firmware/simulator/](../hardware/firmware/simulator/) builds a program for this computer from the same prepared sources as the image (decision 121): the firmware's application, protocol, audio path, HTTP and WebSocket clients, Pebbo's board code and the network guard run unchanged. The build stops if the sources are not the pinned commit with the current patch, if files were changed or added, or if the two components it compiles differ from `dependencies.lock`. It does not look at other folders that git ignores, nor at what the firmware build puts there besides the patch: `sdkconfig.pebbo` and `main/idf_component.yml`, which the simulator does not use, and the board's folder, because it compiles the board code of this repository.

These parts are fakes: ESP-IDF with its tasks, timers and saved settings, the firmware's `Assets` (packed faces and font) and `SystemInfo` (memory and MAC address), the TCP connection below the network guard (`HostTcp` opens a loopback socket instead of the chip's `EspTcp`), the display (it keeps names of faces and texts, no pixels; `lcd_display.cc` does not run), the lights (they keep the colours), the touch panel, the button, the sound chip, echo cancellation and voice detection, the chip's own wake word (`custom_wake_word.h`, switched off in Pebbo's firmware), the conversion between sample rates, Wi-Fi and its setup page. Opus is the real library, in the build that PyAV brings along, not the one for the chip. The few build settings that matter are set by hand in `sim_idf.h` instead of being taken from `sdkconfig.pebbo`, with a message style that needs no LVGL. The address of the core is given when the simulator starts instead of being compiled in. The clock runs 2 to 100 times faster where the body only waits. The simulator opens connections to the one port of its core on this computer and to nothing else, and reports every attempt.

The tests in [test_firmware_simulator.py](../core/tests/test_firmware_simulator.py) connect it to the real core over loopback. Only speech recognition, the language model and the voice are replaced, and all sound is silence or a tone. A core that is busy is imitated by the test. The last run (2026-12-25) had 46 cases on Windows 11, with a simulator built by `zig c++` 0.17.1 (clang 22.1.8, C++23, `-O1`). Linux and other compilers are untested, and CI skips these tests:

| Area | What is tested |
| --- | --- |
| Pairing | Code on the screen, read out once, own token after pairing. A body that is removed while it talks or while it is off goes quiet, gets a new code and a new token, also after a backup was restored. An answer that was still on its way is not played |
| Several bodies | Two bodies with their own tokens: sound, faces and texts reach only the one they are meant for, and removing one does not disturb the other |
| Connection | Core off for longer than two minutes and on again, core started after the body, Wi-Fi lost, restart with a saved pairing, no Wi-Fi at start, also for a body that is already paired. A core that is busy, hangs up or does not answer: growing waits, no restart, same pairing. A core that accepts the connection but never greets, and the attempt after it. A core without its voice |
| Change of the core | An image for another core on the same flash: neither core sees the token of the other. Servers saved by another firmware or through the setup page are not used, also not for the first question right after the setup |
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
