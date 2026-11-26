"""Measure: what does the emulated camera do while it shows the idle shooting screen?  [EMU]

bench.Rig() to "buttons ready" + 1.2 pretend s, then one window (default 1.0 pretend s):
  * every task's run count before and after (the kernel keeps one per task in the task
    table 0x1C00000-0x1C20000; the same words tools/re/taskcmp.py reads from a body dump),
  * which timer interrupts fired, how often,
  * RAM words that count up steadily (candidates for the tick clock and frame counters:
    the window is cut in four, and a word must grow by the same amount, within 2, in each),
  * register accesses by address (every access through Python: slow run), with the cores
    and one code address each,
  * instructions per core.
Made to prepare a body read plan (notes/BODY_READ_pace.md). Nothing is written into the tree.

Run:  C:/Python314/python -P idle_census.py [--window 1.0] [--tap]     (--tap: touch the "<" tab at the start)
"""
import argparse
import collections
import inspect            # noqa: F401
import os
import struct
import sys
import time

os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
EMU = os.path.dirname(HERE)
CLOCK = 27e6
TABLE, TABLE_END = 0x1C00000, 0x1C20000
SCAN, SCAN_END = 0x1C00000, 0x2000000       # where the program's variables live
STATES = {0: 'ready', 1: 'done', 2: 'term', 3: 'susp', 4: 'sleep', 5: 'queue', 6: 'sem', 7: 'evflag',
          8: 'blkmem', 9: 'bytemem', 13: 'mutex'}


def threads(ram):
    """{address: (run count, state, priority, name)} of every task control block."""
    b = bytes(ram[TABLE:TABLE_END])
    out = {}
    i = b.find(b'DRHT')
    while i >= 0:
        if i % 4 == 0:
            w = struct.unpack_from('<16I', b, i)
            np = w[10]
            name = bytes(ram[np:np + 10]).split(b'\0')[0].decode('latin1') if 0 < np < 0x10000000 else '?'
            out[TABLE + i] = (w[1], w[12], w[11], name)
        i = b.find(b'DRHT', i + 4)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--window', type=float, default=1.0)
    ap.add_argument('--tap', action='store_true')
    ap.add_argument('--fast', action='store_true', help='no register statistics (normal speed)')
    a = ap.parse_args()
    sys.path.insert(0, EMU)
    import unicorn                                   # noqa: F401
    import numpy as np
    import bench
    import gx8smp
    if not a.fast:
        orig_init = gx8smp.Machine.__init__

        def init(self, *args, **kw):
            kw.setdefault('hw_in_python', True)
            kw.setdefault('hw', 'hooks')            # hooks: the "touched from" addresses are exact
            orig_init(self, *args, **kw)
        gx8smp.Machine.__init__ = init
    rig = bench.Rig()
    m = rig.m

    def now():
        return m.timers.clock / CLOCK

    def step():
        rig.controls.pump()
        rig.touch.pump()
        stop = m.run(5, until=rig.until)
        rig.count_messages()
        del rig.vg.calls[:max([i for i, r in enumerate(rig.vg.calls) if r['name'] == 'eglSwapBuffers'] or [-1]) + 1]
        if not stop.startswith('turn budget'):
            raise SystemExit('machine stopped: %s' % stop)

    t0 = time.time()
    while not rig.keys_ready():
        step()
    ready = now()
    while now() < ready + 1.2:
        step()
    print('ready at %.2f pretend s (%.0f real s); window %.2f pretend s%s; core %s, hw %s, tlb %s' % (
        ready, time.time() - t0, a.window, ', tab touched' if a.tap else '', m.core_kind, m.hw_mode, m.tlb_mode), flush=True)

    def scan():
        return np.frombuffer(bytes(m.ram[SCAN:SCAN_END]), dtype='<u4').astype(np.int64)

    th0, fired0 = threads(m.ram), dict(m.timers.fired)
    reg0 = {k: e['n'] for k, e in m.mmio.items()}
    insn0, frame0, clock0 = [c.insns for c in m.cores], rig.vg.frame, m.timers.clock
    shots = [scan()]
    start = now()
    if a.tap:
        rig.touch.press(700, 315)
    up = False
    for q in range(1, 5):
        while now() < start + a.window * q / 4:
            if a.tap and not up and now() >= start + 0.08:
                rig.touch.release()
                up = True
            step()
        shots.append(scan())
    secs = (m.timers.clock - clock0) / CLOCK
    th1 = threads(m.ram)

    print('\ninstructions per core per pretend s: %s; frames drawn %d (%.1f a pretend s)' % (
        [int((c.insns - i0) / secs) for c, i0 in zip(m.cores, insn0)], rig.vg.frame - frame0, (rig.vg.frame - frame0) / secs))
    print('\ntimer interrupts fired per pretend s: ' + '  '.join(
        'irq %d: %.1f' % (irq, (n - fired0.get(irq, 0)) / secs) for irq, n in sorted(m.timers.fired.items()) if n != fired0.get(irq, 0)))

    print('\ntasks that ran in the window (runs per pretend s, state at the end, priority, name, control block):')
    rows = sorted(((th1[k][0] - th0[k][0]) / secs, k) for k in th1 if k in th0 and th1[k][0] != th0[k][0])
    for rate, k in reversed(rows):
        print('   %9.1f  %-7s prio %3d  %-9s %#x' % (rate, STATES.get(th1[k][1], th1[k][1]), th1[k][2], th1[k][3], k))
    print('   %d of %d tasks ran; states now: %s' % (len(rows), len(th1), dict(collections.Counter(
        STATES.get(v[1], v[1]) for v in th1.values()))))

    d = [shots[i + 1] - shots[i] for i in range(4)]
    steady = (d[0] > 0) & (np.abs(d[1] - d[0]) <= 2) & (np.abs(d[2] - d[0]) <= 2) & (np.abs(d[3] - d[0]) <= 2)
    idx = np.nonzero(steady)[0]
    by_rate = collections.defaultdict(list)
    for i in idx:
        by_rate[int(round((shots[4][i] - shots[0][i]) / secs))].append(SCAN + 4 * int(i))
    print('\nRAM words that count up steadily (per pretend s: how many words, the first addresses, value now):')
    for rate in sorted(by_rate):
        addrs = by_rate[rate]
        print('   %8d a s: %3d words  %s' % (rate, len(addrs), '  '.join('%#x=%#x' % (x, int(shots[4][(x - SCAN) // 4])) for x in addrs[:6])))

    if not a.fast:
        regs = collections.Counter()
        for k, e in m.mmio.items():
            n = e['n'] - reg0.get(k, 0)
            if n:
                regs[k] = n
        print('\nregister accesses: %d a pretend s. The busiest (per pretend s, address, R/W, cores, a code address, values seen):' % (
            sum(regs.values()) / secs))
        for (addr, kind), n in regs.most_common(40):
            e = m.mmio[(addr, kind)]
            print('   %9.1f  %#010x %s  cores %s  from %s  values %s' % (
                n / secs, addr, kind, ''.join(map(str, sorted(e['cores']))), ' '.join('%#x' % p for p in sorted(e['pcs'])[:3]),
                ' '.join('%#x' % v for v in e['vals'][:4])))


if __name__ == '__main__':
    main()
