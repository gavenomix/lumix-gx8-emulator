# lumix-gx8-emulator

A PC emulator that runs the **real firmware of the Panasonic Lumix DMC-GX8** (v2.2): four ARM
cores, interrupts, timers, the memory chip, an SD card, buttons, dials and the touch screen.
The firmware starts by itself, loads its settings and plug-ins, and draws its own screens in a
browser page you can click.

This is a hobby study of a camera the author owns. It is **not** affiliated with Panasonic.
Help is very welcome - see "Help wanted".

Part one of the project (getting the firmware's key from your own camera, read-only) is here:
[lumix-gx8-usb-service](https://github.com/gavenomix/lumix-gx8-usb-service).

## What works today

Everything below was seen **in the emulator**. The hardware models are our own guesses made
from the firmware's code and from read-only memory reads of one real camera, so "works in the
emulator" is not proof of how the hardware behaves.

- Start-up through the camera's own three loaders into the main program
- The shooting screen, the menus, Q.MENU, touch (one finger), both click wheels
- Playback: full screen, 12 / 30 thumbnails, calendar, zoom, histogram page, Delete Multi
- Live view with a still picture standing in for the sensor, and a 15 mm lens stand-in
- The official firmware update, run from the pretend SD card (2.2, and real 1.1 / 2.0 / 2.1 -> 2.2)
- A service-mode start by keys, ROM BACKUP and restore, and a complete power-off
- Our own small C routine running inside the emulated firmware (`dev/hello_code/`)
- A C core for speed: menus run at about the real camera's pace
- A log of every file name the firmware asks its card for (`tools/emu/filelog.py`)
- The firmware's own frame sequencer and power-off (a timer rule read from the body: see below)

Not there: the shutter and the motion picture button, a real sensor picture, sound, Wi-Fi,
the viewfinder, video recording.

## What is NOT in this repository (on purpose)

- **No firmware, no key, no memory dumps.** You bring your own.
- **No tools that talk to a camera.** Nothing here can touch a real camera.
- **Nothing about flashing changed firmware to a camera.** No changed data has ever been
  written to the author's camera, and this repository does not help you do it. A bad write
  can kill a GX8 for good; there is no known way back.

## What you need to run it

1. Windows, 64-bit (the C core builds for that only for now), Python 3.14, `clang`.
2. `pip install unicorn capstone numpy pillow`
3. The decrypted firmware sections in `decrypted/` (`loader1.bin`, `program.bin`,
   `postboot1.bin` ...). Get the key from your own camera with the repository linked above,
   then `python tools/decrypt_firmware.py`.
4. **A copy of your own camera's memory chip** at `body_backup/nand_v22/imageA_ecc.bin`.
   This is the hard part today: the emulator starts from a chip image, and the tool that
   read the author's chip is not published. See the first item of "Help wanted".

Then: `start-bench.bat` (edit the Python path in it if yours differs) and open
`http://127.0.0.1:8731/`. Tests: `python -P tools/run_tests.py`.

## Changes since the first cut (2026-11-27)

- Timers: a write to a timer's load register restarts a one-shot that ended by itself (ARM SP804
  behaviour). With it the firmware runs its own frame sequencer and powers itself off; the old
  model is `GX8_TIMER_RELOAD=0`. Read from one real camera's memory, not guessed.
- A parked core (`b .` with interrupts open) wakes on an interrupt (`GX8_PARK_WAKE=0` = old rule).
- The pretend SD card's FAT is the size the GX8's own Format makes (no more "formatted by an
  external device" notice).
- `nandwrite.Jobs`: injected jobs now enter in Thumb mode (they crashed before).
- New: `tools/emu/filelog.py` + `test_filelog.py`.

## Project news (2026-12-03)

The emulator code here has not changed since 2026-11-27. What it has been used for since:

- **Own code has run on a real GX8, from RAM only.** A small routine was written into free RAM over
  the USB service interface and hooked into the screen redraw; it drew on the camera's own monitor.
  A lever off / on keeps it (a restart that keeps RAM), a battery pull clears it. The flash chip was
  not written. Rehearsed here first.
- **Photo Style colour is a 16-direction hue engine** in the Cb / Cr plane (per direction two gains
  and a hue shift, plus four master gains), one record per style. Checked on the camera by changing
  one style's record in RAM and measuring photographs of a target.
- **Video, read-only:** the body records H.264 High, 8-bit 4:2:0; no bit-depth switch found on the
  path to the encoder. The format table holds more modes than the menu offers.
- **A loader for mods from the SD card** (in RAM, one hook, a checked file, bad files ignored) runs
  end to end in this emulator. On the camera its bytes have been placed in RAM and read back, not
  yet switched on.

None of that code is in this repository yet; "works in the emulator" is not "works on the camera".

## Layout

- `tools/emu/` - the emulator. `gx8smp.py` is the machine, `ccore/gx8core.c` its fast core,
  `bench.py` the browser page, `gx8controls.py` the buttons by name, `exp_*.py` the stand-ins
  for hardware we do not model properly (each says in its own file what is known).
  `test_*.py` are the tests; each can fail on purpose (`--wrong ...`).
- `tools/re/` - small disassembly helpers. `tools/nand/` - the chip image's format.
- `dev/` - small experiments: our own code in the firmware, a patched boot, the bench page's design.
- `sdcard/`, `sensor/` - put your own pictures here for the pretend card and the pretend sensor.

Comments in the code point at `notes/...` files. Those research notes are not published yet;
they will follow once they are tidied.

## Help wanted

- **A start image made from the public firmware file alone**, so that nobody needs a dump of
  their own camera to try this. `tools/nand/gx8nand.py` has a builder for test images; nobody
  has tried to boot from one yet.
- Linux / macOS build of the C core.
- People who know Panasonic's (Venus Engine era) hardware: timers, the image processor, the
  display controller, the lens protocol. Many stand-ins here are guesses.
- Owners of a GX8 (or GX7 II / GX80 / G7, the same family) who can say how the real camera
  behaves where the emulator is unsure.
- Anyone with experience making a hardware way back (a chip programmer on a spare board).

## License

MIT - see `LICENSE`. It covers the code in this repository, which is the author's own work.
Panasonic's firmware is not part of it and is not covered.

## Thanks

The key-recovery method that made this possible is
[flickering-star/lumix-firmware-research](https://github.com/flickering-star/lumix-firmware-research).
