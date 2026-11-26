"""Compare program's variables on the body with the emulator's (RAM 0x1C20000-0x1D30000).

Inputs: the two body reads (0x81C20000 and 0x81CA8000, 544 KB each) and a full emulator RAM
snapshot. Lists every run of differing bytes, largest groups first, with the code literals in
`program` that point at or just before it (= who uses that variable).

Offline. Run:  python -I tools/re/varcmp.py <vars_a.bin> <vars_b.bin> <emulator_ram.bin> [max]
"""
import bisect
import os
import struct
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
BASE = 0x1C20000
DATA_LEN = 0x6C388          # initialised data copied from program image 0x7523CC


def load_literals():
    """Sorted list of (value, address of the literal) for words in program that point into
    the variable area."""
    b = open(os.path.join(ROOT, 'decrypted', 'program.bin'), 'rb').read()
    out = []
    for o in range(0, 0x732000, 4):                    # code part only
        v = struct.unpack_from('<I', b, o)[0]
        if BASE <= v < BASE + 0x110000:
            out.append((v, 0x20000 + o))
    out.sort()
    return out


def runs(hw, emu, gap=8):
    out, cur = [], None
    for i in range(0, len(hw), 4):
        if hw[i:i + 4] != emu[i:i + 4]:
            if cur and i - cur[1] <= gap:
                cur[1] = i + 4
            else:
                cur = [i, i + 4]
                out.append(cur)
    return out


def main():
    hw = open(sys.argv[1], 'rb').read() + open(sys.argv[2], 'rb').read()
    emu = open(sys.argv[3], 'rb').read()[BASE:BASE + len(hw)]
    top = int(sys.argv[4]) if len(sys.argv) > 4 else 60
    lits = load_literals()
    keys = [v for v, _ in lits]
    rs = runs(hw, emu)
    nd = sum(1 for i in range(0, len(hw), 4) if hw[i:i + 4] != emu[i:i + 4])
    print('area %#x-%#x: %d of %d words differ (%.2f%% identical), %d runs' % (
        BASE, BASE + len(hw), nd, len(hw) // 4, 100 - 100 * nd / (len(hw) / 4), len(rs)))
    print('  in initialised data: %d runs; in zero-initialised variables: %d runs' % (
        sum(1 for a, _ in rs if a < DATA_LEN), sum(1 for a, _ in rs if a >= DATA_LEN)))
    for a, b in rs[:top] if top > 0 else rs:
        addr = BASE + a
        k = bisect.bisect_right(keys, addr) - 1
        who = ''
        if k >= 0 and addr - keys[k] < 0x400:
            base_v = keys[k]
            users = [u for v, u in lits[max(0, k - 6):k + 1] if v == base_v][:4]
            who = ' var %#x+%#x used at %s' % (base_v, addr - base_v, ','.join('%#x' % u for u in users))
        n = min(b - a, 16)
        print('%#x len %-4d body %s | emu %s |%s' % (addr, b - a, hw[a:a + n].hex(), emu[a:a + n].hex(), who))


if __name__ == '__main__':
    main()
