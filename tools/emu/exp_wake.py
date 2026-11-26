"""Experiment: start as after a normal power-on instead of as a wake-up from sleep.

The emulator boots from the image of the body's own memory chip (2026-11-18). In that image
the saved settings hold eep_ow + 0x322 = 1; the card backup of the same body taken one day
earlier (ROM BACKUP, 2026-11-17) holds 0 there, and so does the factory default [HW, files].
What the firmware does with the word [OBS]: at start-up task 2 copies RAM 0x40322 to
0x1E50D3C (0x15AC86); when it is 1 the controller calls FUN_0032492c (0xA3016), which sets
state byte 0x1C77E10 = 6 and raises warning number 2. Seen in the emulator [EMU]: the first
screen is then a battery icon, the card icon and the words "Sleep Cancel", and the first key
press only takes the firmware to the shooting screen.
[INF medium] The word marks "the camera was asleep when the settings were saved": the body
sleeps after about four minutes in service mode, the chip was read in service mode over a long
time, and the image has a section called dram_sleep.

This experiment makes that one word read 0 at the moment task 2 fetches it, so the firmware
takes its normal power-on path, as the owner sees on the body ("the shooting screen at once").
Nothing else in the settings is changed. It is an emulator-side stand-in for "the settings
were saved by a camera that was switched off normally" - not a firmware patch and not a
change to the image file.

Offline. Use:  import exp_wake; exp_wake.attach(machine)
"""
from unicorn import UC_HOOK_CODE

READ_SITE = 0x15AC86                    # ldrh.w r0, [r5, #0x322]   (r5 = 0x40000, the settings in RAM)
FLAG = 0x40322


def attach(m):
    """Sets m.sleep_flag_was to the value the settings held (None until the firmware gets there)."""
    m.sleep_flag_was = None

    def on_read(uc, addr, size, _):
        if m.sleep_flag_was is None:
            m.sleep_flag_was = int.from_bytes(m.ram[FLAG:FLAG + 2], 'little')
        m.ram[FLAG:FLAG + 2] = b'\x00\x00'
    for c in m.cores:
        c.uc.hook_add(UC_HOOK_CODE, on_read, begin=READ_SITE, end=READ_SITE)
    return m
