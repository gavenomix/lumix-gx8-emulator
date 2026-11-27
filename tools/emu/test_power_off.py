"""Test: the firmware's own power-off in the emulator (the power lever, gx8controls.POWER).

bench.Rig(playback=True, live=True, lens='15mm') on a chip that takes writes; 1 pretend s on
the shooting screen, then the lever is flipped to OFF (pin 0x7F081080 bit 5 low). The firmware
must then, by itself and within 12 pretend s [EMU; the owner's description of the body: the
LUMIX logo, then off]:
  1. stop its live view: the frame sequencer posts the "last frame" message 0x2D105 and the
     camera sequence answers the power task (FUN_00126818);
  2. run its shut-down routine FUN_002a9050 and save the way a NORMAL power-off does [OBS:
     the routine's branch for the power block's word + 0x30 = 0, FUN_0033df38]: ONE copy of
     the settings (area 0 or 1 of FUN_0035d3ca) and area 3 - and NOT the adjustment data
     (area 2; FUN_0033de82 / FUN_0033de9a, the "save everything" pair, do not run);
  3. write the chip the way a save does: whole blocks only (page programs a multiple of 64),
     at least 5 blocks, one erase per block or one fewer, and no command the chip model does
     not know;
  4. leave the adjustment data in RAM as it was (a power-off must not change calibration);
  5. reach its final power-off routine FUN_002a8ff0 and leave for the shut-down code in the
     chip's own memory: core 0 ends at 0x60008000, nothing else stops a core.
  6. the firmware drew something after the lever went (the logo screen): at least one frame.

The test switches the timer rule on for itself (GX8_TIMER_RELOAD=1; the default since 2026-11-26, gx8smp).
--wrong oldtimer   the old timer model (GX8_TIMER_RELOAD=0: an ended
                   one-shot is not restarted by a write to its load register) with our forced
                   frame message: the firmware's frame sequencer stays on hold and the
                   power-off stops waiting for the last frame. Must fail (1 - 5).
--wrong nolever    the lever is left at ON: must fail.
Offline. Run:  C:\\Python314\\python -P tools/emu/test_power_off.py [--wrong oldtimer|nolever]
"""
import os
import sys

WRONG = sys.argv[sys.argv.index('--wrong') + 1] if '--wrong' in sys.argv else None
os.environ['GX8_TIMER_RELOAD'] = '0' if WRONG == 'oldtimer' else '1'       # the timer rule (gx8smp.RELOAD_RESTARTS)
os.environ.pop('GX8_FRAME_MSG', None)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import unicorn  # noqa: E402,F401
from unicorn import UC_HOOK_CODE  # noqa: E402
from unicorn.arm_const import UC_ARM_REG_R0  # noqa: E402
import bench  # noqa: E402
import cardfiles  # noqa: E402
import gx8smp  # noqa: E402
import nandwrite  # noqa: E402
import walk  # noqa: E402

ADJ = 0x49000
POSTER, LAST_FRAME = 0x258C26, 0x2D105
STEPS = {0x126818: 'stopped', 0x2A9050: 'shutdown', 0x33DE82: 'save_adj', 0x33DE9A: 'save_both', 0x2A8FF0: 'final'}
SAVE_AREA = 0x35D3CA
OFF_CODE = 0x60008000


def main():
    keep = gx8smp.NandChip
    gx8smp.NandChip = nandwrite.WritableChip
    try:
        w = walk.Walker(os.path.join(os.environ.get('TEMP', '.'), 'gx8_test_power_off'), playback=True, live=True,
                        lens='15mm', card=cardfiles.picture_card())
    finally:
        gx8smp.NandChip = keep
    m, ctl = w.m, w.m.nand.ctl
    order, last_frames, areas = [], [0], []

    def on(uc, addr, size, _):
        if addr == POSTER:
            if uc.reg_read(UC_ARM_REG_R0) == LAST_FRAME:
                last_frames[0] += 1
        elif addr == SAVE_AREA:
            areas.append(uc.reg_read(UC_ARM_REG_R0))
        else:
            order.append((STEPS[addr], len(ctl.programs)))
    for c in m.cores:
        for a in list(STEPS) + [POSTER, SAVE_AREA]:
            c.uc.hook_add(UC_HOOK_CODE, on, None, begin=a, end=a)
        c.uc.ctl_flush_tb()
    w.run(1.0)
    adj_before = bytes(m.ram[ADJ:ADJ + 0xC000])
    frames_before = w.frames
    ctl.arm()
    if WRONG != 'nolever':
        w.rig.controls.power(False)
    stopped, t0 = None, w.now()
    try:
        while w.now() - t0 < 12:
            w.run(0.25)
    except RuntimeError as e:
        stopped = str(e)
    names = [n for n, _ in order]
    programs, erases = len(ctl.programs), len(ctl.erases)
    states = [(c.n, c.state, c.pc()) for c in m.cores]
    print('after %.2f pretend s: steps %s; areas saved %s' % (w.now() - t0, order, areas))
    print('last-frame messages %d; chip: %d page programs, %d erases, unknown commands %s' % (
        last_frames[0], programs, erases, ctl.unexpected[:3]))
    print('cores: %s; the run ended: %s' % ([(n, s, '%#x' % pc) for n, s, pc in states], stopped))
    checks = [
        ('1. the last frame is posted and the sequence answers', last_frames[0] >= 1 and 'stopped' in names),
        ('2. shut-down routine; one settings copy and area 3 saved, not the adjustment data',
         'shutdown' in names and 'save_adj' not in names and 'save_both' not in names
         and len(areas) == 2 and areas[0] in (0, 1) and areas[1] == 3),
        ('3. whole blocks written, no unknown command',
         programs >= 5 * 64 and programs % 64 == 0 and programs // 64 - 1 <= erases <= programs // 64 and not ctl.unexpected),
        ('4. the adjustment data in RAM unchanged', bytes(m.ram[ADJ:ADJ + 0xC000]) == adj_before),
        ('5. final power-off; core 0 at the shut-down code, no other core stopped',
         names[-1:] == ['final'] and states[0][2] == OFF_CODE and all(s not in ('dead', 'parked') for _, s, _ in states[1:])),
        ('6. the firmware drew after the lever went', w.frames > frames_before),
    ]
    ok = True
    for name, good in checks:
        print('  %-66s %s' % (name, 'ok' if good else 'FAIL'))
        ok &= bool(good)
    print('RESULT: %s' % ('PASS' if ok else 'FAIL'))
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
