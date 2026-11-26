"""Name the camera's inputs from RAM reads taken while one control is held.

Each read is two small files made by the owner with the reviewed read tool (see
notes/BODY_READ_buttons.md):
    <label>_a.bin   14 blocks from 0x81C76C00  (program variables 0x1C76C00-0x1C7A3FF)
    <label>_b.bin    1 block  from 0x81EC4000  (0x1EC4000-0x1EC43FF)
`idle` is the read with nothing held. For every other label this prints what differs from
idle in the places the firmware keeps its inputs [OBS, addresses from the code]:
    0x1C77AF0  4 bytes   button / switch inputs from the port-2 chip (a 0 bit = pressed)
    0x1C79254  3 words   more chip inputs (FUN_00163202)
    0x1C7A2A8  0x40      the scanner's own block (FUN_0011d8a4)
    0x1EC41EC  4 words   converter samples: channel 0 at 0x1EC41EC, channel 2 at 0x1EC41F0,
                         channel 3 at 0x1EC41F2 (button ladders; FUN_0011d8a4 fills them)
    0x1C76CDE  word      battery level sample
and, as a catch-all, how many other bytes changed in each file (clocks and counters always do).

Offline; reads files only. Run:
    python -I tools/re/keydiff.py <folder with the .bin files>
    python -I tools/re/keydiff.py --selftest          exit 0 = pass
"""
import os
import struct
import sys

A_BASE, A_LEN = 0x1C76C00, 14 * 1024
B_BASE, B_LEN = 0x1EC4000, 1024
FIELDS = [  # (name, file, address, length)
    ('chip inputs 0x1C77AF0', 'a', 0x1C77AF0, 4),
    ('chip words  0x1C79254', 'a', 0x1C79254, 6),
    ('scan block  0x1C7A2A8', 'a', 0x1C7A2A8, 0x40),
    ('battery     0x1C76CDE', 'a', 0x1C76CDE, 2),
    ('samples ch0 / ? / ch2 / ch3 at 0x1EC41EC', 'b', 0x1EC41EC, 8),
]
# scanner mask bits for the chip inputs (FUN_0011d7ac and 0x11D906-0x11D946) [OBS]
CHIP_BITS = {(0, 0): 0x400, (0, 2): 0x80000, (0, 3): 0x8000, (3, 4): 0x2000, (3, 5): 0x40000,
             (3, 6): 0x10000}


def field(blob, base, addr, n):
    return blob[addr - base:addr - base + n]


def load(folder):
    out = {}
    for fn in sorted(os.listdir(folder)):
        for tag, want in (('_a.bin', A_LEN), ('_b.bin', B_LEN)):
            if fn.endswith(tag):
                data = open(os.path.join(folder, fn), 'rb').read()
                if len(data) != want:
                    raise SystemExit('%s: %d bytes, expected %d' % (fn, len(data), want))
                out.setdefault(fn[:-len(tag)], {})[tag[1]] = data
    return out


def bits_changed(a, b):
    """[(byte index, bit, 'pressed' | 'released')] for 0->1 / 1->0 changes; 0 = pressed."""
    out = []
    for i, (x, y) in enumerate(zip(a, b)):
        for bit in range(8):
            if (x ^ y) >> bit & 1:
                out.append((i, bit, 'pressed' if not y >> bit & 1 else 'released'))
    return out


def compare(idle, other):
    lines = []
    for name, f, addr, n in FIELDS:
        if f not in idle or f not in other:
            lines.append('  %s: file %s missing' % (name, f))
            continue
        base = A_BASE if f == 'a' else B_BASE
        x, y = field(idle[f], base, addr, n), field(other[f], base, addr, n)
        if x == y:
            continue
        if addr == 0x1C77AF0:
            for i, bit, what in bits_changed(x, y):
                m = CHIP_BITS.get((i, bit))
                lines.append('  %s: byte %d bit %d %s (chip register %#x)%s' % (
                    name, i, bit, what, 0x448 + 2 * i, ' = scanner mask %#x' % m if m else ''))
        elif n <= 8:
            lines.append('  %s: %s -> %s' % (name, ' '.join('%04x' % v for v in struct.unpack(
                '<%dH' % (n // 2), x)), ' '.join('%04x' % v for v in struct.unpack('<%dH' % (n // 2), y))))
        else:
            diff = ['+%#04x: %02x -> %02x' % (i, x[i], y[i]) for i in range(n) if x[i] != y[i]]
            lines.append('  %s: %s' % (name, ', '.join(diff[:16]) + (' ...' if len(diff) > 16 else '')))
    for f, base in (('a', A_BASE), ('b', B_BASE)):
        if f in idle and f in other:
            known = set()
            for _, ff, addr, n in FIELDS:
                if ff == f:
                    known.update(range(addr - base, addr - base + n))
            rest = [i for i in range(len(idle[f])) if idle[f][i] != other[f][i] and i not in known]
            if rest:
                lines.append('  elsewhere in file %s: %d bytes differ, first at %s' % (
                    f, len(rest), ', '.join('%#x' % (base + i) for i in rest[:6])))
    return lines or ['  nothing differs in the input fields']


def report(reads):
    if 'idle' not in reads:
        raise SystemExit('need idle_a.bin / idle_b.bin (the read with nothing held)')
    idle = reads['idle']
    if 'a' in idle:
        print('idle: chip inputs %s, chip words %s, battery %s' % (
            field(idle['a'], A_BASE, 0x1C77AF0, 4).hex(' '),
            field(idle['a'], A_BASE, 0x1C79254, 6).hex(' '),
            field(idle['a'], A_BASE, 0x1C76CDE, 2).hex(' ')))
    for label in sorted(reads):
        if label != 'idle':
            print(label)
            print('\n'.join(compare(idle, reads[label])))


def selftest():
    a, b = bytearray(A_LEN), bytearray(B_LEN)
    a[0x1C77AF0 - A_BASE:0x1C77AF0 - A_BASE + 4] = bytes.fromhex('1da30e7e')
    held_a = bytearray(a)
    held_a[0x1C77AF0 - A_BASE] = 0x1C                       # byte 0 bit 0 goes low = pressed
    held_b = bytearray(b)
    struct.pack_into('<H', held_b, 0x1EC41F2 - B_BASE, 0xB8)  # channel 3's reading changes
    held_a[5] = 0x99                                         # some unrelated byte
    out = compare({'a': bytes(a), 'b': bytes(b)}, {'a': bytes(held_a), 'b': bytes(held_b)})
    text = '\n'.join(out)
    ok = ('byte 0 bit 0 pressed (chip register 0x448) = scanner mask 0x400' in text and
          '0000 0000 0000 0000 -> 0000 0000 0000 00b8' in text and 'elsewhere in file b' not in text and
          'elsewhere in file a: 1 bytes differ' in text and
          compare({'a': bytes(a), 'b': bytes(b)}, {'a': bytes(a), 'b': bytes(b)}) ==
          ['  nothing differs in the input fields'])
    print(text)
    print('RESULT: %s' % ('PASS' if ok else 'FAIL'))
    return 0 if ok else 1


if __name__ == '__main__':
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    if sys.argv[1] == '--selftest':
        sys.exit(selftest())
    report(load(sys.argv[1]))
