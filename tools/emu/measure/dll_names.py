"""Measure helper: names for functions of unicorn.dll, from the engine's own table of helpers.

The engine keeps a table (function pointer, name string, ...) of every helper its translated
code may call. This finds a function's pointer in the library's data and prints the strings
that sit in the same table row.            [OBS of a third-party library]

Run:  C:/Python314/python -P dll_names.py 0x1000a0 0x100140 ...
"""
import os
import struct
import sys

import unicorn

path = os.path.join(os.path.dirname(unicorn.__file__), 'lib', 'unicorn.dll')
d = open(path, 'rb').read()
pe = struct.unpack_from('<I', d, 0x3C)[0]
nsec = struct.unpack_from('<H', d, pe + 6)[0]
opt = pe + 24
base = struct.unpack_from('<Q', d, opt + 24)[0]
sec0 = opt + struct.unpack_from('<H', d, pe + 20)[0]
secs = [struct.unpack_from('<8sIIII', d, sec0 + 40 * i) for i in range(nsec)]


def off(rva):
    for name, vsize, va, rsize, raw in secs:
        if va <= rva < va + rsize:
            return raw + rva - va
    return None


def string_at(va):
    o = off(va - base) if va > base else None
    if o is None:
        return None
    s = d[o:o + 64].split(b'\0', 1)[0]
    return s.decode('latin1') if 2 <= len(s) < 60 and all(32 <= c < 127 for c in s) else None


for arg in sys.argv[1:]:
    rva = int(arg, 0)
    key = struct.pack('<Q', base + rva)
    found = []
    at = d.find(key)
    while at >= 0:
        row = []
        for k in range(-2, 5):
            v = struct.unpack_from('<Q', d, at + 8 * k)[0]
            s = string_at(v)
            if s:
                row.append(s)
        found.append((at, row))
        at = d.find(key, at + 1)
    print('%#x: %s' % (rva, found or 'no pointer to it in the data'))
