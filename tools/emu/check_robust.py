r"""Self-check: does the Stage 3 result depend on choices that are ours, not the camera's?

Runs one variant of the boot and prints one line of facts. Variants change only things the
emulator invented (turn length, clock rate, what the I2C chips answer). If a fact changes with a
variant, it is a property of our model, not of the firmware.

Offline. Run:  C:\Python314\python -P tools/emu/check_robust.py <variant> [turns]
Variants: base, base2, q50k, q1m, clock_slow, clock_fast, i2c_nak, i2c_ff, cores1
"""
import hashlib
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(__file__))
import gx8smp  # noqa: E402


def tasks(m):
    b, out, i = bytes(m.ram[0x1C00000:0x1C20000]), {}, 0
    while True:
        i = b.find(b'DRHT', i)
        if i < 0:
            return out
        if i % 4 == 0:
            w = struct.unpack_from('<12I', b, i)
            out[bytes(m.ram[w[10]:w[10] + 10]).split(b'\0')[0].decode('latin1')[-3:]] = w[1]
        i += 4


def main():
    v = sys.argv[1]
    turns = int(sys.argv[2]) if len(sys.argv) > 2 else 3000
    quantum = {'q50k': 50_000, 'q1m': 1_000_000}.get(v, gx8smp.QUANTUM)
    gx8smp.COUNTS_PER_TURN = int(5400 * quantum / 200_000)
    if v == 'clock_slow':
        gx8smp.COUNTS_PER_TURN = 1000
    if v == 'clock_fast':
        gx8smp.COUNTS_PER_TURN = 27000
    m = gx8smp.Machine(ncores=1 if v == 'cores1' else 4)
    if v == 'i2c_nak':
        m.i2c.ack = False
    if v == 'i2c_ff':
        m.i2c.read_value = 0xFF
    heads = [b for _, b in gx8smp.IMAGE[1:]]
    seen = [None]

    def until(mm):
        if seen[0] is None and all(mm.ram[b:b + 4] == b'LOAD' for b in heads):
            seen[0] = (mm.turn, mm.timers.clock)
        return seen[0] is not None and mm.timers.clock - seen[0][1] > 27_000_000   # +1 virtual s
    stop = m.run(turns * (4 if v == 'q50k' else 1), quantum=quantum, until=until)
    t = tasks(m)
    ran = sorted(k for k, n in t.items() if n)
    print('%-10s stop=%s | plug-ins at turn/clock %s | cores %s | settings flag %s | tasks ran %d '
          'hash %s | i2c chips %s | erases %d unknown %d | ram hash %s' % (
              v, stop[:40], seen[0], ''.join(c.state[0] for c in m.cores), m.ram[0x1C7BB74][0],
              len(ran), hashlib.sha1(','.join(ran).encode()).hexdigest()[:8],
              sorted('%d:%02x' % k for k in m.i2c.count), len(m.nand.ctl.erases),
              len(m.nand.ctl.unexpected), hashlib.sha1(bytes(m.ram[:0x6000000])).hexdigest()[:10]))
    print('   ran: ' + ' '.join(ran))


if __name__ == '__main__':
    main()
