r"""Experiment: change ONE hardware input and see whether the boot goes a different way.

A cheap way to find which of the many inputs that read 0 in the emulator matter. It proves
nothing about the body: it only says "the firmware looks at this".

Offline. Run:  C:\Python314\python -P tools/emu/probe_inputs.py <name> <spec> [turns]
spec:  pin:<addr>=<value>     a hardware address that always reads <value>
       spi:<value>            every single-byte reply on the serial ports is <value>
       i2c:<value>            every I2C read returns <value>
       irq:<n>@<counts>       interrupt n raised every <counts> timer counts (27000 = 1 ms)
       none                   baseline
Several specs can be joined with '+'.
"""
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(__file__))
import gx8smp  # noqa: E402
from check_robust import tasks  # noqa: E402


def main():
    name, spec = sys.argv[1], sys.argv[2]
    turns = int(sys.argv[3]) if len(sys.argv) > 3 else 2500
    m = gx8smp.Machine()
    for part in spec.split('+'):
        kind, _, arg = part.partition(':')
        if kind == 'pin':
            a, v = arg.split('=')
            m.pins[int(a, 16)] = int(v, 16)
        elif kind == 'spi':
            val = int(arg, 16)
            inner = m.serial.reply
            m.serial.reply = lambda port, sent, inner=inner, val=val: (
                val if len(sent) == 1 else inner(port, sent))
        elif kind == 'i2c':
            m.i2c.read_value = int(arg, 16)
        elif kind == 'irq':
            n, c = arg.split('@')
            m.timers.add_periodic(int(n), int(c))
    stop = m.run(turns, until=lambda mm: any(
        c.state in ('dead', 'parked') or c.pc() >= 0x60000000 for c in mm.cores))
    t = tasks(m)
    ran = sorted(k for k, n in t.items() if n)
    pages = sorted({a & ~0xFFF for a, _ in m.mmio})
    print('%s|%s|stop=%s|clock=%d|cores=%s|pcs=%s|ran=%d|regs=%d|pages=%d|i2c=%s|erases=%d' % (
        name, spec, stop, m.timers.clock, ''.join(c.state[0] for c in m.cores),
        ','.join('%x' % c.pc() for c in m.cores), len(ran), len(m.mmio), len(pages),
        sorted('%d:%02x' % k for k in m.i2c.count), len(m.nand.ctl.erases)))
    print('RAN ' + ' '.join(ran))
    print('RUNS ' + ' '.join('%s=%d' % kv for kv in sorted(t.items()) if kv[1]))
    print('PAGES ' + ' '.join('%x' % p for p in pages))
    for c in m.cores:
        if c.state in ('dead', 'parked'):
            print('CORE %d %s %s' % (c.n, c.state, c.why))


if __name__ == '__main__':
    main()
