"""cinelike_pasm: CineLike D / V selectable in P / A / S / M (emulator only, Level 0, offline).

The patch (dev/cinelike_pasm/patch.md): in `program`, the four recording-mode records of
P / A / S / M (records 0-3 of the table at 0x601CC0, stride 0x148) get a NULL "allowed
styles" pointer at +0x48, as the four Creative Video records 28-31 have. A null list means
"every style allowed". Data only: 4 pointers, 12 bytes that change, no code.

Takes decrypted/program.bin (read-only), checks every old byte, and writes a NEW file
dev/cinelike_pasm/out/program_cinelike.bin (git-ignored). The emulator's Machine loads
`program` from a file, so this is the form the emulator needs. `program` is not in the
plug-in storage area: tools/nand/patch_image.py cannot place this patch on a chip image, and
nothing here is cleared for any camera (CLAUDE.md Level 2).

Run:  C:\\Python314\\python -I dev/cinelike_pasm/build.py [--replace]
exit 0 = built and checked (exactly the 12 intended bytes differ from decrypted/).
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, '..', '..'))
STOCK = os.path.join(ROOT, 'decrypted', 'program.bin')
OUT_DIR = os.path.join(HERE, 'out')
OUT = os.path.join(OUT_DIR, 'program_cinelike.bin')
REFERENCE_DIRS = ('body_backup', 'decrypted', 'firmware', 'key')    # never written to

BASE = 0x20000                # program's image address = RAM address
TABLE, STRIDE, RECORDS = 0x601CC0, 0x148, 48
OFF_FLAG, OFF_LIST = 0x44, 0x48
STYLE_LIST = 0x605F9E         # u16 list 0,1,2,3,4,5,6,0xFFFF: the styles without CineLike D / V
MODE_IDS = {0: 0x0B, 1: 0x10, 2: 0x11, 3: 0x12}     # record -> mode id: P, A, S, M
MODEL = (28, 29, 30, 31)      # the Creative Video records of the same four ids: list pointer 0

# (image address = RAM address, old bytes, new bytes)
PATCHES = [(TABLE + n * STRIDE + OFF_LIST, STYLE_LIST.to_bytes(4, 'little').hex(), '00000000')
           for n in sorted(MODE_IDS)]


class PatchError(Exception):
    """The patch was refused. Nothing was written."""


def apply(data, table=None):
    """-> patched copy of `data` (bytes). Raises PatchError if any old byte is not as listed."""
    new = bytearray(data)
    for addr, old, repl in (table or PATCHES):
        old, repl = bytes.fromhex(old), bytes.fromhex(repl)
        o = addr - BASE
        if not 0 <= o <= len(data) - len(old) or len(old) != len(repl):
            raise PatchError('%#x: outside program, or old and new differ in length' % addr)
        have = bytes(data[o:o + len(old)])
        if have != old:
            raise PatchError('%#x: OLD BYTES DO NOT MATCH (file has %s, patch expects %s). '
                             'Nothing written.' % (addr, have.hex(), old.hex()))
        new[o:o + len(old)] = repl
    return bytes(new)


def build(out=OUT, image=STOCK, table=None):
    """Write the patched program to the NEW file `out`. -> number of bytes that differ."""
    out_abs = os.path.normcase(os.path.abspath(out))
    for d in REFERENCE_DIRS:
        if out_abs.startswith(os.path.normcase(os.path.join(ROOT, d)) + os.sep):
            raise PatchError('output would land in %s/ (reference data, never written to)' % d)
    with open(image, 'rb') as fh:
        data = fh.read()
    new = apply(data, table)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, 'xb') as fh:                      # never overwrites a file
        fh.write(new)
    return sum(1 for x, y in zip(data, new) if x != y)


def main(argv):
    if '--replace' in argv and os.path.exists(OUT):
        os.remove(OUT)                               # our own earlier output, nothing else
    try:
        n = build()
    except (PatchError, FileExistsError) as e:
        print('REFUSED: %s' % e)
        return 1
    for addr, old, new in PATCHES:
        print('  %#x: %s -> %s' % (addr, old, new))
    print('%d bytes differ from decrypted/program.bin (intended: 12)' % n)
    print('wrote %s (emulator only)' % OUT)
    return 0 if n == 12 else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
