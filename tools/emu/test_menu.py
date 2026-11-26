"""Test: MENU/SET opens the menu, the cursor moves, Delete goes back to the shooting screen.

Runs the bench rig (bench.Rig: the machine, the experiments, the drawing-call log, the
controls) and presses buttons the way the page does. All [EMU]:
  1. the firmware accepts keys within 1 pretend second (no card task to wait for);
  2. MENU/SET: the firmware's screen word 0x1C6DBC8 goes from 0x1001 (shooting screen; the
     body's value [HW]) to 0x0001, and a frame of more than 500 drawing calls is drawn;
  3. Down: another frame is drawn (the cursor moved) and the menu is still up;
  4. Delete / Back: the screen word is 0x1001 again;
  5. the "message on screen" word 0x1C6DBD2 is 0 at the end (0 on the body [HW]);
  6. no core has stopped, and the list of interrupts opened at a place the emulator does
     not watch (gx8smp, Machine.missed_unmask) is empty;
  7. the language table was read whole: the entry of text id 0x66 ("No.Reset") points into
     the loaded English text (a value above 0x5FFFFFF). The firmware reads that table
     starting in the middle of a NAND page; a chip model that ignores the start column
     leaves ids 0-0xBF pointing at single symbol codes, and those labels come out as rows
     of squares (found 2026-11-20).
With --no-card the slot is empty (the firmware's no-card notice is up for the first
seconds; the menu must open all the same). run_tests.py runs both.
Ways to see it fail:
  --no-column  the chip model ignores the column register again -> check 7 fails.
  --wrong   the two inputs as they were until 2026-11-20 (gx8smp.PINS_BODY_READ: "card in"
            with a card that never answers, and pin 0x7C342C9C bit 18 set): keys come late
            and the box "Insert SD card again" swallows them -> checks 1 and 2 fail.

Offline. Run:  python -P tools/emu/test_menu.py [--no-card] [--wrong | --no-column]     exit 0 = pass. About 40 s.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import bench  # noqa: E402
import gx8smp  # noqa: E402

SCREEN, MESSAGE = 0x1C6DBC8, 0x1C6DBD2
TEXT_TABLE = 0x5400D00                  # one pointer per text id (FUN_00a344aa) [OBS]


def main():
    if '--wrong' in sys.argv:
        gx8smp.PINS = dict(gx8smp.PINS_BODY_READ)
    if '--no-column' in sys.argv:
        import test_mount_dupes as tm
        orig = tm.Controller.write
        tm.Controller.write = lambda self, off, val: orig(self, off, 0 if off == 0x12 else val)
    rig = bench.Rig(card='--no-card' not in sys.argv)
    m = rig.m
    bad = []
    frames = []                         # drawing calls per finished frame
    last = [0]

    def check(name, ok, detail):
        print('%-4s %-40s %s' % ('ok' if ok else 'FAIL', name, detail))
        if not ok:
            bad.append(name)

    def u16(addr):
        return int.from_bytes(m.ram[addr:addr + 2], 'little')

    def now():
        return m.timers.clock / 27e6

    def step():
        rig.controls.pump()
        stop = m.run(5, until=rig.until)
        if rig.vg.frame != last[0]:
            last[0] = rig.vg.frame
            calls = rig.vg.calls
            cut = max(i for i, rec in enumerate(calls) if rec['name'] == 'eglSwapBuffers') + 1
            frames.append(cut)
            del calls[:cut]
        return stop.startswith('turn budget')

    def run_to(t):
        while now() < t and step():
            pass

    while not (rig.keys_ready() and now() >= 0.6) and now() < 1.0 and step():
        pass
    check('keys accepted within 1 s', rig.keys_ready(), 'at %.2f pretend s' % now())
    run_to(1.0)
    before, n = u16(SCREEN), len(frames)
    rig.controls.tap('menu')
    run_to(now() + 0.6)
    check('MENU/SET opens the menu', before == 0x1001 and u16(SCREEN) == 0x0001 and any(c > 500 for c in frames[n:]),
          'screen word %#06x -> %#06x, frames after the tap: %s' % (before, u16(SCREEN), frames[n:][:5]))
    n = len(frames)
    rig.controls.tap('down')
    run_to(now() + 0.6)
    check('Down redraws, menu still up', len(frames) > n and u16(SCREEN) == 0x0001,
          'frames %s, screen word %#06x' % (frames[n:][:4], u16(SCREEN)))
    rig.controls.tap('delete')
    run_to(now() + 0.7)
    check('Delete / Back returns to the shooting screen', u16(SCREEN) == 0x1001, 'screen word %#06x' % u16(SCREEN))
    check('no message box left on screen', u16(MESSAGE) == 0, 'message word %#x' % u16(MESSAGE))
    dead = [(c.n, c.why) for c in m.cores if c.state in ('dead', 'parked')]
    check('no core stopped', not dead, str(dead))
    check('no interrupt opened at an unwatched place', not m.missed_unmask,
          '%d events %s' % (len(m.missed_unmask), [(t, c, hex(p)) for t, c, p in m.missed_unmask[:4]]))
    entry = m.u32(TEXT_TABLE + 4 * 0x66)
    check('language table read whole (text id 0x66)', entry > 0x5FFFFFF, 'entry %#x' % entry)
    print('RESULT: %s' % ('PASS' if not bad else 'FAIL: ' + ', '.join(bad)))
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
