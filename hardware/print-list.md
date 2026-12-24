# Print list

**State on 2026-12-24: not ready for printing.** The 15 supplied STL files are complete and have the right scale, and no two of the parts that could be checked share space. But one file is damaged, and the design has errors that stop the assembly. A new CAD export has to come first, so nothing should be printed or ordered from these files.

Everything here comes from a digital check of the files in [case/print/](case/print/) with [`check_print.py`](case/check_print.py). No part was printed, and no bought part was measured. Repeat it with:

```sh
cd core
uv run python ../hardware/case/check_print.py
```

## Findings that block printing

The first column has the names the check prints. A test keeps this table and the check in step.

| Check | Evidence | What it means | Needed in the CAD |
| --- | --- | --- | --- |
| `mesh:wing_cover_right` | 507 open edges, negative volume, 693 triangles instead of the 938 of the left one | The file is no closed solid. A slicer fills it by guessing or drops walls | Export it again, or mirror the left cover. The mirrored left one is closed and fits the right wing with 0.23 mm |
| `loose:head_front`, `loose:head_back` | Four separate pieces in each half: the ribs that should centre and press the BOX-3, and the bosses for the dowels. The side ribs end 14 mm before the wall of the head | They would be printed in the air. Nothing holds the BOX-3 in the head. The two rear ribs also stand 1.2 mm out of the split face, so the back half would lie on them | Join ribs and bosses to the wall, and keep the split face flat |
| `pins:head` | A 12 mm dowel reaches into the BOX-3 (32 mm³ each). The hole in the front half is only 1.2 mm deep | The halves cannot be closed over the dowels. A normal M3x12 screw does not go in either: its head is wider than the 3.2 mm hole | Move the dowels beside or above the BOX-3 |
| `path:cap_light/cap`, `gap:cap_light/cap` | The light (68 x 52 mm) lies in a hollow that is closed all around. At one point near the top both surfaces touch instead of 0.3 mm apart | The light cannot be put into the cap, and supports inside cannot come out | Split the cap into dome and floor. Export the curved surfaces finer |
| `path:wing_glow_left/wing_left`, `path:wing_glow_right/wing_right`, `path:wing_cover_left/wing_left` | A 1.6 mm wall closes the back of both wings, although the source calls them open at the back | Inlays, LED and cover cannot be put in. The same holds for the right cover, whose damaged file is not checked | Cut the hollow through to the back |
| `tool:front left head screw`, `tool:front right head screw` | The bracket's shelf and the bracket are right below the two front screws | No straight screwdriver reaches them. The two rear screws are free | Move the two front screws or cut the shelf there |
| `mute:wires` | The side opening of the plunger lies over its whole height inside the guide, 0.35 mm from its wall | The wires of the cap light cannot leave the plunger | Move the opening below the guide, or cut a slot into the guide |

## Parts

One of each. PLA is matte PLA. "Rotate" turns the file from its place in the assembly, right-handed around the axes of the file, in this order. The volume is that of the solid, without infill. Settings for all: 0.2 mm layers, 3 walls, 15 % gyroid infill, textured PEI plate. Every part fits a 180 mm bed.

| Part | Qty | Filament | On the bed | Rotate | Size on the bed (mm) | Volume (cm³) | Supports | Assembly step | State |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `base` | 1 | PLA lavender | flat bottom down | none | 123 x 123 x 35 | 75.1 | none, only short bridges over the recesses for screws, feet and USB-C | 8 | file passes |
| `ring` | 1 | PETG translucent | flat | none | 105 x 105 x 5 | 32.5 | none | 9 | file passes |
| `torso` | 1 | PLA cream | floor down | none | 111 x 111 x 46 | 67.7 | needed inside, under the bracket's shelf and the top plate (about 62 cm² of level ceilings), and in the wing sockets. They come out through the 72 mm opening in the floor | 4 | file passes, shelf blocks two screws |
| `head_front` | 1 | PLA cream | split face down | X -90° | 114 x 73 x 31 | 22.4 | needed in the visor opening and under steep surfaces | 3, 7 | **blocked** |
| `head_back` | 1 | PLA cream | split face down | X +90° | 114 x 74 x 64 | 44.3 | needed under steep surfaces inside | 7 | **blocked** |
| `visor` | 1 | PLA black | glass side down | X -90° | 86 x 42 x 12 | 8.3 | none | 3 | file passes |
| `cap` | 1 | PLA lavender | pins down | none | 73 x 57 x 25 | 21.4 | needed under the whole floor, because only the two pins touch the bed (17 mm²) | 10 | **blocked** |
| `cap_light` | 1 | PETG translucent | flat floor down | none | 68 x 52 x 14 | 24.9 | none, the LED pocket is a bridge of 11 mm | 10 | **blocked** |
| `mute_plunger` | 1 | PLA lavender | standing, flange below | none | 10 x 10 x 21 | 0.6 | none, but a brim: it stands on 31 mm² | 3 | **blocked** (wire opening) |
| `wing_left` | 1 | PLA cream | front down | Z +18°, Y -22°, X +90° | 64 x 33 x 12 | 6.9 | needed under the rounded edge and the peg | 5 | **blocked** |
| `wing_right` | 1 | PLA cream | front down | Z -18°, Y +22°, X +90° | 64 x 33 x 12 | 6.9 | as on the left | 5 | **blocked** |
| `wing_cover_left` | 1 | PLA cream | outer side down, LED pocket up | Z +18°, Y -22°, X -90° | 50 x 29 x 2 | 1.4 | none | 5 | file passes, does not go in |
| `wing_cover_right` | 1 | PLA cream | outer side down, LED pocket up | Z -18°, Y +22°, X -90° | 50 x 29 x 2 | 1.4 (as on the left) | none | 5 | **blocked**, damaged file |
| `wing_glow_left` | 1 | PETG translucent | wide lip down | Z +18°, Y -22°, X -90° | 22 x 9 x 3 | 0.3 | none, two separate inlays in one file | 5 | file passes, does not go in |
| `wing_glow_right` | 1 | PETG translucent | wide lip down | Z -18°, Y +22°, X -90° | 22 x 9 x 3 | 0.3 | none, two separate inlays in one file | 5 | file passes, does not go in |

The steps are those in the [assembly](README.md#assembly).

## What passes, in numbers

| Subject | Result in the files | In the source |
| --- | --- | --- |
| Sizes and places of the parts | at most 0.23 mm off (cap light), left and right alike | outlines in `pebbo_case.py` |
| Room around the BOX-3 | 0.30 mm in torso, head and visor | 0.3 mm |
| Plunger in its guide | 0.35 mm on each side | 0.35 mm |
| Cap's pins in the head, cap on the plunger | 0.15 mm on each side | 0.15 mm |
| Visor in the head | 0.30 mm | 0.3 mm |
| Wing pegs in the torso, left cover in its wing | 0.24 to 0.28 mm | 0.3 mm |
| Screw holes, insert holes | 3.40 mm, 4.20 mm | 3.4 mm, 4.2 mm |
| M3x40 through base and ring | 3.3 mm in an insert hole 4.0 mm deep | |
| M3x8 through the torso's top plate | 5.0 mm in the head's boss | |
| Both microphone ports | free through visor and head | |
| Sound from the head into the torso | 99 % of the 50 x 10 mm opening is free | |
| Dot grille | about 400 mm² open | |

The clearances are the ones the source asks for. Whether they are right for a certain printer and filament only a test print shows, above all the 0.15 mm of the cap.

## Weak points that are no errors of the files

- **Mute travel.** The cap can go down 0.70 mm before it touches the head. The plunger starts 0.30 mm above the BOX-3, so 0.40 mm are left for a button that is level with the top. The cap's centre is 22 mm behind the plunger, so pressing it at the back tilts it.
- **Screwing down the bracket.** Its inserts sit in a shelf only 3.0 mm thick, so the insert may be no longer than that. The screws must come from above through the bracket, and the BOX-3 then stands above their heads. If the bracket's holes run through its full floor, M3x8 is too short.
- **Bringing in the bracket.** It fits neither straight from above nor straight from below. Tilted through the 72 mm opening in the floor it should go in, but that was only estimated.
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
| BOX-3: place of the two microphone ports | ±17 mm, 5.5 mm below the top | window of the visor |
| Bracket: size, depth of its pocket | 70.5 x 22.5 x 18.8 mm, 1.8 mm | height of the BOX-3, shelf |
| Bracket: which face is the front, place of its holes, whether they have a thread or a recess for the head, thickness there | 60 mm apart, 6.5 mm off the middle | inserts, screw length and direction |
| Bracket: place and direction of USB-C and PMOD, length of the plugs | unknown | room for plugs and wires |
| LED ring: outside, inside, thickness with LEDs and solder | 65.5, 52.3, 3.2 mm | pillars, height of the base |
| Single LED boards | up to 10.4 mm | pockets in cap and wing covers |
| USB-C breakout: board and terminals | unknown | slot and screw column in the base |
| M3 inserts: length, hole advised by the maker | 4.2 mm hole, unknown length | shelf, floor of the torso, bosses |
| Printer and filament: a test piece with holes and pins of 0.15, 0.30 and 0.35 mm clearance | | every fit |

## Limits of the check

- It compares the files with the source and with simple stand-ins for the bought parts. It does not know their connectors, buttons, cables or rounded edges.
- Rays 0.1 to 0.5 mm apart look for overlaps, folds and gaps. Smaller details between them can be missed. Gaps are measured along the axes, for the wings along the wing.
- It tries straight ways only. A blocked part may still go in tilted, except where it is closed in on all sides.
- It says nothing about strength, warping, shrinking, glue, heat, light or sound, and it is no electrical check.
- The STL files were compared with the numbers of the source, not with a new export of the CAD model.
