"""Test: the drawing-call logger's quick reads give what the reference reads give.

vglog.Log notes every OpenVG call with its registers, six stack words and the data behind
its pointers. Since 2026-11-21 it reads the registers with one library call and takes stack
words and data straight from the machine's RAM buffer (vglog.FAST); before, each was a call
through Unicorn's Python binding. Here the bench rig runs with vglog.CHECK on: every logged
call is read both ways and the two must be equal (registers, stack words, every block of
data), through the start-up screens, a touch on the "<" tab and a MENU tap. All [EMU].

  1. the rig runs to the end with no difference;
  2. enough was compared to mean something (calls and data blocks counted).
Way to see it fail:
  --wrong   the quick way reads the stack one word off (vglog.WRONG) -> check 1 fails.

Offline. Run:  python -P tools/emu/test_vglog.py [--wrong] [--to S]      exit 0 = pass.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import gx8smp  # noqa: E402,F401
import vglog  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--wrong', action='store_true', help='quick stack read one word off: must fail')
    ap.add_argument('--to', type=float, default=1.6, help='pretend seconds to run')
    a = ap.parse_args()
    bad = []

    def check(name, ok, detail):
        print('%-4s %-46s %s' % ('ok' if ok else 'FAIL', name, detail), flush=True)
        if not ok:
            bad.append(name)

    vglog.FAST, vglog.CHECK, vglog.WRONG = True, True, a.wrong
    import bench
    rig = bench.Rig()
    m = rig.m
    tapped = lifted = menu = False
    t_tap = None
    why = ''
    try:
        while m.timers.clock / 27e6 < a.to:
            now = m.timers.clock / 27e6
            if not tapped and rig.keys_ready() and now >= 0.5:
                tapped, t_tap = True, now
                rig.touch.press(700, 315)
            if tapped and not lifted and now >= t_tap + 0.08:
                lifted = True
                rig.touch.release()
            if lifted and not menu and now >= t_tap + 0.5:
                menu = True
                rig.controls.tap('menu')
            rig.controls.pump()
            rig.touch.pump()
            stop = m.run(5, until=rig.until)
            if not stop.startswith('turn budget'):
                why = 'the machine stopped: %s' % stop
                break
    except AssertionError as e:
        why = str(e)[:300]
    log = rig.vg
    reads = getattr(log, 'checked_reads', 0)
    check('quick reads = reference reads, every call', not why,
          why or '%d calls and %d data blocks read both ways, %.2f pretend s' % (log.checked, reads, m.timers.clock / 27e6))
    check('enough was compared', log.checked >= 3000 and reads >= 300 and menu and log.frame >= 8,
          '%d calls, %d data blocks, %d frames, touch %s, MENU %s' % (log.checked, reads, log.frame, lifted, menu))
    print('RESULT: %s' % ('PASS' if not bad else 'FAIL: ' + ', '.join(bad)))
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
