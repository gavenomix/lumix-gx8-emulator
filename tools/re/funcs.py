"""Function starts from call targets: every address some Thumb `bl`/`blx`/`b.w` in the firmware
jumps to. enclosing(addr) = the nearest such target at or below addr. More reliable than looking
for a `push`: many functions here start with other instructions.

Offline. Run:  python -I tools/re/funcs.py <hex address> ...   (prints start and callers)
"""
import bisect
import os
import pickle
import struct
import sys

sys.path.insert(0, os.path.dirname(__file__))
import callers  # noqa: E402

CACHE = os.path.join(os.environ.get('TEMP', '.'), 'gx8_calltargets.pkl')


def build():
    tg = {}                                     # target -> [call sites]
    for name, base in callers.IMAGES:
        b = open(os.path.join(callers.ROOT, 'decrypted', name + '.bin'), 'rb').read()
        for o in range(0, len(b) - 4, 2):
            if b[o + 1] & 0xF8 != 0xF0:
                continue
            h1, h2 = struct.unpack_from('<HH', b, o)
            if h2 & 0xC000 == 0xC000:           # bl / blx
                t = callers.bl_target(b, o, base + o)
            elif h2 & 0xD000 == 0x9000:         # b.w
                s = (h1 >> 10) & 1
                j1, j2 = (h2 >> 13) & 1, (h2 >> 11) & 1
                imm = (s << 24) | ((1 - (j1 ^ s)) << 23) | ((1 - (j2 ^ s)) << 22) | (
                    (h1 & 0x3FF) << 12) | ((h2 & 0x7FF) << 1)
                if s:
                    imm -= 1 << 25
                t = (base + o + 4 + imm) & 0xFFFFFFFF
            else:
                continue
            if t is not None and 0x20000 <= t < 0x1500000:
                tg.setdefault(t, []).append(base + o)
    return tg


def load():
    if os.path.exists(CACHE):
        return pickle.load(open(CACHE, 'rb'))
    tg = build()
    pickle.dump(tg, open(CACHE, 'wb'))
    return tg


class Index:
    def __init__(self):
        self.tg = load()
        self.keys = sorted(self.tg)

    def enclosing(self, addr):
        k = bisect.bisect_right(self.keys, addr) - 1
        return self.keys[k] if k >= 0 else None

    def callers(self, start):
        return self.tg.get(start, [])


if __name__ == '__main__':
    ix = Index()
    for a in sys.argv[1:]:
        a = int(a, 16)
        s = ix.enclosing(a)
        cs = ix.callers(s)
        print('%#x is in the function at %#x (%d callers): %s' % (
            a, s, len(cs), ' '.join('%#x' % c for c in cs[:14])))
