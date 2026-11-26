"""Where is each task waiting? Reads a full emulator RAM snapshot (or any RAM image that starts
at address 0) and prints, for every task that has run, the code addresses on its saved stack.

A task that gave up the CPU itself has its return address at saved-sp + 236 (after the saved
VFP registers), then its callers. Deep chains = blocked in the middle of a job.

Offline. Run:  python -I tools/re/waits.py <ram.bin> [min depth]
"""
import struct
import sys


def main():
    ram = open(sys.argv[1], 'rb').read()
    mind = int(sys.argv[2]) if len(sys.argv) > 2 else 3
    b = ram[0x1C00000:0x1C20000]
    rows, i = [], 0
    while True:
        i = b.find(b'DRHT', i)
        if i < 0:
            break
        if i % 4 == 0:
            w = struct.unpack_from('<40I', b, i)
            name = ram[w[10]:w[10] + 10].split(bytes([0]))[0].decode('latin1')[-3:]
            sp = w[2]
            if w[1] and sp + 900 < len(ram) and struct.unpack_from('<I', ram, sp)[0] == 0:
                st = struct.unpack_from('<161I', ram, sp + 236)
                ch = [x for x in st if x & 1 and 0x20000 <= x < 0x1500000]
                if 0x32D9F in ch:
                    ch = ch[:ch.index(0x32D9F)]
                rows.append((len(ch), name, w[1], w[19], ch))
        i += 4
    for n, name, runs, tmo, ch in sorted(rows, key=lambda r: (-r[0], r[1])):
        if n >= mind:
            print('task %s runs=%-6d timeout=%-10s depth=%-2d %s' % (
                name, runs, 'none' if tmo == 0xFFFFFFFF else tmo, n,
                ' '.join('%#x' % x for x in ch[:10])))


if __name__ == '__main__':
    main()
