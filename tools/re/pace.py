"""Rates from two body reads of the task table and the counter words (notes/BODY_READ_pace.md).

Reads only files; nothing here talks to a camera.
  T1, T2   two dumps of 0x1C00000-0x1C20000 (128 KB), `seconds` apart (start to start)
  V1, V2   two dumps of 0x1C75800-0x1C7A3FF (optional), `vseconds` apart
Prints: the tick clock's rate, every task that ran with its runs per second, and every
word of V that grew, with its rate.

Run:  C:\\Python314\\python -I tools/re/pace.py T1 T2 seconds [V1 V2 vseconds]
"""
import struct
import sys

TABLE = 0x1C00000
VBASE = 0x1C75800
TICK = 0x1C00300


def threads(d):
    out = {}
    i = d.find(b'DRHT')
    while i >= 0:
        if i % 4 == 0:
            w = struct.unpack_from('<16I', d, i)
            out[TABLE + i] = (w[1], w[11], w[10])
        i = d.find(b'DRHT', i + 4)
    return out


def name(d, np):
    if TABLE <= np < TABLE + len(d):
        return d[np - TABLE:np - TABLE + 10].split(b'\0')[0].decode('latin1')
    return '?'


def main():
    a, b, secs = open(sys.argv[1], 'rb').read(), open(sys.argv[2], 'rb').read(), float(sys.argv[3])
    t1, t2 = (struct.unpack_from('<I', d, TICK - TABLE)[0] for d in (a, b))
    print('tick clock 0x1C00300: %d -> %d = %d in %.2f s = %.1f a second' % (t1, t2, t2 - t1, secs, (t2 - t1) / secs))
    ticks = (t2 - t1) / 1000.0              # the tick itself as the clock: seconds of camera time
    A, B = threads(a), threads(b)
    rows = sorted(((B[k][0] - A[k][0]) / ticks, k) for k in A if k in B and B[k][0] != A[k][0])
    print('%d of %d tasks ran. Runs per 1000 ticks, priority, name, control block, runs so far:' % (len(rows), len(B)))
    for r, k in reversed(rows):
        print('   %9.1f  prio %3d  %-9s %#x  %d' % (r, B[k][1], name(b, B[k][2]), k, B[k][0]))
    if len(sys.argv) >= 7:
        va, vb, vs = open(sys.argv[4], 'rb').read(), open(sys.argv[5], 'rb').read(), float(sys.argv[6])
        print('words of 0x1C75800.. that changed (per second over %.2f s; address, before, after):' % vs)
        n = 0
        for off in range(0, min(len(va), len(vb)), 4):
            x, y = struct.unpack_from('<I', va, off)[0], struct.unpack_from('<I', vb, off)[0]
            if x != y:
                n += 1
                d = (y - x) & 0xFFFFFFFF
                d = d - (1 << 32) if d >> 31 else d
                print('   %12.1f  %#x  %#x -> %#x' % (d / vs, VBASE + off, x, y))
        print('   %d words changed' % n)


if __name__ == '__main__':
    main()
