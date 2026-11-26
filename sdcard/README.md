# sdcard/ - the pretend camera's SD card

Put files here the way they lie on a real card. The emulator copies this folder onto its
pretend card when it starts (`cardfiles.folder_card`, `bench.py --card-folder`,
`start-bench.bat`, the one start file since 2026-11-24):

    sdcard/DCIM/100_PANA/P1000001.JPG      -> the firmware calls it 100-0001
    sdcard/DCIM/102_PANA/P1020315.JPG      -> 102-0315
    sdcard/GX8__V22.bin                    -> a file in the card's top folder

Rules:
- Names as the camera makes them: at most 8 characters + 3 for the ending, letters, digits,
  `_` and `-`. Anything else is left out and the start-up says so.
- The folder is only READ. What the firmware writes to its card (a deleted picture, a
  favourite mark, new settings) stays inside the running emulator and is gone when it stops.
  Nothing here is ever changed by the emulator.
- Everything in this folder except this file is kept out of git (`.gitignore`): camera files
  are the owner's own pictures.
- Never put `ship.txt`, `FACT_*.TXT` or `EEPROM0*.txt` here to copy to a real card later
  (`CLAUDE.md`, "Never, at any level").

See what would go on the card:  `C:/Python314/python -P tools/emu/cardfiles.py --folder`
