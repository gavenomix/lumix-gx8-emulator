# hello_code — our first own code inside the firmware (emulator only)

**Status 2026-11-22: works in the emulator [EMU]** (`tools/emu/test_hello_code.py`, PASS; the
same test fails on the unpatched image and on a build with the hook left out). **Level 0
only.** Nothing here is cleared for the camera; no box of Level 2 is ticked by this.
Roadmap item 1 (`notes/ROADMAP.md`). Not reviewed independently yet.

Purpose: the first complete chain "C source -> clang -> new code in free space of a plug-in
-> one hooked call -> patched chip image -> the firmware's own mount and loader -> the code
runs and calls named firmware functions". The effect is cosmetic on purpose: one magenta
rectangle in the middle of the shooting screen.

## The patch

| | |
|---|---|
| Module | `postboot1` (V2.2) |
| New code | 64 bytes (62 of Thumb code + 2 of padding) at **0x00CB2900** (file offset 0x392900), in the 0xFF tail of the slot |
| Hook | **0x00965392**: `bl 0x97867E` (eglSwapBuffers) -> `bl 0xCB2900` (hello) |
| Bytes | code: 64 x `ff` -> `BLOB_HEX` in `build.py`; hook: `13f074f9` -> `4df3b5fa` |
| On the chip (this body's image) | code: logical block 28 = block 536, page 37, chunk 0; hook: logical block 2 = block 120, page 10, chunk 1; 2 x 13 ECC bytes recomputed |

What the code does (`hello.c`): `vgSetfv(VG_CLEAR_COLOR 0x1121, 4, {1, 0, 1, 1})`,
`vgClear(300, 488, 120, 80)`, then `eglSwapBuffers(dpy, surface)` with the caller's own two
arguments, and returns its result. No data section, no literal pool, no float code (the
colour is written as bit patterns on the stack).

Firmware functions used (`link.ld`): vgSetfv 0x9FA3EA and vgClear 0x9FAB04 (`vgnames.py`, tag
RUN), eglSwapBuffers 0x97867E (named by the firmware's EGL table).

## Why here

- **Free space [OBS + EMU]:** postboot1's content ends at file 0x392854 (run-in-place part
  0 - 0x324C3C, tail 0x324C3C - 0x392854, which the loader copies to 0x03E00000); the slot
  is 0x3A0000 long. The rest, RAM 0x00CB2854 - 0x00CBFFFF (0xD7AC bytes), is 0xFF in
  `decrypted/`, is programmed on the chip (every chunk from 0xCB2800 to 0xCBFFFF carries
  the ECC `gx8ecc` computes, so the builder accepts a patch anywhere in it) [OBS], is
  read into RAM by the loader with the rest of the slot (a marker written there arrived in
  RAM), and was still all 0xFF in RAM after 8,000 turns of the stock boot (4 frames).
  Not shown: that nothing ever uses that RAM in a state the emulator has not reached.
  Other free runs, not used: postboot2 file 0x589CC8 (0xD6338 x FF) and 0x33EEBC (0x24AE0C x
  00: probably working memory, do not use without a look), postboot3 / postboot4 (0x1FFE4 x FF
  each: empty plug-ins), postboot5 file 0x17C7A4 (0x2385C x FF; the builder refuses pb5).
- **Hook [OBS + EMU]:** the code has three calls of eglSwapBuffers: 0x924D0E, 0x924F60
  and 0x965392 (`tools/re/funcs.py`) [OBS]. Only 0x965392 ran in four frames of the stock
  boot's shooting screen (return address 0x965396) [EMU]; what the other two are for (other
  screens?) is not known, and frames that go through them get no rectangle; the call's result is not used by the caller. One
  4-byte instruction changes, to another `bl`; both targets are Thumb.
- **Drawing calls [EMU]:** the firmware's own screen clears are the same pair,
  vgSetfv(0x1121, 4, ptr) then vgClear (full clear 0, 288, 720, 480), and it sets the colour
  again before each of its clears, so ours leaves no state behind that it relies on.
  [INF, medium: seen for the shooting screen's frames only.]

## What the test shows [EMU, Machine(tlb='cpu')]

- The pinned bytes are what clang 20.1.8 makes from `hello.c`; capstone: the code's only
  calls are the three above, nothing else leaves it, it ends with `pop {r4, r5, r7, pc}`.
- Builder: wrong old bytes at the hook refused; code over bytes that are not 0xFF refused;
  `verify`: 94 bytes differ between the two images = 68 data + 26 ECC, in 2 chunks.
- Boot: no erase, no ECC error in 44,873 chunks read, block map as worked out, flag 0x42
  completed, run-in-place parts = `decrypted/` + exactly the 4 hook bytes, the code is in RAM
  when the plug-ins are loaded and still there at the end, no core stopped.
- First frame: 612 drawing calls against the stock boot's 610. The two new ones are the last
  before eglSwapBuffers and come from inside our code (return addresses 0xCB2922, 0xCB2932);
  eglSwapBuffers gets the stock arguments (1, 0x5516700), now from 0xCB293A; the other 609
  records equal the stock ones. Our painter's picture: 9,600 pixels changed (120 x 80, all
  magenta), none outside. Pictures: `out/frame_stock.png`, `out/frame_hello.png`.
- Second frame: the firmware carried on after our code returned; 457 calls against 455,
  again the stock records plus our three at the end. One difference is left out of the
  comparison and named by the test: at 35 calls of vgGetError (which takes no arguments)
  two leftover registers are higher by a fixed amount (r1 + 80, r2 + 64) - they look like
  the engine's own counters, moved on by our two calls [INF, not traced].

## What it could break / what is not shown

- The rectangle is drawn on EVERY frame that goes through this swap call, on every screen
  (menus, playback ...), not only the shooting screen. Seen: the first two frames.
- The DMP graphics engine is not emulated. "The rectangle shows" means: the firmware's
  OpenVG entry points got the two calls, and our painter (our reading of the standard)
  paints them. Scissor or mask state of the real engine at that moment: not seen.
- Whether the body's MMU allows running code at 0xCB2900: the emulator ran it with the
  firmware's own page tables (`tlb='cpu'`) [EMU]; not hardware proof.
- The code uses 32 bytes of the caller's stack (16 pushed + 16 for the colour) plus what
  vgSetfv / vgClear need, on the drawing task's stack. Stack headroom of that task: not
  measured. [INF, low risk: the same task calls far deeper drawing code.]
- A self-check of plug-in memory in a state the emulator does not reach: not excluded (as in
  `dev/first_patch/patch.md`).
- The ECC is `gx8ecc`'s arithmetic, not the controller's (as in first_patch).
- The CPU model given to clang (`cortex-a9`) is a guess; the code uses only plain Thumb-2
  (ARMv7-A) instructions: capstone decodes all 24, and the emulator's Cortex-A15 ran them.

## Files

- `hello.c`, `link.ld` — the source and where it is linked (firmware addresses as symbols).
- `build.py` — pinned code bytes, the two patches, the builder call
  (`tools/nand/patch_image.py` does the work); `--compile` builds `hello.c` again and
  compares.
- `out/` — git-ignored and **private** (built from the body's image, holds its settings and
  serial): `imageA_hello_code.bin`, `build_report.json`, the pictures, clang's `hello.o /
  .elf / .bin`.

Build: `C:\Python314\python -I dev/hello_code/build.py --replace [--compile]`
Test: `C:\Python314\python -P tools/emu/test_hello_code.py [--wrong stock|nohook]`

## How to write the next routine (the recipe this proves)

1. Write C with `extern` firmware functions; give their addresses (+1 for Thumb) in `link.ld`.
2. Compile: `clang --target=thumbv7a-none-eabi -mcpu=cortex-a9 -mthumb -Os -ffreestanding
   -nostdlib -fno-pic -ffunction-sections -mfloat-abi=soft -c`; link: `ld.lld -N
   --defsym=BLOB=<addr> -T link.ld`; `llvm-objcopy -O binary -j .text`.
3. Free space: 0xCB2940 - 0xCBFFFF is still unused (about 54 KB).
4. Hook with a `bl` (reach: 16 MB either way; `build.thumb_bl`), old bytes checked by the builder.
5. Test on `Machine(tlb='cpu')`, with a control that leaves the hook out.
