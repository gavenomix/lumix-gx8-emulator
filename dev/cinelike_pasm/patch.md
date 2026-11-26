# cinelike_pasm — CineLike D / V selectable in P / A / S / M (emulator only)

**Status 2026-11-22: works in the emulator [EMU]** (`tools/emu/test_cinelike_pasm.py`, PASS;
the same test fails on the unpatched program and on a build that leaves mode P out).
**Level 0 only.** Nothing here is cleared for the camera; no box of Level 2 is ticked.
Roadmap item 2 (`notes/ROADMAP.md`). Not reviewed independently yet.

The stock body offers CineLike D / V only in Creative Video mode [HW, owner 2026-11-17 and
photo 2026-11-22; owner: "it's not in the other modes"]; in P / A / S / M the emulator
shows the two buttons greyed [EMU]. This patch makes them
selectable there too.

## The patch

| | |
|---|---|
| Module | `program` (V2.2), base 0x20000 |
| What | the "allowed styles" pointer (+0x48) of recording-mode records 0-3 (table 0x601CC0, stride 0x148) |
| Change | `0x00605F9E` (list 0, 1, 2, 3, 4, 5, 6, end) -> `0x00000000` (null = every style allowed) |
| Addresses | 0x601D08 (P), 0x601E50 (A), 0x601F98 (S), 0x6020E0 (M); `9e5f6000` -> `00000000` each; 12 bytes change |

The model is the firmware's own: records 28-31 are the same four mode ids with variant
byte 1 and hold a null pointer. With the dial on Creative Video the emulated firmware
uses such a record (seen: id 0x12, variant 1, null list) and a touch selects CineLike D
there on the stock program too, as on the body [EMU, in the test; agrees with HW]; the flag word before the
pointer and the two words behind it are equal in each pair (0 / 28, 1 / 29, ...) [OBS].

## Why this is the right spot

- Records 0-3 carry mode ids 0x0B / 0x10 / 0x11 / 0x12 = the bytes the firmware itself gives
  the mode dial positions P / A / S / M (`gx8controls.MODES`, from the body read) [OBS + HW].
  CORRECTS the "inference, medium" in `notes/cinelike_wifi.md`.
- The record of the current mode is copied to RAM 0x1E53B60; with the patch its +0x48 is 0
  in each of the four modes [EMU].
- The menu greys a style that is not in the list, the mode re-apply (`FUN_00328726`) drops a
  live style that is not in the list; both read this one pointer (`cinelike_wifi.md` Part 2
  and 3) [OBS there, effect seen here EMU].

## What the test shows [EMU, Machine(tlb='cpu')]

Stock and patched program, the same keys:

| step | stock | patched |
|---|---|---|
| start in P (the body's saved style is 8 = CineLike V) | live style 0 (Standard) | live 8, shooting screen shows CNEV |
| Q.MENU Photo Style list | CNED / CNEV greyed | all nine enabled; nothing else in the picture differs |
| touch CineLike D | nothing | live 7, saved 7 |
| touch CineLike V | nothing | live 8, saved 8 |
| mode dial A, S, M, P | (Vivid stays) | CineLike V stays in all four |

No core stopped. Pictures: `out/list_stock.png`, `out/list_patched.png`.

## What it does NOT show

- **The picture.** The emulator has no sensor and no image pipeline. "CineLike is live in P"
  = the firmware's style bytes (0x1E5C529, 0x1E59A88+0x2B0) and its menu say so. Whether a
  photo or video shot in P then gets CineLike's tone curve is not shown; the style ->
  hardware link is not found (`notes/IMAGE_PATH.md`). Only the body could tell.
- Whether Panasonic left CineLike out of the photo modes for a reason (JPEG engine tables
  missing for those styles in stills? a crash?): not known. [INF: on later bodies CineLike
  is offered in photo modes, so it is likely a product decision.]
- The Rec menu's Photo Style page and the back-Fn adjust screen in P: not walked with the
  patch. Stills capture, video start: the emulator cannot do them.
- Other modes (C1-C3, iA, PANO, ART, scene records): untouched and not walked.

## What it could break

- A saved CineLike style now also applies in P / A / S / M after power-on (seen: the body's
  saved style 8 becomes live in P at once). On stock it silently falls back to Standard.
- Anything that assumes styles 7 / 8 never reach the stills path. Not seen, not excluded.

## Getting it onto a body: not possible by our route, and not planned

`program` is not in the plug-in storage area; `tools/nand/patch_image.py` cannot place it,
and the emulator loads `program` from a file (loader3's job on the body), not through the
firmware's own loader. So Level 2 box 1 is NOT met by this patch. A plug-in-side way to get
the same effect (e.g. code in postboot1 free space that clears the pointer in the RAM copy
at 0x1E53B60 on each mode change, as `dev/hello_code` shows new code can run) would be the
route to study if this is ever wanted on the body. Custom firmware stays on hold.

## Files

- `build.py` — the four patches, old bytes checked; writes `out/program_cinelike.bin`.
- `out/` — git-ignored: the built program, the pictures, the test's walk folders.

Build: `C:\Python314\python -I dev/cinelike_pasm/build.py --replace`
Test: `C:\Python314\python -P tools/emu/test_cinelike_pasm.py [--wrong stock|notp]`
Try it by hand: not wired into `start-bench.bat` (the bench loads `decrypted/program.bin`).
