# Pebbo hardware

Pebbo's body: an Espressif ESP32-S3-BOX-3 in a 3D-printed case shaped after the [concept image](../lieferung-fm/), a warm LED ring, glowing wings and a glowing cap. The body is a thin client: it streams sound to the Pebbo core on the home network and plays Pebbo's voice. Everything else runs in the core. Hardware designs are licensed under [CERN-OHL-P v2](LICENSE).

![Pebbo case next to the concept](case/comparison.png)

Top row: the concept. Bottom row: the printed case from the same sides (rendered from the STL files).

| Folder | Contents |
| --- | --- |
| [case/](case/) | Parametric case (`pebbo_case.py`, build123d), STL files in `case/print/` (STEP files are written there by the script), a fit check, an offline check of the STL files and preview renders |
| [print-list.md](print-list.md) | Print list, findings of the offline check and open measurements |
| [firmware/](firmware/) | Pebbo's board code for the open [xiaozhi-esp32](https://github.com/78/xiaozhi-esp32) firmware, the pinned build, its checks and a simulator that runs it on a computer |

Setting up a body (flashing, Wi-Fi, pairing) is described in [docs/devices.md](../docs/devices.md).

## Why these parts

- **ESP32-S3-BOX-3** (Espressif): display, two microphones, speaker, mute button and, most importantly, echo cancellation on the device with a hardware loopback. Pebbo can listen while it speaks, so it can be interrupted. It is the reference board of the xiaozhi firmware and needs no soldering. Its glass, speaker box and microphone covers are glued in and tuned by Espressif, so the case is built around the closed unit.
- **BOX-3 BRACKET** (in the standard kit): the BOX-3 plugs into it, and it gives the BOX-3 its power and has a free GPIO on a PMOD header for the data line of the lights. The header has 3.3 V only, no 5 V.
- **WS2812B lights**: a 24-LED ring in the base, one LED in each wing and one under the cap, all on one data line.

Because the BOX-3 (66 x 61 mm) is taller than the display in the concept, the whole case keeps the concept's proportions at 1.3 times its size: about 175 mm tall, the head 114 mm wide.

## Shopping list (Switzerland, prices checked on 2026-11-20)

**Do not order from this list yet.** The mount of the BRACKET has to be designed anew, and the wiring is [not settled](#power-and-wiring). Both will change the screws, inserts and electrical parts.

| Part | Qty | About CHF | Where | Notes |
| --- | --- | --- | --- | --- |
| Espressif ESP32-S3-BOX-3 (standard kit, includes the BRACKET) | 1 | 47 | [Mouser CH](https://www.mouser.ch/c/?q=ESP32-S3-BOX-3) (part 356-ESP32-S3-BOX-3) | Not the BOX-3B: it lacks the BRACKET |
| WS2812B ring, 24 LEDs, 65.5 mm outside, 52.3 mm inside | 1 | 18 to 27 | [Bastelgarage](https://www.bastelgarage.ch) ring set, or Adafruit 1586 at [Digitec](https://www.digitec.ch) | Other rings fit if they are about 66 mm across, see `LED_RING_*` in `pebbo_case.py` |
| WS2812B single LED on a round 10 mm board | 3 | 3 | Bastelgarage | Two wings and the cap |
| USB-C power supply, 5 V 3 A (for example Apple 20 W) | 1 | 20 | Digitec | The BOX-3 needs 5 V 2 A, the lights up to 0.3 A at Pebbo's brightness |
| USB-C socket breakout with screw terminals | 1 | 4 | Bastelgarage or AliExpress | Sits in the back of the base: 5 V in. Which one is open: it needs a 5.1 kΩ resistor on each CC pin, or a USB-C supply stays off |
| USB-C plug with open wires (or a short USB-C cable cut in half) | 1 | 5 | Bastelgarage or AliExpress | Feeds the BRACKET from the breakout |
| M3 heat-set inserts (4.2 mm hole) | 11 | 15 (set) | Bastelgarage insert set | 3 in the torso bottom, 4 in the head floor, the rest belonged to the wrong mount of the bracket |
| M3 screws: 3 x M3x40, 4 x M3x8, 2 x M3 with nuts and washers (bracket, length still open), 2 x M3x12 set screws without a head (as dowels, length still open) | 11 | 15 (assortment) | Bastelgarage | Low or countersunk heads for the base |
| Silicone wire 3-core 26 AWG, about 1 m, and 4 female jumper wires | 1 | 10 | Bastelgarage | Light chain and the data line to the PMOD header |
| Rubber feet, 10 mm round | 4 | 5 | Any | |
| Filament PLA matte, ivory or cream | 1 kg | 20 | Digitec | Head, torso, wings |
| Filament PLA matte, lavender | 1 kg | 20 | Digitec | Base, cap, mute plunger |
| Filament PETG translucent or "natural" | 1 kg | 20 | Digitec | Glowing ring, wing and cap inlays |
| Filament PLA matte black | 1 kg | 20 | Digitec | Visor |
| **Total body** | | **about 225 to 235** | | Without a printer. Filament is enough for several Pebbos. |
| 3D printer Bambu Lab A1 mini (optional) | 1 | 186 | Digitec | Every part fits its 180 mm bed. Run it in LAN-only mode. Cheaper than three or four print-service orders for a prototype. |

The brain (the computer that runs speech recognition, the language model and the voice) is covered in [docs/devices.md](../docs/devices.md#what-runs-pebbo).

## Printing

**Do not print or order the supplied files yet.** The offline check finds errors in the design that no printer setting repairs. The [print list](print-list.md) names them, and has for each of the 15 parts the quantity, filament, position on the bed, supports and place in the assembly, and what still has to be measured on the bought parts.

Use the [prepared core environment](../docs/development.md#setup). The check runs offline without syncing packages.

```sh
cd core
uv run --offline --no-sync python ../hardware/case/check_print.py
```

It needs no CAD library. Exit 1 means a failure and 3 means only open checks remain. Even exit 0 covers the digital files alone.

To change a size, edit the constants at the top of [case/pebbo_case.py](case/pebbo_case.py) and run it in the CAD environment. All three scripts share this one. Installing it needs the internet, running them does not:

```sh
cd hardware/case
uv venv --python 3.12 .venv
uv pip install --exclude-newer 2026-11-21 build123d==0.13.0 vtk==9.7.2 pillow==13.0.0
.venv/Scripts/python pebbo_case.py      # writes print/*.stl and *.step; .venv/bin/python on Linux and macOS
.venv/Scripts/python check_fit.py       # no part may overlap another or the BOX-3
.venv/Scripts/python render.py          # preview images
```

The date keeps out every package published later, also those that these three install, so the same versions are chosen each time. Whoever raises a version moves the date as well, to at least 7 days before the day of the change.

`check_fit.py` builds the parts anew, places the BOX-3, its bracket and the LED ring and ends with 1 if anything collides or if the dimensions of the BOX-3 or bracket disagree with the maker's. It also ends with 1, with the line `NOT CHECKED`, if a body is empty or not valid, or if the library cannot work out an intersection or gives an impossible volume. It does not notice loose pieces, parts that cannot be put in, or a damaged export. Run `check_print.py` after every export for that. The BOX-3 position is computed: as far forward as the head allows, so its screen sits close to the visor. Seen from 30 degrees above, nothing of the screen is hidden. From 38 degrees (a seated person at a desk), about 2 mm are.

The CAD check rejects the old shelf and an incorrect seating depth even with corrected bracket dimensions. Only the mesh check looks for a wall in the actual parts and follows the screw and board passages through it.

## Assembly

**The supplied case cannot be assembled**, because the bracket has no place in it. This is the order the rest of the geometry asks for. Steps marked with † do not work with the supplied files, and ‡ is not proven, see the [findings](print-list.md#findings-that-block-printing) and [what was not checked](print-list.md#not-checked). Nobody has built it yet. The torso must stay open at the bottom until the head and the wings are on, so the base comes late.

1. **Inserts.** Press M3 heat-set inserts into the three holes under the torso and into the four floor bosses of the head halves.
2. **Wires.** Cut three wires for each of the three single LEDs. Do not solder the LED of the cap yet: its board is wider than the plunger and its guide.
3. **Front of the head.** Glue the visor into the front half from the front. Thread the wires of the cap LED through the mute plunger and out at its side †. Put the plunger into its guide from inside, the flange under the guide.
4. **Bracket** †. Not possible with this case. The bracket belongs in front of an upright wall, held by two level M3 screws with nuts and washers, and its board and sockets reach through an opening to the back. The torso has a level shelf instead.
5. **BOX-3** †. Plug the BOX-3 into the bracket from above. Its height in this case is wrong, because it goes about 15 mm into the bracket and not 1.8 mm.
6. **Head.** Lower the front half over the BOX-3 from above. It cannot come from the front, because a strip of its floor lies behind the BOX-3. Add the back half from behind with the two dowels †. Screw both to the torso with four M3x8 screws from inside the torso (the two front ones †).
7. **Wings, on the table.** Press the glow inlays into the slots from behind †. Thread the wires through the peg, solder them to the LED, lay it into the wing cover and glue the cover in †.
8. **Wings, on the body.** Pull the wires into the torso and glue the pegs into its sockets. This comes after the head, because its halves do not pass the wings.
9. **Base.** Lay the LED ring on the three pillars, LEDs up. Glue the USB-C breakout into the slot at the back. Do not wire or switch on anything yet, see [power and wiring](#power-and-wiring).
10. **Close the body.** Put the glowing ring and the torso on the base and fasten them with three M3x40 screws from under the base.
11. **Cap.** Thread the wires through the floor of the cap and solder them to its LED. Put the LED into its pocket in the cap light and glue the cap light into the cap †. Glue the cap onto the plunger with its two pins in the guide holes.

Pressing the cap is meant to press the BOX-3's mute button. With the supplied plunger it cannot: its tip [rests on the housing](print-list.md#findings-that-block-printing) beside the button. The button switches at each press, the BOX-3 starts with its microphones on, also after a power cut, and its mute light disappears under the head. So from outside nobody can tell whether Pebbo hears.

### Power and wiring

Not settled, and nothing here was built or measured. Someone qualified has to design it before anything is bought, connected or switched on. What is known from data sheets and circuit diagrams:

- The lights take 5 V, which the PMOD header does not have. The planned data line is IO39, on pin 3 of the socket J2. The pin beside it carries USB data.
- A WS2812B at 5 V wants at least 3.5 V as a high data signal, and the ESP32-S3 guarantees 2.64 V. Adafruit [advises a level shifter](https://learn.adafruit.com/adafruit-neopixel-uberguide/best-practices), which is missing in the list.
- The lights must never get data while they have no 5 V, for example when only the socket of the BOX-3 is plugged in to flash it.
- The limit of 0.3 A for the lights exists only in the firmware. All 27 at full white would take about 1.5 A, which together with the BOX-3 is more than a supply of 3 A gives. A fuse, the thickness of the wires and a strain relief for the socket are open.

## Measurements of the bought parts

These numbers are taken over from Espressif's STEP files ([esp-box repository](https://github.com/espressif/esp-box/tree/master/hardware/esp32_s3_box_3_shell)) and drawings:

| Part | Value |
| --- | --- |
| BOX-3 main unit | 66.0 x 61.0 x 16.6 mm, microphone ports 2 x Ø1.8 mm at ±17 mm, 5.5 mm below the top on the front, speaker on the right side, mute button on top |
| BOX-3 BRACKET, dimensioned | For an upright wall: two level M3 holes of 3.3 mm, 60 mm apart, and 9 mm below them the middle of an opening of 66 x 10 mm with round ends (R5) for the board, its USB-C and its PMOD sockets ([template](https://github.com/espressif/esp-box/blob/aae1b7a6d193d968cf53e42f291a60c4ca1c622c/hardware/ESP32-S3-BOX-3-BRACKET_template.PDF)) |
| BOX-3 BRACKET, read from the model | 70.5 mm wide, 18.8 deep, 22.5 high, holes 5.5 mm below its top. The BOX-3 goes in about 15.1 mm. `pebbo_case.py` has it lying down, which is wrong |
| Buttons, read from the model | Mute: about 6.0 x 4.7 mm, level with the top, about 2.5 mm in front of the middle. BOOT and RESET: 17.6 and 42.6 mm below the top, on the left as seen from the front |
| LED ring | 65.5 mm outside, 52.3 mm inside, 3.2 mm thick |

None of them has been measured on a real part. The print list has the [measurements that are still open](print-list.md#measurements-still-open).
