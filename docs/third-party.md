# Third-party models and voices

Pebbo downloads these models once and then runs them locally. Each keeps its own licence. Attribution for the CC BY licensed parts is given here.

| Component | Used for | Licence | Source |
| --- | --- | --- | --- |
| Whisper large-v3-turbo (CTranslate2 conversion) | Speech recognition | MIT | [OpenAI](https://huggingface.co/openai/whisper-large-v3-turbo) |
| Pocket TTS, German model, or the English one if chosen | Speech synthesis | Code MIT, weights CC BY 4.0, © Kyutai | [Kyutai](https://github.com/kyutai-labs/pocket-tts) |
| Voice "vera" (VCTK speaker p229) | Pebbo's default voice in both languages | CC BY 4.0, from the [CSTR VCTK Corpus](https://datashare.ed.ac.uk/handle/10283/3443), University of Edinburgh | [kyutai/tts-voices](https://huggingface.co/kyutai/tts-voices) |
| Voice "alba" (Alba MacKenna, casual) | Alternative voice | CC BY 4.0, voice acted by Alba MacKenna | [kyutai/tts-voices](https://huggingface.co/kyutai/tts-voices) |
| Ministral 3 8B Instruct | Answers | Apache-2.0, © Mistral AI | [Mistral AI](https://huggingface.co/mistralai/Ministral-3-8B-Instruct-2512) |
| CAM++ speaker embedding model (3D-Speaker, VoxCeleb) | Speaker recognition | Apache-2.0 | [sherpa-onnx releases](https://github.com/k2-fsa/sherpa-onnx/releases/tag/speaker-recongition-models) |
| Silero VAD | Voice activity detection | MIT | [Silero](https://github.com/snakers4/silero-vad) |
| Smart Turn v3 | End-of-turn detection | BSD-2-Clause | [Pipecat](https://huggingface.co/pipecat-ai/smart-turn-v3) |

## Software for integrations

| Component | Used for | Licence | Source |
| --- | --- | --- | --- |
| MCP Python SDK (`mcp`, `mcp-types`) | Client for MCP servers such as Home Assistant. Contacts only the servers the owner configured. Its OpenTelemetry tracing is only the API without an exporter, so it records and sends nothing. | MIT | [modelcontextprotocol/python-sdk](https://github.com/modelcontextprotocol/python-sdk) |
| httpx2 | HTTP client of the MCP SDK. Pebbo turns off proxies from the environment for it. | BSD-3-Clause | [PyPI](https://pypi.org/project/httpx2/) |
| jsonschema, referencing, rpds-py, PyJWT | Dependencies of the MCP SDK | MIT | PyPI |
| sse-starlette | Dependency of the MCP SDK (server side, unused by Pebbo) | BSD-3-Clause | PyPI |
| pywin32 | Dependency of the MCP SDK on Windows | PSF | PyPI |
| cryptography | Encrypting stored credentials with Fernet (decision 109), and backups with Fernet and Argon2id (decision 117). Already installed as a dependency of the WebRTC library and PyJWT, now also used directly. Version 50.0.2, published 2026-09-30. It computes locally and Pebbo uses no part of it that opens a connection; no telemetry was found in the installed sources. | Apache-2.0 or BSD-3-Clause | [pyca/cryptography](https://github.com/pyca/cryptography) |

Home Assistant and Music Assistant run as separate programs and are not bundled. The [home stack](home-stack.md) lets Docker download their images from the projects' own registry onto the owner's computer, pinned by digest:

| Image | Used for | Licence | Source |
| --- | --- | --- | --- |
| `ghcr.io/home-assistant/home-assistant` 2026.12.2 | Smart home hub of the home stack, and the Python that runs Pebbo's three helper scripts | Apache-2.0 | [home-assistant/core](https://github.com/home-assistant/core) |
| `ghcr.io/music-assistant/server` 2.10.16 | Music server of the home stack | Apache-2.0. Its image contains an FFmpeg built with GPL and non-free options, see the [licence note](home-stack.md#audit-of-2026-12-23) | [music-assistant/server](https://github.com/music-assistant/server) |

Both were audited for outbound calls on 2026-12-23 and run without a route to the internet.

## Software for the phone app and the control centre

| Component | Used for | Licence | Source |
| --- | --- | --- | --- |
| Expo SDK 58 (`expo`, `expo-secure-store`, `expo-haptics`, `expo-status-bar`, `expo-system-ui`, `expo-localization`, `expo-build-properties`) | Phone app framework, token storage in Keychain and Keystore, haptics, the phone's language. The Expo CLI runs only through `apps/mobile/scripts/expo.mjs` with `EXPO_NO_TELEMETRY=1` and `EXPO_OFFLINE=1`. expo-updates and expo-dev-client are not used, so the app has no update or account service. | MIT | [expo/expo](https://github.com/expo/expo) |
| `@expo/ui` 58 | The platforms' own buttons and language switch: SwiftUI on iOS, Jetpack Compose on Android | MIT | [expo/expo](https://github.com/expo/expo) |
| React Native 0.88 | Native app runtime | MIT | [facebook/react-native](https://github.com/facebook/react-native) |
| React Navigation 7 (`@react-navigation/native`, `@react-navigation/bottom-tabs`) | The platforms' own tab bar and headers in the app | MIT | [react-navigation](https://github.com/react-navigation/react-navigation) |
| react-native-screens, react-native-safe-area-context | Native screens and safe areas | MIT | [software-mansion](https://github.com/software-mansion/react-native-screens), [th3rdwave](https://github.com/th3rdwave/react-native-safe-area-context) |
| react-native-svg | Pebbo's face and icons in the app | MIT | [software-mansion/react-native-svg](https://github.com/software-mansion/react-native-svg) |
| `@noble/curves` 2.5.1, `@noble/hashes` 2.5.1, `@noble/ciphers` 2.5.0 | P-256, SHA-256 with HKDF, and AES-GCM for the app's way over the [relay](relay.md) (decision 171) | MIT | [paulmillr/noble-curves](https://github.com/paulmillr/noble-curves), [noble-hashes](https://github.com/paulmillr/noble-hashes), [noble-ciphers](https://github.com/paulmillr/noble-ciphers) |
| uqr | Drawing the pairing QR code in the control centre, locally | MIT | [unjs/uqr](https://github.com/unjs/uqr) |

Development only: the phone app's tests run on react-native-web (MIT) in jsdom (MIT) with Testing Library (MIT). None of them is part of the app.

Audit of the packages added for the native controls and languages (2026-12-23, by reading and searching the installed sources):

- `@expo/ui` 58.0.30 (published 2026-11-26, brings `sf-symbols-typescript`, MIT): no telemetry, analytics or cloud service found. Its Android image loader can fetch `http(s)` images. Pebbo passes it only images bundled with the app.
- `expo-localization` 58.0.5 (published 2026-10-19, brings `rtl-detect`, BSD-3-Clause): reads the phone's settings, no network code found.
- `react-native-web` 0.21.4 (published 2026-10-08, tests only): the version Expo SDK 58 recommends.
- expo-symbols was not used, because it brings a package of Google fonts and the native tab bar draws SF Symbols itself.

Audit of the packages for the relay (2026-12-26, by reading and searching the installed sources):

- `@noble/curves` 2.5.1 and `@noble/hashes` 2.5.1 (published 2026-12-18), `@noble/ciphers` 2.5.0 (published 2026-12-08): no install scripts, no network code, no telemetry, no `eval`, and no dependency but `@noble/hashes`. The versions are exact. The Hermes compiler of React Native 0.88 takes them as they are. They look for `crypto.getRandomValues` only if nobody gives them random bytes, and Pebbo always does. Their authors aim at constant time, but JavaScript cannot guarantee it.
- Ready-made HPKE libraries were looked at and not used, see decision 171.

The app has no in-app QR scanner: expo-camera scans codes on Android with Google ML Kit, which may contact Google's servers and send usage metrics. The phone's own camera app opens the pairing link instead (see [phone app](phone.md#what-the-app-contacts)).

## Software for the body and the case

| Component | Used for | Licence | Source |
| --- | --- | --- | --- |
| xiaozhi-esp32 firmware | Firmware of Pebbo bodies, built with Pebbo's board code | MIT. The text beside its GIF decoder gifdec releases that into the public domain; which version it is, and whether it has changes by LVGL under MIT, is open. The origin of its sounds is open | [78/xiaozhi-esp32](https://github.com/78/xiaozhi-esp32) |
| ESP-IDF 6.1 | Building the firmware, and its libraries inside it | Apache-2.0, with parts under other permissive licences | [Espressif](https://github.com/espressif/esp-idf) |
| esp-wifi-connect, esp-ml307 | Wi-Fi setup, HTTP and WebSocket in the firmware | esp-wifi-connect MIT, esp-ml307 Apache-2.0 | [78](https://github.com/78) |
| Feather (origin concluded from the drawings, the package names none) | Four icons in the Wi-Fi setup page of esp-wifi-connect | MIT, if they are Feather's | [Feather](https://github.com/feathericons/feather) |
| cJSON, LVGL | JSON and drawing in the firmware | MIT | [cJSON](https://github.com/DaveGamble/cJSON), [LVGL](https://github.com/lvgl/lvgl) |
| xiaozhi-fonts, uart-uhci | Packaged fonts in the firmware. The serial driver is only compiled, nothing of it is in the image | Apache-2.0 as declared by the packages. The fonts inside have their own licences, see the next row | [78](https://github.com/78) |
| Noto Sans (with SC, TC, JP, KR, Thai and Arabic), Noto Emoji, Material Symbols Outlined | Text, symbols and icons in the firmware, converted in xiaozhi-fonts, which names the font files but not their origin or version | As far as they are the published fonts: Noto [SIL Open Font License 1.1](https://github.com/notofonts/latin-greek-cyrillic/blob/main/OFL.txt), Material Symbols Apache-2.0 | [Noto](https://github.com/notofonts), [Noto Emoji](https://github.com/google/fonts/tree/main/ofl/notoemoji), [Material](https://github.com/google/material-design-icons) |
| Montserrat, Font Awesome 5 Free | LVGL's built-in font in the firmware | SIL Open Font License 1.1 | [Montserrat](https://github.com/JulietaUla/Montserrat), [Font Awesome](https://github.com/FortAwesome/Font-Awesome/tree/5.x) |
| esp-sr, esp_audio_codec, esp_audio_effects, esp_image_effects, esp_new_jpeg, gmf_fft | Echo cancellation, Opus, resampling and pictures in the firmware, partly as compiled libraries. gmf_fft is only needed to build | Espressif's modified MIT licence: free to use, only with Espressif products. Which third-party code is inside is open, among it WebRTC and the version of Opus | [Espressif component registry](https://components.espressif.com) |
| esp-dsp, dl_fft, mqtt, esp_codec_dev, esp_lvgl_port, esp_lcd_ili9341, button, led_strip, cmake_utilities | Drivers and helpers in the firmware | Apache-2.0, dl_fft MIT and Apache-2.0, message code of mqtt BSD-3-Clause | [Espressif component registry](https://components.espressif.com) |
| PyAV (FFmpeg with libopus) | Opus audio for bodies in the core | BSD-3-Clause, bundled FFmpeg LGPL-2.1 | [PyAV](https://github.com/PyAV-Org/PyAV) |
| build123d | Building the case (development only) | Apache-2.0 | [build123d](https://github.com/gumyr/build123d) |
| VTK | Case preview images (development only) | BSD-3-Clause | [VTK](https://vtk.org) |

The exact versions of the firmware's components are in [idf_component.yml](../hardware/firmware/xiaozhi/idf_component.yml). Checked on 2026-12-23 for the pinned versions (decision 112):

- All of them were public for at least 7 days. xiaozhi-fonts 2.0.1 and dl_fft 0.8.1 were newer and not taken.
- Their readable source code contains no usage statistics, internet time or downloads of their own. What the firmware itself could contact and how that is closed is listed under [what the firmware can reach](devices.md#what-the-firmware-can-reach).
- The package xiaozhi-fonts names the Noto fonts as its source but contains no copy of the Open Font License. The licence texts and copyright notices found for the fonts and the other parts of a local check image are in [hardware/firmware/notices](../hardware/firmware/notices/README.md), with the evidence, the open points with who can settle each, and the limits of the check (2026-12-24, decision 114). `python hardware/firmware/notices.py` compares them offline with the pinned sources, and with `--build` with a finished build. `python hardware/firmware/read_build.py` reads from a finished build which headers have code in it. That is no clearance to pass on an image, and none may be passed on while a point is open. `notices.py --release` fails as long as that is so.
- That image also contained GCC's runtime library, under GPL-3.0-or-later with the GCC runtime library exception: 32 compiled objects, and code from 54 headers of libstdc++ in 52 objects compiled here. Whether the conditions of the exception are met is open, so both are recorded as a finding and not accepted. Two of these headers also name the Boost Software License 1.0, which is recorded as a finding until its admission is decided.
- Its list of certificate authorities comes from Mozilla's `certdata.txt`, which is under MPL-2.0. This concerns that list, not the whole firmware.
- Pebbo does not distribute firmware images. The libraries under Espressif's licence may only be used with Espressif chips, which the BOX-3 has. They cannot be read as source code; that they reach nothing rests on the network check in Pebbo's board code and on the search of the finished program for addresses.

Voices in the Kyutai voice collection marked as non-commercial (Expresso, EARS) must not be used as Pebbo defaults.

## Licence check of the dependencies

Checked on 2026-11-21 with the installed packages of the core and `pnpm licenses list --prod`:

- The web app's runtime dependencies are MIT licensed. The libraries the phone app uses at runtime (listed above) are MIT licensed, except `rtl-detect` (BSD-3-Clause). The Expo CLI and Metro, which build the phone app, bring build tools under other permissive licences (Apache-2.0, BSD, ISC, BlueOak-1.0.0, 0BSD, Unlicense, CC0, CC BY 4.0 for the caniuse-lite data, Python-2.0 for argparse), lightningcss (MPL-2.0, unmodified) and node-forge (BSD-3-Clause or GPL-2.0, used under BSD-3-Clause). None of these build tools ends up in the app (checked on 2026-11-21 with `pnpm licenses list --prod --filter @pebbo/mobile`).
- All Python dependencies are under permissive licences (MIT, BSD, Apache-2.0, ISC, PSF and similar), with two exceptions that are allowed:
  - `num2words` (LGPL), used unmodified as a library by the speech pipeline. Pebbo does not bundle or change it.
  - NVIDIA's CUDA runtime packages (`nvidia-cublas-cu12`, `nvidia-cudnn-cu12`, `nvidia-cuda-nvrtc-cu12`, NVIDIA licence), installed only with the optional `gpu` extra on the user's machine and never redistributed by Pebbo.
- No GPL code is bundled. This is about what Pebbo publishes. For the runtime objects of GCC in a locally built firmware image see [above](#software-for-the-body-and-the-case). The firmware's own licence (MIT) and the hardware licence (CERN-OHL-P v2) are compatible with the Apache-2.0 code.

## Development aids

| Component | Used for | Licence | Source |
| --- | --- | --- | --- |
| Matt Pocock's skills (27 skills in `.agents/skills/`) | Instructions for coding agents working on this repository: grilling, specs and tickets, TDD, code review, debugging and more. Text only; not part of Pebbo. | MIT | [mattpocock/skills](https://github.com/mattpocock/skills) |

