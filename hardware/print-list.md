# Print list

**State on 2026-12-24: not ready for printing.** The 15 supplied STL files are complete, and the parts have the size the source gives them as far as that could be checked. But one file is damaged, and the design has errors that stop the assembly. A new CAD export has to come first, so nothing should be printed or ordered from these files.

Everything here comes from a digital check of the files in [case/print/](case/print/) with [`check_print.py`](case/check_print.py). No part was printed, and no bought part was measured. Repeat it with:

```sh
cd core
uv run python ../hardware/case/check_print.py
```

| Result | Meaning | Supplied files |
| --- | --- | --- |
| `ok` | measured and within its limits | 97 |
| `FAIL` | measured and wrong, or something needed is missing | 17 |
| `open` | could not be checked, which is not a pass | 9 |
| `note` | a measured value without a limit | 4 |

It ends with 0 only if everything is `ok` or a `note`, with 1 if something failed, and with 3 if nothing failed but something is open. For these files it ends with 1. The tests of the core pass all the same: they show that the check finds the defects, not that the parts are good.

## Findings that block printing

The first column has the names the check prints. A test compares them with this table.

| Check | Evidence | What it means | Needed in the CAD |
| --- | --- | --- | --- |
| `mesh:wing_cover_right` | 693 triangles, an odd number, which no closed surface can have. 499 edges at the rim of a hole, and 8 more where triangles do not fit together | The file is no closed solid. A slicer fills it by guessing or drops walls | Export it again, or mirror the left cover |
| `pieces:head_front`, `pieces:head_back` | Four separate pieces in each half: the ribs that should centre and press the BOX-3, and the bosses for the dowels. The side ribs end 14 mm before the wall of the head | They would be printed in the air. The two rear ribs also stand 1.2 mm out of the split face, so the back half would lie on them | Join ribs and bosses to the wall. A rear rib has to reach past the split face to touch the BOX-3, so put it on the front half or choose another position on the bed |
| `hold:BOX-3 left`, `hold:BOX-3 right`, `hold:BOX-3 back` | Nothing that is attached to the head stands near these sides of the BOX-3 | Inside the head, only the visor in front keeps it in place. Taking the loose ribs away would not cure this | As above. The speaker is on the right side of the BOX-3, so a rib joined to the wall there must leave a way for the sound |
| `pins:head` | A 12 mm dowel reaches 4.5 mm into the BOX-3 (32 mm³ each). The hole in the front half is only 1.2 mm deep, half the dowel needs 6 mm | The halves cannot be closed over the dowels. A normal M3x12 screw does not go in either: its head is wider than the 3.2 mm hole | Move the dowels beside or above the BOX-3, with deep enough holes in both halves |
| `path:cap_light/cap` | The light (68 x 52 mm) lies in a hollow that is closed all around | The light cannot be put into the cap, and supports inside cannot come out | Split the cap into dome and floor |
| `gap:cap_light/cap` | At one point near the top both surfaces touch instead of being 0.3 mm apart. The flat triangles of the export lie up to 0.47 mm inside the curves of cap and light, although the export asks for 0.02 mm | The parts jam or need sanding. The source itself leaves room | Export these curved surfaces finer, and find out why the tolerance has no effect on them |
| `path:wing_glow_left/wing_left`, `path:wing_glow_right/wing_right`, `path:wing_cover_left/wing_left` | A 1.6 mm wall closes the back of both wings, although the source calls them open at the back | Inlays, LED and cover cannot be put in | Cut the hollow through to the back |
| `gap:wing_glow_left/wing_left`, `gap:wing_glow_right/wing_right` | Each file has two pieces as expected, but both belong to the upper slot: the inlay and its lip, 0.3 mm apart. Nothing is there for the lower slot | The lower slots stay open, and the lips hold on to nothing. The function in the source keeps the two largest pieces, and these are the wrong ones | Join each lip to its inlay, so that two pieces are two inlays |
| `tool:front left head screw`, `tool:front right head screw` | Below these screws are the torso's floor, the shelf of the bracket and the bracket itself. The floor is open only up to 36 mm from the middle, the screws are 42 mm away | No straight screwdriver reaches them. The two rear screws are free | Moving the screws or cutting the shelf is not enough, because beside the BOX-3 no place is above the opening. It takes passages through shelf and floor, or another way to fasten the front |
| `mute:wires` | The opening at the side of the plunger is 4.0 mm high and lies completely inside the guide, 0.35 mm from its wall | The wires of the cap light cannot leave the plunger | Cut a slot into the guide or shorten it. Below the guide there is no room: the flange fills the 2 mm there |

## Not checked

These are no passes. Each one needs what the last column says.

| Check | Why it is open | Needed |
| --- | --- | --- |
| `origin` | Nothing next to the files says which state of the source they were exported from. A correction made only in the source would go unnoticed | `source.sha256` written with the export |
| `pieces:wing_cover_right`, `overlap:wing_cover_right`, `gap:wing_cover_right/wing_right`, `path:wing_cover_right/wing_right`, `print:wing_cover_right` | A mesh that is not closed has no inside to measure. A mirrored left cover would fit, but would not go in either | A closed file |
| `gap:mute_plunger/head_front`, `gap:cap/mute_plunger` | Measured 0.35 and 0.15 mm on each side. The source has these clearances only as differences of radii inside its functions, so there is nothing to compare them with | `PLUNGER_GUIDE_GAP` and `PLUNGER_CAP_GAP` in the source |
| `path:bracket/torso` | The bracket goes in neither straight from above (414 mm² in the way) nor straight from below. Lying flat it does not pass the opening in the floor either: 74.0 mm across its corners against 72.4 mm. The source gives no tilted way, so none was checked | `BRACKET_WAY` in the source, see [below](#for-a-new-export), or a wider opening |

## Parts

One of each. PLA is matte PLA. "Rotate" turns the file from its place in the assembly, right-handed around the axes of the file, in this order. The volume is that of the solid, without infill. Settings for all: 0.2 mm layers, 3 walls, 15 % gyroid infill, textured PEI plate. Every part fits a 180 mm bed. "No finding" is about the file alone and no release for printing: a repair of the other parts can change these too.

| Part | Qty | Filament | On the bed | Rotate | Size on the bed (mm) | Volume (cm³) | Supports | Assembly step | State |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `base` | 1 | PLA lavender | flat bottom down | none | 123 x 123 x 35 | 75.1 | none, only short bridges over the recesses for screws, feet and USB-C | 9 | no finding |
| `ring` | 1 | PETG translucent | flat | none | 105 x 105 x 5 | 32.5 | none | 10 | no finding |
| `torso` | 1 | PLA cream | floor down | none | 111 x 111 x 46 | 67.7 | needed inside, under the bracket's shelf and the top plate (about 62 cm² of level ceilings), and in the wing sockets. They come out through the 72 mm opening in the floor | 4 | **blocked** (two screws, way in for the bracket open) |
| `head_front` | 1 | PLA cream | split face down | X -90° | 114 x 73 x 31 | 22.4 | needed in the visor opening and under steep surfaces | 3, 7 | **blocked** |
| `head_back` | 1 | PLA cream | split face down | X +90° | 114 x 74 x 64 | 44.3 | needed under steep surfaces inside | 7 | **blocked** |
| `visor` | 1 | PLA black | glass side down | X -90° | 86 x 42 x 12 | 8.3 | none | 3 | no finding |
| `cap` | 1 | PLA lavender | pins down | none | 73 x 57 x 25 | 21.4 | needed under the whole floor, because only the two pins touch the bed (17 mm²) | 11 | **blocked** |
| `cap_light` | 1 | PETG translucent | flat floor down | none | 68 x 52 x 14 | 24.9 | none, the LED pocket is a bridge of 11 mm | 11 | **blocked** |
| `mute_plunger` | 1 | PLA lavender | standing, flange below | none | 10 x 10 x 21 | 0.6 | none, but a brim: it stands on 31 mm² | 3 | **blocked** (wire opening) |
| `wing_left` | 1 | PLA cream | front down | Z +18°, Y -22°, X +90° | 64 x 33 x 12 | 6.9 | needed under the rounded edge and the peg | 7, 8 | **blocked** |
| `wing_right` | 1 | PLA cream | front down | Z -18°, Y +22°, X +90° | 64 x 33 x 12 | 6.9 | as on the left | 7, 8 | **blocked** |
| `wing_cover_left` | 1 | PLA cream | outer side down, LED pocket up | Z +18°, Y -22°, X -90° | 50 x 29 x 2 | 1.4 | none | 7 | file closed, does not go in |
| `wing_cover_right` | 1 | PLA cream | outer side down, LED pocket up | Z -18°, Y +22°, X -90° | 50 x 29 x 2 | 1.4 (as on the left) | none | 7 | **blocked**, damaged file |
| `wing_glow_left` | 1 | PETG translucent | wide lip down | Z +18°, Y -22°, X -90° | 22 x 9 x 3 | 0.3 | needed as supplied, because the inlay hangs 0.3 mm above its loose lip | 7 | **blocked**, lower inlay missing |
| `wing_glow_right` | 1 | PETG translucent | wide lip down | Z -18°, Y +22°, X -90° | 22 x 9 x 3 | 0.3 | as on the left | 7 | **blocked**, lower inlay missing |

The steps are those in the [assembly](README.md#assembly).

## What passes, in numbers

| Subject | Result in the files | In the source |
| --- | --- | --- |
| Outer sizes and places of base, ring, torso, head, visor, cap, plunger and wings, each side by itself | at most 0.17 mm off (visor) | outlines in `pebbo_case.py` |
| Cap light, left cover | checked by their fit in cap and wing. The size of the right cover is only compared with the left one | |
| Room around the BOX-3 | 0.30 mm in torso, head and visor | 0.3 mm |
| Cap's pins in the head | 0.15 mm on each side of each pin | half of `FIT` |
| Visor in the head | 0.30 mm | 0.3 mm |
| Wing pegs in the torso, left cover in its wing | 0.28 to 0.30 mm | 0.3 mm |
| Screw holes, insert holes | 3.40 mm, 4.20 mm | 3.4 mm, 4.2 mm |
| M3x40 through base and ring | 3.4 mm in an insert hole 4.0 mm deep | |
| M3x8 through the torso's top plate | 5.0 mm in insert holes 6.5 mm deep | |
| Both microphone ports | free up to the glass, 1.5 mm to spare | |
| Sound from the head into the torso | 511 mm² open, more than the 403 mm² of the dot grille. The way from the speaker to this opening is not checked | |
| Order of the assembly | each part named in the steps has a straight way in, except for the findings and open points above | |

A clearance passes only if its narrowest place is neither smaller nor larger than the source says, give or take 0.08 mm for the triangles of the files. That is judged on both sides of each axis across the joint, for each pin and each inlay by itself, and at least 1 mm² on each side has to be that close. Where a joint gets wider away from there is not judged. Whether the clearances are right for a certain printer and filament only a test print shows, above all the 0.15 mm of the cap.

## Weak points that are no errors of the files

- **Mute travel.** The cap can go down 0.70 mm before it touches the head. The plunger starts 0.30 mm above the BOX-3, so 0.40 mm are left for a button that is level with the top. The cap's centre is 22 mm behind the plunger, so pressing it at the back tilts it.
- **Screwing down the bracket.** Its inserts sit in a shelf only 3.0 mm thick, so the insert may be no longer than that. The screws must come from above through the bracket, and the BOX-3 then stands above their heads. If the bracket's holes run through its full floor, M3x8 is too short.
- **Order of head and wings.** Once the wings are glued on, the halves of the head no longer slide in from behind: about 4 mm² of each wing are in the way. So the wings come after the head, and their wires must be pulled in while the torso is still open at the bottom.
- **Sound.** The speaker is on the right side of the BOX-3. Whether its sound reaches the opening behind the BOX-3 depends on its exact place and on the ribs to come.
- **USB-C breakout.** Behind the slot (13.0 x 7.0 mm) there are only 10.8 mm to the column of the rear screw. Nothing but glue holds the breakout against the force of plugging in.
- **Bracket's plugs.** Next to it are 11.4 mm on each side, 13.1 mm in front and 62.8 mm behind. A straight plug with its cable fits only behind.
- **LED ring.** It lies on three pillars that do not hold it sideways, and its LEDs have no gap to the glowing ring. A ring thicker than 3.2 mm, solder joints included, keeps the base from closing.
- **Wings.** Their pegs are glued only into the 2.4 mm wall of the torso.

## Measurements still open

These need the real parts. Until then, the numbers in the source are assumptions taken from drawings.

| Measure | Assumed | Decides |
| --- | --- | --- |
| BOX-3: width, height, depth, also at its widest point | 66.0 x 61.0 x 16.6 mm | all room around it |
| BOX-3: place of the mute button, how far it stands out, how far it must be pressed | middle of the top, level with it, unknown travel | plunger length, cap travel |
| BOX-3: place of the speaker on the right side | unknown | ribs beside it, way of the sound into the torso |
| BOX-3: place of the two microphone ports | ±17 mm, 5.5 mm below the top | window of the visor |
| Bracket: size, depth of its pocket | 70.5 x 22.5 x 18.8 mm, 1.8 mm | height of the BOX-3, shelf |
| Bracket: which face is the front, place of its holes, whether they have a thread or a recess for the head, thickness there | 60 mm apart, 6.5 mm off the middle | inserts, screw length and direction |
| Bracket: place and direction of USB-C and PMOD, length of the plugs | unknown | room for plugs and wires |
| LED ring: outside, inside, thickness with LEDs and solder | 65.5, 52.3, 3.2 mm | pillars, height of the base |
| Single LED boards | up to 10.4 mm | pockets in cap and wing covers |
| USB-C breakout: board and terminals | unknown | slot and screw column in the base |
| M3 inserts: length, hole advised by the maker | 4.2 mm hole, unknown length | shelf, floor of the torso, bosses |
| Printer and filament: a test piece with holes and pins of 0.15, 0.30 and 0.35 mm clearance | | every fit |

## For a new export

`check_print.py --print FOLDER --source FILE` checks other files against the source they come from. The source is parsed and never run: only plain arithmetic in it is worked out, so a value that needs the CAD library cannot be read. What is missing becomes `open` or `FAIL`, never `ok`. A source has to offer:

| Name | What | If it is missing |
| --- | --- | --- |
| `PARTS` with all names of the list above. Further parts named `cap_...` belong to the cap, so `cap` (dome) and `cap_floor` work | parts to look for | `FAIL` |
| The constants of `pebbo_case.py`, under their present names, also `GRILLE_HEIGHT` (middle of the grille as a share of `TORSO_H`) | sizes and places | `open`, or `assembly` `FAIL` without any further check if the place of a bought part depends on it, as with `FIT` or `BOX_D` |
| `head_split_y()`, `torso_head_screws()`, `dowels()`, `mute_xy()`, `cap_center()`, `visor_front()`, `mic_z()`, `wing_root()`, `box_y()`, built from arithmetic and `box_front_y()` only | places of screws, dowels and openings. `box_front_y()` itself is read off the back of the visor | `open` |
| `PLUNGER_GUIDE_GAP`, `PLUNGER_CAP_GAP` | clearance on each side in mm | `open` |
| `source.sha256` next to the STL files | SHA-256 of the source as UTF-8 with `\n` line ends, in hexadecimal, as the first word | `open` |
| `BRACKET_WAY = ((x, y, z, tilt), ...)` | the way of the bracket into the torso: its middle in mm and its tilt in degrees, right-handed around y | only straight ways are tried; `open` if none is free |
| `CAP_PIN_GAP` | clearance on each side in mm | half of `FIT` is taken |
| `PART_PIECES = {"name": 2}` | parts that consist of several pieces on purpose | the two wing inlays count as 2, all others as 1 |
| `PRINT_ROTATION = {"name": [("X", 180)]}` | how a part lies on the bed, turned from its place in the assembly | the table above is taken; `open` for a new part |
| `DOWEL_D`, `DOWEL_LENGTH`, `HEAD_SCREW_LENGTH`, `BASE_SCREW_LENGTH`, `MIC_D`, `WIRES_D` | sizes of bought parts in mm | 3, 12, 8, 40 and 1.8 are taken, and for the wires the bore of the plunger |

What the check expects of the shape:

- Each half of the head has at least two screws, one on the left and one on the right. The base has at least three that surround the middle, so no two neighbours are 180 degrees or more apart. Screws less than 6 mm apart count as one.
- The head screws are still put in from below, with a free way of 6 mm for the screwdriver, and grip at least 3 mm.
- There are at least two dowels at different places. Each one stands across the split face and has a hole for half its length in both halves, and nowhere reaches into their walls.
- The cap has one pin in the back half on the left and one on the right.
- Each piece named `cap_...` other than the light sits inside `cap` with `FIT` on its left, right, front and back.
- Each slot of a wing has one inlay in one piece, with `FIT` at both ends and above and below.
- On each side, at least 10 mm² that belong to the head or the visor stand within `FIT` + 0.1 mm of the BOX-3, more than 3 mm above the floor of the head.
- `BRACKET_WAY` has 2 to 50 places, none further than 1000 mm away or turned by more than 360 degrees. In the first one the bracket is wholly outside the box around the torso. The last one is its mounted place, level and within 0.08 mm. Between two places it moves in a straight line and tilts evenly. A way that breaks these rules or hits the torso is a `FAIL`, even if a straight way is free. One that cannot be read or takes too long to follow is `open`.
- The front half goes on from above, the back half from behind, wing inlays and covers from behind, and each piece of the cap can be parted from the light in a straight line.

## Limits of the check

- It compares the files with the source and with simple stand-ins for the bought parts. It does not know their connectors, buttons, cables or rounded edges.
- Rays 0.1 to 0.5 mm apart look for overlaps, folds and gaps. Smaller details between them can be missed. Gaps are measured along the axes, for the wings along the wing.
- For the bracket it follows the whole way in `BRACKET_WAY`, not only its places: `ok` means that a box 0.01 mm smaller on each side touches the torso's triangles nowhere between start and end. The rooms it prints are lower bounds, the real ones can be larger. The bracket is a plain box of the size in the source, without its plugs, cables, buttons or a hand that holds it, and only the torso is there. The triangles themselves are up to the tolerance of the export away from the CAD surfaces.
- For all other parts it tries straight ways only. A blocked part may still go in tilted, except where it is closed in on all sides. A free way says nothing about hands, tools and wires.
- Joints are measured across their axes at the narrowest place of each side. How deep a pin, a peg or an inlay goes in is not measured, only that at least 1 mm² on each side is as close as planned.
- "499 edges" and the like describe the file. How many places have to be repaired does not follow from them.
- It says nothing about strength, warping, shrinking, glue, heat, light or sound, and it is no electrical check.
- The STL files were compared with the numbers of the source, not with a new export of the CAD model. `check_fit.py`, which needs the CAD library, was only tested with a stand-in for the library since it treats bodies and results that cannot be used as failures. It relies on the library to notice when an intersection goes wrong: if the library reports nothing shared by mistake, only `overlaps` in the check of the files can show it.
