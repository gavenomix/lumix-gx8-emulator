"""Test: register pages as callback regions give the same machine as the memory hooks.

gx8smp.Machine(hw='mmio') (the default since 2026-11-21) maps every hardware register page
as a Unicorn callback region; Machine(hw='hooks') is the way before it: plain pages and a
pair of memory hooks, which makes every load of RAM slow (see gx8smp.HW_MODE). This test
runs one machine of each kind side by side, one round at a time, with the comparisons of
test_ccore.py (after every round: clock, every core's registers, interrupts, timers; every
--every rounds: all of RAM, the register pages, the CPU contexts), and at the end of a run
also the register statistics (machine.mmio): which registers were touched, how often, which
values were seen, and (added after the review of 2026-11-21) every call into a device
model: core, read or write, address, width and written value, in order. That last one works
with the C core too, where the statistics leave out plain registers. All [EMU].

  1. a plain Machine() uses callback regions;
  2. Python core, bare machine: hooks = callback regions (--py rounds; every register
     access is counted by Python here, so the statistics compare all of them);
  3. C core, bare machine (--bare rounds);
  4. C core, bench rig with a MENU tap (to --rig pretend seconds, tap at --tap).
What this test does NOT see (review of 2026-11-21): with the C core plain registers are
not counted, and the Python-core run is short (0.1 pretend s, bare machine). The bench's
8-byte stores to 0xD0000000 (from 0.32 s; see gx8smp.HW_MODE) are therefore outside it: a
Python-core bench rig run to 0.45 s shows the statistics differ there (two entries per
store), with RAM and register pages still the same. The reviewer's own run compared all
1.5 million calls into the device models to 5.4 pretend s, with ten taps: identical.

Not compared, because known to differ:
  * the "touched from" addresses in machine.mmio (inside a callback region Unicorn's PC is
    the start of the running block);
  * bytes 3064-3067 of Unicorn's saved CPU context: before a memory hook runs, Unicorn
    notes there which register and width the load or store instruction has (`ldr r7,[r0]`
    leaves 0x03870000, `ldrb r1,..` 0x03010000; without a hook the word stays as it was)
    [measured 2026-11-21, unicorn 2.1.4]. [INF, high: QEMU's fault-report template for the
    instruction, read only when a fault is reported to a hypervisor; no register of the
    machine. The firmware's registers, RAM and register pages are compared in full.]
Ways to see it fail:
  --wrong        the callback regions do not store what the firmware writes
                 (GX8_HW_WRONG=store, read by gx8smp and gx8ccore) -> checks 2 and 3 fail.
  --wrong-calls  a region's write callback hands every write to the device model twice
                 (patched in here, Python core) -> check 2 fails on the device calls, or
                 earlier on what the doubled write did to the machine.

Offline. Run:  python -P tools/emu/test_hw_mmio.py [--quick] [--wrong] [--wrong-calls] [--py N]
               [--bare N] [--rig S] [--tap S] [--every N] [--no-rig]      exit 0 = pass.
"""
import argparse
import functools
import hashlib
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import gx8smp  # noqa: E402
import test_ccore  # noqa: E402


HOOK_NOTE = (3064, 3068)        # see the text above


def record_device_calls():
    """From now on every machine keeps a count and a running hash of the calls that reach a
    device model through Core._on_hw_read / _on_hw_write (machine._devcalls). Put on the
    class before any machine is built: a core hands the method to Unicorn when it is made.
    Calls for an address with no device are left out (first touches and plain registers:
    the two ways differ there by design, see gx8smp.HW_MODE)."""
    for name, kind in (('_on_hw_read', b'R'), ('_on_hw_write', b'W')):
        orig = getattr(gx8smp.Core, name)

        @functools.wraps(orig)                      # the C core picks its hook by this name
        def wrapped(self, uc, access, addr, size, value, _, orig=orig, kind=kind):
            m = self.m
            if m.device(addr) is not None:
                d = m.__dict__.setdefault('_devcalls', [0, hashlib.sha256()])
                d[0] += 1
                v = value & ((1 << (8 * size)) - 1) if kind == b'W' else 0
                d[1].update(b'%s%d %x %d %x;' % (kind, self.n, addr, size, v))
            return orig(self, uc, access, addr, size, value, _)
        setattr(gx8smp.Core, name, wrapped)


def device_calls(m):
    d = m.__dict__.get('_devcalls')
    return (d[0], d[1].hexdigest()) if d else (0, '')


def stats(m):
    """machine.mmio without the 'touched from' addresses."""
    return {'%#010x %s' % k: (e['n'], sorted(e['cores']), list(e['vals'])) for k, e in m.mmio.items()}


def lockstep(name, a, b, step, done, every):
    old = test_ccore.CONTEXT_SKIP
    test_ccore.CONTEXT_SKIP = tuple(old) + (HOOK_NOTE,)
    try:
        ok, text = test_ccore.lockstep(name, a, b, step, done, every)
    finally:
        test_ccore.CONTEXT_SKIP = old
    text = text.replace('Python core:', 'hooks:           ').replace('C core:     ', 'callback regions:')
    if ok:
        sa, sb = stats(a), stats(b)
        if sa != sb:
            keys = sorted(k for k in set(sa) | set(sb) if sa.get(k) != sb.get(k))
            return False, '%s: the machines agree, the register statistics do not (%d of %d registers), first: %s\n' \
                          '      hooks:            %r\n      callback regions: %r' % (
                              name, len(keys), len(set(sa) | set(sb)), keys[0], sa.get(keys[0]), sb.get(keys[0]))
        text += '; %d registers, %d counted accesses, same statistics' % (len(sa), sum(v[0] for v in sa.values()))
        da, db = device_calls(a), device_calls(b)
        if da != db or not da[0]:
            return False, '%s: the machines agree, the calls into the device models do not: hooks %d calls (%s), ' \
                          'callback regions %d calls (%s)' % (name, da[0], da[1][:12], db[0], db[1][:12])
        text += '; %d calls into device models, the same in the same order' % da[0]
    return ok, text


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--quick', action='store_true', help='the short run for tools/run_tests.py')
    ap.add_argument('--wrong', action='store_true', help='callback regions that do not store: must fail')
    ap.add_argument('--wrong-calls', action='store_true', help='a region write reaches the device twice: must fail')
    ap.add_argument('--py', type=int, help='rounds of the bare machine on the Python core')
    ap.add_argument('--bare', type=int, help='rounds of the bare machine on the C core')
    ap.add_argument('--rig', type=float, help='pretend seconds of the bench rig')
    ap.add_argument('--tap', type=float, help='pretend second of the MENU tap')
    ap.add_argument('--every', type=int, default=25, help='rounds between full comparisons (RAM, pages, contexts)')
    ap.add_argument('--no-rig', action='store_true')
    a = ap.parse_args()
    n_py = a.py or (150 if a.quick else 400)
    n_c = a.bare or (600 if a.quick else 2500)
    rig_end = a.rig or (0.75 if a.quick else 1.6)
    tap_at = a.tap or (0.6 if a.quick else 1.0)
    bad = []

    def check(name, ok, detail):
        print('%-4s %-46s %s' % ('ok' if ok else 'FAIL', name, detail), flush=True)
        if not ok:
            bad.append(name)

    if a.wrong:
        os.environ['GX8_HW_WRONG'] = 'store'
        gx8smp.WRONG_MMIO = True
    record_device_calls()
    if a.wrong_calls:
        plain = gx8smp.Core._mmio_write

        def twice(self, uc, off, size, value, page):
            self._on_hw_write(uc, 0, page + off, size, value, None)
            plain(self, uc, off, size, value, page)
        gx8smp.Core._mmio_write = twice
    default = gx8smp.Machine()
    check('a plain Machine() uses callback regions', default.hw_mode == 'mmio',
          'hw_mode %r (gx8smp.HW_MODE = %r), core %r' % (default.hw_mode, gx8smp.HW_MODE, default.core_kind))
    del default

    for core, rounds in ((('py', n_py),) if a.wrong_calls else (('py', n_py), ('c', n_c))):
        h, c = gx8smp.Machine(core=core, hw='hooks'), gx8smp.Machine(core=core, hw='mmio')
        name = 'bare machine, %s core: regions = hooks' % ('Python' if core == 'py' else 'C')
        if (h.core_kind, c.core_kind, h.hw_mode, c.hw_mode) != (core, core, 'hooks', 'mmio'):
            check(name, False, 'got cores %s / %s, modes %s / %s' % (h.core_kind, c.core_kind, h.hw_mode, c.hw_mode))
            continue
        try:
            ok, text = lockstep('bare machine', h, c, lambda m, r: m.run(1), lambda m, n=rounds: m.turn >= n, a.every)
        except Exception as e:                      # e.g. --wrong-calls: a device model given a write twice
            ok, text = False, 'a machine stopped with %s: %s (hooks at turn %d, callback regions at turn %d)' % (
                type(e).__name__, e, h.turn, c.turn)
        check(name, ok, text)
        del h, c

    if not a.no_rig and not a.wrong and not a.wrong_calls:
        import bench
        rigs = {}
        for mode in ('hooks', 'mmio'):
            old, gx8smp.HW_MODE = gx8smp.HW_MODE, mode
            try:
                rigs[mode] = bench.Rig(paint=False)
            finally:
                gx8smp.HW_MODE = old
        by_machine = {id(r.m): r for r in rigs.values()}
        tapped = set()

        def step(m, _r):
            rig = by_machine[id(m)]
            if id(m) not in tapped and m.timers.clock / 27e6 >= tap_at:
                tapped.add(id(m))
                rig.controls.tap('menu')
            rig.controls.pump()
            m.run(1, until=rig.until)

        name = 'bench rig, C core: regions = hooks'
        got = (rigs['hooks'].m.hw_mode, rigs['mmio'].m.hw_mode, rigs['hooks'].m.core_kind, rigs['mmio'].m.core_kind)
        if got != ('hooks', 'mmio', 'c', 'c'):
            check(name, False, 'the two rigs got %s' % (got,))
        else:
            ok, text = lockstep('bench rig', rigs['hooks'].m, rigs['mmio'].m, step,
                                lambda m: m.timers.clock / 27e6 >= rig_end, a.every)
            if ok:
                r = rigs['mmio']
                screen = int.from_bytes(r.m.ram[0x1C6DBC8:0x1C6DBCA], 'little')
                text += '; MENU tapped at %.2f s, key reports %d, screen word %#06x' % (
                    tap_at, sum(1 for e in r.msgs if e[4][2] == bench.KEY_REPORT), screen)
                if len(tapped) != 2:
                    ok, text = False, 'the run ended before the MENU tap (%s)' % text
            check(name, ok, text)
    print('RESULT: %s' % ('PASS' if not bad else 'FAIL: ' + ', '.join(bad)))
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
