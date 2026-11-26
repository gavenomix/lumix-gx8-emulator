"""Measure helper: disassemble one function of unicorn.dll by its offset (from slide.py --sample).

Run:  C:/Python314/python -P dll_func.py 0x1000a0 [lines]      [OBS of a third-party library]
"""
import struct
import sys

import capstone
import unicorn
import os

path = os.path.join(os.path.dirname(unicorn.__file__), 'lib', 'unicorn.dll')
d = open(path, 'rb').read()
pe = struct.unpack_from('<I', d, 0x3C)[0]
nsec = struct.unpack_from('<H', d, pe + 6)[0]
opt = pe + 24
sec0 = opt + struct.unpack_from('<H', d, pe + 20)[0]
secs = [struct.unpack_from('<8sIIII', d, sec0 + 40 * i) for i in range(nsec)]


def off(rva):
    for name, vsize, va, rsize, raw in secs:
        if va <= rva < va + max(vsize, rsize):
            return raw + rva - va
    raise SystemExit('rva %#x not in a section' % rva)


pd_rva, pd_size = struct.unpack_from('<II', d, opt + 112 + 3 * 8)
fns = sorted(struct.unpack_from('<II', d, off(pd_rva) + i) for i in range(0, pd_size, 12))
ex_rva = struct.unpack_from('<I', d, opt + 112)[0]
e = off(ex_rva)
n, f_rva, n_rva, o_rva = struct.unpack_from('<I', d, e + 0x18)[0], *struct.unpack_from('<III', d, e + 0x1C)
names = {}
for i in range(n):
    o = struct.unpack_from('<H', d, off(o_rva) + 2 * i)[0]
    nm = d[off(struct.unpack_from('<I', d, off(n_rva) + 4 * i)[0]):].split(b'\0', 1)[0].decode()
    names[struct.unpack_from('<I', d, off(f_rva) + 4 * o)[0]] = nm

want = int(sys.argv[1], 0)
lines = int(sys.argv[2]) if len(sys.argv) > 2 else 70
start, end = next(((s, e2) for s, e2 in fns if s <= want < e2), (want, want + 0x100))
print('function %#x - %#x (%d bytes) %s' % (start, end, end - start, names.get(start, '')))
md = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_64)
for k, ins in enumerate(md.disasm(d[off(start):off(start) + (end - start)], start)):
    if k >= lines:
        break
    note = ''
    if ins.mnemonic == 'call' and ins.op_str.startswith('0x'):
        t = int(ins.op_str, 16)
        note = '   ; ' + names.get(t, 'fn %#x' % next((s for s, e2 in fns if s <= t < e2), t))
    print('%#8x  %-8s %s%s' % (ins.address, ins.mnemonic, ins.op_str, note))
