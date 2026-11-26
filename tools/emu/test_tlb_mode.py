"""Test: Unicorn's virtual TLB (fast RAM stores) gives the same machine as its normal TLB.

gx8smp.Machine(tlb='virtual') (the default since 2026-11-21) runs every core with
UC_TLB_VIRTUAL and our own fill rule (gx8smp.tlb_fill; gx_hook_tlb in gx8core.c);
Machine(tlb='cpu') is the way before it and the reference. Why, and what the rule has to
do, is in gx8smp.TLB_MODE. All [EMU].

  1. a plain Machine() uses the virtual TLB;
  2. bare engine, the program's start-up code: the registers at the start of every block
     are the same in both modes (the start-up copy loop has loads inside an IT block: this
     is where Unicorn's virtual TLB goes wrong without our rule);
  3. bare engine: a loop that writes a new instruction over a routine and calls it, 200
     times, with the routine on another page and on the caller's own page: every call must
     run the NEW instruction (a store over translated code must still be noticed);
  4. Python core, bare machine: cpu = virtual, one round at a time (the comparisons of
     test_ccore.py: clock, registers, interrupts, timers; all of RAM, register pages and
     CPU contexts every --every rounds);
  5. C core, bare machine;
  6. C core, bench rig WITH the drawing-call logger (as the bench runs), a touch on the "<"
     tab (the slide the speed work is about) and, in the full run, a MENU tap after it: the
     machines as above, and the logged drawing calls the same, call by call; frames must
     have been drawn after the touch.
Not compared, because known to differ: bytes 3064-3067 of Unicorn's saved CPU context.
Before a load / store fill (as before a memory hook, see test_hw_mmio.py) Unicorn notes
there which register and width the instruction has (`ldr r7,[r0]` leaves 0x03870000).
[INF, high: QEMU's fault-report template for the instruction, read only when a data abort
is reported to a hypervisor; no register of the machine. The firmware's registers, RAM and
register pages are compared in full.]
Ways to see it fail:
  --wrong-it   the fill rule does not clear the IT state (GX8_TLB_WRONG=it, read by gx8smp
               and gx8ccore) -> checks 2, 4 and 5 fail.
Check 3 has no switch of its own kind: whether a store over translated code is noticed is
the engine's doing, given the rights our rule hands out, and we cannot switch the engine's
part off. The check records what Unicorn 2.1.4 does (it would fail on an engine or a rule
that let stale code run: the sum would be 200). --stale only shows that the check compares
at all: it asks for that wrong sum.

Offline. Run:  python -P tools/emu/test_tlb_mode.py [--quick] [--wrong-it] [--stale] [--py N]
               [--bare N] [--rig S] [--tap S] [--every N] [--no-rig]      exit 0 = pass.
"""
import argparse
import ctypes
import hashlib
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(__file__))
import gx8smp  # noqa: E402
import test_ccore  # noqa: E402
from unicorn import Uc, UC_ARCH_ARM, UC_MODE_ARM, UC_PROT_ALL, UC_HOOK_BLOCK, UC_HOOK_TLB_FILL, UC_TLB_VIRTUAL  # noqa: E402
from unicorn.arm_const import (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R4, UC_ARM_REG_SP, UC_ARM_REG_CPSR,  # noqa: E402
                               UC_CPU_ARM_CORTEX_A15)

KEEP = []


def bare(virtual, size=gx8smp.RAM_SIZE, views=gx8smp.RAM_VIEWS):
    """One engine set up as Core.__init__ does it, without the machine."""
    ram = ctypes.create_string_buffer(size)
    KEEP.append(ram)
    uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    uc.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_A15)
    if virtual:
        uc.ctl_set_tlb_mode(UC_TLB_VIRTUAL)
        uc.hook_add(UC_HOOK_TLB_FILL, gx8smp.tlb_fill)        # user data None = no Core
    for v in views:
        uc.mem_map_ptr(v, size, UC_PROT_ALL, ram)
    return uc, ram


def startup_blocks(virtual, limit):
    """(address, size, r0-r12 and CPSR) at the start of each of the first `limit` blocks."""
    uc, ram = bare(virtual)
    prog, base = gx8smp.IMAGE[0]
    data = open(os.path.join(gx8smp.DEC, prog), 'rb').read()
    ctypes.memmove(ctypes.addressof(ram) + base, data, len(data))
    out = []

    def hook(u, addr, size, _):
        out.append((addr, size, tuple(u.reg_read(UC_ARM_REG_R0 + i) for i in range(13)), u.reg_read(UC_ARM_REG_CPSR)))
        if len(out) >= limit:
            u.emu_stop()
    uc.hook_add(UC_HOOK_BLOCK, hook)
    uc.reg_write(UC_ARM_REG_CPSR, 0xD3)
    try:
        uc.emu_start(gx8smp.RESET, 0xFFFFFFF0)
    except Exception as e:                          # noqa: BLE001
        out.append(('stopped', str(e), (), 0))
    return out


def rewrite_loop(virtual, routine_at, base=0x2000):
    """The routine `mov r0,#1; bx lr` gets its number raised by one and is called, 200 times;
    returns the sum of what it gave back (20300 when every call ran the new instruction)."""
    uc, _ram = bare(virtual, 0x100000, (0,))
    bl = 0xEB000000 | (((routine_at - (base + 0x14 + 8)) >> 2) & 0xFFFFFF)
    uc.mem_write(routine_at, struct.pack('<2I', 0xE3A00001, 0xE12FFF1E))
    #  mov r4,#0 ; mov r5,#200 ; top: ldr r2,[r1] ; add r2,#1 ; str r2,[r1] ; bl routine ; add r4,r0 ; subs r5,#1 ; bne top ; b .
    uc.mem_write(base, struct.pack('<10I', 0xE3A04000, 0xE3A050C8, 0xE5912000, 0xE2822001, 0xE5812000, bl,
                                   0xE0844000, 0xE2555001, 0x1AFFFFF8, 0xEAFFFFFE))
    uc.reg_write(UC_ARM_REG_R1, routine_at)
    uc.reg_write(UC_ARM_REG_SP, 0x80000)
    uc.emu_start(base, base + 0x24)
    return uc.reg_read(UC_ARM_REG_R4)


SYNDROME_NOTE = (3064, 3068)    # see the text above ("Not compared")


def lockstep(name, a, b, step, done, every):
    old = test_ccore.CONTEXT_SKIP
    test_ccore.CONTEXT_SKIP = tuple(old) + (SYNDROME_NOTE,)
    try:
        ok, text = test_ccore.lockstep(name, a, b, step, done, every)
    finally:
        test_ccore.CONTEXT_SKIP = old
    return ok, text.replace('Python core:', 'normal TLB: ').replace('C core:     ', 'virtual TLB:')


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--quick', action='store_true', help='the short run for tools/run_tests.py')
    ap.add_argument('--wrong-it', action='store_true', help='the fill rule leaves the IT state: must fail')
    ap.add_argument('--stale', action='store_true', help='check 3 expects what a stale routine would give: must fail')
    ap.add_argument('--blocks', type=int, help='blocks of start-up code in check 2')
    ap.add_argument('--py', type=int, help='rounds of the bare machine on the Python core')
    ap.add_argument('--bare', type=int, help='rounds of the bare machine on the C core')
    ap.add_argument('--rig', type=float, help='pretend seconds of the bench rig')
    ap.add_argument('--tap', type=float, help='pretend second of the tap on the touch tab')
    ap.add_argument('--every', type=int, default=25, help='rounds between full comparisons (RAM, pages, contexts)')
    ap.add_argument('--no-rig', action='store_true')
    a = ap.parse_args()
    n_blocks = a.blocks or (60000 if a.quick else 200000)
    n_py = a.py or (150 if a.quick else 400)
    n_c = a.bare or (600 if a.quick else 2500)
    rig_end = a.rig or (0.95 if a.quick else 2.8)
    tap_at = a.tap or (0.55 if a.quick else 1.5)
    menu_at = None if a.quick else tap_at + 0.5
    bad = []

    def check(name, ok, detail):
        print('%-4s %-46s %s' % ('ok' if ok else 'FAIL', name, detail), flush=True)
        if not ok:
            bad.append(name)

    if a.wrong_it:
        os.environ['GX8_TLB_WRONG'] = 'it'
        gx8smp.WRONG_TLB = True

    default = gx8smp.Machine()
    check('a plain Machine() uses the virtual TLB', default.tlb_mode == 'virtual',
          'tlb_mode %r (gx8smp.TLB_MODE = %r), core %r' % (default.tlb_mode, gx8smp.TLB_MODE, default.core_kind))
    del default

    ta, tb = startup_blocks(False, n_blocks), startup_blocks(True, n_blocks)
    diff = next((i for i, (x, y) in enumerate(zip(ta, tb)) if x != y), None)
    if diff is None and len(ta) == len(tb) == n_blocks:
        check('start-up code, block by block', True, '%d blocks, registers and flags the same' % n_blocks)
    else:
        d = diff if diff is not None else min(len(ta), len(tb)) - 1
        check('start-up code, block by block', False, 'first difference at block %d of %d / %d:\n      normal  %s\n      virtual %s' % (
            d, len(ta), len(tb), _show(ta[d]), _show(tb[d])))

    want = 20300 if not a.stale else 200             # 200 = the routine as first translated, every time
    got = {(v, at): rewrite_loop(v, at) for v in (False, True) for at in (0x1000, 0x2100)}
    check('a store over translated code is noticed', all(g == want for g in got.values()),
          'sum of 200 calls, wanted %d: %s' % (want, ', '.join('%s TLB, routine at %#x: %d' % (
              'virtual' if v else 'normal', at, g) for (v, at), g in sorted(got.items()))))

    for core, rounds in (('py', n_py), ('c', n_c)):
        n, v = gx8smp.Machine(core=core, tlb='cpu'), gx8smp.Machine(core=core, tlb='virtual')
        name = 'bare machine, %s core: virtual = normal' % ('Python' if core == 'py' else 'C')
        if (n.core_kind, v.core_kind, n.tlb_mode, v.tlb_mode) != (core, core, 'cpu', 'virtual'):
            check(name, False, 'got cores %s / %s, modes %s / %s' % (n.core_kind, v.core_kind, n.tlb_mode, v.tlb_mode))
            continue
        try:
            ok, text = lockstep('bare machine', n, v, lambda m, r: m.run(1), lambda m, k=rounds: m.turn >= k, a.every)
        except Exception as e:                      # noqa: BLE001  e.g. --wrong-it: the firmware runs off
            ok, text = False, 'a machine stopped with %s: %s (normal at turn %d, virtual at turn %d)' % (
                type(e).__name__, e, n.turn, v.turn)
        if ok and core == 'c':
            text += '; fills of the virtual TLB %d' % v._cc.fills()
        check(name, ok, text)
        del n, v

    if not a.no_rig and not a.wrong_it and not a.stale:
        import bench
        rigs = {}
        for mode in ('cpu', 'virtual'):
            old, gx8smp.TLB_MODE = gx8smp.TLB_MODE, mode
            try:
                rigs[mode] = bench.Rig()             # logger on, as the bench has it
            finally:
                gx8smp.TLB_MODE = old
        by_machine = {id(r.m): r for r in rigs.values()}
        tapped, lifted, menu = set(), set(), set()
        drawn = {id(r.m): [0, hashlib.sha256(), None] for r in rigs.values()}   # calls, their hash, frame at the touch

        def step(m, _r):
            rig = by_machine[id(m)]
            now = m.timers.clock / 27e6
            if id(m) not in tapped and now >= tap_at and rig.keys_ready():
                tapped.add(id(m))
                drawn[id(m)][2] = rig.vg.frame
                rig.touch.press(700, 315)
            if id(m) in tapped and id(m) not in lifted and now >= tap_at + 0.08:
                lifted.add(id(m))
                rig.touch.release()
            if menu_at is not None and id(m) not in menu and now >= menu_at:
                menu.add(id(m))
                rig.controls.tap('menu')
            rig.controls.pump()
            rig.touch.pump()
            m.run(1, until=rig.until)
            calls = rig.vg.calls                    # finished frames: into the hash, off the list
            cuts = [i for i, r in enumerate(calls) if r['name'] == 'eglSwapBuffers']
            if cuts:
                d = drawn[id(m)]
                for r in calls[:cuts[-1] + 1]:
                    d[0] += 1
                    d[1].update(repr(sorted(r.items())).encode())
                del calls[:cuts[-1] + 1]

        name = 'bench rig, C core: virtual = normal'
        got = (rigs['cpu'].m.tlb_mode, rigs['virtual'].m.tlb_mode, rigs['cpu'].m.core_kind, rigs['virtual'].m.core_kind)
        if got != ('cpu', 'virtual', 'c', 'c'):
            check(name, False, 'the two rigs got %s' % (got,))
        else:
            ok, text = lockstep('bench rig', rigs['cpu'].m, rigs['virtual'].m, step,
                                lambda m: m.timers.clock / 27e6 >= rig_end, a.every)
            if ok:
                r = rigs['virtual']
                dn, dv = drawn[id(rigs['cpu'].m)], drawn[id(r.m)]
                frames = r.vg.frame - (dv[2] if dv[2] is not None else r.vg.frame)
                text += '; "<" tab touched at %.2f s, touch reports %d, point reads %d, %d frames after the touch%s, fills %d' % (
                    tap_at, r.touch.reports, r.touch.reads, frames,
                    ', MENU tapped at %.2f s' % menu_at if menu_at is not None else '', r.m._cc.fills())
                if (dn[0], dn[1].hexdigest()) != (dv[0], dv[1].hexdigest()):
                    ok, text = False, 'the machines agree, the logged drawing calls do not: %d against %d (%s)' % (dn[0], dv[0], text)
                elif len(lifted) != 2 or not r.touch.reads or frames < 3 or (menu_at is not None and len(menu) != 2):
                    ok, text = False, 'the run ended before the slide was drawn (%s)' % text
                else:
                    text += '; %d drawing calls logged, the same in the same order' % dv[0]
            check(name, ok, text)
    print('RESULT: %s' % ('PASS' if not bad else 'FAIL: ' + ', '.join(bad)))
    return 1 if bad else 0


def _show(t):
    if not t[2]:
        return '%s %s' % (t[0], t[1])
    return 'block at %#x size %d, r0-r12 %s, CPSR %#x' % (t[0], t[1], ' '.join('%x' % v for v in t[2]), t[3])


if __name__ == '__main__':
    sys.exit(main())
