# first_patch — yellow text on the shooting screen (emulator only)

**Status 2026-11-20: works in the emulator [EMU]** (`tools/emu/test_patched_boot.py`, PASS; the
same test fails on the unpatched image and on two deliberately wrong builds). **Level 0 only.**
Nothing here is cleared for the camera; no box of Level 2 is ticked by this.

Purpose: the first complete chain "patch -> patched chip image -> the firmware's own storage
mount and plug-in loader -> RAM -> a visible change", with a test that can fail. The change
itself is cosmetic on purpose.

## The patch

| | |
|---|---|
| Module | `postboot1` (V2.2), run-in-place part (file offset 0x1A361C < tail start 0x324C3C) |
| What | the colour-ramp table of one gradient paint: 27 stops x {offset, r, g, b, a}, 32-bit floats |
| Image address | table 0x00AC361C - 0x00AC3837 (= RAM address; file offset 0x1A361C; storage window 0x1A361C) |
| Change | the **blue** float of each of the 27 stops -> 0.0 (27 x 4 bytes at 0x00AC3628 + 20 x n, n = 0..26) |
| Bytes | 108 data bytes; every address with old and new bytes is in `build.py` (`PATCHES`) |
| On the chip (this body's image) | storage logical block 13 = physical block 296: page 6 chunk 3 (96 bytes) and page 7 chunk 0 (12 bytes); 2 x 13 ECC bytes recomputed |

Old -> new, first and last rows (all 27 in `build.py`; the builder checks every old byte):

| address | old | new | |
|---|---|---|---|
| 0x00AC3628 | `f7e4613f` (0.8824) | `00000000` | stop 0 |
| 0x00AC363C | `f7e4613f` (0.8824) | `00000000` | stop 1 |
| ... | | | |
| 0x00AC381C | `7cf2703f` (0.9412) | `00000000` | stop 25 |
| 0x00AC3830 | `c3f5783f` (0.9725) | `00000000` | stop 26 |

## Why this one

- Found through the drawing-call log (`tools/emu/vglog.py`) of the first frame: record 11 is
  `vgSetParameterfv(paint, VG_PAINT_COLOR_RAMP_STOPS 0x1A03, 135, 0x00AC361C)`, called from
  0x00965124 in the paint set-up function 0x00965086. The pointer goes straight from the
  literal 0xAC35F8 + 0x24 into the call: the table is plain read-only data, not code. [OBS]
- That paint (a 28-pixel repeating vertical grey gradient) is the fill of 16 of the 36 shapes
  of the shooting screen (text and icons) and the stroke of one. [EMU]
- No aligned literal in any module points into 0xAC3600 - 0xAC3A77 except the three in that
  function's own pool (0xAC35F8, 0xAC3838, 0xAC3A78). [OBS] Not excluded: code that reaches
  the table from a neighbouring base address with a computed offset. [INF, low risk]
- It is in postboot1: loaded after the power-on rescue decision; postboot5 (the service-USB
  dispatcher) is untouched; no LOAD header is touched.
- It spans two pages and both chunk kinds (chunk 0 with the 8 tag bytes in its ECC, chunk 3
  without), so the builder's two ECC paths are both used.

## What the test shows [EMU]

- Builder: wrong old bytes refused, nothing written. `verify`: 134 bytes differ between the
  two images = 108 data + 26 ECC, in exactly those 2 chunks; block map unchanged.
- Boot: no erase, no ECC error in 44,873 chunks read (checked with `gx8ecc`), block map in the
  firmware's RAM = the builder's, flag 0x42 completed, plug-ins in RAM = `decrypted/` + exactly
  the 108 bytes; the stock boot holds the old bytes.
- First frame: 610 drawing calls in both boots; they differ in one record (record 11, its 27
  blue values); 9,162 pixels of our painter's picture differ, all only by less blue.
  Pictures: `out/frame_stock.png`, `out/frame_patched.png`.

## What it could break

- Every screen element painted with this paint turns from grey to yellow, in every mode and
  menu that uses it, not only on the shooting screen (the paint is made once at set-up).
  Seen so far: the first frame only. Menus, playback and the viewfinder were not run.
- Yellow text on a bright live view may be harder to read than grey. Cosmetic.
- The real graphics engine (DMP) is not emulated: our painter reads the table by the OpenVG
  standard. How the engine itself treats a ramp with blue = 0 was not seen. [INF: it is an
  ordinary colour]
- Nothing reads these bytes for a check as far as known: the loader tests only the `LOAD`
  word [OBS, `notes/PACKET_mod_routes.md` A]. Not excluded by this test: a later self-check of
  plug-in memory in a state the emulator does not reach.
- The ECC is `gx8ecc`'s arithmetic (learned from this chip, checked on all its chunks). That
  the camera's controller accepts it is not shown by any emulator run (see the test's text).

## Files

- `build.py` — the patch list and the builder call (`tools/nand/patch_image.py` does the work).
- `out/` — git-ignored and **private** (built from the body's image, holds its settings and
  serial): `imageA_first_patch.bin`, `build_report.json`, the two pictures, the test's own
  `test_patched_boot.bin`.

Build: `C:\Python314\python -I dev/first_patch/build.py --replace`
Test: `C:\Python314\python -P tools/emu/test_patched_boot.py [--wrong stock|ecc|addr]`
