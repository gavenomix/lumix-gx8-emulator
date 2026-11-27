"""Test: the C core gives the same machine as the Python core, round for round.

gx8smp.Machine(core='c') keeps the interrupt controller, the per-core hooks, the turn (and
later the timers) in tools/emu/ccore/gx8core.c; Machine(core='py') is the Python code they
were ported from. This test runs one machine of each kind side by side from power-on, one
round (machine.run(1)) at a time, and compares after EVERY round:
    turn, stop reason, timer clock, idle skips, NAND words; each core's state, reason, pc,
    CPSR, SP, LR, r0-r12, interrupts taken, instruction count; each core's pending
    interrupts IN ORDER with their source, the active lists, the enabled sets, the length
    of the controller's event log; the timers' channels in the order they were first
    touched, the periodic sources, the waiting one-shot events and the fired counts; the
    list of interrupts opened at an unwatched place; which core ran last.
and every --every rounds (default 25) also: all of RAM (256 MB, byte for byte), the
hardware register pages, each core's whole CPU context as Unicorn saves it (banked
registers, coprocessor state), and the acknowledge counts.
It names the first round and the first thing that differs, with both values. All [EMU].

  1. the machine a plain gx8smp.Machine() gives on this PC IS the C core (a silent fall
     back to the Python core would only show as lost speed);
  2. bare machine, --bare rounds (default 1,200; --quick 400);
  3. bench rig (bench.Rig(paint=False): card, experiments, message log, controls), run with
     the rig's own stop test, a MENU tap at --tap pretend seconds, to --rig pretend seconds
     (default tap 1.0, end 1.6; --quick: tap 0.6, end 0.75).
Both machines use the same interrupt delivery: gx8smp.IRQ_MODE unless --irq-mode says
'sites' or 'blocks' (with 'blocks' the Python side runs a Python function before every
block, so the test takes several times longer than the C core alone would).
Way to see it fail:
  --wrong   the C core acknowledges the LAST enabled pending interrupt instead of the first
            (GX8_CCORE_WRONG=ack, read by gx8ccore.Ccore) -> check 2 fails.

Offline. Run:  python -P tools/emu/test_ccore.py [--quick] [--wrong] [--bare N] [--rig S] [--tap S]
               [--every N] [--no-rig] [--irq-mode sites|blocks]        exit 0 = pass.
"""
import argparse
import ctypes
import hashlib
import os
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))
import gx8smp  # noqa: E402
from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_SP, UC_ARM_REG_LR  # noqa: E402

# Parts of Unicorn's saved CPU context (4,340 bytes with unicorn 2.1.4: a 40-byte header, then
# the ARM CPU state) that are not the machine's state [measured 2026-11-20]:
#   bytes 16-39: header fields that are not filled in the plain context mode - whatever the
#     allocator left there (seen to differ between two machines of any kind);
#   bytes 2104-2111: a value taken from the PC's clock; it differs between two runs of the
#     SAME Python core too (the only bytes that did, after 120 rounds).
#   bytes 3064-3067 (added 2026-11-21, with the virtual TLB as the default): Unicorn's note
#     of which register and width the last load / store had that went through a TLB fill
#     (or, with hw='hooks', a memory hook: see test_hw_mmio.py). When a fill happens depends
#     on what is in the TLB, which is the engine's own business and not the same on two
#     engines: the Python core and the C core differed there on the bench rig, in round 325
#     when compared every 25 rounds and in round 1300 when compared every round, with RAM,
#     registers and the rest of the context equal [measured]. [INF, high: QEMU's
#     fault-report template for the instruction; no register of the machine.]
CONTEXT_SKIP = ((16, 40), (2104, 2112), (3064, 3068))
_memcmp = ctypes.cdll.msvcrt.memcmp
_memcmp.restype, _memcmp.argtypes = ctypes.c_int, (ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t)


def _fn_name(fn):
    f = getattr(fn, 'func', fn)                 # the method's name only: the class of machine.gic
    return getattr(f, '__name__', repr(f))      # is Gic on one side and CGic on the other


def every_round(m):
    """(name, value) pairs, cheap enough to compare after every round."""
    t, g = m.timers, m.gic
    yield 'turn', m.turn
    yield 'stop reason', m.stop_reason
    yield 'timer clock', t.clock
    yield 'idle skips', m.idle_skips
    yield 'NAND words', m.nand_words
    yield 'core that ran last', m.cur.n if m.cur else None
    for c in m.cores:
        uc = c.uc
        yield 'core %d state' % c.n, c.state
        yield 'core %d pc' % c.n, c.pc()
        yield 'core %d CPSR' % c.n, c.cpsr()
        yield 'core %d SP' % c.n, uc.reg_read(UC_ARM_REG_SP)
        yield 'core %d LR' % c.n, uc.reg_read(UC_ARM_REG_LR)
        yield 'core %d r0-r12' % c.n, [uc.reg_read(UC_ARM_REG_R0 + i) for i in range(13)]
        yield 'core %d interrupts taken' % c.n, c.irqs_taken
        yield 'core %d instructions' % c.n, c.insns
        yield 'core %d reason' % c.n, c.why
        yield 'core %d pending interrupts (id, source) in order' % c.n, list(g.pending[c.n].items())
    yield 'active interrupts', [list(a) for a in g.active]
    yield 'enabled shared interrupts', sorted(g.enabled)
    yield 'enabled per-core interrupts', [sorted(s) for s in g.enabled_local]
    yield 'interrupt log length', len(g.log)
    yield 'timer channels in order (address, load, value, control, ended)', [(a, c[0], c[1], c[2], c[3]) for a, c in t.ch.items()]
    yield 'periodic sources (irq, period, left)', [tuple(p) for p in t.periodic]
    yield 'one-shot events (counts left, callback)', [(e[0], _fn_name(e[1])) for e in t.events]
    yield 'timer interrupts fired', sorted(t.fired.items())
    yield 'timer register writes kept', len(t.writes)
    yield 'interrupts opened at an unwatched place', list(m.missed_unmask)


def now_and_then(a, b):
    """The expensive comparisons. Returns None or (name, value a, value b)."""
    if sorted(a._hw) != sorted(b._hw):
        return 'set of hardware pages', ['%#x' % p for p in sorted(set(a._hw) - set(b._hw))], [
            '%#x' % p for p in sorted(set(b._hw) - set(a._hw))]
    for page in sorted(a._hw):
        x, y = bytes(a._hw[page]), bytes(b._hw[page])
        if x != y:
            off = next(i for i in range(len(x)) if x[i] != y[i]) & ~3
            return 'hardware register %#x' % (page + off), x[off:off + 4].hex(), y[off:off + 4].hex()
    pa, pb = ctypes.addressof(a.ram), ctypes.addressof(b.ram)
    if _memcmp(pa, pb, gx8smp.RAM_SIZE):
        lo, hi = 0, gx8smp.RAM_SIZE             # first byte that differs, by halving
        while hi - lo > 1:
            mid = (lo + hi) // 2
            if _memcmp(pa + lo, pb + lo, mid - lo):
                hi = mid
            else:
                lo = mid
        w = lo & ~3
        return 'RAM at %#x' % w, bytes(a.ram[w:w + 4]).hex(), bytes(b.ram[w:w + 4]).hex()
    for ca, cb in zip(a.cores, b.cores):
        x, y = bytearray(bytes(ca.uc.context_save())), bytearray(bytes(cb.uc.context_save()))
        for lo, hi in CONTEXT_SKIP:
            x[lo:hi] = y[lo:hi] = bytes(hi - lo)
        if x != y:
            off = next(i for i in range(min(len(x), len(y))) if x[i] != y[i])
            return 'core %d CPU context, first difference at byte %d of %d' % (ca.n, off, len(x)), x[off:off + 8].hex(), y[off:off + 8].hex()
    x, y = sorted(a.gic.acks.items()), sorted(b.gic.acks.items())
    if x != y:
        return 'acknowledge counts ((core, id), times)', sorted(set(x) - set(y)), sorted(set(y) - set(x))
    return None


def lockstep(name, a, b, step, done, every):
    """Run machines a (Python core) and b (C core) one round at a time. step(machine, round)
    runs one round; done(machine) ends the run. Returns (ok, text)."""
    t0 = time.time()
    rounds = checks = 0
    while True:
        rounds += 1
        step(a, rounds)
        step(b, rounds)
        for (n1, v1), (_n2, v2) in zip(every_round(a), every_round(b)):
            if v1 != v2:
                return False, '%s: FIRST DIFFERENCE in round %d: %s\n      Python core: %r\n      C core:      %r' % (
                    name, rounds, n1, v1, v2)
        stop = done(a) or not a.stop_reason.startswith('turn budget')
        if rounds % every == 0 or stop:
            checks += 1
            d = now_and_then(a, b)
            if d:
                return False, ('%s: FIRST DIFFERENCE found in round %d (it arose in the %d rounds before; run with '
                               '--every 1 to name the round): %s\n      Python core: %r\n      C core:      %r' % (
                                   name, rounds, every, d[0], d[1], d[2]))
        if stop:
            break
    dead = [(c.n, c.state, c.why) for c in a.cores if c.state in ('dead', 'parked')]
    text = '%d rounds identical (%d full comparisons), %.2f pretend s, interrupts taken %s, RAM %s, %.0f s' % (
        rounds, checks, a.timers.clock / 27e6, [c.irqs_taken for c in a.cores],
        hashlib.sha256(bytes(a.ram)).hexdigest()[:16], time.time() - t0)
    if dead:
        return False, '%s: both machines agree, but a core stopped: %s (%s)' % (name, dead, text)
    return True, text


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--quick', action='store_true', help='the short run for tools/run_tests.py')
    ap.add_argument('--wrong', action='store_true', help='a C core with one deliberate difference: must fail')
    ap.add_argument('--bare', type=int, help='rounds of the bare machine')
    ap.add_argument('--rig', type=float, help='pretend seconds of the bench rig')
    ap.add_argument('--tap', type=float, help='pretend second of the MENU tap')
    ap.add_argument('--every', type=int, default=25, help='rounds between full comparisons (RAM, pages, contexts)')
    ap.add_argument('--no-rig', action='store_true')
    ap.add_argument('--irq-mode', choices=('sites', 'blocks'), help='interrupt delivery of both machines')
    a = ap.parse_args()
    if a.irq_mode:
        gx8smp.IRQ_MODE = a.irq_mode
    bare = a.bare or (400 if a.quick else 1200)
    rig_end = a.rig or (0.75 if a.quick else 1.6)
    tap_at = a.tap or (0.6 if a.quick else 1.0)
    bad = []

    def check(name, ok, detail):
        print('%-4s %-42s %s' % ('ok' if ok else 'FAIL', name, detail), flush=True)
        if not ok:
            bad.append(name)

    if a.wrong:
        os.environ['GX8_CCORE_WRONG'] = 'ack'
    default = gx8smp.Machine()
    check('a plain Machine() runs on the C core', default.core_kind == 'c',
          'core %r (gx8smp.CORE = %r), interrupt delivery %r' % (default.core_kind, gx8smp.CORE, default.irq_mode))
    del default

    py, c = gx8smp.Machine(core='py'), gx8smp.Machine(core='c')
    ok, text = lockstep('bare machine', py, c, lambda m, r: m.run(1), lambda m: m.turn >= bare, a.every)
    check('bare machine: C core = Python core', ok, text)
    del py, c

    if not a.no_rig and not a.wrong:
        import bench
        rigs = {}
        for kind in ('py', 'c'):
            old, gx8smp.CORE = gx8smp.CORE, kind
            try:
                rigs[kind] = bench.Rig(paint=False)
            finally:
                gx8smp.CORE = old
        kinds = (rigs['py'].m.core_kind, rigs['c'].m.core_kind)
        by_machine = {id(r.m): r for r in rigs.values()}
        tapped = set()

        def step(m, _r):
            rig = by_machine[id(m)]
            if id(m) not in tapped and m.timers.clock / 27e6 >= tap_at:
                tapped.add(id(m))
                rig.controls.tap('menu')
            rig.controls.pump()
            m.run(1, until=rig.until)

        if kinds != ('py', 'c'):
            check('bench rig: C core = Python core', False, 'the two rigs got cores %s' % (kinds,))
        else:
            ok, text = lockstep('bench rig', rigs['py'].m, rigs['c'].m, step,
                                lambda m: m.timers.clock / 27e6 >= rig_end, a.every)
            if ok:
                r = rigs['py']
                screen = int.from_bytes(r.m.ram[0x1C6DBC8:0x1C6DBCA], 'little')
                text += '; MENU tapped at %.2f s, key reports %d, screen word %#06x' % (
                    tap_at, sum(1 for e in r.msgs if e[4][2] == bench.KEY_REPORT), screen)
                if len(tapped) != 2:
                    ok, text = False, 'the run ended before the MENU tap (%s)' % text
            check('bench rig: C core = Python core', ok, text)
    print('RESULT: %s' % ('PASS' if not bad else 'FAIL: ' + ', '.join(bad)))
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
