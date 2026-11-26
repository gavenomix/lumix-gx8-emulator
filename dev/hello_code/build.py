"""hello_code: build the chip image that holds our first own routine (Level 0, offline).

The patch (dev/hello_code/patch.md): 64 bytes of new Thumb code (hello.c, compiled with the
PC's clang) go into the unused 0xFF tail of the postboot1 slot, and the screen redraw's call
of eglSwapBuffers (postboot1 0x965392) is turned into a call of that code. The code paints a
magenta rectangle and then calls eglSwapBuffers itself.

Takes the ECC-clean image of the body's chip (read-only), checks every old byte, and writes
a NEW image to dev/hello_code/out/ (git-ignored; PRIVATE: it holds the body's settings and
serial). Not cleared for any camera: this output is for the emulator only (CLAUDE.md Level 2).

The code bytes are pinned here (BLOB_HEX) so the build and the test need no compiler.
`--compile` builds hello.c again with clang and must give the same bytes.

Run:  C:\\Python314\\python -I dev/hello_code/build.py [--replace] [--compile]
  --replace    delete an earlier dev/hello_code/out/imageA_hello_code.bin first
  --compile    compile hello.c and compare with BLOB_HEX (exit 1 if they differ)
exit 0 = built and verified (the whole new image also goes through gx8ecc.check). About 20 s.
"""
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, '..', '..'))
sys.path.insert(0, os.path.join(ROOT, 'tools', 'nand'))
import patch_image as pi  # noqa: E402

STOCK = os.path.join(ROOT, 'body_backup', 'nand_v22', 'imageA_ecc.bin')   # = gx8boot.DEFAULT_NAND
OUT_DIR = os.path.join(HERE, 'out')
OUT = os.path.join(OUT_DIR, 'imageA_hello_code.bin')
LLVM = r'C:\Program Files\LLVM\bin'

BLOB = 0x00CB2900             # in the 0xFF tail of the postboot1 slot (0xCB2854 - 0xCBFFFF)
HOOK = 0x00965392             # the screen redraw's `bl eglSwapBuffers` (1 of 3 call sites)
SWAP = 0x0097867E             # eglSwapBuffers (tools/emu/vgnames.py)
VG_SETFV = 0x009FA3EA
VG_CLEAR = 0x009FAB04
VG_CLEAR_COLOR = 0x1121
RECT = (300, 488, 120, 80)    # x, y, w, h as handed to vgClear (the full clear is 0, 288, 720, 480)
COLOR = (1.0, 0.0, 1.0, 1.0)  # r, g, b, a

# hello.c -> clang 20.1.8, flags in compile_blob(); 62 bytes of code + 2 of padding
BLOB_HEX = ('b0b584b00c4605464ff07e50002100906a46019104210290039041f2211047f5'
            '64fd4ff496704ff4f4717822502348f5e9f828462146c5f4a2fe04b0b0bdd4d4')


def thumb_bl(at, target):
    """The 4 bytes of a Thumb-2 `bl target` placed at address `at`."""
    off = target - (at + 4)
    if off & 1 or not -(1 << 24) <= off < (1 << 24):
        raise ValueError('bl from %#x to %#x: out of reach' % (at, target))
    s = (off >> 24) & 1
    i1, i2 = (off >> 23) & 1, (off >> 22) & 1
    j1, j2 = (1 - i1) ^ s, (1 - i2) ^ s
    h1 = 0xF000 | (s << 10) | ((off >> 12) & 0x3FF)
    h2 = 0xD000 | (j1 << 13) | (j2 << 11) | ((off >> 1) & 0x7FF)
    return h1.to_bytes(2, 'little') + h2.to_bytes(2, 'little')


def table(hook=True, blob_hex=None):
    """[(image address = RAM address, old hex, new hex)]. hook=False leaves the call alone:
    the code is on the chip but nothing ever runs it (the test's control)."""
    blob = bytes.fromhex(blob_hex or BLOB_HEX)
    t = [(BLOB, 'ff' * len(blob), blob.hex())]
    if hook:
        t.append((HOOK, thumb_bl(HOOK, SWAP).hex(), thumb_bl(HOOK, BLOB).hex()))
    return t


PATCHES = table()


def patches(t=None):
    return [pi.Patch('ram:%#x' % a, old, new) for a, old, new in (t or PATCHES)]


def build(out=OUT, image=STOCK, t=None):
    """Write the patched image to the new file `out`. Returns patch_image's report.
    Raises patch_image.PatchError (and writes nothing) if any old byte is not as listed."""
    os.makedirs(os.path.dirname(out), exist_ok=True)
    return pi.build(image, out, patches(t))


def have_clang():
    return all(os.path.exists(os.path.join(LLVM, f + '.exe')) for f in ('clang', 'ld.lld', 'llvm-objcopy'))


def compile_blob(work=OUT_DIR):
    """Compile hello.c for BLOB with the PC's clang. -> the code bytes."""
    os.makedirs(work, exist_ok=True)
    o, elf, binf = (os.path.join(work, 'hello.' + e) for e in ('o', 'elf', 'bin'))
    for cmd in (
        [os.path.join(LLVM, 'clang'), '--target=thumbv7a-none-eabi', '-mcpu=cortex-a9', '-mthumb',
         '-Os', '-ffreestanding', '-nostdlib', '-fno-pic', '-ffunction-sections', '-mfloat-abi=soft',
         '-c', os.path.join(HERE, 'hello.c'), '-o', o],
        [os.path.join(LLVM, 'ld.lld'), '-N', '--defsym=BLOB=%#x' % BLOB, '-T',
         os.path.join(HERE, 'link.ld'), o, '-o', elf],
        [os.path.join(LLVM, 'llvm-objcopy'), '-O', 'binary', '-j', '.text', elf, binf],
    ):
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode:
            raise RuntimeError('%s failed: %s' % (os.path.basename(cmd[0]), (r.stdout + r.stderr)[-600:]))
    with open(binf, 'rb') as fh:
        return fh.read()


def main(argv):
    if '--compile' in argv:
        got = compile_blob()
        same = got.hex() == BLOB_HEX
        print('clang gives %d bytes: %s' % (len(got), 'the pinned bytes' if same else 'NOT the pinned bytes'))
        if not same:
            print(got.hex())
            return 1
    if '--replace' in argv and os.path.exists(OUT):
        os.remove(OUT)                               # our own earlier output, nothing else
    try:
        report = build()
    except pi.PatchError as e:
        print('REFUSED: %s' % e)
        return 1
    pi.print_build(report)
    with open(STOCK, 'rb') as fh:
        stock = fh.read()
    with open(OUT, 'rb') as fh:
        new = fh.read()
    ok, rep = pi.verify(stock, new, patches(), full_ecc=True)
    pi.print_verify(ok, rep)
    with open(os.path.join(OUT_DIR, 'build_report.json'), 'w') as fh:
        json.dump({'build': report, 'verify': rep, 'verified': ok}, fh, indent=1)
    print('wrote %s (PRIVATE, emulator only)' % OUT)
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
