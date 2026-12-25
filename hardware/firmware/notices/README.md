# Notices of the body firmware

What was found in a BOX-3 image made by [build_firmware.py](../build_firmware.py), and the licence texts and copyright notices that go with it. Checked on 2026-12-24 with one local check image (a core on 127.0.0.1). The lists of headers are those of the check image of 2026-12-25, which has the same object files.

| File | Contents |
| --- | --- |
| [inventory.json](inventory.json) | The parts found: version, licence, copyright, source, the object files and headers each entry stands for, and the evidence. Also what was not found in the image, and the open points |
| [objects.txt](objects.txt) | Every object file that the linker took into the program or the bootloader of that image |
| [texts/](texts/) | The licence texts and notices, unchanged from the packages or their official sources, with checksums in the inventory. A few are taken from the headers of source files, without the comment signs |
| [headers.txt](headers.txt) | Every header the compiler read for an object in that image, with the licences it states itself |
| [header-code.txt](header-code.txt) | The headers with instructions in that image: the licences and copyright lines each states itself, and its objects with bytes |
| [header-notices.txt](header-notices.txt) | The different notices in all these headers by paragraph, with the texts that have the same words, and what no text has |
| [notices.py](../notices.py) | The check, and one file with all notices |
| [read_build.py](../read_build.py) | Makes the three lists of headers from a finished build, or compares them with it |

```sh
python hardware/firmware/notices.py
python hardware/firmware/notices.py --build hardware/firmware/build/xiaozhi --write NOTICES.txt
python hardware/firmware/notices.py --build hardware/firmware/build/xiaozhi --release
```

The first line needs no build and also runs in the core's tests. A new commit, component version, asset file or a changed text stops it until the inventory was checked again. The second one also reads the linker's records of a finished build: its object files must be exactly those in `objects.txt`, and fonts, sounds and pages must be the checked files. A record that ends early or has a line that is not understood is an error. The third one ends with an error while anything forbids passing an image on: an open point, a licence that is only recorded as a finding, or no build to compare. It does not run `read_build.py --check`, which must have passed for the same build as well, see [below](#how-the-check-build-was-read). All of them work offline and change nothing in the build.

A new object file therefore stops the check even in a known library. Look up what it is and which licence it has, add an entry if it needs one, and only then add it to `objects.txt`.

The same holds for headers. An object compiled here can contain code from a header of another package, so every line of `header-code.txt` must be covered by an entry:

- `headers` in an entry names the headers it stands for, or their folder. The licences that a header states must be those of its entries, and of alternatives (`OR`) one is enough. If one of the alternatives is under the GPL, the entry must also name the open point about the choice; between permissive ones, such as `Apache-2.0 OR MIT`, the check does not ask for that. Its copyright lines must be in their texts. For Apache-2.0 the holder's name in the entry is enough.
- `header_objects` names the objects that contain code from these headers and that `objects` of the same entry does not name. It must be exactly the list that `header-code.txt` gives.

A header with a copyright line but no terms of its own (`no terms` in `headers.txt`) must be under `headers_without_terms` in the inventory, with the place of its terms. A header that can only be used under the GPL stops the check even without instructions in the image, except the compiler's own headers under the recorded GCC runtime exception.

`evidence` says only what was read. What is concluded from a name, a compiler mark or a likeness is in the open points, and `open` in the entry names the point. The check stops at words of doubt in `evidence`, and at an entry whose `evidence` calls something open without naming a point, but it cannot tell whether a sentence is true. All of them were held against their sources by hand on 2026-12-24.

## Fonts and symbols in the image

| Font | Where | Licence |
| --- | --- | --- |
| Noto Sans, Noto Sans SC, TC, JP, KR, Thai and Arabic, 20 px | Basic characters in the program, the common ones in the assets | OFL-1.1, if they are the published fonts (open) |
| Noto Emoji (one colour), 30 px, 21 characters | Program | OFL-1.1, if it is the published font (open) |
| Material Symbols Outlined, 20 and 30 px | Program | Apache-2.0, if it is the published font (open) |
| Montserrat Medium with Font Awesome 5 Free, 14 px | Program, LVGL's default font | OFL-1.1 |
| Four icons with the drawings of Feather's | Wi-Fi setup page | MIT, if they are Feather's (open) |

Noto Color Emoji is not in the image. Pebbo's own faces take its place.

## What this does not say

A passed check means that a build has the same object files as the one image that was looked at. It is no proof that the inventory is complete, no statement about the licence of the firmware as a whole, and no permission to pass on an image.

The check cannot see:

- fonts or other content inside an object file whose name does not show it. It goes by names such as `font_..._20_4` and `.ogg`
- third-party code inside Espressif's compiled libraries, or copied into a file without a notice
- what an object took from a header other than instructions, see [below](#how-the-check-build-was-read)
- a finished image. It compares the names of the packed assets and the font, and does not check that the linker's records belong to a particular image
- whether an attribution is right. That was done by reading

The `gaps` in the inventory are open, among them the versions of the Noto and Material fonts, the origin of the spoken prompts and the wording of 12 texts for which no pinned source is on the machine. Each names who can settle it:

| `who` | Meaning |
| --- | --- |
| a download after an audit | A public source that was not on the machine, such as the sources of the compiler package. Nothing is downloaded before its origin and contents were checked |
| the maker | Only whoever made the part can say, for example Espressif for its compiled libraries |
| this project | The files are here, but nobody has read them for this yet |
| the owner | A decision of Pebbo's owner, such as whether code under the GCC runtime exception or Boost's licence is accepted at all, and which licence is used where a file offers several |

No image may be passed on while a point is open. The check says so every time and refuses a point that names nobody. The list of points may only be empty if no entry names one, no finding is left and every text was compared; a missing list is an error. To accept a finding, or to settle the choice of a licence, the check itself has to be changed, with a decision.

Several of Espressif's libraries may only be used with Espressif's chips. Three parts need care:

- **Runtime library of GCC.** It is in the image in two ways: 32 compiled objects of libstdc++ and libgcc, and code from 54 headers of libstdc++ in 52 objects of the firmware's own code and packages. The entry lists both apart. They are recorded as a finding under `GPL-3.0-or-later WITH GCC-exception-3.1`, not accepted: Pebbo's rule against bundled GPL code is unchanged. The [exception](texts/gcc-runtime-exception-3.1.txt) covers only files that carry its notice, and only if all target code came from eligible compilation processes (sections 0 and 1). It allows no general presumption (section 2). All 54 headers carry the notice. For each of the 32 objects the entry names the files, 48 in all, that the line tables give as the origin of its instructions. There the notice was read for 18 of them: one source in GCC 15.2.0 and 17 headers in the copies the compiler package installs. The other 30 are sources that the package does not contain. Whether all code came from eligible compilation processes is open as well: the objects' compiler marks are recorded, but a mark proves no process. The check refuses any other runtime object and any other entry under this licence.
- **Boost code in libstdc++.** Two of these headers, `bits/shared_ptr.h` and `bits/shared_ptr_base.h`, are based on Boost and also name the [Boost Software License 1.0](texts/boost-shared-ptr.txt). It is not among the project's accepted licences yet, so it is a finding as well, for these two headers only.
- **Certificate authorities.** The list made from Mozilla's `certdata.txt` is the part under [MPL-2.0](texts/mpl-2.0.txt), not the firmware around it. For a covered part in executable form, section 3.2 asks that its source form is available and that recipients are told how to get it. How that would be done is open.

## How the check build was read

[read_build.py](../read_build.py) reads the records of a finished build and makes the three lists of headers. It works offline, changes nothing in the build and needs the sources the build was made from: the folder of the firmware, the pinned ESP-IDF and the pinned compiler package. It finds them through the build's own `project_description.json`. It refuses a firmware or an ESP-IDF at another commit, and an ESP-IDF with changed tracked files. The compiler package is only recognised by the version in its `package.json`, and changed files in the firmware's folder are not noticed. It runs `git` to check the pinned commits and `readelf` from that compiler package, and no other program.

```sh
python hardware/firmware/read_build.py --build hardware/firmware/build/xiaozhi --check
```

`--check` compares with the lists kept here, `--write` writes them anew. The same build always gives the same lists, with names relative to the three sources. Input that is missing, ends early or is not understood is an error. It does six things:

1. **Headers read.** Ninja's records (`.ninja_deps`) name the headers the compiler read for each object: 1830 headers for the 740 objects compiled in the check build, in `headers.txt`. An assembler file may have no record there. None was without one in the check build; the output counts and names any.
2. **Headers with code.** The line tables (`.debug_line` of the program and the bootloader) say which file each instruction came from, and the linker's records in which object it lies: 151336 bytes from 222 headers in 361 objects, in `header-code.txt`. An inline function that several objects brought along is in the image once and counts once.
3. **Words of the headers.** The paragraphs of all these headers that state terms are compared with the texts, in `header-notices.txt`. Five paragraphs and 64 copyright lines are in no text, all from headers without code in the image.
4. **Source files.** The licences and copyright lines of the files compiled here must be in the entries of their objects: 546 of the 723 files have some, 177 have none. 23 more objects have no source but a file that the build wrote itself, around the sounds, the pages of the Wi-Fi setup and the certificate list; these have entries of their own, and the output names the objects.
5. **Runtime objects.** The files that the line tables name for the 32 runtime objects of GCC must be those in the inventory.
6. **Wording of the texts.** Each text with a `compared` record in the inventory must have the wording of the local files named there, which are identified by git blob or SHA-256. A caption above a section, or a name in brackets behind a line, says which file it is from.

Limits of the line tables:

- They show instructions only. A constant, a macro or the layout of a structure taken from a header leaves no trace of the header, so one that is only in `headers.txt` may still have shaped the image.
- For code from a macro they name the file that uses the macro, not the header that defines it.
- 631 of the 1371 objects came compiled, from Espressif's libraries and the compiler package. Which headers were read for them is not known, and some of them have no line tables.
- A header's licence is read from its own words. 20 of the headers read have a copyright line or a pointer to a file `LICENSE`, but no terms, and 386 say nothing at all. That these are under the licence of their package is concluded from where they are. A header with terms that are not known, with an SPDX line that is not fully understood or names a licence outside `KNOWN` in `notices.py`, or with a copyright line without a holder, is `not recognised`, and the check refuses it. The same holds for source files. Other copyright lines are only seen at the beginning of a line or comment.

The compiler mark (`.comment`), the names of functions and the text in the data of compiled libraries were read once by hand. A mark or a name is what a file says about itself, not proof of an origin.

The C library is the one in the compiler package, so [its text](texts/picolibc.txt) is that package's `COPYING.picolibc`, not the copy in ESP-IDF, which is from another state of picolibc.

Pebbo publishes no images. See [decision 114](../../../docs/decisions.md).
