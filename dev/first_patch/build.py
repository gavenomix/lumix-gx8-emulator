"""first_patch: build the patched chip image for the emulator (Level 0, offline).

The patch (dev/first_patch/patch.md): in postboot1, the colour-ramp table of the gradient
paint that fills the text and icons of the shooting screen gets blue = 0.0 in all 27 stops
(light grey -> yellow). Data only, 27 x 4 bytes, no code.

Takes the ECC-clean image of the body's chip (read-only), checks every old byte, and writes
a NEW image to dev/first_patch/out/ (git-ignored; PRIVATE: it holds the body's settings and
serial). Then verifies from the two files that exactly the intended bytes changed.
Not cleared for any camera: this output is for the emulator only (CLAUDE.md Level 2).

Run:  C:\\Python314\\python -I dev/first_patch/build.py [--replace]
  --replace    delete an earlier dev/first_patch/out/imageA_first_patch.bin first
exit 0 = built and verified (the whole new image also goes through gx8ecc.check). About 20 s.
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, '..', '..'))
sys.path.insert(0, os.path.join(ROOT, 'tools', 'nand'))
import patch_image as pi  # noqa: E402

STOCK = os.path.join(ROOT, 'body_backup', 'nand_v22', 'imageA_ecc.bin')   # = gx8boot.DEFAULT_NAND
OUT_DIR = os.path.join(HERE, 'out')
OUT = os.path.join(OUT_DIR, 'imageA_first_patch.bin')

TABLE = 0x00AC361C            # 27 colour-ramp stops x {offset, r, g, b, a} floats (postboot1+0x1A361C)
STOPS = 27
# (image address = RAM address, old bytes, new bytes): the blue float of each stop -> 0.0
PATCHES = [
    (0x00AC3628, 'f7e4613f', '00000000'),   # stop  0  blue 0.8824
    (0x00AC363C, 'f7e4613f', '00000000'),   # stop  1  blue 0.8824
    (0x00AC3650, 'a4df5e3f', '00000000'),   # stop  2  blue 0.8706
    (0x00AC3664, 'e8d95c3f', '00000000'),   # stop  3  blue 0.8627
    (0x00AC3678, '23db593f', '00000000'),   # stop  4  blue 0.8510
    (0x00AC368C, '39d6553f', '00000000'),   # stop  5  blue 0.8353
    (0x00AC36A0, 'b7d1503f', '00000000'),   # stop  6  blue 0.8157
    (0x00AC36B4, 'cdcc4c3f', '00000000'),   # stop  7  blue 0.8000
    (0x00AC36C8, '7ac7493f', '00000000'),   # stop  8  blue 0.7882
    (0x00AC36DC, 'f8c2443f', '00000000'),   # stop  9  blue 0.7686
    (0x00AC36F0, '33c4413f', '00000000'),   # stop 10  blue 0.7569
    (0x00AC3704, 'b1bf3c3f', '00000000'),   # stop 11  blue 0.7373
    (0x00AC3718, '0bb5363f', '00000000'),   # stop 12  blue 0.7137
    (0x00AC372C, '58a8253f', '00000000'),   # stop 13  blue 0.6471
    (0x00AC3740, 'c8981b3f', '00000000'),   # stop 14  blue 0.6078
    (0x00AC3754, '6ea3213f', '00000000'),   # stop 15  blue 0.6314
    (0x00AC3768, '71ac2b3f', '00000000'),   # stop 16  blue 0.6706
    (0x00AC377C, '0bb5363f', '00000000'),   # stop 17  blue 0.7137
    (0x00AC3790, 'e0be3e3f', '00000000'),   # stop 18  blue 0.7451
    (0x00AC37A4, 'f8c2443f', '00000000'),   # stop 19  blue 0.7686
    (0x00AC37B8, '7ac7493f', '00000000'),   # stop 20  blue 0.7882
    (0x00AC37CC, 'e5d0523f', '00000000'),   # stop 21  blue 0.8235
    (0x00AC37E0, '23db593f', '00000000'),   # stop 22  blue 0.8510
    (0x00AC37F4, 'f7e4613f', '00000000'),   # stop 23  blue 0.8824
    (0x00AC3808, '10e9673f', '00000000'),   # stop 24  blue 0.9059
    (0x00AC381C, '7cf2703f', '00000000'),   # stop 25  blue 0.9412
    (0x00AC3830, 'c3f5783f', '00000000'),   # stop 26  blue 0.9725
]


def patches(table=None):
    return [pi.Patch('ram:%#x' % a, old, new) for a, old, new in (table or PATCHES)]


def build(out=OUT, image=STOCK, table=None):
    """Write the patched image to the new file `out`. Returns patch_image's report.
    Raises patch_image.PatchError (and writes nothing) if any old byte is not as listed."""
    os.makedirs(os.path.dirname(out), exist_ok=True)
    return pi.build(image, out, patches(table))


def main(argv):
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
    sys.exit(main(sys.argv))
