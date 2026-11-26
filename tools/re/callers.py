r"""List every Thumb `bl` / `blx` to one address, with the small constant put in r0 just before.

Used for kernel calls whose first argument is an id (start task N, send to mailbox N ...).
Offline. Run:  C:\Python314\python -I tools/re/callers.py <hex target> [r0 values to keep, comma list]
"""
import os
import struct
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
IMAGES = [('program', 0x20000), ('postboot1', 0x920000), ('postboot2', 0xCC0000),
          ('postboot3', 0x1320000), ('postboot4', 0x1340000), ('postboot5', 0x1360000)]


def bl_target(b, o, addr):
    h1, h2 = struct.unpack_from('<HH', b, o)
    if h1 & 0xF800 != 0xF000 or h2 & 0xC000 != 0xC000:
        return None
    s = (h1 >> 10) & 1
    j1, j2 = (h2 >> 13) & 1, (h2 >> 11) & 1
    i1, i2 = 1 - (j1 ^ s), 1 - (j2 ^ s)
    imm = (s << 24) | (i1 << 23) | (i2 << 22) | ((h1 & 0x3FF) << 12) | ((h2 & 0x7FF) << 1)
    if s:
        imm -= 1 << 25
    t = addr + 4 + imm
    if not h2 & 0x1000:            # blx: target is ARM, word aligned
        t = ((addr + 4) & ~3) + imm
    return t & 0xFFFFFFFF


def r0_before(b, o):
    """Value of the last `movs r0,#imm8` / `movw r0,#imm16` in the 8 halfwords before o."""
    for k in range(1, 9):
        p = o - 2 * k
        if p < 0:
            break
        h = struct.unpack_from('<H', b, p)[0]
        if h & 0xFF00 == 0x2000:
            return h & 0xFF
        if p >= 2:
            h1 = struct.unpack_from('<H', b, p - 2)[0]
            if h1 & 0xFBF0 == 0xF240 and h & 0x8F00 == 0x0000:      # movw r0
                return ((h1 & 0xF) << 12) | ((h1 >> 10 & 1) << 11) | ((h >> 12 & 7) << 8) | (h & 0xFF)
    return None


def find(target):
    out = []
    for name, base in IMAGES:
        b = open(os.path.join(ROOT, 'decrypted', name + '.bin'), 'rb').read()
        for o in range(0, len(b) - 4, 2):
            if b[o + 1] & 0xF8 == 0xF0 and bl_target(b, o, base + o) == target & ~1:
                out.append((base + o, r0_before(b, o)))
    return out


def veneers(target):
    """Addresses that hold a Thumb `b.w target` (the plug-ins reach `program` through these)."""
    out = []
    for name, base in IMAGES:
        b = open(os.path.join(ROOT, 'decrypted', name + '.bin'), 'rb').read()
        for o in range(0, len(b) - 4, 2):
            h1, h2 = struct.unpack_from('<HH', b, o)
            if h1 & 0xF800 == 0xF000 and h2 & 0xD000 == 0x9000:
                s_ = (h1 >> 10) & 1
                j1, j2 = (h2 >> 13) & 1, (h2 >> 11) & 1
                imm = (s_ << 24) | ((1 - (j1 ^ s_)) << 23) | ((1 - (j2 ^ s_)) << 22) | (
                    (h1 & 0x3FF) << 12) | ((h2 & 0x7FF) << 1)
                if s_:
                    imm -= 1 << 25
                if (base + o + 4 + imm) & 0xFFFFFFFF == target & ~1:
                    out.append(base + o)
    return out


def find_all(target):
    """Direct callers plus callers through one `b.w` veneer."""
    res = find(target)
    for v in veneers(target):
        res += find(v)
    return sorted(set(res))


if __name__ == '__main__':
    tgt = int(sys.argv[1], 16)
    keep = {int(x, 0) for x in sys.argv[2].split(',')} if len(sys.argv) > 2 else None
    res = find_all(tgt)
    print('%d callers of %#x' % (len(res), tgt))
    for a, r0 in res:
        if keep is None or r0 in keep:
            print('  %#x  r0=%s' % (a, r0))
