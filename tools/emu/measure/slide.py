"""Measure: emulator speed in the touch-tab slide (notes/HANDOFF_speed_engine.md).  [EMU]

bench.Rig() from power-on to "buttons ready" + 1.2 pretend s, then two timed windows:
  idle   0.35 pretend s of the shooting screen
  slide  tap on the "<" tab at (700, 315), finger up after 0.08 pretend s, 0.35 pretend s in all
For each window: real s, pretend s per real s, engine starts, instructions, turns, calls
from C into Python for a register, frames. MEASURE ONLY; nothing is written into the tree.

  --sample     a second thread stops the emulator thread about 1000 times a second and
               notes where it is (sampler.py: by library, function and exact place)
  --no-log     without the drawing-call logger (paint=False)
  --set K=V    set gx8smp.<K> = V before the machine is built, may repeat; the old ways:
               --set TLB_MODE=cpu (Unicorn's normal TLB), --set PLAIN_SPANS= (the second
               screen layer as register pages found on first touch)
  --count-blocks     one more block hook per core that counts blocks (slower run)
  --count-hooks      one counting hook on every hooked code address: which are hit, how often
  --count-registers  every register access through Python, counted by page (much slower)
  --reps N     windows are run N times (idle, slide, idle, slide ...; the tab closes by itself
               only on the first slide, so later slides are other work: compare first with first)

Run:  C:/Python314/python -P slide.py [--sample] [--no-log]
"""
import argparse
import bisect
import collections
import ctypes
import inspect            # noqa: F401  (Python's own `dis` before tools/re can shadow it)
import json
import os
import sys
import threading
import time
from ctypes import wintypes

os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
EMU = os.path.dirname(HERE)
CLOCK = 27e6


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--sample', action='store_true')
    ap.add_argument('--no-log', action='store_true')
    ap.add_argument('--set', action='append', default=[])
    ap.add_argument('--reps', type=int, default=1)
    ap.add_argument('--window', type=float, default=0.35)
    ap.add_argument('--json')
    ap.add_argument('--count-hooks', action='store_true', help='count the hits of every hooked code address (slower run)')
    ap.add_argument('--count-registers', action='store_true', help='count every register access by page (slow run)')
    ap.add_argument('--count-blocks', action='store_true', help='count blocks per core (one more hook: slower)')
    ap.add_argument('--pieces', type=int, default=25, help='with --sample: hottest 256-byte pieces of unicorn.dll to list')
    a = ap.parse_args()

    sys.path.insert(0, EMU)
    sys.path.insert(1, HERE)
    import sampler as sampler_mod
    import unicorn                                   # noqa: F401
    import bench
    import gx8smp
    for kv in a.set:
        k, v = kv.split('=', 1)
        setattr(gx8smp, k, () if k == 'PLAIN_SPANS' else type(getattr(gx8smp, k))(v) if not isinstance(getattr(gx8smp, k), str) else v)

    if a.count_registers:           # every register access through Python: machine.mmio counts them all
        orig_init = gx8smp.Machine.__init__

        def init(self, *args, **kw):
            kw.setdefault('hw_in_python', True)
            orig_init(self, *args, **kw)
        gx8smp.Machine.__init__ = init

    code_hooks = []                 # (engine handle, address) of every code hook the machine puts in
    if a.count_hooks:
        real_add = gx8smp.uclib.uc_hook_add

        def uc_hook_add(uch, handle, htype, *rest):
            val = lambda x: getattr(x, 'value', x)     # noqa: E731
            if val(htype) == 4 and len(rest) >= 4:      # UC_HOOK_CODE: callback, user data, begin, end
                code_hooks.append((val(uch), val(rest[2]), val(rest[3])))
            return real_add(uch, handle, htype, *rest)
        gx8smp.uclib.uc_hook_add = uc_hook_add

    t0 = time.perf_counter()
    rig = bench.Rig(paint=not a.no_log)
    m = rig.m

    def now():
        return m.timers.clock / CLOCK

    def step():
        rig.controls.pump()
        rig.touch.pump()
        stop = m.run(5, until=rig.until)
        rig.count_messages()
        if rig.vg:
            calls = rig.vg.calls
            cuts = [i for i, r in enumerate(calls) if r['name'] == 'eglSwapBuffers']
            if cuts:
                del calls[:cuts[-1] + 1]
        if not stop.startswith('turn budget'):
            raise SystemExit('machine stopped: %s' % stop)

    while not rig.keys_ready():
        step()
    t_ready = now()
    while now() < t_ready + 1.2:
        step()
    print('ready at %.2f pretend s, %.1f real s; core %s, hw %s, irq %s' % (
        t_ready, time.perf_counter() - t0, m.core_kind, m.hw_mode, m.irq_mode), flush=True)

    nblocks = None
    if a.count_blocks:                               # one more block hook per core: inc qword [r9]; ret
        from unicorn import UC_HOOK_BLOCK
        uclib = bench.gx8smp.uclib
        k32 = ctypes.WinDLL('kernel32')
        k32.VirtualAlloc.restype = ctypes.c_void_p
        k32.VirtualAlloc.argtypes = (ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_uint32)
        stub = k32.VirtualAlloc(None, 4096, 0x3000, 0x40)
        ctypes.memmove(stub, bytes.fromhex('49ff01c3'), 4)
        nblocks = (ctypes.c_uint64 * len(m.cores))()
        for c in m.cores:
            h = ctypes.c_size_t()
            err = uclib.uc_hook_add(c.uc._uch, ctypes.byref(h), UC_HOOK_BLOCK, ctypes.c_void_p(stub),
                                    ctypes.c_void_p(ctypes.addressof(nblocks) + 8 * c.n),
                                    ctypes.c_uint64(1), ctypes.c_uint64(0))
            assert not err
            c.uc.ctl_flush_tb()

    hook_counts = None
    if a.count_hooks:                                # one counting hook per hooked address and core
        from unicorn import UC_HOOK_CODE
        gx8smp.uclib.uc_hook_add = real_add
        k32 = ctypes.WinDLL('kernel32')
        k32.VirtualAlloc.restype = ctypes.c_void_p
        k32.VirtualAlloc.argtypes = (ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_uint32)
        stub2 = k32.VirtualAlloc(None, 4096, 0x3000, 0x40)
        ctypes.memmove(stub2, bytes.fromhex('49ff01c3'), 4)
        by_handle = {ctypes.cast(c.uc._uch, ctypes.c_void_p).value: c for c in m.cores}
        per_core = collections.defaultdict(collections.Counter)      # core -> address -> hooks there
        for uch, begin, end in code_hooks:
            c = by_handle.get(uch)
            if c is not None:
                per_core[c.n][begin if begin == end else (begin, end)] += 1
        slots = [(n, addr) for n in sorted(per_core) for addr in sorted(per_core[n], key=str) if isinstance(addr, int)]
        hook_counts = (ctypes.c_uint64 * len(slots))()
        for i, (n, addr) in enumerate(slots):
            h = ctypes.c_size_t()
            err = real_add(m.cores[n].uc._uch, ctypes.byref(h), UC_HOOK_CODE, ctypes.c_void_p(stub2),
                           ctypes.c_void_p(ctypes.addressof(hook_counts) + 8 * i), ctypes.c_uint64(addr), ctypes.c_uint64(addr))
            assert not err
        for c in m.cores:
            c.uc.ctl_flush_tb()
        print('code hooks per core (before the counting ones): %s; ranged ones: %s' % (
            {n: sum(v.values()) for n, v in sorted(per_core.items())},
            sorted({k for v in per_core.values() for k in v if not isinstance(k, int)})), flush=True)

    sampler = None
    if a.sample:
        sampler = sampler_mod.Sampler(threading.get_native_id())
        sampler.start()

    py_calls = [0]
    cc = m._cc
    if cc:                                           # count the calls from C into Python for a register
        orig = cc._on_py_hw

    def snap():
        return {'real': time.perf_counter(), 'clock': m.timers.clock, 'turn': m.turn,
                'starts': cc.lib.gx_starts(cc.mp) if cc else 0,
                'insns': [c.insns for c in m.cores], 'irqs': [c.irqs_taken for c in m.cores],
                'frames': rig.vg.frame if rig.vg else 0, 'blocks': list(nblocks) if nblocks else [], 'mmio': sum(e['n'] for e in m.mmio.values())}

    rows = []

    def window(label, seconds, tap):
        if sampler:
            sampler.label, sampler.on = label, True
        s0 = snap()
        hc0 = list(hook_counts) if hook_counts is not None else None
        reg0 = {k: e['n'] for k, e in m.mmio.items()} if a.count_registers else None
        start = now()
        if tap:
            rig.touch.press(700, 315)
        up = False
        while now() < start + seconds:
            if tap and not up and now() >= start + 0.08:
                rig.touch.release()
                up = True
            step()
        s1 = snap()
        if sampler:
            sampler.on = False
        real = s1['real'] - s0['real']
        pretend = (s1['clock'] - s0['clock']) / CLOCK
        row = {'label': label, 'real_s': round(real, 3), 'pretend_s': round(pretend, 3),
               'speed': round(pretend / real, 3), 'starts': s1['starts'] - s0['starts'],
               'turns': s1['turn'] - s0['turn'],
               'insns': [y - x for x, y in zip(s0['insns'], s1['insns'])],
               'irqs': [y - x for x, y in zip(s0['irqs'], s1['irqs'])],
               'frames': s1['frames'] - s0['frames'], 'blocks': [y - x for x, y in zip(s0['blocks'], s1['blocks'])], 'py_register_calls': s1['mmio'] - s0['mmio']}
        rows.append(row)
        print('%-7s real %.3f s  speed %.3f  starts %6d  turns %5d  insns %s (sum %.1f M)  irqs %s  frames %d  py reg %d' % (
            label, real, row['speed'], row['starts'], row['turns'], row['insns'], sum(row['insns']) / 1e6,
            row['irqs'], row['frames'], row['py_register_calls']), flush=True)
        if hook_counts is not None:
            hits = collections.Counter()
            cores_of = collections.defaultdict(set)
            for i, (n, addr) in enumerate(slots):
                d = hook_counts[i] - hc0[i]
                if d:
                    hits[addr] += d
                    cores_of[addr].add(n)
            walked = sum((hook_counts[i] - hc0[i]) * per_core[n][addr] * sum(per_core[n].values()) for i, (n, addr) in enumerate(slots))
            print('        hooked instructions run %d; hook-list entries Unicorn walked for them about %.1f M (without the counting hooks)' % (
                sum(hits.values()), walked / 1e6), flush=True)
            print('        top addresses (hits, hooks there, cores): ' + '  '.join(
                '%#x %d x%d %s' % (addr, k, per_core[min(cores_of[addr])][addr], ''.join(map(str, sorted(cores_of[addr]))))
                for addr, k in hits.most_common(16)), flush=True)
        if a.count_registers:
            pages = collections.Counter()
            for (addr, kind), e in m.mmio.items():
                d = e['n'] - reg0.get((addr, kind), 0)
                if d:
                    pages[(addr & ~0xFFF, kind)] += d
            tot = sum(pages.values())
            print('        register accesses %d: %s' % (tot, '  '.join('%#x %s %d' % (pg, k, n) for (pg, k), n in pages.most_common(14))), flush=True)
        if cc and m.tlb_mode == 'virtual':
            print('        fills of the virtual TLB so far %d' % cc.fills(), flush=True)
        if row['blocks']:
            print('        blocks %s (sum %.2f M)' % (row['blocks'], sum(row['blocks']) / 1e6), flush=True)

    for rep in range(a.reps):
        window('idle%d' % rep, a.window, False)
        window('slide%d' % rep, a.window, True)

    if sampler:
        sampler.done = True
        sampler.join()
        sampler_mod.report(sampler, a.pieces)
    if a.json:
        with open(a.json, 'w') as f:
            json.dump(rows, f)


if __name__ == '__main__':
    main()
