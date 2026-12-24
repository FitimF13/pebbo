# Notices of the body firmware

What is inside the BOX-3 image that [build_firmware.py](../build_firmware.py) makes, and the licence texts and copyright notices that belong to it. Checked on 2026-12-24 with a local check image (a core on 127.0.0.1).

| File | Contents |
| --- | --- |
| [inventory.json](inventory.json) | Every part of the image: version, licence, copyright, source, the objects it covers and the evidence. Also what is not in the image, and what could not be established |
| [texts/](texts/) | The licence texts and notices, unchanged from the packages or their official sources, with checksums in the inventory. A few are taken from the headers of source files, without the comment signs |
| [notices.py](../notices.py) | The check, and one file with all notices |

```sh
python hardware/firmware/notices.py
python hardware/firmware/notices.py --build hardware/firmware/build/xiaozhi --write NOTICES.txt
```

The first line needs no build and also runs in the core's tests: a new commit, component version or font stops it until the inventory was checked again. The second one reads the linker's records of a finished build. Everything with at least one byte in the program or the bootloader must have an entry, and each font, sound, page and certificate list one of its own. Both work offline and change nothing in the build.

## Fonts and symbols in the image

| Font | Where | Licence |
| --- | --- | --- |
| Noto Sans, Noto Sans SC, TC, JP, KR, Thai and Arabic, 20 px | Basic characters in the program, the common ones in the assets | OFL-1.1 |
| Noto Emoji (one colour), 30 px, 21 characters | Program | OFL-1.1 |
| Material Symbols Outlined, 20 and 30 px | Program | Apache-2.0 |
| Montserrat Medium with Font Awesome 5 Free, 14 px | Program, LVGL's default font | OFL-1.1 |
| Four Feather icons | Wi-Fi setup page | MIT |

Noto Color Emoji is not in the image. Pebbo's own faces take its place.

## What this does not say

A passed check means that the inventory is complete for that build. It does not allow anyone to pass on an image:

- The points under `gaps` in the inventory are open, above all the versions of the Noto and Material fonts, the origin of the spoken prompts, and third-party code inside Espressif's compiled libraries.
- Several of these libraries may only be used with Espressif's chips.
- The image contains the runtime libraries of GCC. They are under the GPL with an exception that allows programs under other terms.
- The list of certificate authorities is under MPL-2.0, so whoever passes on an image must also say where its source is. Pebbo's firmware opens no TLS connection and could do without the list.

Pebbo publishes no images. See [decision 114](../../../docs/decisions.md).
