"""Test: the OpenVG name table and the software painter (no emulator run, a few seconds).

1. vgnames: the 98 entry points are found again from the image and the seven names the
   firmware itself gives agree with our table.
2. vgrender on hand-made call lists with known answers: a filled square lands where the matrix
   says (y up), even-odd leaves a hole where non-zero does not, the scissor cuts, vgClear uses
   the clear colour, a stroke has its width, a linear gradient runs from stop to stop, and an
   unknown call is reported as not painted.
Each check compares pixels with numbers worked out by hand, so a wrong painter fails.
3. The quick painter (Renderer.fast = True, 2026-11-20) against the reference (fast = False):
   the same calls through both, and img must be the same bit for bit after every step - a
   path drawn at many places (whole pixels and parts of a pixel), under scissor boxes that
   cut it or hide it, after its contents changed, after its handle was destroyed and given
   out again, both fill rules, stroked and filled, gradients, images, vgClear, a saved and
   reloaded painter; save() gives a real PNG with the reference's pixels. And the array
   rasteriser coverage_rows() against coverage() on 300 random polygon sets.

--wrong makes the quick painter forget that a path can change (it keeps the flattened path
of a handle for ever): part 3 must then FAIL, which shows that it can.
--wrong-stroke (2026-11-21): kept stroke coverages are looked up by path alone, without the
matrix and the stroke settings: check 11 must then FAIL.

Offline. Run:  python -P tools/emu/test_vg_render.py [--wrong]      exit 0 = pass
"""
import io
import os
import pickle
import math
import random
import struct
import sys

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(__file__))
import vgnames  # noqa: E402
import vgrender  # noqa: E402

BAD = []


def check(name, ok, detail=''):
    print('%-4s %s %s' % ('ok' if ok else 'FAIL', name, detail))
    if not ok:
        BAD.append(name)


def fw(x):
    return struct.unpack('<I', struct.pack('<f', x))[0]


def c(name, *args, **extra):
    d = {'name': name, 'args': list(args) + [0] * (10 - len(args))}
    d.update(extra)
    return d


SQUARE = bytes([0x02, 0x04, 0x04, 0x04, 0x00])          # move, 3 lines, close (absolute)


def square(x0, y0, x1, y1):
    return [x0, y0, x1, y0, x1, y1, x0, y1]


def base(color=(1.0, 0.0, 0.0, 1.0)):
    return [c('vgCreatePaint', ret=0x50000000),
            c('vgSetParameterfv', 0x50000000, 0x1A01, 4, values=list(color)),
            c('vgSetPaint', 0x50000000, 3),
            c('vgCreatePath', 0, 3, ret=0x10000000)]


def px(r, x, y):
    return [round(float(v), 3) for v in r.img[y, x]]


def px3(r, x, y):
    return [round(float(v), 3) for v in r.img[y, x]]


P1, P2, GRAD = 0x10000000, 0x10000001, 0x50000001          # base() makes path P1 and paint 0x50000000
W, H = 160, 120


def differ(f, r):
    """What differs between the quick painter f and the reference r ('' = nothing)."""
    why = []
    if f.img.tobytes() != r.img.tobytes():
        ne = (f.img != r.img).any(axis=2)
        why.append('%d pixels differ, largest difference %.3g' % (int(ne.sum()), float(np.abs(f.img - r.img).max())))
    for what in ('painted', 'skipped', 'notes'):
        if dict(getattr(f, what)) != dict(getattr(r, what)):
            why.append('%s: %s / %s' % (what, dict(getattr(f, what)), dict(getattr(r, what))))
    return '; '.join(why)


def walk(name, steps, f=None, r=None, lit=1):
    """Feed the steps (lists of calls) to both painters; compare after each one. At least
    `lit` steps must change the picture, so that a list that draws nothing cannot pass."""
    f = f or vgrender.Renderer(W, H, fast=True)
    r = r or vgrender.Renderer(W, H, fast=False)
    why, changed = '', 0
    for k, calls in enumerate(steps):
        before = r.img.tobytes()
        for rec in calls:
            f.call(rec)
            r.call(rec)
        changed += r.img.tobytes() != before
        why = differ(f, r)
        if why:
            why = 'step %d: %s' % (k, why)
            break
    if not why and changed < lit:
        why = 'only %d steps changed the picture, %d wanted' % (changed, lit)
    check('quick = reference: %s' % name, not why, why or '(%d steps, %d of them change the picture)' % (len(steps), changed))
    return f, r


def text_path(seed, n=9):
    """A row of n outlines with curves and holes, about 40 units high: (segments, coordinates)."""
    rnd = random.Random(seed)
    segs, co, x = [], [], 0.0
    for _ in range(n):
        w, h = rnd.uniform(18, 40), rnd.uniform(25, 45)
        j = [rnd.uniform(-3, 3) for _ in range(8)]
        segs += [0x02, 0x0A, 0x04, 0x0C, 0x05, 0x00]         # move, quad, line, cubic, line (relative), close
        co += [x + j[0], j[1], x + w / 2, h + j[2], x + w, j[3], x + w + j[4], h * 0.6,
               x + w * 0.8, h + j[5], x + w * 0.3, h * 1.1, x + j[6], h * 0.8, j[7], -3.0]
        if rnd.random() < 0.6:                               # a hole (or, with non-zero, a second layer)
            segs += [0x02, 0x04, 0x04, 0x00]
            co += [x + w * 0.3, h * 0.2, x + w * 0.6, h * 0.25, x + w * 0.45, h * 0.5]
        x += w + rnd.uniform(-2, 6)
    return bytes(segs), co


def place(tx, ty=14.0):
    """The matrix the firmware sets for a line of menu text (y turned over, two scales)."""
    return [c('vgSeti', 0x1100, 0x1400), c('vgLoadMatrix', matrix=[2.0, 0.0, 0.0, 0.0, -2.0, 0.0, 0.0, float(H), 1.0]),
            c('vgTranslate', fw(tx), fw(ty)), c('vgScale', fw(0.2), fw(0.2)), c('vgScale', fw(1.0), fw(0.9615))]


def setup():
    segs, co = text_path(7)
    return base((1.0, 1.0, 1.0, 0.8)) + [
        c('vgCreatePath', 0, 3, ret=P2),
        c('vgCreatePaint', ret=GRAD), c('vgSetParameteri', GRAD, 0x1A00, 0x1B01),
        c('vgSetParameterfv', GRAD, 0x1A04, 4, values=[0.0, 0.0, 300.0, 40.0]),
        c('vgSetParameterfv', GRAD, 0x1A03, 10, values=[0.0, 1.0, 0.2, 0.0, 1.0, 1.0, 0.0, 0.4, 1.0, 0.5]),
        c('vgSetfv', 0x1121, 4, values=[0.2, 0.25, 0.3, 1.0]),
        c('vgAppendPathData', P1, len(segs), segs=segs, coords=co)]


def quick_against_reference():
    clear = [c('vgClear', 0, 0, W, H)]
    scis = lambda *v: [c('vgSeti', 0x1131, 1), c('vgSetiv', 0x1106, len(v), values=list(v))]   # noqa: E731
    noscis = [c('vgSeti', 0x1131, 0)]
    fill, stroke, both = [c('vgDrawPath', P1, 2)], [c('vgDrawPath', P1, 1)], [c('vgDrawPath', P1, 3)]
    nz, eo = [c('vgSeti', 0x1101, 0x1901)], [c('vgSeti', 0x1101, 0x1900)]

    # 1. one path, many places: the firmware's scrolling text, 1 unit = 2 pixels per step
    steps = [setup() + nz]
    steps += [clear + place(tx) + fill for tx in (50.0, 49.0, 48.0, 30.0, 0.0, -1.0, -20.0, -64.0, 75.0, 50.0)]
    walk('a path at ten whole-pixel places', steps, lit=10)
    steps = [setup() + nz] + [clear + place(tx, ty) + fill for tx, ty in (
        (50.5, 14.0), (49.25, 14.0), (12.37, 14.3), (-3.61, 13.9), (50.0, 14.125), (0.1, 14.0), (50.0, 14.0))]
    walk('a path at places between pixels', steps)
    # without a clear between: the second drawing lies over the first (partly see-through paint)
    walk('a path drawn over itself, moved', [setup() + nz + clear] + [place(tx) + fill for tx in (20.0, 21.0, 20.5, 20.0)])
    # a turned and sheared matrix: every corner is a sum of three parts (the menus never turn)
    walk('a path turned and sheared', [setup() + nz] + [
        clear + sc + [c('vgSeti', 0x1100, 0x1400), c('vgLoadIdentity'), c('vgTranslate', fw(tx), fw(30.0)),
                      c('vgRotate', fw(17.0)), c('vgShear', fw(0.2), fw(0.1)), c('vgScale', fw(0.3), fw(0.5))] + both + noscis
        for sc in ([], scis(40, 30, 70, 50)) for tx in (30.0, 31.0, 30.3)], lit=6)

    # ... and the corner points themselves, 2,000 of them: a sum in another order would move a
    # corner by one rounding step, which the pictures above show only once in a long while
    rr, rnd = vgrender.Renderer(W, H), random.Random(3)
    for rec in [c('vgSeti', 0x1100, 0x1400), c('vgLoadIdentity'), c('vgTranslate', fw(30.3), fw(41.7)),
                c('vgRotate', fw(17.0)), c('vgShear', fw(0.2), fw(0.1)), c('vgScale', fw(0.3), fw(0.5))]:
        rr.call(rec)
    pts = [(rnd.uniform(-300, 300), rnd.uniform(-300, 300)) for _ in range(2000)]
    want = rr.to_surface(pts)
    gx, gy = rr.to_surface_xy(np.array([p[0] for p in pts]), np.array([p[1] for p in pts]))
    check('quick = reference: corner points on the surface', gx.tobytes() == np.array([p[0] for p in want]).tobytes() and
          gy.tobytes() == np.array([p[1] for p in want]).tobytes() and len(set(p[0] for p in want)) > 1900)

    # 2. scissor boxes: cut it, hide it, two boxes, an empty one, one hanging off the surface, none.
    # (The text lies in pixel rows 28 to 45 from the top; a box counts its y from the bottom.)
    steps = [setup() + nz + clear]
    for v in ((50, 78, 40, 8), (150, 5, 8, 8), (0, 0, 4, 4), (10, 70, 30, 20, 70, 80, 50, 5), (50, 78, 0, 8),
              (-20, 60, 60, 400), (100, 80, 500, 6), (), (50, 78, 40, 8, 7), (30, 84, 100, 1)):
        for tx in (30.0, 29.0, -10.0):
            steps.append(scis(*v) + place(tx) + fill + noscis)
    walk('scissor boxes that cut the path or hide it', steps, lit=15)
    walk('vgClear under scissor boxes', [setup()] + [
        scis(*v) + [c('vgSetfv', 0x1121, 4, values=[0.1 * k, 0.5, 0.25, 0.75]), c('vgClear', x, y, w, h)] + noscis
        for k, (v, (x, y, w, h)) in enumerate((((50, 60, 40, 30), (0, 0, W, H)), ((), (0, 0, W, H)),
                                               ((10, 50, 30, 60, 70, 70, 50, 20), (20, 40, 80, 60)),
                                               ((0, 0, W, H), (0xFFFFFFF0, 0xFFFFFFF8, 40, 30)),
                                               ((0, 0, W, H), (150, 110, 400, 300)), ((0, 0, W, H), (30, 30, 0, 9))))] + [
        [c('vgClear', 5, 5, 20, 300)], [c('vgClear', 300, 5, 20, 20)]])

    # 3. the path changes: more data, cleared and filled again, appended from / transformed from another
    s2, c2 = text_path(11, 5)
    s3, c3 = text_path(12, 3)
    f, r = walk('a path that changes between drawings', [
        setup() + nz + clear + place(30.0) + fill,
        [c('vgAppendPathData', P1, len(s3), segs=s3, coords=[v + 9.0 for v in c3])] + clear + place(30.0) + fill,
        [c('vgClearPath', P1, 3), c('vgAppendPathData', P1, len(s2), segs=s2, coords=c2)] + clear + place(30.0) + fill,
        clear + place(29.0) + fill,
        [c('vgAppendPathData', P2, len(s3), segs=s3, coords=c3), c('vgAppendPath', P1, P2)] + clear + place(29.0) + fill,
        place(3.0) + [c('vgTransformPath', P1, P2)] + clear + place(20.0) + fill,
        [c('vgClearPath', P1, 3)] + clear + place(20.0) + fill,          # empty: reported, nothing drawn
        [c('vgAppendPathData', P1, len(s3), segs=s3, coords=c3)] + clear + place(20.0) + fill])
    check('an empty path is reported by both', f.skipped.get('vgDrawPath of an empty or unknown path') == 1 and
          r.skipped == f.skipped, str(dict(f.skipped)))
    walk('a handle destroyed and given out again', [
        setup() + nz + clear + place(30.0) + fill,
        [c('vgDestroyPath', P1), c('vgCreatePath', 0, 3, ret=P1),
         c('vgAppendPathData', P1, len(s2), segs=s2, coords=c2)] + clear + place(30.0) + fill,
        [c('vgDestroyPath', P1)] + clear + place(30.0) + fill,
        [c('vgCreatePath', 0, 3, ret=P1), c('vgAppendPathData', P1, len(s3), segs=s3, coords=c3)] + clear + place(30.0) + both])

    # 4. both fill rules (a star that crosses itself, squares inside each other), stroke, fill + stroke
    star = [c('vgClearPath', P1, 3), c('vgAppendPathData', P1, 12, segs=bytes([2, 4, 4, 4, 4, 0]) + SQUARE + SQUARE,
              coords=[20.5, 10, 80.25, 95, 5, 40.125, 130, 42.5, 15, 99.75] + square(40, 20, 110, 90) + square(60, 35, 90, 70))]
    ident = [c('vgSeti', 0x1100, 0x1400), c('vgLoadIdentity')]
    steps = [setup() + star + ident]
    for rule in (eo, nz):
        for sc in ([], scis(30, 20, 70, 60)):
            steps.append(clear + rule + sc + fill + noscis)
    walk('even-odd and non-zero', steps, lit=4)
    steps = [setup() + nz]
    for width, cap, join in ((3.0, 0x1700, 0x1800), (7.5, 0x1701, 0x1801), (1.0, 0x1702, 0x1802)):
        steps.append([c('vgSetf', 0x1110, fw(width)), c('vgSeti', 0x1111, cap), c('vgSeti', 0x1112, join)])
        for sc in ([], scis(50, 76, 60, 12)):
            steps += [clear + sc + place(30.0) + stroke + noscis, clear + sc + place(11.0) + both + noscis]
    walk('stroked, and filled + stroked', steps, lit=12)

    # 5. a gradient needs every pixel's own place, also inside a scissor box
    grad = [c('vgSetPaint', GRAD, 3)]
    walk('gradient paint', [setup() + nz + grad] + [clear + sc + place(tx) + both + noscis
                                                    for sc in ([], scis(50, 76, 60, 12)) for tx in (30.0, 29.0, 12.4)], lit=6)

    # 6. images: turned over, hanging off the surface, cut by the scissor, and one that lands between pixels
    rnd = random.Random(5)
    raw = struct.pack('<%dI' % (48 * 24), *[rnd.getrandbits(32) for _ in range(48 * 24)])
    steps = [setup() + [c('vgCreateImageStandardDataDMP', fmt, 40, 20, len(raw), 0x1000, ret=0x2C000000 + fmt, pixels=raw)
                        for fmt in (0, 1, 2)] + clear + [c('vgSeti', 0x1100, 0x1401)]]
    for k, (sy, tx, ty) in enumerate(((-1.0, 10.0, 60.0), (1.0, 100.0, 30.0), (-1.0, -15.0, 10.0), (-1.0, 140.0, 125.0),
                                      (1.0, 30.5, 40.5), (-1.0, 60.0, 70.5), (1.0, 500.0, 40.0))):
        sc = scis(20, 30, 100, 50, 130, 0, 20, 100) if k % 2 else []
        steps.append(sc + [c('vgLoadMatrix', matrix=[1.0, 0.0, 0.0, 0.0, sy, 0.0, tx, ty, 1.0]),
                           c('vgDrawImage', 0x2C000000 + k % 3)] + noscis)
    f, r = walk('images', steps, lit=6)

    # 7. save(): a real PNG with the reference's pixels; the second and third time only the
    # part painted since is composed again
    def png_pixels(rr, **kw):
        buf = io.BytesIO()
        buf.name = 'screen.png'
        rr.save(buf, **kw)
        data = buf.getvalue()
        return data[:8] == b'\x89PNG\r\n\x1a\n', np.asarray(Image.open(io.BytesIO(data)).convert('RGB'))

    def by_hand(rr, crop, bg):
        a = rr.img[:, :, 3:4]
        rgb = rr.img[:, :, :3] * a + np.array(bg, dtype=np.float32)[None, None, :] / 255.0 * (1 - a)
        x, y, w, h = crop
        return (np.clip(rgb, 0, 1) * 255 + 0.5).astype(np.uint8)[y:y + h, x:x + w]

    why, seen = [], set()
    bench = ((0, 0, 120, 80), (48, 48, 48))                   # one box, one background, as the bench asks
    more = [scis(40, 76, 30, 12) + place(25.0) + [c('vgSeti', 0x1100, 0x1400)] + fill + noscis,
            [c('vgSetfv', 0x1121, 4, values=[0.9, 0.1, 0.1, 0.3]), c('vgClear', 100, 60, 30, 20)],   # over the box's edge
            [c('vgClear', 130, 5, 20, 20)],                                                          # outside the box
            [c('vgSeti', 0x1100, 0x1401), c('vgLoadMatrix', matrix=[1.0, 0.0, 0.0, 0.0, -1.0, 0.0, 5.0, 110.0, 1.0]),
             c('vgDrawImage', 0x2C000001)],
            [], clear + place(30.0) + [c('vgSeti', 0x1100, 0x1400)] + both, place(31.0) + fill]
    for k, calls in enumerate(more):
        for rec in calls:
            f.call(rec)
            r.call(rec)
        # the last round asks for other boxes and backgrounds too, and then for the first again
        for crop, bg in (bench,) if k < len(more) - 1 else (
                bench, ((8, 4, 100, 90), (48, 48, 48)), ((0, 0, 120, 80), (200, 0, 30)), (None, (0, 0, 0)),
                ((100, 60, 120, 120), (9, 9, 9)), bench):
            okf, pf = png_pixels(f, crop=crop, bg=bg)
            okr, pr = png_pixels(r, crop=crop, bg=bg)
            seen.add(pf.tobytes())
            if not (okf and okr and pf.shape == pr.shape and pf.tobytes() == pr.tobytes()):
                why.append('round %d crop %s bg %s: quick and reference differ' % (k, crop, bg))
            elif crop and crop[0] + crop[2] <= W and pf.tobytes() != by_hand(r, crop, bg).tobytes():
                why.append('round %d crop %s: not the composed picture' % (k, crop))
    check('save(): a PNG with the same pixels as the reference', not why and not differ(f, r) and len(seen) >= 9,
          '; '.join(why[:3]) or '(%d different pictures)' % len(seen))

    # 8. a painter saved and loaded again (the bench does that) goes on the same way; so does
    # one from a state saved before 2026-11-20, which has none of the new fields
    blob = pickle.dumps(f)
    f2 = pickle.loads(blob)
    old = vgrender.Renderer.__new__(vgrender.Renderer)
    old.__setstate__({k: v for k, v in pickle.loads(blob).__dict__.items() if k not in ('fast',) + vgrender.Renderer._CACHES})
    check('a loaded painter keeps nothing it should not', f2._flat == {} and f2._rgb is None and old.fast is True and
          b'_flat' not in blob and b'_rgb' not in blob)
    for name, ff in (('a painter saved and loaded', f2), ('a painter from an older saved state', old)):
        rr = pickle.loads(pickle.dumps(r))
        rr.fast = False
        walk(name, [[c('vgSeti', 0x1100, 0x1400)] + clear + place(30.0) + fill, clear + place(28.0) + both], ff, rr)

    # 9. the array rasteriser against the reference, 300 random sets of polygons: corners on
    # sample rows, on whole pixels, left of 0 and right of the surface, level sides, crossings
    rnd, why = random.Random(20261120), []
    for case in range(300):
        w, h = rnd.choice(((24, 18), (9, 30), (40, 7), (1, 5)))

        def coord(size):
            kind = rnd.random()
            if kind < 0.3:
                return rnd.uniform(-6.0, size + 6.0)
            if kind < 0.5:
                return float(rnd.randint(-3, size + 3))
            if kind < 0.8:
                return (rnd.randint(-8, 4 * size + 8) + 0.5) / 4.0          # exactly on a sample row
            return rnd.randint(-8, 8 * size + 8) / 8.0
        polys = []
        for _ in range(rnd.randint(1, 4)):
            pts = [(np.float64(coord(w)), np.float64(coord(h))) for _ in range(rnd.randint(3, 8))]
            if rnd.random() < 0.3:
                pts.insert(rnd.randrange(len(pts)), pts[rnd.randrange(len(pts))])
            polys.append(pts)
        nonzero = rnd.random() < 0.5
        r0, r1 = (0, h) if rnd.random() < 0.5 else sorted((rnd.randint(0, h), rnd.randint(0, h)))
        want = vgrender.coverage(polys, w, h, nonzero)
        x, y, nxt, _first, _count = vgrender.poly_arrays(polys)
        got = vgrender.coverage_rows(x, y, x[nxt], y[nxt], w, h, nonzero, r0, r1)
        have = np.zeros((h, w), dtype=np.float32)
        if got is not None:
            blk, row, col = got
            if row < r0 or row + blk.shape[0] > r1 or col < 0 or col + blk.shape[1] > w:
                why.append('case %d: block outside the rows asked for' % case)
                continue
            have[row:row + blk.shape[0], col:col + blk.shape[1]] = blk
        if have[r0:r1].tobytes() != want[r0:r1].tobytes():
            why.append('case %d (%dx%d, %s, rows %d-%d): %d pixels differ' % (
                case, w, h, 'non-zero' if nonzero else 'even-odd', r0, r1, int((have[r0:r1] != want[r0:r1]).sum())))
    check('coverage_rows() = coverage() on 300 random polygon sets', not why, '; '.join(why[:3]))

    # 12. ADDED 2026-11-21 (the painter's speed on moving frames): the stroke loop in C
    # (ccore/vgcover.c, stroke_cover_c) against the Python loop (stroke_cover_py), on 250
    # random strokes: open and closed lines of 2-9 corners, widths 0.3-9, every cap and
    # join, under matrices that move by parts of a pixel, scale, turn and push part of the
    # stroke off the surface. The whole coverage array and the box must be the same.
    lib = vgrender.cover_lib()
    if lib is None:
        check('C stroke coverage = Python loop', os.environ.get('GX8_VGCOVER') == 'off',
              'the C library is not there (no clang?): the painter paints strokes in Python')
    else:
        rnd, why = random.Random(20261121), []
        rr = vgrender.Renderer(96, 72)
        for case in range(250):
            subs = []
            for _ in range(rnd.randint(1, 3)):
                pts = [(rnd.uniform(-10, 100), rnd.uniform(-10, 80)) for _ in range(rnd.randint(2, 9))]
                if rnd.random() < 0.2:
                    pts.append(pts[rnd.randrange(len(pts))])            # a corner twice
                subs.append((pts, rnd.random() < 0.4))
            pieces = vgrender.stroke_pieces(subs, rnd.choice([0.3, 1.0, 1.5, 2.0, 3.7, 9.0]),
                                            rnd.choice([0x1700, 0x1701, 0x1702]), rnd.choice([0x1800, 0x1801, 0x1802]),
                                            rnd.choice([1.0, 4.0, 10.0]))
            ang, sc = rnd.uniform(-0.5, 0.5) if rnd.random() < 0.5 else 0.0, rnd.choice([1.0, 1.0, 0.5, 1.7])
            rr.mat[vgrender.PATH] = np.array([[sc * math.cos(ang), -sc * math.sin(ang), rnd.uniform(-20, 20)],
                                              [sc * math.sin(ang), sc * math.cos(ang), rnd.uniform(-20, 20)],
                                              [0.0, 0.0, 1.0]])
            want = np.zeros((rr.h, rr.w), dtype=np.float32)
            got = np.zeros((rr.h, rr.w), dtype=np.float32)
            box_w = vgrender.stroke_cover_py(pieces, rr.to_surface, want)
            box_g = vgrender.stroke_cover_c(lib, pieces, rr.to_surface_xy, got) if pieces else None
            if box_g is False:
                why.append('case %d: the C side would not take it' % case)
            elif box_g != box_w:
                why.append('case %d: box %r, reference %r' % (case, box_g, box_w))
            elif got.tobytes() != want.tobytes():
                why.append('case %d (%d pieces): %d pixels differ, largest step %.3g' % (
                    case, len(pieces), int((got != want).sum()), float(np.abs(got - want).max())))
        lit = int((want > 0).sum())
        check('C stroke coverage = Python loop on 250 random strokes', not why,
              '; '.join(why[:3]) or 'the last one lit %d pixels' % lit)

    # 11. ADDED 2026-11-21 (touch tabs): kept stroke coverages. The same stroke again and again,
    # moved by whole pixels and by parts of one, back to where it was, under scissor boxes,
    # with other widths, caps, joins and miter limits, after the path changed, and over a
    # handle destroyed and given out again: quick = reference after every step.
    s3, c3 = text_path(12, 3)
    stroke = [c('vgDrawPath', P1, 1)]
    wid = lambda v: [c('vgSetf', 0x1110, fw(v))]                # noqa: E731
    seti = lambda t, v: [c('vgSeti', t, v)]                    # noqa: E731
    sc = [c('vgSeti', 0x1131, 1), c('vgSetiv', 0x1106, 4, values=[40, 60, 80, 20])]
    nosc = [c('vgSeti', 0x1131, 0)]
    steps = [setup() + wid(3.0) + [c('vgClear', 0, 0, W, H)] + place(30.0) + stroke]
    for extra in ([], [], place(31.0), place(30.0), place(30.5), place(30.0), sc, nosc, wid(5.0), wid(3.0),
                  seti(0x1111, 0x1701), seti(0x1112, 0x1801), seti(0x1111, 0x1700) + seti(0x1112, 0x1800),
                  [c('vgSetf', 0x1113, fw(1.0))], [c('vgSetf', 0x1113, fw(4.0))],
                  [c('vgAppendPathData', P1, len(s3), segs=s3, coords=[v + 9.0 for v in c3])],
                  [c('vgDestroyPath', P1), c('vgCreatePath', 0, 3, ret=P1),
                   c('vgAppendPathData', P1, len(s3), segs=s3, coords=c3)], []):
        steps.append(extra + [c('vgClear', 0, 0, W, H)] + stroke)
    f, _r = walk('kept strokes: same, moved, back, other settings, changed path', steps, lit=10)
    check('kept strokes: the quick painter kept some', len(f._strokes) >= 5, '%d kept' % len(f._strokes))

    # 10. ADDED 2026-11-21 (review, claim 8): a polygon whose corners all lie right of the
    # scissor box, the nearest one a rounding step from its edge. A crossing of its side
    # comes out inside the box; the quick way used to drop the polygon by its corners.
    tri = [(100.00000000000006, 49.624999999999986), (39439.7053788498, 605.7568683960083),
           (39489.7579660935, 585.30441987719)]
    imgs = []
    for fast in (False, True):
        r = vgrender.Renderer(160, 120, fast)
        r.scissoring, r.rects = True, [0, 0, 100, 120]
        r.paths[1] = [('M', [tri[0]]), ('L', [tri[1]]), ('L', [tri[2]]), ('Z',)]
        r.changed(1)
        r.call({'name': 'vgDrawPath', 'args': [1, 2]})
        imgs.append(r.img)
    lit = int((imgs[0][:, :, 3] > 0).sum())
    check('quick = reference: a polygon a rounding step outside the scissor box',
          imgs[0].tobytes() == imgs[1].tobytes() and lit >= 1,
          '%d pixels differ, %d lit in the reference' % (int((imgs[0] != imgs[1]).sum()), lit))


def main():
    if '--wrong' in sys.argv:                # the quick painter no longer notices a changed path
        vgrender.Renderer.path_token = lambda self, handle: None
        print('--wrong: flattened paths are kept for ever; the checks of part 3 must fail')
    if '--wrong-cover' in sys.argv:          # the C stroke coverage weighs a sample row wrongly
        vgrender.COVER_WRONG = 1
        print('--wrong-cover: the C stroke coverage is wrong on purpose; the stroke checks must fail')
    if '--wrong-stroke' in sys.argv:         # a kept stroke is found again wherever it is drawn
        orig = vgrender.Renderer.stroke_key
        vgrender.Renderer.stroke_key = lambda self, h: None if orig(self, h) is None else orig(self, h)[:2]
        print('--wrong-stroke: kept strokes forget the matrix and the settings; check 11 must fail')
    bad = vgnames.check()
    check('name table matches the image', not bad, '; '.join(bad))
    check('98 names, all different', len(vgnames.NAMES) == 98 and len(vgnames.BY_NAME) == 98)

    # filled square, y axis up: user (10,10)-(20,20) on a 40x30 surface -> rows 10..19
    r = vgrender.render(base() + [
        c('vgAppendPathData', 0x10000000, 5, segs=SQUARE, coords=square(10, 10, 20, 20)),
        c('vgDrawPath', 0x10000000, 2)], 40, 30)
    check('fill: inside is red', px(r, 15, 15) == [1, 0, 0, 1], str(px(r, 15, 15)))
    check('fill: outside untouched', px(r, 25, 15) == [0, 0, 0, 0] and px(r, 15, 5) == [0, 0, 0, 0])
    check('fill: 100 pixels', abs(float(r.img[:, :, 3].sum()) - 100.0) < 0.01, '%.2f' % r.img[:, :, 3].sum())

    # y is up: a square at user y 0..5 must be at the BOTTOM rows of the picture
    r = vgrender.render(base() + [
        c('vgAppendPathData', 0x10000000, 5, segs=SQUARE, coords=square(0, 0, 5, 5)),
        c('vgDrawPath', 0x10000000, 2)], 40, 30)
    check('y axis points up', px(r, 2, 27)[3] == 1 and px(r, 2, 2)[3] == 0)

    # matrix: scale 2 then translate (1,1) -> user square 0..5 covers surface 2..12
    r = vgrender.render(base() + [
        c('vgSeti', 0x1100, 0x1400), c('vgLoadIdentity'), c('vgScale', fw(2.0), fw(2.0)),
        c('vgTranslate', fw(1.0), fw(1.0)),
        c('vgAppendPathData', 0x10000000, 5, segs=SQUARE, coords=square(0, 0, 5, 5)),
        c('vgDrawPath', 0x10000000, 2)], 40, 30)
    check('matrix: scale then translate', abs(float(r.img[:, :, 3].sum()) - 100.0) < 0.01 and
          px(r, 3, 30 - 3)[3] == 1 and px(r, 1, 30 - 3)[3] == 0, '%.2f' % r.img[:, :, 3].sum())

    # two nested squares drawn the same way round: even-odd has a hole, non-zero has none
    nested = [c('vgAppendPathData', 0x10000000, 10, segs=SQUARE + SQUARE,
                coords=square(5, 5, 25, 25) + square(10, 10, 20, 20))]
    r = vgrender.render(base() + nested + [c('vgSeti', 0x1101, 0x1900), c('vgDrawPath', 0x10000000, 2)], 40, 30)
    check('even-odd leaves the hole', px(r, 15, 15)[3] == 0 and px(r, 7, 15)[3] == 1)
    r = vgrender.render(base() + nested + [c('vgSeti', 0x1101, 0x1901), c('vgDrawPath', 0x10000000, 2)], 40, 30)
    check('non-zero fills the hole', px(r, 15, 15)[3] == 1)

    # scissor: only x 12..15, y(user) 12..15 survives
    r = vgrender.render(base() + [
        c('vgSeti', 0x1131, 1), c('vgSetiv', 0x1106, 4, values=[12, 12, 4, 4]),
        c('vgAppendPathData', 0x10000000, 5, segs=SQUARE, coords=square(10, 10, 20, 20)),
        c('vgDrawPath', 0x10000000, 2)], 40, 30)
    check('scissor cuts the fill', abs(float(r.img[:, :, 3].sum()) - 16.0) < 0.01, '%.2f' % r.img[:, :, 3].sum())

    # vgClear with a clear colour
    r = vgrender.render([c('vgSetfv', 0x1121, 4, values=[0.0, 1.0, 0.0, 0.5]), c('vgClear', 2, 3, 4, 5)], 40, 30)
    check('clear: colour and place', px(r, 3, 30 - 4) == [0, 1, 0, 0.5] and px(r, 7, 30 - 4)[3] == 0 and
          abs(float((r.img[:, :, 3] > 0).sum()) - 20) < 0.01)

    # stroke: horizontal line of width 4 from x 5 to 25 at y 15 -> 20 x 4 = 80 pixels (butt caps)
    r = vgrender.render(base() + [
        c('vgSetf', 0x1110, fw(4.0)), c('vgSeti', 0x1111, 0x1700),
        c('vgAppendPathData', 0x10000000, 2, segs=bytes([0x02, 0x04]), coords=[5, 15, 25, 15]),
        c('vgDrawPath', 0x10000000, 1)], 40, 30)
    check('stroke: width and length', abs(float(r.img[:, :, 3].sum()) - 80.0) < 0.01, '%.2f' % r.img[:, :, 3].sum())

    # stroke corner: L shape (5,5)->(25,5)->(25,25), width 4, miter join, both turn directions.
    # Outer corner pixel must be painted. Area by hand: two legs 20 x 4 = 160, minus the 2 x 2
    # they share, plus the 2 x 2 outer corner the miter adds = 160.
    for name, pts, corner in (('left turn', [5, 5, 25, 5, 25, 25], (26, 30 - 4)),
                              ('right turn', [5, 25, 25, 25, 25, 5], (26, 30 - 27))):
        r = vgrender.render(base() + [
            c('vgSetf', 0x1110, fw(4.0)), c('vgSeti', 0x1111, 0x1700), c('vgSeti', 0x1112, 0x1800),
            c('vgSetf', 0x1113, fw(4.0)),
            c('vgAppendPathData', 0x10000000, 3, segs=bytes([0x02, 0x04, 0x04]), coords=pts),
            c('vgDrawPath', 0x10000000, 1)], 40, 30)
        area = float(r.img[:, :, 3].sum())
        check('stroke corner, %s: outer corner filled' % name, px(r, *corner)[3] == 1, str(px(r, *corner)))
        check('stroke corner, %s: area 160' % name, abs(area - 160.0) < 0.05, '%.2f' % area)

    # linear gradient black -> white along x 10..20
    r = vgrender.render(base() + [
        c('vgSetParameteri', 0x50000000, 0x1A00, 0x1B01),
        c('vgSetParameterfv', 0x50000000, 0x1A04, 4, values=[10.0, 0.0, 20.0, 0.0]),
        c('vgSetParameterfv', 0x50000000, 0x1A03, 10, values=[0.0, 0, 0, 0, 1.0, 1.0, 1, 1, 1, 1.0]),
        c('vgAppendPathData', 0x10000000, 5, segs=SQUARE, coords=square(10, 10, 20, 20)),
        c('vgDrawPath', 0x10000000, 2)], 40, 30)
    check('gradient runs left to right', px(r, 10, 15)[0] == 0.05 and px(r, 19, 15)[0] == 0.95,
          '%s %s' % (px(r, 10, 15)[0], px(r, 19, 15)[0]))

    # relative and curved segments: quad from (0,0) via (10,20) to (20,0), closed -> area 400/3 * ... = 133.3
    r = vgrender.render(base() + [
        c('vgAppendPathData', 0x10000000, 3, segs=bytes([0x02, 0x0B, 0x00]), coords=[5, 5, 10, 20, 20, 0]),
        c('vgDrawPath', 0x10000000, 2)], 40, 30)
    area = float(r.img[:, :, 3].sum())
    check('relative quad: area', abs(area - 133.33) < 2.0, '%.2f' % area)

    # an unknown call must be reported, not silently dropped
    r = vgrender.render([c('vgConvolve', 0x30000000), c('vgDrawImage', 0x30000000)], 8, 8)
    check('unknown call is reported', r.skipped.get('vgConvolve') == 1 and
          r.skipped.get('vgDrawImage of an unknown image') == 1, str(dict(r.skipped)))

    # image: 2 wide, 2 high, row length 3 words (one spare), format 1 = sRGBA, red in the top byte.
    # Row 0 (the image's bottom row) = red, green; row 1 = blue, half-clear white.
    words = [0xFF0000FF, 0x00FF00FF, 0, 0x0000FFFF, 0xFFFFFF80, 0]
    raw = struct.pack('<6I', *words)
    img = c('vgCreateImageStandardDataDMP', 1, 2, 2, len(raw), 0x1000, ret=0x2C000000, pixels=raw)
    # matrix as the firmware uses it: y turned over, origin at user (10, 20): image row 0 on top
    r = vgrender.render([img, c('vgSeti', 0x1100, 0x1401),
                         c('vgLoadMatrix', matrix=[1.0, 0.0, 0.0, 0.0, -1.0, 0.0, 10.0, 20.0, 1.0]),
                         c('vgDrawImage', 0x2C000000)], 40, 30)
    check('image: row 0 on top when y is turned over', px3(r, 10, 10) == [1, 0, 0, 1] and
          px3(r, 11, 10) == [0, 1, 0, 1] and px3(r, 10, 11) == [0, 0, 1, 1], '%s %s %s' % (
              px3(r, 10, 10), px3(r, 11, 10), px3(r, 10, 11)))
    check('image: alpha kept, spare word not drawn', px3(r, 11, 11)[3] == 0.502 and px3(r, 12, 10)[3] == 0,
          str(px3(r, 11, 11)))
    r = vgrender.render([img, c('vgSeti', 0x1100, 0x1401), c('vgLoadIdentity'), c('vgTranslate', fw(10.0), fw(20.0)),
                         c('vgDrawImage', 0x2C000000)], 40, 30)
    check('image: row 0 at the bottom without the turn', px3(r, 10, 30 - 21) == [1, 0, 0, 1] and
          px3(r, 10, 30 - 22) == [0, 0, 1, 1], '%s %s' % (px3(r, 10, 9), px3(r, 10, 8)))

    # image with spare rows as the firmware hands them over (2026-11-20): 20 wide, 3 high comes
    # as rows of 32 words and 8 rows. Row 0 = red, row 2 = blue; the spare rows are white and
    # must not be drawn. Before the fix such an image was skipped (the menu's tab icons).
    rows = [[0xFF0000FF] * 32, [0x00FF00FF] * 32, [0x0000FFFF] * 32] + [[0xFFFFFFFF] * 32] * 5
    raw = struct.pack('<256I', *[w for row in rows for w in row])
    img = c('vgCreateImageStandardDataDMP', 1, 20, 3, len(raw), 0x1000, ret=0x2C000001, pixels=raw)
    r = vgrender.render([img, c('vgSeti', 0x1100, 0x1401),
                         c('vgLoadMatrix', matrix=[1.0, 0.0, 0.0, 0.0, -1.0, 0.0, 5.0, 20.0, 1.0]),
                         c('vgDrawImage', 0x2C000001)], 40, 30)
    check('image with spare rows: drawn, 20 x 3 only', px3(r, 5, 10) == [1, 0, 0, 1] and
          px3(r, 24, 12) == [0, 0, 1, 1] and px3(r, 25, 12)[3] == 0 and px3(r, 5, 13)[3] == 0 and
          not r.skipped, '%s %s %s %s' % (px3(r, 5, 10), px3(r, 24, 12), px3(r, 5, 13), dict(r.skipped)))

    quick_against_reference()

    print('RESULT: %s' % ('PASS' if not BAD else 'FAIL: ' + ', '.join(BAD)))
    return 1 if BAD else 0


if __name__ == '__main__':
    sys.exit(main())
