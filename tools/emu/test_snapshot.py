"""Test: a run that was saved and loaded ends exactly like one that was not.

snapshot.py keeps a machine's whole state in a file. All [EMU]:
  1. bare machine: run 700 turns, save, run 300 more -> fingerprint A (RAM hash, hardware
     pages, every core's registers, clock, interrupt counts). A fresh machine, state loaded,
     300 turns -> the same fingerprint;
  2. the saved file refuses a wrong key (another emulator version or chip image);
  3. bench rig (experiments, drawing-call log, controls): run to the first finished frame
     plus 300 turns, save, 400 more turns -> fingerprint and number of logged drawing calls.
     A fresh rig, state loaded, 400 turns -> the same.
Way to see it fail:
  --wrong   the timers are left out when loading -> check 1 fails.
  --quick   skip check 3 (the bare machine only, about 40 s).

Offline. Run:  python -P tools/emu/test_snapshot.py [--wrong] [--quick]     exit 0 = pass.
"""
import hashlib
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(__file__))
import gx8smp  # noqa: E402
import snapshot  # noqa: E402
from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_SP, UC_ARM_REG_LR  # noqa: E402


def fingerprint(m):
    regs = []
    for c in m.cores:
        regs.append((c.n, c.state, c.pc(), c.cpsr(), c.uc.reg_read(UC_ARM_REG_SP), c.uc.reg_read(UC_ARM_REG_LR),
                     tuple(c.uc.reg_read(UC_ARM_REG_R0 + i) for i in range(8)), c.irqs_taken))
    hw = hashlib.sha256(b''.join(b'%d' % p + bytes(m._hw[p]) for p in sorted(m._hw))).hexdigest()[:16]
    return (m.turn, m.timers.clock, hashlib.sha256(bytes(m.ram)).hexdigest()[:20], hw, tuple(regs),
            m.nand_words, tuple(sorted(m.timers.fired.items())))


def main():
    bad = []
    tmp = tempfile.mkdtemp(prefix='gx8snap_')
    path = os.path.join(tmp, 'bare.state')

    def check(name, ok, detail):
        print('%-4s %-46s %s' % ('ok' if ok else 'FAIL', name, detail))
        if not ok:
            bad.append(name)

    try:
        m = gx8smp.Machine()
        m.run(700)
        t = time.time()
        snapshot.save(path, m)
        t_save = time.time() - t
        m.run(300)
        a = fingerprint(m)
        m2 = gx8smp.Machine()
        t = time.time()
        snapshot.load(path, m2, skip_roots=('timers',) if '--wrong' in sys.argv else ())
        t_load = time.time() - t
        m2.run(300)
        b = fingerprint(m2)
        diff = [n for n, x, y in zip(('turn', 'clock', 'RAM', 'hardware pages', 'registers', 'NAND words',
                                      'timer interrupts'), a, b) if x != y]
        check('bare machine: loaded run = straight run', a == b,
              'differs in %s' % diff if diff else 'RAM %s, turn %d; file %.0f MB, save %.1f s, load %.1f s' % (
                  a[2], a[0], os.path.getsize(path) / 1e6, t_save, t_load))
        try:
            snapshot.load(path, gx8smp.Machine(), key='0' * 24)
            check('wrong key refused', False, 'loaded')
        except ValueError as e:
            check('wrong key refused', True, str(e)[:60])

        if '--quick' not in sys.argv:
            import bench
            path2 = os.path.join(tmp, 'rig.state')

            def roots(rig):
                return {'rig': rig, 'controls': rig.controls, 'vglog': rig.vg}
            rig = bench.Rig()
            rig.m.run(4000, until=lambda mm: rig.until(mm) or mm.vd_from is not None)
            rig.m.run(300, until=rig.until)
            snapshot.save(path2, rig.m, roots(rig))
            n0 = len(rig.vg.calls)
            rig.m.run(400, until=rig.until)
            a = fingerprint(rig.m) + (len(rig.vg.calls), rig.vg.frame, rig.armed)
            rig2 = bench.Rig()
            snapshot.load(path2, rig2.m, roots(rig2))
            same_start = len(rig2.vg.calls) == n0
            rig2.m.run(400, until=rig2.until)
            b = fingerprint(rig2.m) + (len(rig2.vg.calls), rig2.vg.frame, rig2.armed)
            diff = [n for n, x, y in zip(('turn', 'clock', 'RAM', 'hardware pages', 'registers', 'NAND words',
                                          'timer interrupts', 'drawing calls', 'frames', 'armed'), a, b) if x != y]
            check('bench rig: loaded run = straight run', a == b and same_start,
                  'differs in %s' % diff if diff else 'turn %d, %d drawing calls, %d frames' % (a[0], a[7], a[8]))
    finally:
        for fn in os.listdir(tmp):
            os.remove(os.path.join(tmp, fn))
        os.rmdir(tmp)
    print('RESULT: %s' % ('PASS' if not bad else 'FAIL: ' + ', '.join(bad)))
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
