"""Names of the public OpenVG entry points in postboot1 (the wrapper layer 0x9FA278-0x9FBAAC).

How they were found (notes/dmp_gfx_api_table.md has the evidence per function):
  * every public function starts by calling the "current context" helper 0x9FBAAC; splitting
    the layer at those 98 calls gives 98 functions [OBS];
  * seven of them are named by the firmware's own table at 0xCB2768 (the *DMP ones) [OBS];
  * the rest follow the order of the Khronos header openvg.h group by group, and the ones seen
    running take the arguments the standard says (paint handles with 0x1A00, 0xFFF path
    capabilities, 9-float matrices ...) [INF].

Offline. Run:  python -I tools/emu/vgnames.py     (prints the table)
Self-check: the seven firmware-named addresses must be among the 98 starts found again from the
image; exits non-zero if not.
"""
import os
import struct
import sys

CTX_HELPER = 0x9FBAAC
SWAP = 0x97867E                    # eglSwapBuffers (firmware-named, EGL table)

# (address, name, tag)  tag: OBS = named by the firmware; RUN = order + more (arguments seen
# running, or the standard's constants in its code); ORD = position in the header order only
# (some of these have code evidence too: see the notes table); UNK = no name.
TABLE = [
    (0x9FA278, 'vgGetError', 'RUN'), (0x9FA29A, 'vgFlush', 'ORD'), (0x9FA2C2, 'vgFinish', 'ORD'),
    (0x9FA2EA, 'vgLoadIdentity', 'RUN'), (0x9FA2FE, 'vgLoadMatrix', 'RUN'),
    (0x9FA316, 'vgGetMatrix', 'ORD'), (0x9FA32E, 'vgMultMatrix', 'ORD'),
    (0x9FA346, 'vgTranslate', 'RUN'), (0x9FA362, 'vgScale', 'RUN'), (0x9FA37E, 'vgShear', 'ORD'),
    (0x9FA39A, 'vgRotate', 'ORD'),
    (0x9FA3B2, 'vgSetf', 'RUN'), (0x9FA3CE, 'vgSeti', 'RUN'), (0x9FA3EA, 'vgSetfv', 'RUN'),
    (0x9FA40A, 'vgSetiv', 'RUN'), (0x9FA42A, 'vgGetf', 'ORD'), (0x9FA448, 'vgGeti', 'RUN'),
    (0x9FA466, 'vgGetVectorSize', 'ORD'), (0x9FA484, 'vgGetfv', 'ORD'), (0x9FA4A4, 'vgGetiv', 'ORD'),
    (0x9FA4C4, 'vgSetParameterf', 'ORD'), (0x9FA56A, 'vgSetParameteri', 'RUN'),
    (0x9FA614, 'vgSetParameterfv', 'RUN'), (0x9FA6C2, 'vgSetParameteriv', 'ORD'),
    (0x9FA76E, 'vgGetParameterf', 'ORD'), (0x9FA81E, 'vgGetParameteri', 'ORD'),
    (0x9FA8C8, 'vgGetParameterVectorSize', 'ORD'), (0x9FA95A, 'vgGetParameterfv', 'ORD'),
    (0x9FAA0C, 'vgGetParameteriv', 'ORD'),
    (0x9FAB04, 'vgClear', 'RUN'),
    (0x9FAB40, 'vgCreatePath', 'RUN'), (0x9FAB78, 'vgClearPath', 'RUN'),
    (0x9FAB94, 'vgDestroyPath', 'RUN'), (0x9FABBE, 'vgRemovePathCapabilities', 'ORD'),
    (0x9FABDA, 'vgGetPathCapabilities', 'ORD'), (0x9FABF8, 'vgAppendPath', 'RUN'),
    (0x9FAC14, 'vgAppendPathData', 'RUN'), (0x9FAC3C, 'vgModifyPathCoords', 'ORD'),
    (0x9FAC5C, 'vgTransformPath', 'RUN'), (0x9FAC78, 'vgInterpolatePath', 'ORD'),
    (0x9FAC9C, 'vgPathLength', 'ORD'), (0x9FACC2, 'vgPointAlongPath', 'ORD'),
    (0x9FACFA, 'vgPathBounds', 'ORD'), (0x9FAD20, 'vgPathTransformedBounds', 'ORD'),
    (0x9FAD46, 'vgDrawPath', 'RUN'),
    (0x9FAD9C, 'vgCreatePaint', 'RUN'), (0x9FADB6, 'vgDestroyPaint', 'ORD'),
    (0x9FADE0, 'vgSetPaint', 'RUN'), (0x9FADFC, 'vgGetPaint', 'ORD'),
    (0x9FAE1A, 'vgSetColor', 'RUN'), (0x9FAE36, 'vgGetColor', 'ORD'),
    (0x9FAE54, 'vgPaintPattern', 'ORD'),
    (0x9FAE70, 'vgCreateImage', 'ORD'), (0x9FAE98, 'vgDestroyImage', 'ORD'),
    (0x9FAEC2, 'vgClearImage', 'ORD'), (0x9FAEE8, 'vgImageSubData', 'ORD'),
    (0x9FAF1C, 'vgGetImageSubData', 'ORD'), (0x9FAF50, 'vgChildImage', 'ORD'),
    (0x9FAF7A, 'vgGetParent', 'ORD'), (0x9FAFB0, 'vgCopyImage', 'ORD'),
    (0x9FAFD2, 'vgDrawImage', 'ORD'), (0x9FB018, 'vgSetPixels', 'ORD'),
    (0x9FB064, 'vgWritePixels', 'ORD'), (0x9FB0E8, 'vgGetPixels', 'ORD'),
    (0x9FB13C, 'vgReadPixels', 'ORD'), (0x9FB17E, 'vgCopyPixels', 'ORD'),
    (0x9FB1BA, 'vgColorMatrix', 'ORD'), (0x9FB1FE, 'vgConvolve', 'ORD'),
    (0x9FB24C, 'vgSeparableConvolve', 'ORD'), (0x9FB27E, 'vgGaussianBlur', 'ORD'),
    (0x9FB2A4, 'vgLookup', 'ORD'), (0x9FB2D8, 'vgLookupSingle', 'ORD'),
    (0x9FB304, 'vgHardwareQuery', 'RUN'), (0x9FB410, 'vgGetString', 'RUN'),
    (0x9FB44C, 'vgMask', 'ORD'), (0x9FB4B0, 'vgRenderToMask', 'ORD'),
    (0x9FB52E, 'vgCreateMaskLayer', 'ORD'), (0x9FB552, 'vgDestroyMaskLayer', 'ORD'),
    (0x9FB594, 'vgFillMaskLayer', 'ORD'), (0x9FB5B6, 'vgCopyMask', 'ORD'),
    (0x9FB5F2, 'vgCreateFont', 'ORD'), (0x9FB610, 'vgDestroyFont', 'ORD'),
    (0x9FB63A, 'vgSetGlyphToPath', 'ORD'), (0x9FB664, 'vgSetGlyphToImage', 'ORD'),
    (0x9FB68A, 'vgClearGlyph', 'ORD'), (0x9FB6A6, 'vgDrawGlyph', 'ORD'),
    (0x9FB6FE, 'vgDrawGlyphs', 'ORD'),
    (0x9FB766, 'vgDrawSubImageDMP', 'OBS'), (0x9FB7C2, 'vgDrawSubImagesDMP', 'OBS'),
    (0x9FB828, 'vgMultiDrawImageDMP', 'OBS'), (0x9FB87C, 'vgDrawPathDataDMP', 'OBS'),
    (0x9FB8E6, 'vgDrawPathDataArraysDMP', 'OBS'), (0x9FB952, 'vgCreateImageDataDMP', 'OBS'),
    (0x9FB98A, 'vgCreateImageStandardDataDMP', 'OBS'),
    (0x9FB9BE, 'vg_unnamed_9fb9be', 'UNK'), (0x9FB9F8, 'vg_unnamed_9fb9f8', 'UNK'),
    (0x9FBA30, 'vg_unnamed_9fba30', 'UNK'), (0x9FBA80, 'vg_unnamed_9fba80', 'UNK'),
]
NAMES = {a: n for a, n, _ in TABLE}
BY_NAME = {n: a for a, n, _ in TABLE}

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
BASE = 0x920000


def image():
    return open(os.path.join(ROOT, 'decrypted', 'postboot1.bin'), 'rb').read()


def find_starts(b=None):
    """The 98 wrapper starts, found again from the image: the push before each bl 0x9FBAAC."""
    b = b or image()
    out = []
    for o in range(0x9FA270 - BASE, CTX_HELPER - BASE, 2):
        h1, h2 = struct.unpack_from('<HH', b, o)
        if h1 & 0xF800 != 0xF000 or h2 & 0xD000 != 0xD000:
            continue
        s = (h1 >> 10) & 1
        j1, j2 = (h2 >> 13) & 1, (h2 >> 11) & 1
        imm = (s << 24) | ((1 - (j1 ^ s)) << 23) | ((1 - (j2 ^ s)) << 22) | (
            (h1 & 0x3FF) << 12) | ((h2 & 0x7FF) << 1)
        if s:
            imm -= 1 << 25
        if (BASE + o + 4 + imm) & 0xFFFFFFFF != CTX_HELPER:
            continue
        start = BASE + o
        for k in range(1, 12):
            h = struct.unpack_from('<H', b, o - 2 * k)[0]
            if h & 0xFE00 == 0xB400 or h == 0xE92D:        # push / push.w
                start = BASE + o - 2 * k
                break
        out.append(start)
    return out


def firmware_named(b=None):
    """name -> address for the vg*DMP entries of the firmware's own name table."""
    b = b or image()
    out = {}
    for a, n, tag in TABLE:
        if tag != 'OBS':
            continue
        s = b.find(n.encode() + bytes([0]))
        p = b.find(struct.pack('<I', s + BASE)) if s >= 0 else -1
        out[n] = (struct.unpack_from('<I', b, p + 4)[0] & ~1) if p >= 0 else None
    return out


def check():
    b = image()
    starts = find_starts(b)
    bad = []
    if starts != [a for a, _, _ in TABLE]:
        bad.append('wrapper starts differ from the table (%d found)' % len(starts))
    for n, a in firmware_named(b).items():
        if a != BY_NAME[n]:
            bad.append('%s: firmware table says %s, ours %#x' % (n, a and hex(a), BY_NAME[n]))
    return bad


if __name__ == '__main__':
    for a, n, tag in TABLE:
        print('%#x  %-30s %s' % (a, n, tag))
    bad = check()
    print('self-check: %s' % ('ok (98 starts, 7 firmware names agree)' if not bad else '; '.join(bad)))
    sys.exit(1 if bad else 0)
