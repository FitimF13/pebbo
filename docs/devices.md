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
   There is no default: the address must be given, as a numeric IPv4 address on the home network. The image is written to `hardware/firmware/out/pebbo-box-3.bin`, with a record of what it was built from next to it. Give the PC a fixed address in the router, so the body always finds it. See [building the firmware](#building-the-firmware).
3. **Flash it** with the BOX-3 connected by USB, from the same terminal:
   ```sh
   python -m esptool --chip esp32s3 erase_flash
   python -m esptool --chip esp32s3 write_flash 0x0 hardware/firmware/out/pebbo-box-3.bin
   ```
   Erasing first removes old settings, among them an old Wi-Fi password. Pebbo's firmware also ignores and deletes a server that another firmware saved.
4. **Wi-Fi.** On first start the body opens a hotspot named `Xiaozhi-XXXX`. Join it with a phone, open `http://192.168.4.1` and enter the home Wi-Fi. Under "Advanced", the address of the core can be changed later without rebuilding the firmware, in the form `http://<address of the PC>:8100/xiaozhi/ota/`. Anything that is not a numeric address on the home network is ignored, and the body goes back to the core it was built for.
5. **Pair it.** The body shows and says a six-digit code. Open the control centre, section **Geräte**, and enter the code. The body connects and Pebbo greets you. A removed body must pair again.
6. **Talk.** Say "Hey Pebbo" as with the PC app. Pressing the cap mutes the microphones. A click on the BOX-3's boot button (left side, under the case) pauses and resumes listening.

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

## What the firmware can reach

The stock firmware contacts its manufacturer's server at every start, takes any server from its settings, falls back to an MQTT broker, and downloads firmware, faces and announcements from addresses that a server sends. Pebbo's build removes or refuses all of this (decision 112). The body reaches the core and nothing else:

| Path in the stock firmware | In Pebbo's firmware |
| --- | --- |
| Default server of the manufacturer | The core's address is built in; the build stops without one |
| Another server saved in the settings | Used only if it is a numeric address on the home network. Otherwise deleted at start |
| MQTT and UDP connection, with a name lookup of the broker | The firmware's MQTT protocol is not compiled in, and every MQTT, UDP or TLS connection is refused. Saved MQTT settings are deleted at start |
| Firmware updates over the air | Every download is refused, also one that the core asks for. New firmware comes by USB |
| Download of faces and announcements, upload of screenshots | Refused |
| Sending sound to a debugging computer, Bluetooth setup, crash dumps | Not compiled in |
| Internet time (NTP), also from the router | Off. The core sends the time |
| Weather, location, usage statistics | The firmware has none |

The check sits where connections are opened ([core_only_network.cc](../hardware/firmware/pebbo-box-3/core_only_network.cc)): a TCP connection goes to the core's address and port or fails, HTTP requests go only to the two addresses under `/xiaozhi/ota/`, and TLS, UDP and MQTT always fail. A network library that the firmware links still contains code for TLS, UDP and MQTT, but Pebbo's board never hands it out. The body still takes part in the home network as every device does: it joins the Wi-Fi and asks the router for an address (DHCP).

During Wi-Fi setup the body runs an open hotspot with a web page. Someone within range could join it in that time.

## Building the firmware

`build_firmware.py` makes the same firmware from the same sources every time, and never writes to a device.

- **Pinned:** the full commits of xiaozhi-esp32 (2.6.0 and 13 commits, 2026-11-19) and of ESP-IDF (v6.1, 2026-08-25), the compiler (`esp-15.2.0_20251204`), and all components with exact versions and checksums ([idf_component.yml](../hardware/firmware/xiaozhi/idf_component.yml), [dependencies.lock](../hardware/firmware/xiaozhi/dependencies.lock)). The build stops if one of them differs or if ESP-IDF has local changes.
- **Pebbo's changes:** a small patch ([pebbo.patch](../hardware/firmware/xiaozhi/pebbo.patch)), settings ([sdkconfig.pebbo](../hardware/firmware/xiaozhi/sdkconfig.pebbo)) and the board code ([pebbo-box-3/](../hardware/firmware/pebbo-box-3/)). The build stops if a setting has no effect.
- **Contacted while building:** `github.com` for the firmware sources, `components.espressif.com` and `components-file.espressif.com` for the components. Nothing is installed with pip. Components go into a folder of the build, not into the shared cache.
- **Checked afterwards:** every web address inside the program must be the core's, the body's own setup page or the name of the SVG format. The record next to the image (`pebbo-box-3.json`) lists the revisions and SHA-256 sums.
- **For checking only:** with `--core http://127.0.0.1:8100` the image is called `pebbo-box-3-check.bin`. A body with it can reach nothing.

**Last checked build** (2026-12-24, on Windows, for 127.0.0.1, nothing flashed): about nine minutes, the program fills 65 percent of its partition.

| Part | Bytes | SHA-256 |
| --- | --- | --- |
| Program | 2,691,584 | `a69b7de6d6552d5bb2a921be3964d3f23ff2a29268f808143bc3e8da2c7c8e3a` |
| Faces and font | 1,430,237 | `cfc66f53b19e5a11d5f4028b19aeb4d8d4d12bef2bcbe2aad14e6ac162575853` |
| Image | 9,818,845 | `50741668215b30989f4f13cfa02b5d2c1ee9edbd67d164b39d0f7ff0c9e34afb` |

A second build in another new folder gave exactly the same image, byte for byte. The program contains no Bluetooth, NTP or crash dump code. This image has not been started on a real BOX-3 yet.
