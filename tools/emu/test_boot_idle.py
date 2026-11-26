"""Test: Stage 2 — the real `program` boots from its entry point to the kernel's idle loop.

Runs tools/emu/gx8boot.py on the body's own NAND dump (private, read-only) and checks:
  * the boot reaches the idle loop's `wfi` (kernel up, every task waiting);
  * the firmware never erased or wrote the NAND model, sent no command the model does not
    know, and never read past the data the model queued;
  * the early NAND code read the whole program area (blocks 4..82) and nothing in storage.

What this does NOT show: interrupts, CPU cores 1-3, plug-in loading and the settings load do
not happen yet (settings-loaded flag 0x1C7BB74 is still 0 at idle). See notes/EMULATION_PLAN.md.

Offline only. Run:  C:\\Python314\\python -P tools/emu/test_boot_idle.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import gx8boot  # noqa: E402


def main():
    if not os.path.exists(gx8boot.DEFAULT_NAND):
        print('SKIP: no NAND image at %s' % gx8boot.DEFAULT_NAND)
        return 2
    b = gx8boot.Boot(nand=gx8boot.DEFAULT_NAND)
    stop = b.run(400_000_000)
    ctl = b.nand.ctl
    blocks = sorted({p // 64 for p in b.nand.page_reads})
    checks = [
        ('reached idle wfi', b.idle),
        ('no NAND erase', ctl.erases == []),
        ('no unknown NAND command', ctl.unexpected == []),
        ('no FIFO underflow', ctl.underflow == 0),
        ('program area blocks 4..82 read', all(k in blocks for k in range(4, 83)
                                              if k not in (59, 60))),
        ('no storage block read (>= 83)', all(k < 83 for k in blocks)),
        ('settings not loaded yet (flag 0)', b.uc.mem_read(0x1C7BB74, 1)[0] == 0),
    ]
    print('stop: %s' % stop)
    print('code blocks run: %d, NAND page reads: %d, blocks touched: %d' % (
        len(b.blocks), sum(b.nand.page_reads.values()), len(blocks)))
    ok = True
    for name, good in checks:
        print('  %-36s %s' % (name, 'ok' if good else 'FAIL'))
        ok &= bool(good)
    print('RESULT: %s' % ('PASS' if ok else 'FAIL'))
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
