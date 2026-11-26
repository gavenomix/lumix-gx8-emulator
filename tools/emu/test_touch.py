"""Test: the touch chip stand-in (touch.py) - taps reach the firmware as the body's did.

Runs the bench rig with touch.Touch and taps the picture. Checks:
  1. before any tap the firmware listens: interrupt 168 and the pin interrupt (0x7F0DE410
     bit 0) are on, and the record at 0x1F4DB86 is empty (the body's first read [HW]);
  2-3. a tap at the two places the owner tapped on the body (picture points made from the
     body's raw bytes, top-left and bottom-right): after the lift, the chip's bytes in RAM
     (0x1F4DB79..7D) and the first 8 bytes of the firmware's record equal what the body held
     after those taps [HW, notes/BODY_READ_touch.md]: this is the firmware's own
     raw -> screen conversion run on our bytes;
  4. the record's state goes 1 (down), then 3 (held), then 0 after the lift [OBS: code];
  5. the "<" touch tab at the right edge, tapped on the shooting screen, makes the firmware
     redraw the screen (a frame), and no frame is drawn in the same time without a tap;
  6. in the menu (MENU/SET), a tap on the third row opens that item: the firmware's
     message-box word 0x1C6DBD2 goes from 0 to not 0 [EMU: the No.Reset question was
     seen painted when this test was written]; Delete / Back then closes it;
  7. drag: while the finger is down and moves, the record's x, y follow it (the firmware's
     formula on our raw values) and its state stays 1 / 3;
  8. no core stopped;
  9. a saved state (snapshot.py, as the bench keeps one), loaded into a fresh rig: the chip
     stand-in the I2C model calls is that rig's Touch, and a tap on a menu row still opens it.
Ways to see it fail:
  --wrong-flip  feed raw x, y unreversed (the picture point itself) -> checks 2, 3 and 6
                fail (run 2026-11-21)
  --no-bell     never ring interrupt 168 -> checks 1-6 fail (1: the test's own stand-in
                then answers "not listening"; run 2026-11-21)
  --split       after loading, a second Touch registers itself as chip 0x90, so the page's
                clicks would go to an object the I2C model no longer calls -> check 9 fails.
                (A saved state itself cannot split them: snapshot.assign fills the existing
                objects in place, so rig.touch and machine.i2c.chips keep one object; tried
                2026-11-21 by leaving out the touch root, and the i2c root too: still one.)

Offline. Run:  python -P tools/emu/test_touch.py [--wrong-flip | --no-bell]   exit 0 = pass.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import bench  # noqa: E402
import touch  # noqa: E402

SCREEN, MESSAGE = 0x1C6DBC8, 0x1C6DBD2
# the body's bytes after each tap [HW, ram/touch/r2_R1.bin and r3_R1.bin]
BODY = {
    'top-left': (603, 391, bytes.fromhex('21125b8700'), bytes.fromhex('6700580099 02f702'.replace(' ', ''))),
    'bottom-right': (139, 45, bytes.fromhex('21008b2d00'), bytes.fromhex('0402b201ec0c7f0e')),
}


def main():
    rig = bench.Rig()
    m = rig.m
    t = rig.touch
    t.flip = '--wrong-flip' not in sys.argv
    if '--no-bell' in sys.argv:
        t.listening = lambda: False
    bad = []
    frames = []
    last = [0]

    def check(name, ok, detail):
        print('%-4s %-48s %s' % ('ok' if ok else 'FAIL', name, detail))
        if not ok:
            bad.append(name)

    def now():
        return m.timers.clock / 27e6

    def step():
        rig.controls.pump()
        t.pump()
        stop = m.run(5, until=rig.until)
        if rig.vg.frame != last[0]:
            last[0] = rig.vg.frame
            calls = rig.vg.calls
            cut = max(i for i, rec in enumerate(calls) if rec['name'] == 'eglSwapBuffers') + 1
            frames.append(now())
            del calls[:cut]
        return stop.startswith('turn budget')

    def run_to(x):
        while now() < x and step():
            pass

    def u16(a):
        return int.from_bytes(m.ram[a:a + 2], 'little')

    def tap(px, py, hold=0.08, after=0.4):
        states = []
        t.press(px, py)
        end = now() + hold
        while now() < end and step():
            states.append(t.record()[2])
        t.release()
        end = now() + after
        while now() < end and step():
            states.append(t.record()[2])
        return states

    while not (rig.keys_ready() and now() >= 1.0) and now() < 1.5 and step():
        pass
    run_to(1.2)
    check('firmware listens, record empty',
          m.gic.is_enabled(0, touch.IRQ) and t.listening() and bytes(m.ram[touch.RECORD:touch.RECORD + 22]) == bytes(22),
          'irq %d on: %s, pin on: %s, record %s' % (touch.IRQ, m.gic.is_enabled(0, touch.IRQ), t.listening(),
                                                    m.ram[touch.RECORD:touch.RECORD + 8].hex(' ')))
    all_states = []
    for name, (rx, ry, raw, rec) in BODY.items():
        px, py = touch.WIDTH - 1 - rx, touch.HEIGHT - 1 - ry
        all_states += tap(px, py, hold=0.3) + ['|']
        got_raw = bytes(m.ram[touch.RAW + 1:touch.RAW + 6])
        got_rec = bytes(m.ram[touch.RECORD:touch.RECORD + 8])
        check('%s tap: RAM equals the body' % name, got_raw == raw and got_rec == rec,
              'picture (%d, %d): raw %s (body %s), record %s (body %s)' % (
                  px, py, got_raw.hex(' '), raw.hex(' '), got_rec.hex(' '), rec.hex(' ')))
    seq = [s for i, s in enumerate(all_states) if i == 0 or s != all_states[i - 1]]
    check('record state: down, held, up, idle', seq == [0, 1, 3, 2, 0, '|'] * 2,
          'states in order: %s' % seq)

    run_to(now() + 0.4)
    n = len(frames)
    run_to(now() + 0.5)
    quiet = len(frames) - n
    n = len(frames)
    tap(700, 315, after=0.5)
    check('"<" tab redraws the shooting screen', quiet == 0 and len(frames) > n,
          'frames in 0.5 s without a tap: %d, after the tap: %d' % (quiet, len(frames) - n))

    rig.controls.tap('menu')
    run_to(now() + 0.8)
    before = u16(SCREEN)
    run_to(now() + 0.5)
    idle = u16(SCREEN)
    tap(360, 300, after=0.8)
    after = u16(SCREEN)
    rig.controls.tap('delete')
    run_to(now() + 0.8)
    back = u16(SCREEN)
    check('menu: a tap on a row opens it, Delete goes back',
          before == idle == 0x0001 and after not in (0x0001, 0x1001) and back == 0x0001,
          'screen word: menu %#06x, 0.5 s later %#06x, after the tap %#06x, after Delete %#06x' % (
              before, idle, after, back))
    # drag: the record follows the finger (the firmware's formula on our raw values)
    path = []
    t.press(200, 200)
    run_to(now() + 0.1)
    path.append(t.record())
    t.move(300, 250)
    run_to(now() + 0.1)
    path.append(t.record())
    t.release()
    run_to(now() + 0.3)

    def fw(px, py):
        rx, ry = touch.to_raw(px, py)
        return 639 - rx * 8 // 9, 479 - ry
    check('drag: the record follows the finger',
          [p[:2] for p in path] == [fw(200, 200), fw(300, 250)] and all(p[2] in (1, 3) for p in path),
          'records while down %s, expected %s' % (path, [fw(200, 200), fw(300, 250)]))
    dead = [(c.n, c.why) for c in m.cores if c.state in ('dead', 'parked')]
    check('no core stopped', not dead, str(dead))

    # a saved state (as the bench keeps one) must bring the touch back tied to the new rig
    import snapshot
    import tempfile
    roots = rig.roots()
    rig.controls.tap('menu')
    run_to(now() + 0.8)
    fd, spath = tempfile.mkstemp(suffix='.state')
    os.close(fd)
    try:
        snapshot.save(spath, m, roots)
        rig2 = bench.Rig()
        roots2 = rig2.roots()
        snapshot.load(spath, rig2.m, roots2)
        if '--split' in sys.argv:            # a second stand-in takes the chip's place
            touch.Touch(rig2.m)
    finally:
        os.remove(spath)
    m2, t2 = rig2.m, rig2.touch

    def run2(dur):
        end = m2.timers.clock + dur * 27e6
        while m2.timers.clock < end:
            rig2.controls.pump()
            t2.pump()
            if not m2.run(5, until=rig2.until).startswith('turn budget'):
                break
    tied = m2.i2c.chips.get((touch.BUS, touch.ADDR)) is t2
    s0 = int.from_bytes(m2.ram[SCREEN:SCREEN + 2], 'little')
    t2.press(360, 300)
    run2(0.08)
    t2.release()
    run2(0.8)
    s1 = int.from_bytes(m2.ram[SCREEN:SCREEN + 2], 'little')
    check('after a saved state: touch tied and working', tied and s0 == 0x0001 and s1 not in (0x0001, 0x1001),
          'chip stand-in is the rig\'s touch: %s; screen word %#06x -> %#06x after a tap on a menu row' % (tied, s0, s1))
    print('reports rung: %d, point reads by the firmware: %d' % (t.reports, t.reads))
    print('RESULT: %s' % ('PASS' if not bad else 'FAIL: ' + ', '.join(bad)))
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
