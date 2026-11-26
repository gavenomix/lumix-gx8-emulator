r"""Compare two task-table reads of the body (0x1C00000, 128 KB): which tasks ran in between.

Offline. Run:  C:\Python314\python -I tools/re/taskdiff.py <earlier.bin> <later.bin>
"""
import struct
import sys

BASE = 0x1C00000
ST = {0: 'ready', 1: 'done', 2: 'term', 3: 'susp', 4: 'sleep', 5: 'queue', 6: 'sem', 7: 'evflag'}


def threads(b):
    out, i = {}, 0
    while True:
        i = b.find(b'DRHT', i)
        if i < 0:
            return out
        if i % 4 == 0:
            w = struct.unpack_from('<16I', b, i)
            np = w[10] - BASE
            name = b[np:np + 10].split(b'\0')[0].decode('latin1') if 0 <= np < len(b) else '?'
            out[BASE + i] = (name, w[1], w[11], w[12])
        i += 4


def main():
    a, b = (open(p, 'rb').read() for p in sys.argv[1:3])
    A, B = threads(a), threads(b)
    print('threads: %d / %d, same addresses: %s' % (len(A), len(B), set(A) == set(B)))
    rows = sorted(((B[k][1] - A[k][1]) & 0xFFFFFFFF, k) for k in A if k in B)
    total = sum(r[0] for r in rows) or 1
    print('tasks that ran between the two reads (%d of %d):' % (sum(1 for r in rows if r[0]), len(rows)))
    for d, k in reversed(rows):
        if d:
            new = ' FIRST RUN' if A[k][1] == 0 else ''
            st = '' if A[k][3] == B[k][3] else '  state %s -> %s' % (
                ST.get(A[k][3], A[k][3]), ST.get(B[k][3], B[k][3]))
            print('  %-9s +%-7d (%4.1f%%) prio=%-3d total=%d%s%s' % (
                B[k][0], d, 100 * d / total, B[k][2], B[k][1], new, st))
    words = sum(1 for i in range(0, len(a), 4) if a[i:i + 4] != b[i:i + 4])
    print('words changed: %d of %d' % (words, len(a) // 4))


if __name__ == '__main__':
    main()
