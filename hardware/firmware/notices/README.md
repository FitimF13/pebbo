# Notices of the body firmware

What was found in a BOX-3 image made by [build_firmware.py](../build_firmware.py), and the licence texts and copyright notices that go with it. Checked on 2026-12-24 with one local check image (a core on 127.0.0.1).

| File | Contents |
| --- | --- |
| [inventory.json](inventory.json) | The parts found: version, licence, copyright, source, the object files each entry stands for, and the evidence. Also what was not found in the image, and the open points |
| [objects.txt](objects.txt) | Every object file that the linker took into the program or the bootloader of that image |
| [texts/](texts/) | The licence texts and notices, unchanged from the packages or their official sources, with checksums in the inventory. A few are taken from the headers of source files, without the comment signs |
| [header-code.txt](header-code.txt) | The 221 headers that the line tables of the check build name as the origin of instructions in the image, with bytes and objects |
| [notices.py](../notices.py) | The check, and one file with all notices |

```sh
python hardware/firmware/notices.py
python hardware/firmware/notices.py --build hardware/firmware/build/xiaozhi --write NOTICES.txt
```

The first line needs no build and also runs in the core's tests. A new commit, component version, asset file or a changed text stops it until the inventory was checked again. The second one also reads the linker's records of a finished build: its object files must be exactly those in `objects.txt`, and fonts, sounds and pages must be the checked files. A record that ends early or has a line that is not understood is an error. Both work offline and change nothing in the build.

A new object file therefore stops the check even in a known library. Look up what it is and which licence it has, add an entry if it needs one, and only then add it to `objects.txt`.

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

A passed check means that a build has the same object files as the one image that was looked at. It is no proof that the inventory is complete, no statement about the licence of the firmware as a whole, and no permission to pass on an image.

The check cannot see:

- fonts or other content inside an object file whose name does not show it. It goes by names such as `font_..._20_4` and `.ogg`
- third-party code inside Espressif's compiled libraries, or copied into a file without a notice
- notices that stand only in included header files. What was read from the check build is in the open points and in `header-code.txt`; the check does not repeat that reading
- a finished image. It compares the names of the packed assets and the font, and does not check that the linker's records belong to a particular image
- whether an attribution is right. That was done by reading

The `gaps` in the inventory are open, among them the versions of the Noto and Material fonts and the origin of the spoken prompts. Each names who can settle it:

| `who` | Meaning |
| --- | --- |
| a download after an audit | A public source that was not on the machine, such as the sources of the compiler package. Nothing is downloaded before its origin and contents were checked |
| the maker | Only whoever made the part can say, for example Espressif for its compiled libraries |
| the owner | A decision of Pebbo's owner, such as whether code under the GCC runtime exception is accepted at all |

No image may be passed on while a point is open. The check says so every time and refuses an inventory without open points, or with a point that names nobody.

Several of Espressif's libraries may only be used with Espressif's chips. Two parts need care:

- **Runtime objects of GCC.** 32 objects of libstdc++ and libgcc are in the image. They are recorded as a finding under `GPL-3.0-or-later WITH GCC-exception-3.1`, not accepted: Pebbo's rule against bundled GPL code is unchanged. The [exception](texts/gcc-runtime-exception-3.1.txt) covers only files that carry its notice, and only if all target code came from eligible compilation processes (sections 0 and 1). It allows no general presumption (section 2). The entry names, per object, the 48 files that the line tables give as the origin of its instructions. The notice was read for 18 of them: one source in GCC 15.2.0 and 17 headers in the copies the compiler package installs. The other 30 are sources that the package does not contain. Whether all code came from eligible compilation processes is open as well: the objects' compiler marks are recorded, but a mark proves no process. The check refuses any other runtime object and any other entry under this licence.
- **Certificate authorities.** The list made from Mozilla's `certdata.txt` is the part under [MPL-2.0](texts/mpl-2.0.txt), not the firmware around it. For a covered part in executable form, section 3.2 asks that its source form is available and that recipients are told how to get it. How that would be done is open.

## How the check build was read

Besides the linker's records, three kinds of records of the check build were read once, with a few lines of Python and no foreign tool. The numbers are in the inventory; `notices.py` does not repeat the reading.

- **Dependency records** (`.ninja_deps`): the headers the compiler read for each object. Being read does not mean that anything of a header is in the image.
- **Line tables** (`.debug_line` of the program and the bootloader): which file each instruction came from. Each address range was assigned to its object through the linker's records. They show instructions only, not constants, macros or data layouts.
- **Compiled libraries**: the compiler mark (`.comment`), the names of defined functions and the text in the data of each linked object. A mark or a name is what a file says about itself, not proof of an origin.

The C library is the one in the compiler package, so [its text](texts/picolibc.txt) is that package's `COPYING.picolibc`, not the copy in ESP-IDF, which is from another state of picolibc.

Pebbo publishes no images. See [decision 114](../../../docs/decisions.md).
