"""Test: the bench rig boots to the shooting screen in P and the scanner survives the display tick.

Builds the same machine as bench.py (gx8smp + the experiments exp_gfx, exp_jpeg, exp_vd,
exp_frames, exp_wake + the drawing-call log) and checks, all [EMU]:
  1. the firmware reads the mode dial as P (byte 0x1C7A2AE = 0B, the body's value on P);
  2. a frame of at least 30 drawn shapes appears within 2 pretend seconds (the shooting
     screen; the "Sleep Cancel" screen the saved settings start in has 8);
  3. task 14 (the scanner) keeps running after the display tick has started: its run count
     goes up by at least 5 between 150 and 450 turns after the first frame;
  4. no core has stopped.
Ways to see it fail (run each once after a change to these parts):
  --no-ready   the display-side status bit 0x7F009020 reads 0 again -> check 3 fails
  --as-saved   without exp_wake -> check 2 fails
  --no-dials   without the second converter -> check 1 fails (the firmware reads Creative Video)

Offline. Run:  python -P tools/emu/test_bench_boot.py [--no-ready | --as-saved | --no-dials]
exit 0 = pass. About two minutes.
"""
import collections
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import bench  # noqa: E402
import gx8smp  # noqa: E402
import gx8controls as gc  # noqa: E402

LIMIT = 4000
SCREEN_BY = 2.0             # pretend seconds. With a card in (the default since 2026-11-20) the
#                             shooting screen comes at about 0.4 s; without exp_wake ("Sleep
#                             Cancel" first) only at about 5 s, which --as-saved must show


def main():
    if '--no-dials' in sys.argv:
        orig = gx8smp.Machine.__init__
        gx8smp.Machine.__init__ = lambda self, *a, **k: orig(self, *a, **dict(k, dials=False))
    rig = bench.Rig(wake='--as-saved' not in sys.argv, tick_ready='--no-ready' not in sys.argv)
    m = rig.m
    bad = []

    def check(name, ok, detail):
        print('%-4s %-34s %s' % ('ok' if ok else 'FAIL', name, detail))
        if not ok:
            bad.append(name)

    m.run(LIMIT, until=lambda mm: rig.until(mm) or mm.vd_from is not None)
    if m.vd_from is None:
        check('first frame', False, 'no finished frame in %d turns' % LIMIT)
    else:
        # CHANGED 2026-11-20: not "the first frame" any more but "a frame within SCREEN_BY":
        # other screens can come first (the "Sleep Cancel" screen, a notice).
        def shapes():
            n = collections.Counter(r['frame'] for r in rig.vg.calls if r['name'] == 'vgDrawPath')
            return max(n.values()) if n else 0
        while shapes() < 30 and m.timers.clock / 27e6 < SCREEN_BY:
            if not m.run(200, until=rig.until).startswith('turn budget'):
                break
        first = shapes()
        check('mode dial reads P', m.ram[gc.MODE_BYTE][0] == 0x0B, 'byte %02x (body 0b)' % m.ram[gc.MODE_BYTE][0])
        check('the shooting screen is drawn', first >= 30, 'a frame of %d shapes by turn %d (%.1f pretend s)' % (
            first, m.turn, m.timers.clock / 27e6))
        m.run(150, until=rig.until)
        a = bench.tasks(m).get('014', 0)
        m.run(300, until=rig.until)
        b = bench.tasks(m).get('014', 0)
        check('scanner alive under the tick', b - a >= 5, 'task 14 ran %d times in 300 turns' % (b - a))
    dead = [c.n for c in m.cores if c.state in ('dead', 'parked')]
    check('no core stopped', not dead, str(dead))
    print('turn %d' % m.turn)
    print('RESULT: %s' % ('PASS' if not bad else 'FAIL: ' + ', '.join(bad)))
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
