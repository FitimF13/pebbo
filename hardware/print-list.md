# Print list

**State on 2026-12-24: not ready for printing.** The 15 supplied STL files are complete, and the parts have the size the source gives them as far as that could be checked. But one file is damaged, and the design has errors that stop the assembly. The worst one: the bracket that carries the BOX-3 is drawn lying down on a shelf, but it belongs on an upright wall. So the supplied case has no place for it. A new CAD export has to come first, so nothing should be printed or ordered from these files.

Everything here comes from a digital check of the files in [case/print/](case/print/) with [`check_print.py`](case/check_print.py). No part was printed, and no bought part was measured. Use the [prepared core environment](../docs/development.md#setup) to repeat it offline without syncing packages.

```sh
cd core
uv run --offline --no-sync python ../hardware/case/check_print.py
```

| Result | Meaning | Supplied files |
| --- | --- | --- |
| `ok` | measured and within its limits | 94 |
| `FAIL` | measured and wrong, or something needed is missing | 22 |
| `open` | could not be checked, which is not a pass | 17 |
| `note` | a measured value without a limit | 2 |

It ends with 0 only if everything is `ok` or a `note`, with 1 if something failed, and with 3 if nothing failed but something is open. For these files it ends with 1. The tests of the core pass all the same: they show that the check finds the defects, not that the parts are good.

## Findings that block printing

The first column has the names the check prints. A test compares them with this table.

| Check | Evidence | What it means | Needed in the CAD |
| --- | --- | --- | --- |
| `maker:bracket size`, `maker:bracket wall`, `maker:BOX-3 in bracket` | The source has the bracket lying down: 22.5 mm deep and 18.8 high instead of 18.8 deep and 22.5 high. The torso has a level shelf instead of an upright wall with the [maker's template](README.md#measurements-of-the-bought-parts). The BOX-3 goes 1.8 mm into it instead of about 15.1 mm | The bracket cannot be mounted, and the height of the BOX-3 and everything built around it is wrong. No `ok` below says anything against this | A new mount: an upright wall, room for the board, its sockets and plugs behind it, and new heights |
| `maker:mute button` | The tip of the plunger (6.3 mm) reaches 3.3 mm beyond the button of about 6.0 x 4.7 mm, whose middle lies about 2.5 mm further forward. A collar follows 0.2 mm above the tip | The plunger rests on the housing, so the cap cannot mute Pebbo | Move and narrow the tip, and put the collar higher |
| `maker:side buttons` | The side ribs of the front half stand 0.30 mm from BOOT and RESET | A push from the side could restart Pebbo or stop it from listening | Keep the ribs away from both |
| `mesh:wing_cover_right` | 693 triangles, an odd number, which no closed surface can have. 499 edges at the rim of a hole, and 8 more where triangles do not fit together | The file is no closed solid. A slicer fills it by guessing or drops walls | Export it again, or mirror the left cover |
| `pieces:head_front`, `pieces:head_back` | Four separate pieces in each half: the ribs that should centre and press the BOX-3, and the bosses for the dowels. The side ribs end 14 mm before the wall of the head | They would be printed in the air. The two rear ribs also stand 1.2 mm out of the split face, so the back half would lie on them | Join ribs and bosses to the wall. A rear rib has to reach past the split face to touch the BOX-3, so put it on the front half or choose another position on the bed |
| `hold:BOX-3 left`, `hold:BOX-3 right`, `hold:BOX-3 back` | Nothing that is attached to the head stands near these sides of the BOX-3 | Inside the head, only the visor in front keeps it in place. Taking the loose ribs away would not cure this | As above. The speaker is on the right side of the BOX-3, so a rib joined to the wall there must leave a way for the sound |
| `pins:head` | A 12 mm dowel reaches 4.5 mm into the BOX-3 (32 mm³ each). The hole in the front half is only 1.2 mm deep, half the dowel needs 6 mm. The holes are in loose pieces | The halves cannot be closed over the dowels. A normal M3x12 screw does not go in either: its head is wider than the 3.2 mm hole | Move the dowels beside or above the BOX-3, with deep enough holes in both halves |
| `path:cap_light/cap` | The light (68 x 52 mm) lies in a hollow that is closed all around | The light cannot be put into the cap, and supports inside cannot come out | Split the cap into dome and floor |
| `gap:cap_light/cap` | The clearance grid detects a local overlap instead of 0.3 mm of air. The flat triangles of the export lie up to 0.47 mm inside the curves of cap and light, although the export asks for 0.02 mm | The parts may jam. The nominal source leaves room | Export these curved surfaces finer, and find out why the tolerance has no effect on them |
| `path:wing_glow_left/wing_left`, `path:wing_glow_right/wing_right`, `path:wing_cover_left/wing_left` | A 1.6 mm wall closes the back of both wings, although the source calls them open at the back | Inlays, LED and cover cannot be put in | Cut the hollow through to the back |
| `gap:wing_glow_left/wing_left`, `gap:wing_glow_right/wing_right` | Each file has two pieces as expected, but both belong to the upper slot: the inlay and its lip, 0.3 mm apart. Nothing is there for the lower slot | The lower slots stay open, and the lips hold on to nothing. The function in the source keeps the two largest pieces, and these are the wrong ones | Join each lip to its inlay, so that two pieces are two inlays |
| `tool:front left head screw`, `tool:front right head screw` | Below these screws are the torso's floor, the shelf of the bracket and the bracket itself. The floor is open only up to 36 mm from the middle, the screws are 42 mm away | No straight screwdriver reaches them. Whether the two rear screws are free depends on the real bracket | Moving the screws or cutting the shelf is not enough, because beside the BOX-3 no place is above the opening. It takes passages through shelf and floor, or another way to fasten the front |
| `mute:wires` | The 4.0 mm side opening lies inside the guide, 0.35 mm from its wall. A 3.199 mm gauge based on the bore fails at every sampled height along the 6.35 mm side path | No exit demonstrated for that diameter. The actual bundle diameter and bend radius are unknown | Measure the bundle and provide a slot or shorten the guide. The flange occupies the 2 mm below it |

## Not checked

These are no passes. Each one needs what the last column says.

| Check | Why it is open | Needed |
| --- | --- | --- |
| `origin` | Nothing next to the files says which state of the source they were exported from. A correction made only in the source would go unnoticed | `source.sha256` written with the export |
| `pieces:wing_cover_right`, `overlap:wing_cover_right`, `gap:wing_cover_right/wing_right`, `path:wing_cover_right/wing_right`, `print:wing_cover_right` | A mesh that is not closed has no inside to measure. A mirrored left cover would fit, but would not go in either | A closed file |
| `gap:mute_plunger/head_front`, `gap:cap/mute_plunger` | Measured 0.35 and 0.15 mm on each side. The source has these clearances only as differences of radii inside its functions, so there is nothing to compare them with | `PLUNGER_GUIDE_GAP` and `PLUNGER_CAP_GAP` in the source |
| `overlap:bracket`, `path:bracket/torso`, `hole:bracket inserts`, `screw:bracket`, `tool:bracket screws`, `room:bracket`, `tool:back left head screw`, `tool:back right head screw` | They were measured with the wrong stand-in, so no result counts, not even a good one. As drawn, that stand-in goes in neither straight from above (414 mm² of the torso in the way) nor from below, and the source gives no tilted way | A source with the maker's bracket and a check of its board and plugs |
| `path:speaker/torso` | Only the openings are measured, not the way between them | The place of the speaker and the ribs of the new head |

## Parts

One of each. PLA is matte PLA. "Rotate" turns the file from its place in the assembly, right-handed around the axes of the file, in this order. The volume is that of the solid, without infill. Settings for all: 0.2 mm layers, 3 walls, 15 % gyroid infill, textured PEI plate. Every part fits a 180 mm bed. "No finding" is about the file alone and no release for printing: a repair of the other parts can change these too.

| Part | Qty | Filament | On the bed | Rotate | Size on the bed (mm) | Volume (cm³) | Supports | Assembly step | State |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `base` | 1 | PLA lavender | flat bottom down | none | 123 x 123 x 35 | 75.1 | none, only short bridges over the recesses for screws, feet and USB-C | 9 | no finding |
| `ring` | 1 | PETG translucent | flat | none | 105 x 105 x 5 | 32.5 | none | 10 | no finding |
| `torso` | 1 | PLA cream | floor down | none | 111 x 111 x 46 | 67.7 | needed inside, under the bracket's shelf and the top plate (about 62 cm² of level ceilings), and in the wing sockets. They come out through the 72 mm opening in the floor | 4 | **blocked** (no mount for the bracket, two screws) |
| `head_front` | 1 | PLA cream | split face down | X -90° | 114 x 73 x 31 | 22.4 | needed in the visor opening and under steep surfaces | 3, 6 | **blocked** |
| `head_back` | 1 | PLA cream | split face down | X +90° | 114 x 74 x 64 | 44.3 | needed under steep surfaces inside | 6 | **blocked** |
| `visor` | 1 | PLA black | glass side down | X -90° | 86 x 42 x 12 | 8.3 | none | 3 | no finding |
| `cap` | 1 | PLA lavender | pins down | none | 73 x 57 x 25 | 21.4 | needed under the whole floor, because only the two pins touch the bed (17 mm²) | 11 | **blocked** |
| `cap_light` | 1 | PETG translucent | flat floor down | none | 68 x 52 x 14 | 24.9 | none, the LED pocket is a bridge of 11 mm | 11 | **blocked** |
| `mute_plunger` | 1 | PLA lavender | standing, flange below | none | 10 x 10 x 21 | 0.6 | none, but a brim: it stands on 31 mm² | 3 | **blocked** (tip beside the button, wire opening) |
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
| Sampled clearances at the source position of the BOX-3 | 0.30 to 0.31 mm at torso, head and visor, 0.30 mm below the plunger | 0.3 mm |
| Cap's pins in the head | 0.15 mm on each side of each pin | half of `FIT` |
| Visor in the head | 0.30 mm | 0.3 mm |
| Wing pegs in the torso, left cover in its wing | 0.28 to 0.30 mm | 0.3 mm |
| Screw holes, insert holes | 3.40 mm, 4.20 mm | 3.4 mm, 4.2 mm |
| M3x40 through base and ring | 3.4 mm in an insert hole 4.0 mm deep | |
| M3x8 through the torso's top plate | 5.0 mm in insert holes 6.5 mm deep | |
| Both microphone ports | No obstruction on the 0.05 mm grid through the visor and front half up to the glass. Minimum margin at the sampled visor section 1.5 mm | |
| Sound from the head into the torso | 493 mm² open straight through both plates after excluding the screws, more than the 403 mm² of the dot grille. The way from the speaker to this opening is not checked | 50 × 10 mm opening centred 9 mm behind the BOX-3 |
| Straight assembly paths | For the pairs checked, except for the findings and open points above, the sampled obstruction is below 1 mm². The complete assembly sequence is unverified | |

A clearance passes only if its narrowest place is neither smaller nor larger than the source says, give or take 0.08 mm for the triangles of the files. That is judged on both sides of each axis across the joint, for each pin and each inlay by itself, and at least 1 mm² on each side has to be that close. Where a joint gets wider away from there is not judged. Whether the clearances are right for a certain printer and filament only a test print shows, above all the 0.15 mm of the cap.

## Weak points that are no errors of the files

- **Mute travel.** The cap can go down 0.70 mm before it touches the head. The plunger starts 0.30 mm above the BOX-3, so 0.40 mm would be left if the tip met only the button, which it does not. The cap's centre is 22 mm behind the plunger, so pressing it at the back tilts it.
- **Order of head and wings.** Once the wings are glued on, the halves of the head no longer slide in from behind: about 4 mm² of each wing are in the way. So the wings come after the head, and their wires must be pulled in while the torso is still open at the bottom.
- **Sound.** The speaker is on the right side of the BOX-3. Whether its sound reaches the opening behind the BOX-3 depends on its exact place and on the ribs to come.
- **USB-C breakout.** Behind the slot (13.0 x 7.0 mm) there are only 10.8 mm to the column of the rear screw. Nothing but glue holds the breakout against the force of plugging in.
- **Bracket's board and plugs.** They stand out about 19 mm behind the mounting wall, scaled from the drawing, and a plug with the bend of its cable needs more. The source has none of it.
- **Mute state.** The button switches at each press, and the BOX-3 starts with the microphones on, also after a power cut. Its mute light is on top and disappears under the head, so nobody can see whether Pebbo is muted.
- **LED ring.** It lies on three pillars that do not hold it sideways, and its LEDs have no gap to the glowing ring. A ring thicker than 3.2 mm, solder joints included, keeps the base from closing.
- **Wings.** Their pegs are glued only into the 2.4 mm wall of the torso.

## Measurements still open

These need the real parts. Until then, the numbers in the source are assumptions taken from drawings.

| Measure | Assumed | Decides |
| --- | --- | --- |
| BOX-3: width, height, depth, also at its widest point | 66.0 x 61.0 x 16.6 mm | all room around it |
| BOX-3: place of the mute button, how far it stands out, how far it must be pressed | in the source the middle of the top, by the maker's model about 2.5 mm in front of it, level with the top, unknown travel | plunger length, cap travel |
| BOX-3: place of the speaker on the right side | about 26 to 39 mm below the top, scaled from a drawing | ribs beside it, way of the sound into the torso |
| BOX-3: place of the two microphone ports | ±17 mm, 5.5 mm below the top | window of the visor |
| Bracket: size, how deep the BOX-3 goes in | 70.5 mm wide, 18.8 deep, 22.5 high, about 15.1 mm by the maker's model | height of the BOX-3, shelf |
| Bracket: screws, nuts and washers, thickness of the wall they can hold | two level M3 screws through a wall, 60 mm apart, unknown length | wall, screw length, access from both sides |
| Bracket: place and direction of USB-C and PMOD, length of the plugs | unknown | room for plugs and wires |
| LED ring: outside, inside, thickness with LEDs and solder | 65.5, 52.3, 3.2 mm | pillars, height of the base |
| Single LED boards | up to 10.4 mm | pockets in cap and wing covers |
| USB-C breakout: board and terminals | unknown | slot and screw column in the base |
| M3 inserts: length, hole advised by the maker | 4.2 mm hole, unknown length | shelf, floor of the torso, bosses |
| Printer and filament: a test piece with holes and pins of 0.15, 0.30 and 0.35 mm clearance | | every fit |

## For a new export

`check_print.py --print FOLDER --source FILE` checks other files against the source they come from. Only arithmetic is evaluated. The checker never runs the source. Plain assignments and flat tuple or list unpacking take effect in source order. A later assignment cannot change an earlier calculation. Use one definition per helper and keep dimensions out of conditional assignments. Unsupported or missing inputs leave the affected checks open or stop assembly checks with a failure.

| Name | What | If it is missing |
| --- | --- | --- |
| `PARTS` with all names of the list above. Further parts named `cap_...` belong to the cap, so `cap` (dome) and `cap_floor` work | parts to look for | `FAIL` |
| The constants of `pebbo_case.py`, under their present names, also `GRILLE_HEIGHT` (middle of the grille as a share of `TORSO_H`) | sizes and places | `open`, or `assembly` `FAIL` without any further check if the place of a bought part depends on it, as with `FIT` or `BOX_D` |
| `HEAD_TOP_INSET`, `WING_ROOT_Y` | distance below the nominal head top and position of both wing roots along y, in mm | respective `size` stays `open` |
| `SOUND_W`, `SOUND_D`, `SOUND_BACK`, `TORSO_PLATE` | width and depth of the sound opening, centre behind the BOX-3 and thickness of the top plate of the torso, in mm | `open:sound` stays `open` |
| `head_split_y()`, `torso_head_screws()`, `dowels()`, `mute_xy()`, `cap_center()`, `visor_front()`, `mic_z()`, `wing_root()`, `box_y()`, built from arithmetic and `box_front_y()` only | places of screws, dowels and openings. `box_front_y()` itself is read off the back of the visor | `open` |
| `PLUNGER_GUIDE_GAP`, `PLUNGER_CAP_GAP` | clearance on each side in mm | `open` |
| `source.sha256` next to the STL files | SHA-256 of the source as UTF-8 with `\n` line ends, in hexadecimal, as the first word | `open` |
| `BRACKET_WAY = ((x, y, z, tilt), ...)` | the way of the bracket into the torso: its middle in mm and its tilt in degrees, right-handed around y | only straight ways are tried; `open` if none is free |
| `CAP_PIN_GAP` | clearance on each side in mm | half of `FIT` is taken |
| `PART_PIECES = {"name": 2}` | only compared: each file of wing inlays has 2 pieces and every other part 1, and a source that says otherwise is a `FAIL` | nothing is compared, the same numbers are needed |
| `BRACKET_W`, `BRACKET_D`, `BRACKET_H`, `BOX_SINK` | the bracket as mounted: width, depth from front to back, height, and how deep the BOX-3 goes in | `open`, or `assembly` `FAIL` without the first three |
| `PRINT_ROTATION = {"name": [("X", 180)]}` | how a part lies on the bed, turned from its place in the assembly | the table above is taken; `open` for a new part |
| `DOWEL_D`, `DOWEL_LENGTH`, `HEAD_SCREW_LENGTH`, `BASE_SCREW_LENGTH`, `MIC_D`, `WIRES_D` | sizes of bought parts in mm | 3, 12, 8, 40 and 1.8 are taken, and for the wires the bore of the plunger |

What the check expects of the shape:

- Each half of the head has at least two screws, one on the left and one on the right. The base has at least three that surround the middle, so no two neighbours are 180 degrees or more apart. Screws less than 6 mm apart count as one.
- A nominal 3 mm shank must get through the base and ring or the top plate of the torso, and into the insert hole as far as the calculated grip. Rays 0.05 mm apart check the whole depth. The check follows each screw from its measured seat to its tip, including the entrance to the insert hole. Hole widths are measured separately in two directions at one level, midway between the measured plate faces for the head screws. Neither check measures the fit of the insert itself.
- The head screws go in from below and must grip at least 3 mm. A 0.05 mm grid across a 6 mm shaft checks the torso, bracket and BOX-3 stand-ins from below up to the underside of the top plate. The tool path ends and the shank path starts at the same seat height, measured at one point 0.6 mm inboard of the nominal hole rim. On a closed torso, a missing seat fails the screw and hole checks and leaves tool access open. An open torso mesh fails the mesh check and leaves all three measurements open. The handle, bit engagement and movement of the hand are untested.
- There are at least two dowels at different places. Each one stands across the split face and has a hole for half its length in both halves, and nowhere reaches into their walls.
- The cap has one pin in the back half on the left and one on the right.
- Each piece named `cap_...` other than the light sits inside `cap` with `FIT` on its left, right, front and back.
- Each slot of a wing has one inlay in one piece, with `FIT` at both ends and above and below.
- The BOX-3 stand-in must match the nominal width, depth and height in [`maker.py`](case/maker.py) exactly (66.0 × 16.6 × 61.0 mm). A mismatch fails `maker:BOX-3 size` and leaves checks against that body open, including the button checks.
- On each side, at least 10 mm² that belong to the head or the visor stand within `FIT` + 0.1 mm of the BOX-3, more than 3 mm above the floor of the head.
- `BRACKET_WAY` has 2 to 50 places, none further than 1000 mm away or turned by more than 360 degrees. In the first one the bracket is wholly outside the box around the torso. The last one is its mounted place, level and within 0.08 mm. Between two places it moves in a straight line and tilts evenly. A way that breaks these rules or hits the torso is a `FAIL`, even if a straight way is free. One that cannot be read or takes too long to follow is `open`.
- An upright wall in the torso or head must meet the back of the bracket. The check locates both faces above the two screws and midway between them. At mid-depth it looks for two 3.3 mm holes, 60 mm apart and 5.5 mm below the bracket top, and a 66 × 10 mm opening centred 9 mm below them. Each end of each measured span has to be within 0.3 mm of the template.
- Through that entire wall, rays 0.1 mm apart must leave room for both M3 shanks and the rounded board opening, allowing 0.3 mm at the rim of the opening. This does not check the exact corner profile, the nuts or the board and plugs. A new mount with a separate plate needs its own checks.
- A pass that relies on the bracket requires agreement on its size, the wall and the seating depth, both declared and as placed. Even then the vertical screws of the old shelf cannot demonstrate attachment to an upright wall. A measured obstruction still fails.
- The plunger hangs `FIT` above the BOX-3, give or take 0.08 mm, measured by rays 0.25 mm apart. The requested gap must be positive. The lowest point must be above the top of the BOX-3 even after rounding that top to STL precision. Its tip must fit over the mute button alone.
- For the sound opening, the rim must match the source within 0.35 mm in the torso plate and the rear head floor. Depth is measured on the centre line and width one sixth of the depth from the rear edge, clear of the screw bosses. The checked depth through both layers covers at least the declared thicknesses and extends to the faces measured 0.6 mm beyond each end of that width. A 0.25 mm grid counts only rays clear through both layers, excluding the screws. Their area must at least equal the open area of the grille. This tests the local passage alone.
- For BOOT and RESET, a 0.1 mm grid checks both head halves and the torso over the full depth of the BOX-3, 2 mm up and down from each button centre. Any material less than 1 mm from the left face or penetrating the left half of the BOX-3 fails. The 1 mm is a choice of this check.
- For the cap wires, the gauge uses the full `WIRES_D`, or the smaller of two bore spans measured above the slot when the bundle is unspecified. It tests two straight legs from the plunger top to a sampled exit height and from the axis to one diameter beyond the shaft wall. The checker samples the longest straight side opening along x or y every 0.1 mm, with rays at most 0.05 mm apart across the gauge. It checks the plunger, both head halves and the cap. No bend, cap LED channel, continuation past the local exit or movement during a press is verified.
- The front half goes on from above, the back half from behind, wing inlays and covers from behind, and each piece of the cap can be parted from the light in a straight line.

## Limits of the check

- What is `ok` holds for the places the source gives. While a `maker:` check fails, these places are wrong, and the row says nothing about the real assembly.
- The maker's numbers in [`maker.py`](case/maker.py) come from drawings and models, partly without a dimension. None was measured on a real part.
- It compares the files with the source and with simple stand-ins for the bought parts. It does not know their connectors, buttons, cables or rounded edges.
- Grid checks cover the sampled rays only. Details between rays can be missed. The pairwise overlap screen uses a 0.5 mm grid and refines detected overlaps at 0.2 mm against a 0.1 mm³ limit. Gap checks use a separate 0.25 mm grid along the joint axes and can detect a local overlap even when the volume screen passes.
- Triangles must share edges to form one shell. A shared point does not join two pieces. Zero-area triangles are reported and ignored. A mesh with no remaining solid, a shell of zero volume or a non-positive total volume cannot be used for measurements of its inside.
- For the bracket it follows the whole way in `BRACKET_WAY`, not only its places: `ok` means that a box 0.01 mm smaller on each side touches the torso's triangles nowhere between start and end. The rooms it prints are lower bounds, the real ones can be larger. The bracket is a plain box of the size in the source, without its plugs, cables, buttons or a hand that holds it, and only the torso is there. The triangles themselves are up to the tolerance of the export away from the CAD surfaces.
- Straight paths compare two parts at a time on a 0.4 mm grid (0.5 mm for the bracket), ignoring up to 0.01 mm of depth and requiring less than 1 mm² of obstruction. Different pairs can pass in different directions. No combined path, hands, tools or wiring follow from these results.
- Joints are measured across their axes at the narrowest place of each side. How deep a pin, a peg or an inlay goes in is not measured, only that at least 1 mm² on each side is as close as planned.
- "499 edges" and the like describe the file. How many places have to be repaired does not follow from them.
- It says nothing about strength, warping, shrinking, glue, heat, light or sound, and it is no electrical check.
- The STL files were compared with the numbers of the source, not with a new export of the CAD model. `check_fit.py`, which needs the CAD library, was only tested with a stand-in for the library since it treats bodies and results that cannot be used as failures. It relies on the library to notice when an intersection goes wrong: if the library reports nothing shared by mistake, only `overlaps` in the check of the files can show it.
