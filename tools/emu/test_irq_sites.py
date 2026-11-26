"""Test: the fast interrupt deliveries lose nothing, judged by the exact single-step one.

gx8smp delivers a waiting interrupt at the instruction where the firmware clears the CPSR I
bit. The first way found that instruction by single steps (irq_mode='steps': exact, slow).
irq_mode='sites' finds it by hooks at the places a byte-pattern scan lists
(gx8smp.unmask_sites); irq_mode='blocks' asks at every block start (Core._on_block) and
needs no list - checks 6 and 7. This test checks, all [EMU]:
  1. the scan lists the four places that the old single-step code saw opening interrupts in a
     run to the shooting screen (movs pc,lr 0x2C1C0; cpsie i 0x318D4; msr cpsr_c 0x31C00;
     Thumb cpsie i 0xA3B64);
  2. the native block-budget hook exists on this PC (else the emulator falls back to
     Unicorn's slow instruction count: correct, but the speed is gone);
  3. a boot of 900 turns: every core has taken interrupts, no core is dead, all five
     plug-ins are loaded, and the list of "interrupts opened at a place we do not watch"
     (machine.missed_unmask) is empty;
  4. the same budget gives the same machine: two runs of 300 turns end with identical RAM;
  5. the exact way as the judge: 450 turns of the same boot with the old single-step delivery
     (Machine(irq_mode='steps')), noting every instruction after which the I bit went from
     set to clear. Each of them must be in the scan's list. (Added 2026-11-20: since a woken
     core's `cpsie` is done by hand, a boot no longer fails when hooks are missing -
     interrupts just come late - so checks 3 and 4 cannot see a hole in the list.)
  6. irq_mode='blocks' rests on one property of Unicorn: an instruction that writes CPSR
     ends its translation block, so the instruction behind it starts a new block and the
     block hook sees the I bit it left. Judged on the firmware's own code: for every place
     where the exact run of check 5 saw interrupts open and execution went straight on
     (`cpsie`, `msr`; an exception return jumps away and ends its block anyway), the
     address behind it must have been the START of a block every time it ran in a
     'blocks' run of the same 450 turns, never the middle of one;
  7. that 'blocks' run: every core took interrupts, none stopped, all five plug-ins are
     loaded, the tripwire list machine.missed_unmask is empty.
Ways to see it fail:
  --wrong          the four known places are taken out of the scan's result -> check 5 fails.
  --wrong-blocks   an address in the middle of the idle loop's delay (0xA3B4A, the second of
                   ten nops) is added to the places of check 6 -> check 6 fails.

Offline. Run:  python -P tools/emu/test_irq_sites.py [--wrong | --wrong-blocks]     exit 0 = pass. About 1 minute.
"""
import hashlib
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import gx8smp  # noqa: E402

KNOWN_AFTER = (0x318D8, 0x31C04, 0xA3B66)      # the address behind the instruction
KNOWN_AT = (0x2C1C0,)
PLUGINS = [base for _fn, base in gx8smp.IMAGE[1:]]


def main():
    bad = []

    def check(name, ok, detail):
        print('%-4s %-44s %s' % ('ok' if ok else 'FAIL', name, detail))
        if not ok:
            bad.append(name)

    after, at = gx8smp.unmask_sites()
    miss = [hex(a) for a in KNOWN_AFTER if a not in after] + [hex(a) for a in KNOWN_AT if a not in at]
    check('scan lists the four known places', not miss, '%d + %d places, missing %s' % (len(after), len(at), miss))
    check('native block budget available', gx8smp.native_stub() is not None, 'stub at %s' % gx8smp.native_stub())
    if '--wrong' in sys.argv:
        gx8smp.unmask_sites = lambda: ([a for a in after if a not in KNOWN_AFTER],
                                       [a for a in at if a not in KNOWN_AT])

    m = gx8smp.Machine(irq_mode='sites')
    m.run(300)
    first = hashlib.sha256(bytes(m.ram)).hexdigest()
    m.run(600)
    dead = [(c.n, c.why) for c in m.cores if c.state in ('dead', 'parked')]
    check('no core stopped', not dead, str(dead))
    check('every core took interrupts', all(c.irqs_taken > 5 for c in m.cores), str([c.irqs_taken for c in m.cores]))
    loaded = [bytes(m.ram[b:b + 4]) == b'LOAD' for b in PLUGINS]
    check('all five plug-ins loaded', all(loaded), str(loaded))
    check('no interrupt opened at an unwatched place', not m.missed_unmask,
          '%d events %s' % (len(m.missed_unmask), [(t, c, hex(p)) for t, c, p in m.missed_unmask[:6]]))
    if '--wrong' not in sys.argv:
        m2 = gx8smp.Machine(irq_mode='sites')
        m2.run(300)
        check('repeatable (RAM equal after 300 turns)', hashlib.sha256(bytes(m2.ram)).hexdigest() == first, first[:16])

    # 5. the exact delivery as the judge
    after2, at2 = gx8smp.unmask_sites()
    after2, at2 = set(after2), set(at2)
    seen = {}
    behind = {}                         # opening instruction -> where execution went on
    orig_go = gx8smp.Core._go

    def go(self, count):
        if count != 1:
            return orig_go(self, count)
        pc, cpsr = self.pc(), self.cpsr()
        r = orig_go(self, 1)
        if cpsr & 0x80 and not self.cpsr() & 0x80:
            seen[pc] = seen.get(pc, 0) + 1
            behind.setdefault(pc, set()).add(self.pc())
        return r

    gx8smp.Core._go = go
    old_limit, gx8smp.STEP_LIMIT = gx8smp.STEP_LIMIT, 2000
    try:
        m3 = gx8smp.Machine(irq_mode='steps')
        m3.run(450)
    finally:
        gx8smp.Core._go, gx8smp.STEP_LIMIT = orig_go, old_limit
    outside = [hex(pc) for pc in sorted(seen) if pc not in at2 and pc + 2 not in after2 and pc + 4 not in after2]
    check('exact run: every place that opened interrupts is in the scan', seen and not outside,
          '%d places seen %s, not in the scan: %s' % (len(seen), [hex(p) for p in sorted(seen)], outside))

    # 6. + 7. delivery by the block hook
    from unicorn import UC_HOOK_BLOCK
    straight = sorted({a for pc, after in behind.items() for a in after if 0 < a - pc <= 4})
    watch = list(straight) + ([0xA3B4A] if '--wrong-blocks' in sys.argv else [])
    lo, hi = (min(watch), max(watch)) if watch else (0, 0)
    started, inside = {}, {}

    def on_block(uc, addr, size, _):
        if addr <= hi and addr + size > lo:
            for a in watch:
                if a == addr:
                    started[a] = started.get(a, 0) + 1
                elif addr < a < addr + size:
                    inside[a] = addr
    m4 = gx8smp.Machine(irq_mode='blocks')
    for c in m4.cores:
        c.uc.hook_add(UC_HOOK_BLOCK, on_block)
    m4.run(450)
    check('blocks: behind an opening instruction a block starts',
          bool(straight) and not inside and all(a in started for a in straight),
          '%d places %s, started a block %s times, found INSIDE a block: %s' % (
              len(straight), [hex(a) for a in straight], [started.get(a, 0) for a in straight],
              {hex(a): hex(b) for a, b in inside.items()}))
    dead = [(c.n, c.why) for c in m4.cores if c.state in ('dead', 'parked')]
    loaded = [bytes(m4.ram[b:b + 4]) == b'LOAD' for b in PLUGINS]
    check("blocks: the boot runs (core '%s')" % m4.core_kind,
          not dead and all(c.irqs_taken > 5 for c in m4.cores) and all(loaded) and not m4.missed_unmask,
          'stopped %s, interrupts taken %s, plug-ins %s, tripwire %s' % (
              dead, [c.irqs_taken for c in m4.cores], loaded, m4.missed_unmask[:4]))
    print('RESULT: %s' % ('PASS' if not bad else 'FAIL: ' + ', '.join(bad)))
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
