"""Test: the second screen layer's memory as plain pages gives the same machine as before.

0xD0000000-0xD005FFFF is plain memory on the body [HW, notes/BODY_READ_d0_block.md]. Since
2026-11-21 the emulator maps it as ordinary memory from the start (gx8smp.PLAIN_SPANS,
Core._map_plain); before, each page was a register page found on first touch (a callback
region), which made every access there slow. This test runs a bench rig of each kind side by
side, one round at a time, with the comparisons of test_ccore.py (after every round: clock,
every core's registers, interrupts, timers; every --every rounds: all of RAM, every page
buffer including the layer's, the CPU contexts). All [EMU].

  1. a plain Machine() has the layer's pages as plain memory on every core (in Core._pages,
     not among the pages found on first touch);
  2. bench rig, C core, with a tap on the "<" touch tab: plain pages = register pages found
     on first touch; and the layer's buffers are not empty at the end (the firmware drew).
Way to see it fail:
  --wrong   the plain pages are mapped onto buffers of their own (GX8_PLAIN_WRONG=buffer),
            so what the firmware draws never reaches machine.hw_page -> check 2 fails.

Offline. Run:  python -P tools/emu/test_plain_pages.py [--quick] [--wrong] [--rig S] [--tap S]
               [--every N]                                            exit 0 = pass.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import gx8smp  # noqa: E402
import test_ccore  # noqa: E402
import test_tlb_mode  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--quick', action='store_true', help='the short run for tools/run_tests.py')
    ap.add_argument('--wrong', action='store_true', help='plain pages on buffers of their own: must fail')
    ap.add_argument('--rig', type=float, help='pretend seconds of the bench rig')
    ap.add_argument('--tap', type=float, help='pretend second of the tap on the touch tab')
    ap.add_argument('--every', type=int, default=25, help='rounds between full comparisons (RAM, pages, contexts)')
    a = ap.parse_args()
    rig_end = a.rig or (0.8 if a.quick else 1.9)
    tap_at = a.tap or (0.55 if a.quick else 1.5)
    bad = []

    def check(name, ok, detail):
        print('%-4s %-46s %s' % ('ok' if ok else 'FAIL', name, detail), flush=True)
        if not ok:
            bad.append(name)

    spans = gx8smp.PLAIN_SPANS
    pages = [p for lo, hi in spans for p in range(lo, hi, gx8smp.PAGE)]
    m = gx8smp.Machine()
    held = [c.n for c in m.cores if all(p in c._pages and p not in c._dyn for p in pages)]
    kinds = set()
    for c in m.cores:
        for lo, hi, perms in c.uc.mem_regions():
            if lo in pages:
                kinds.add((hi - lo + 1, perms))
    check('the layer is plain memory on every core', spans and len(held) == len(m.cores) and kinds == {(gx8smp.PAGE, 3)},
          '%d pages (%s), on cores %s, mapped as (size, rights) %s' % (
              len(pages), ', '.join('%#x-%#x' % s for s in spans), held, sorted(kinds)))
    del m

    import bench
    rigs = {}
    for kind in ('first touch', 'plain'):
        old = gx8smp.PLAIN_SPANS, gx8smp.WRONG_PLAIN
        gx8smp.PLAIN_SPANS = () if kind == 'first touch' else spans
        gx8smp.WRONG_PLAIN = a.wrong and kind == 'plain'
        try:
            rigs[kind] = bench.Rig(paint=False)
        finally:
            gx8smp.PLAIN_SPANS, gx8smp.WRONG_PLAIN = old
    for p in pages:                     # the comparison wants the same set of page buffers on both sides
        rigs['first touch'].m.hw_page(p)
    by_machine = {id(r.m): r for r in rigs.values()}
    tapped, lifted = set(), set()

    def step(m, _r):
        rig = by_machine[id(m)]
        now = m.timers.clock / 27e6
        if id(m) not in tapped and now >= tap_at and rig.keys_ready():
            tapped.add(id(m))
            rig.touch.press(700, 315)
        if id(m) in tapped and id(m) not in lifted and now >= tap_at + 0.08:
            lifted.add(id(m))
            rig.touch.release()
        rig.controls.pump()
        rig.touch.pump()
        m.run(1, until=rig.until)

    name = 'bench rig: plain pages = pages found on first touch'
    ref, new = rigs['first touch'].m, rigs['plain'].m
    dyn = sum(1 for p in pages if p in ref.cores[0]._dyn)
    if dyn or any(p in new.cores[0]._dyn for p in pages):
        check(name, False, 'the two rigs were not built as meant')
    else:
        ok, text = test_tlb_mode.lockstep('bench rig', ref, new, step, lambda m: m.timers.clock / 27e6 >= rig_end, a.every)
        text = text.replace('normal TLB: ', 'first touch:').replace('virtual TLB:', 'plain:      ')
        if ok:
            drawn = sum(1 for p in pages if any(bytes(new._hw[p])))
            found = sum(1 for p in pages if p in ref.cores[0]._dyn or p in ref.cores[2]._dyn)
            text += '; "<" tab touched at %.2f s; %d of the layer\'s %d pages hold something; the old way found %d of them by first touch' % (
                tap_at, drawn, len(pages), found)
            if len(lifted) != 2 or not drawn or not found:
                ok, text = False, 'nothing to compare: the firmware did not draw on the layer (%s)' % text
        check(name, ok, text)
    print('RESULT: %s' % ('PASS' if not bad else 'FAIL: ' + ', '.join(bad)))
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
