"""Test: Stage 3 — the real `program` boots on four cores, with interrupts and a timer tick.

Part 1 (no clock):

Runs tools/emu/gx8smp.py on the body's own NAND dump (private, read-only) and checks:
  * all four cores end asleep in `wfi` with nothing pending (they wait for a timer tick);
  * cores 1-3 each took at least one interrupt sent by another core;
  * the firmware loaded the settings itself (flag 0x1C7BB74 = 1) and read storage blocks;
  * the firmware's own loader put postboot1 at 0x920000, byte-equal to decrypted/postboot1.bin
    (the run-in-place part);
  * the tick timer was started and interrupts were enabled;
  * the NAND model saw no erase, no unknown command and no read past its data.
Part 2 (same machine, clock on): timer interrupts are delivered and the boot goes on until
  * all five plug-ins (postboot1-5) are in RAM, loaded by the firmware's own loader from the
    NAND model, each byte-equal to decrypted/ over its run-in-place part;
  * then 500 more turns pass with no core dead or parked, the tick still arriving, and still no
    NAND erase.
Part 3: the same boot with the "power switch" pin low: the firmware must take its shut-down
path (code copied to 0x60008000) instead. This is the run that shows the test can fail.

What this does NOT show: that any plug-in code works; screen, buttons, sensor, lens and card do
not exist here and read as 0. Every hardware model is ours (see gx8smp.py) -> [EMU] only.

Offline only. Run:  C:\\Python314\\python -P tools/emu/test_smp_boot.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import gx8smp  # noqa: E402

PB1_BASE, PB1_XIP = 0x00920000, 0x00C44C3C - 0x00920000   # tail (data) is copied elsewhere
# (file, base, bytes that stay in place). A LOAD header's word +0x14 is where the data tail
# starts in the image; the loader copies that tail to other RAM.
PLUGINS = [(fn, base) for fn, base in gx8smp.IMAGE[1:]]


def xip_part(data, base):
    tail = int.from_bytes(data[0x14:0x18], 'little')
    return data[:tail - base] if base < tail <= base + len(data) else data


def plugin_ok(m, fn, base):
    want = xip_part(open(os.path.join(gx8smp.DEC, fn), 'rb').read(), base)
    return bytes(m.ram[base:base + len(want)]) == want


def main():
    if not os.path.exists(gx8smp.DEFAULT_NAND):
        print('SKIP: no NAND image at %s' % gx8smp.DEFAULT_NAND)
        return 2
    m = gx8smp.Machine()
    stop = m.run(600, clock=False)
    ctl = m.nand.ctl
    pb1 = open(os.path.join(gx8smp.DEC, 'postboot1.bin'), 'rb').read()[:PB1_XIP]
    blocks = {p // 64 for p in m.nand.page_reads}
    tick = [v for a, v in m.timers.writes if a == 0x7F020008]
    checks = [
        ('stopped because every core sleeps', stop.startswith('no core can run')),
        ('all four cores asleep in wfi', all(c.state == 'sleep' for c in m.cores)),
        ('nothing pending or active', not any(m.gic.pending) and not any(m.gic.active)),
        ('cores 1-3 took an interrupt', all(c.irqs_taken >= 1 for c in m.cores[1:])),
        ('settings loaded (flag 1)', m.ram[0x1C7BB74] == b'\x01'),
        ('storage blocks read (>= 83)', any(b >= 83 for b in blocks)),
        ('postboot1 loaded by the firmware', bytes(m.ram[PB1_BASE:PB1_BASE + PB1_XIP]) == pb1),
        ('tick timer started (control 0xF2)', bool(tick) and tick[-1] == 0xF2),
        ('interrupts enabled (> 10)', len(m.gic.enabled) > 10),
        ('no NAND erase', ctl.erases == []),
        ('no unknown NAND command', ctl.unexpected == []),
        ('no FIFO underflow', ctl.underflow == 0),
    ]
    print('stop: %s' % stop)
    print('NAND page reads: %d, blocks touched: %d, interrupts enabled: %d, interrupt log: %d' % (
        sum(m.nand.page_reads.values()), len(blocks), len(m.gic.enabled), len(m.gic.log)))

    # part 2: clock on
    stop2 = m.run(8000, until=lambda mm: mm.turn % 20 == 0 and all(
        mm.ram[b:b + 4] == b'LOAD' for _, b in PLUGINS))
    loaded_at = m.turn
    m.run(500)
    bad = [c.n for c in m.cores if c.state in ('dead', 'parked')]
    print('part 2: %s; plug-ins seen at turn %d; ticks: %s; core states: %s' % (
        stop2, loaded_at, dict(m.timers.fired), [(c.state, c.why) for c in m.cores]))
    for fn, base in PLUGINS:
        checks.append(('%s loaded by the firmware' % fn, plugin_ok(m, fn, base)))
    checks += [
        ('tick interrupt 36 delivered (> 100)', m.gic.acks[(0, 36)] > 100),
        ('I2C bus used: chips 0x72 and 0x90 on bus 1', m.i2c.count[(1, 0x72)] > 0 and m.i2c.count[(1, 0x90)] > 0),
        ('no core dead or parked', not bad),
        ('still no NAND erase / unknown command', ctl.erases == [] and ctl.unexpected == []),
        ('still no FIFO underflow', ctl.underflow == 0),
    ]

    # control run: power switch pin low -> shut-down routine in the 0x60008000 RAM
    off = gx8smp.Machine(pins={})
    off.run(600, clock=False, until=lambda mm: mm.cores[0].pc() >= 0x60000000)
    checks.append(('switch pin low: firmware shuts down instead',
                   off.cores[0].pc() >= 0x60000000 and len(off.gic.enabled) == 0))
    print('control run stop: %s, core 0 pc=%#x' % (off.stop_reason, off.cores[0].pc()))

    ok = True
    for name, good in checks:
        print('  %-44s %s' % (name, 'ok' if good else 'FAIL'))
        ok &= bool(good)
    print('RESULT: %s' % ('PASS' if ok else 'FAIL'))
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
