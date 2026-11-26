"""Paint the OpenVG call log (vglog.py) with a small software renderer.

Follows the OpenVG 1.1 rules for the calls the firmware was seen to make: matrices, paths
(move / line / h-line / v-line / quad / cubic, absolute and relative), fill (even-odd, non-zero),
stroke (width, butt/round/square caps, miter/round/bevel joins), colour and linear-gradient
paint, vgClear, scissor rectangles, source-over blending. Anything else in the log is counted
and reported as "not painted" - the picture is only as complete as that list is empty.

This is our reading of the standard, not the DMP engine: edge quality and rounding will differ
from the camera [INF]. Vendor settings (0xC070, 0xC120-0xC125) are ignored.

Two ways to the same picture (2026-11-20): Renderer.fast = True paints fills, vgClear, images
and save() with array arithmetic on the part of the surface that is touched; fast = False is
the reference, the code as it was. Both must give the same img, bit for bit
(test_vg_render.py). Strokes are rasterised by the reference in both.

Offline. Run:  python -P tools/emu/vgrender.py <log.pkl> <out.png> [--size WxH] [--crop x,y,w,h]
                                               [--upto N] [--bg rrggbb]
"""
import collections
import ctypes
import hashlib
import math
import os
import pickle
import shutil
import struct
import subprocess
import sys

import numpy as np
from PIL import Image

SS = 4                                   # sample rows per pixel
PATH, IMAGE, FILLP, STROKEP, GLYPH = 0x1400, 0x1401, 0x1402, 0x1403, 0x1404
NCOORD = {0: 0, 1: 2, 2: 2, 3: 1, 4: 1, 5: 4, 6: 6, 7: 2, 8: 4}


def f32(w):
    return struct.unpack('<f', struct.pack('<I', w & 0xFFFFFFFF))[0]


def ident():
    return np.eye(3)


def vgmat(v):
    """OpenVG order {sx, shy, w0, shx, sy, w1, tx, ty, w2} -> 3x3."""
    return np.array([[v[0], v[3], v[6]], [v[1], v[4], v[7]], [v[2], v[5], v[8]]], dtype=float)


def apply(m, pts):
    return [(m[0, 0] * x + m[0, 1] * y + m[0, 2], m[1, 0] * x + m[1, 1] * y + m[1, 2]) for x, y in pts]


def to_abs(segs, coords):
    """Segment bytes + coordinates -> absolute commands ('M'|'L'|'Q'|'C', points) / ('Z',)."""
    out, i = [], 0
    sx = sy = ox = oy = px = py = 0.0     # start of subpath, current point, last control point
    for c in segs:
        rel, cmd = c & 1, (c & 0x1E) >> 1
        n = NCOORD.get(cmd)
        if n is None:
            raise ValueError('path command %#x not handled' % c)
        v = coords[i:i + n]
        i += n
        if cmd == 0:
            out.append(('Z',))
            ox, oy = sx, sy
            px, py = ox, oy
            continue
        bx, by = (ox, oy) if rel else (0.0, 0.0)
        if cmd == 1:
            ox, oy = bx + v[0], by + v[1]
            sx, sy = ox, oy
            px, py = ox, oy
            out.append(('M', [(ox, oy)]))
        elif cmd in (2, 3, 4):
            if cmd == 2:
                x, y = bx + v[0], by + v[1]
            elif cmd == 3:
                x, y = bx + v[0], oy
            else:
                x, y = ox, by + v[0]
            ox, oy = x, y
            px, py = ox, oy
            out.append(('L', [(x, y)]))
        elif cmd == 5:
            p1 = (bx + v[0], by + v[1])
            p2 = (bx + v[2], by + v[3])
            out.append(('Q', [p1, p2]))
            px, py = p1
            ox, oy = p2
        elif cmd == 6:
            p1, p2, p3 = (bx + v[0], by + v[1]), (bx + v[2], by + v[3]), (bx + v[4], by + v[5])
            out.append(('C', [p1, p2, p3]))
            px, py = p2
            ox, oy = p3
        elif cmd == 7:
            p1 = (2 * ox - px, 2 * oy - py)
            p2 = (bx + v[0], by + v[1])
            out.append(('Q', [p1, p2]))
            px, py = p1
            ox, oy = p2
        elif cmd == 8:
            p1 = (2 * ox - px, 2 * oy - py)
            p2, p3 = (bx + v[0], by + v[1]), (bx + v[2], by + v[3])
            out.append(('C', [p1, p2, p3]))
            px, py = p2
            ox, oy = p3
    return out


def flatten(cmds, steps=12):
    """Absolute commands -> list of (points, closed) polylines."""
    subs, cur, closed = [], [], False
    start = None
    for c in cmds:
        if c[0] == 'M':
            if len(cur) > 1:
                subs.append((cur, False))
            cur = [c[1][0]]
            start = c[1][0]
        elif c[0] == 'Z':
            if len(cur) > 1:
                subs.append((cur, True))
            cur = [start] if start is not None else []
        else:
            if not cur:
                cur = [(0.0, 0.0)]
                start = cur[0]
            p0 = cur[-1]
            if c[0] == 'L':
                cur.append(c[1][0])
            elif c[0] == 'Q':
                p1, p2 = c[1]
                for k in range(1, steps + 1):
                    t = k / steps
                    a, b, d = (1 - t) ** 2, 2 * t * (1 - t), t * t
                    cur.append((a * p0[0] + b * p1[0] + d * p2[0], a * p0[1] + b * p1[1] + d * p2[1]))
            else:
                p1, p2, p3 = c[1]
                for k in range(1, steps + 1):
                    t = k / steps
                    a, b, d, e = (1 - t) ** 3, 3 * t * (1 - t) ** 2, 3 * t * t * (1 - t), t ** 3
                    cur.append((a * p0[0] + b * p1[0] + d * p2[0] + e * p3[0],
                                a * p0[1] + b * p1[1] + d * p2[1] + e * p3[1]))
    if len(cur) > 1:
        subs.append((cur, False))
    return subs


def coverage(polys, w, h, nonzero):
    """Polygons (surface pixels, y down) -> float coverage array h x w."""
    cov = np.zeros((h, w + 1), dtype=np.float32)
    edges = []
    for pts in polys:
        n = len(pts)
        for i in range(n):
            (x0, y0), (x1, y1) = pts[i], pts[(i + 1) % n]
            if y0 == y1:
                continue
            d = 1
            if y0 > y1:
                x0, y0, x1, y1, d = x1, y1, x0, y0, -1
            edges.append((y0, y1, x0, (x1 - x0) / (y1 - y0), d))
    if not edges:
        return cov[:, :w]
    ymin = max(0, int(math.floor(min(e[0] for e in edges))))
    ymax = min(h, int(math.ceil(max(e[1] for e in edges))))
    wgt = 1.0 / SS
    # SPEED 2026-11-20: each sample row looks only at the edges that can cross it (they are
    # filed under the first row they may touch), not at every edge of the shape. The test
    # `e[0] <= y < e[1]` is still made for each of them, so the result is the same.
    first = ymin * SS
    starts = {}
    for e in edges:
        r0 = max(first, int(e[0] * SS) - 1)
        starts.setdefault(r0, []).append(e)
    active = []
    for row in range(first, ymax * SS):
        y = (row + 0.5) / SS
        new = starts.get(row)
        if new or (row & 15) == 0:
            active = [e for e in active if e[1] > y]
            if new:
                active += new
        xs = [(e[2] + (y - e[0]) * e[3], e[4]) for e in active if e[0] <= y < e[1]]
        if len(xs) < 2:
            continue
        xs.sort()
        wind, line = 0, cov[row // SS]
        for k in range(len(xs) - 1):
            wind += xs[k][1]
            inside = (wind != 0) if nonzero else (k % 2 == 0)
            if not inside:
                continue
            a, b = max(0.0, xs[k][0]), min(float(w), xs[k + 1][0])
            if b <= a:
                continue
            ia, ib = int(a), int(b)
            if ia == ib:
                line[ia] += (b - a) * wgt
            else:
                line[ia] += (ia + 1 - a) * wgt
                if ib > ia + 1:
                    line[ia + 1:ib] += wgt
                line[ib] += (b - ib) * wgt
    return np.clip(cov[:, :w], 0.0, 1.0)


def poly_arrays(polys):
    """Polygons (lists of points) -> (x, y, index of the corner after each corner, index of
    each polygon's first corner, corners per polygon), as arrays for coverage_rows()."""
    xs, ys, nxt, first, count = [], [], [], [], []
    for pts in polys:
        n, base = len(pts), len(xs)
        if not n:
            continue
        xs += [p[0] for p in pts]
        ys += [p[1] for p in pts]
        nxt += list(range(base + 1, base + n)) + [base]
        first.append(base)
        count.append(n)
    return (np.array(xs, dtype=np.float64), np.array(ys, dtype=np.float64), np.array(nxt, dtype=np.int64),
            np.array(first, dtype=np.int64), np.array(count, dtype=np.int64))


def coverage_rows(x0, y0, x1, y1, w, h, nonzero, r0=0, r1=None):
    """coverage() once more, in array arithmetic, for the pixel rows r0 .. r1-1 only.

    x0, y0 -> x1, y1 are the sides of all polygons (surface pixels, float64 arrays). Returns
    (block, row, column): a float32 block of coverage and the pixel its top left corner lies
    on, or None when nothing is covered in those rows. Outside the block the coverage is 0.

    SPEED 2026-11-20: the menu's scrolling description is one path of 139 outlines that the
    firmware draws again at a new place 20 times a pretend second; coverage() took 48 ms of
    Python for it, this takes 2.5. coverage() stays as it is: it is the reference, and
    this function has to give its numbers bit for bit (test_vg_render.py holds the two
    against each other). What that takes:
      - the same float64 sums in the same order for every crossing: x0 + (y - y0) * slope;
      - per pixel the same additions in the same order (sample rows downwards, spans from
        the left; a span gives its first pixel, the pixels between, its last pixel). An
        edge pixel is added as float64 and stored as float32, as `line[ia] += ...` does
        with the np.float64 corner points Renderer.to_surface() hands the reference (with
        plain Python floats it would add in float32: not the same sums); the pixels
        between get 0.25 as float32. So nothing is summed up first and added later.
    It is NOT allowed to rasterise in a window moved sideways, or to reuse a block at another
    place: x0 + (y - y0) * slope rounds differently at another x (measured on the scrolling
    text: 21 of 179 pictures had a float32 value one step off against a moved copy).
    """
    r1 = h if r1 is None else r1
    keep = y0 != y1
    if not keep.any():
        return None
    x0, y0, x1, y1 = x0[keep], y0[keep], x1[keep], y1[keep]
    down = y0 > y1
    ex, ey0 = np.where(down, x1, x0), np.where(down, y1, y0)
    ex1, ey1 = np.where(down, x0, x1), np.where(down, y0, y1)
    ed = np.where(down, -1, 1)
    slope = (ex1 - ex) / (ey1 - ey0)
    lo = max(r0, 0, int(math.floor(ey0.min())))
    hi = min(r1, h, int(math.ceil(ey1.max())))
    if hi <= lo:
        return None
    first, last = lo * SS, hi * SS
    # every side with the sample rows it may cross (one row to spare at both ends); the
    # reference's own test, e[0] <= y < e[1], then picks the rows
    ra = np.clip(np.floor(ey0 * SS) - 1, first, last).astype(np.int64)
    rb = np.clip(np.ceil(ey1 * SS) + 1, first, last).astype(np.int64)
    cnt = rb - ra
    tot = int(cnt.sum())
    if not tot:
        return None
    e = np.repeat(np.arange(len(cnt)), cnt)
    row = ra[e] + (np.arange(tot) - (np.cumsum(cnt) - cnt)[e])
    y = (row + 0.5) / SS
    ok = (ey0[e] <= y) & (y < ey1[e])
    e, row, y = e[ok], row[ok], y[ok]
    if len(e) < 2:
        return None
    x = ex[e] + (y - ey0[e]) * slope[e]
    if not np.isfinite(x).all():
        raise ArithmeticError('a crossing is not a finite number')    # the caller takes the reference
    d = ed[e]
    order = np.lexsort((d, x, row))                  # as the reference sorts (x, d) in a row
    row, x, d = row[order], x[order], d[order]
    n = len(row)
    pair = row[:-1] == row[1:]                       # this crossing and the next: one sample row
    start = np.empty(n, dtype=bool)
    start[0] = True
    start[1:] = ~pair
    head = np.maximum.accumulate(np.where(start, np.arange(n), 0))     # first crossing of the row
    if nonzero:
        cs = np.cumsum(d)
        inside = (cs - (cs[head] - d[head]))[:-1] != 0
    else:
        inside = ((np.arange(n) - head)[:-1] & 1) == 0
    sel = pair & inside
    a = np.maximum(0.0, x[:-1][sel])
    b = np.minimum(float(w), x[1:][sel])
    srow = row[:-1][sel]
    ok = b > a
    a, b, srow = a[ok], b[ok], srow[ok]
    if not len(a):
        return None
    wgt = 1.0 / SS
    ia, ib = a.astype(np.int64), b.astype(np.int64)
    one = ia == ib
    c0, ncol = int(ia.min()), int(ib.max()) - int(ia.min()) + 1
    cov = np.zeros((hi - lo, ncol), dtype=np.float32)
    flat = cov.reshape(-1)
    prow = srow // SS - lo
    sub = srow % SS
    # the edge pixels of every span, in the reference's order: first pixel, then last pixel
    col = np.stack([ia, ib], axis=1).reshape(-1)
    val = np.stack([np.where(one, (b - a) * wgt, (ia + 1 - a) * wgt), (b - ib) * wgt], axis=1).reshape(-1)
    use = np.stack([np.ones(len(a), dtype=bool), ~one], axis=1).reshape(-1)
    prow2, sub2, srow2 = np.repeat(prow, 2)[use], np.repeat(sub, 2)[use], np.repeat(srow, 2)[use]
    col, val = col[use], val[use]
    f = prow2 * ncol + (col - c0)
    # a pixel can get several of these in one sample row (a span ends in it, the next one
    # begins in it): they stand next to each other here, and `turn` counts them
    m = len(f)
    again = np.zeros(m, dtype=bool)
    again[1:] = (f[1:] == f[:-1]) & (srow2[1:] == srow2[:-1])
    turn = np.arange(m) - np.maximum.accumulate(np.where(again, 0, np.arange(m)))
    wide = ib > ia + 1
    for j in range(SS):
        mj = sub2 == j
        fj, vj, tj = f[mj], val[mj], turn[mj]
        t = 0
        while len(fj):
            now = tj == t
            i = fj[now]
            flat[i] = flat[i] + vj[now]              # float32 + float64, stored as float32
            fj, vj, tj = fj[~now], vj[~now], tj[~now]
            t += 1
        wj = wide & (sub == j)
        if wj.any():                                 # the pixels between: +0.25, or +0 elsewhere
            step = np.zeros((hi - lo, ncol), dtype=np.int8)
            step[prow[wj], ia[wj] + 1 - c0] = 1
            step[prow[wj], ib[wj] - c0] -= 1
            cov += np.cumsum(step, axis=1, dtype=np.int8) * np.float32(wgt)
    np.clip(cov, 0.0, 1.0, out=cov)
    if c0 + ncol > w:                                # the reference's spare column w
        cov = cov[:, :w - c0]
        if not cov.shape[1]:
            return None
    return cov, lo, c0


COVER_SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'ccore', 'vgcover.c')
COVER_FLAGS = ['-O2', '-Wall', '-shared', '-ffp-contract=off']
COVER_WRONG = 0                          # test_vg_render.py --wrong-cover: the C coverage weighs a sample row wrongly
_cover = [None, False]                   # the loaded library, "tried already"


def cover_lib():
    """ccore/vgcover.c as a loaded library, or None when it cannot be built or loaded here
    (the painter then takes the Python way, which gives the same picture). Built with clang
    into ccore/build/ under a name made from the source's hash, as gx8ccore.py does it."""
    if _cover[1]:
        return _cover[0]
    _cover[1] = True
    try:
        if os.name != 'nt' or ctypes.sizeof(ctypes.c_void_p) != 8 or os.environ.get('GX8_VGCOVER') == 'off':
            return None
        h = hashlib.sha256(' '.join(COVER_FLAGS).encode())
        h.update(open(COVER_SRC, 'rb').read().replace(b'\r\n', b'\n'))
        build = os.path.join(os.path.dirname(COVER_SRC), 'build')
        dll = os.path.join(build, 'vgcover_%s.dll' % h.hexdigest()[:16])
        if not os.path.exists(dll):
            clang = next((c for c in (os.environ.get('GX8_CLANG'), r'C:\Program Files\LLVM\bin\clang.exe',
                                      shutil.which('clang')) if c and os.path.exists(c)), None)
            if not clang:
                return None
            os.makedirs(build, exist_ok=True)
            tmp = os.path.join(build, 'tmp%d_%s' % (os.getpid(), os.path.basename(dll)))
            r = subprocess.run([clang] + COVER_FLAGS + ['-o', tmp, COVER_SRC], capture_output=True, text=True)
            if r.returncode or not os.path.exists(tmp):
                print('vgrender: vgcover.c did not build, painting strokes in Python: %s' % (r.stdout + r.stderr).strip()[-300:],
                      flush=True)
                return None
            try:
                os.replace(tmp, dll)
            except OSError:                  # another process built it meanwhile
                if not os.path.exists(dll):
                    return None
            for junk in (tmp, tmp[:-4] + '.lib', tmp[:-4] + '.exp'):
                try:
                    os.remove(junk)
                except OSError:
                    pass
        lib = ctypes.CDLL(dll)
        lib.vg_stroke_cover.restype = ctypes.c_int
        lib.vg_stroke_cover.argtypes = (ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p,
                                        ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int)
        if lib.vg_version() != 2:
            return None
        lib.vg_compose.restype = None
        lib.vg_compose.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_void_p,
                                   ctypes.c_void_p, ctypes.c_int)
        _cover[0] = lib
    except (OSError, AttributeError):
        _cover[0] = None
    return _cover[0]


def stroke_cover_py(pieces, to_surface, cov):
    """The stroke loop of vgDrawPath, the reference: every piece (user space) is put on
    the surface, rasterised by coverage() inside its own bounding box and joined into cov by
    maximum. Returns the box (y0, y1, x0, x1) that holds every piece's box, or None."""
    h, w = cov.shape
    box = None
    for piece in pieces:
        q = to_surface(piece)
        xs, ys = [pt[0] for pt in q], [pt[1] for pt in q]
        x0, x1 = max(0, int(math.floor(min(xs)))), min(w, int(math.ceil(max(xs))) + 1)
        y0, y1 = max(0, int(math.floor(min(ys)))), min(h, int(math.ceil(max(ys))) + 1)
        if x1 <= x0 or y1 <= y0:
            continue
        part = coverage([[(x - x0, y - y0) for x, y in q]], x1 - x0, y1 - y0, True)
        np.maximum(cov[y0:y1, x0:x1], part, out=cov[y0:y1, x0:x1])
        box = (y0, y1, x0, x1) if box is None else (
            min(box[0], y0), max(box[1], y1), min(box[2], x0), max(box[3], x1))
    return box


def piece_arrays(pieces):
    """Stroke pieces as arrays for stroke_cover_c: (corners per piece, all x, all y)."""
    return (np.array([len(q) for q in pieces], dtype=np.int32),
            np.array([pt[0] for q in pieces for pt in q], dtype=np.float64),
            np.array([pt[1] for q in pieces for pt in q], dtype=np.float64))


def stroke_cover_c(lib, pieces, to_surface_xy, cov, arrays=None):
    """The stroke loop of vgDrawPath in C: every piece rasterised in its own box and joined
    into cov by maximum. Returns the box (y0, y1, x0, x1) that holds every piece, None when
    no piece touches the surface, or False when the C side would not take it (the caller
    then does it in Python). arrays: piece_arrays(pieces), when the caller has kept them."""
    counts, ux, uy = arrays or piece_arrays(pieces)
    if not len(counts) or counts.max() > 64:
        return False
    sx, sy = to_surface_xy(ux, uy)
    sx, sy = np.ascontiguousarray(sx, dtype=np.float64), np.ascontiguousarray(sy, dtype=np.float64)
    h, w = cov.shape
    box = (ctypes.c_int32 * 4)()
    scratch = np.empty((h + 1) * (w + 2), dtype=np.float32)
    n = lib.vg_stroke_cover(sx.ctypes.data, sy.ctypes.data, counts.ctypes.data, len(counts), cov.ctypes.data,
                            w, h, box, scratch.ctypes.data, COVER_WRONG)
    if n < 0:
        return False
    return tuple(box) if n else None


def circle(cx, cy, r, n=16):
    return [(cx + r * math.cos(2 * math.pi * k / n), cy + r * math.sin(2 * math.pi * k / n)) for k in range(n)]


def stroke_pieces(subs, width, cap, join, miter):
    """Polylines (user space) -> list of convex polygons whose union is the stroke."""
    hw, out = width / 2.0, []
    for pts, closed in subs:
        p = [pts[0]]
        for q in pts[1:]:
            if abs(q[0] - p[-1][0]) + abs(q[1] - p[-1][1]) > 1e-9:
                p.append(q)
        if closed and len(p) > 1 and abs(p[0][0] - p[-1][0]) + abs(p[0][1] - p[-1][1]) < 1e-9:
            p.pop()
        n = len(p)
        if n < 2:
            continue
        segs = [(p[i], p[(i + 1) % n]) for i in range(n if closed else n - 1)]
        dirs = []
        for a, b in segs:
            dx, dy = b[0] - a[0], b[1] - a[1]
            ln = math.hypot(dx, dy)
            ux, uy = dx / ln, dy / ln
            dirs.append((ux, uy))
            nx, ny = -uy * hw, ux * hw
            out.append([(a[0] + nx, a[1] + ny), (b[0] + nx, b[1] + ny), (b[0] - nx, b[1] - ny), (a[0] - nx, a[1] - ny)])
        joins = range(len(segs)) if closed else range(len(segs) - 1)
        for i in joins:
            v = segs[i][1]
            d0, d1 = dirs[i], dirs[(i + 1) % len(segs)]
            cross = d0[0] * d1[1] - d0[1] * d1[0]
            if abs(cross) < 1e-9 and d0[0] * d1[0] + d0[1] * d1[1] > 0:
                continue
            if join == 0x1801:
                out.append(circle(v[0], v[1], hw))
                continue
            s = 1.0 if cross > 0 else -1.0           # outer side: right of a left turn
            a = (v[0] + d0[1] * hw * s, v[1] - d0[0] * hw * s)
            b = (v[0] + d1[1] * hw * s, v[1] - d1[0] * hw * s)
            piece = [v, a, b]
            cosang = -(d0[0] * d1[0] + d0[1] * d1[1])          # cos of the interior angle
            sin_half = math.sqrt(max(0.0, (1 - cosang) / 2))
            if join == 0x1800 and sin_half > 1e-6 and 1.0 / sin_half <= miter:
                mx, my = a[0] + b[0] - 2 * v[0], a[1] + b[1] - 2 * v[1]
                ml = math.hypot(mx, my)
                if ml > 1e-9:
                    k = (hw / sin_half) / ml
                    piece = [v, a, (v[0] + mx * k, v[1] + my * k), b]     # one piece: no seam
            out.append(piece)
        if not closed and cap != 0x1700:
            for v, d in ((p[0], (-dirs[0][0], -dirs[0][1])), (p[-1], dirs[-1])):
                if cap == 0x1701:
                    out.append(circle(v[0], v[1], hw))
                else:
                    nx, ny = -d[1] * hw, d[0] * hw
                    ex, ey = d[0] * hw, d[1] * hw
                    out.append([(v[0] + nx, v[1] + ny), (v[0] + nx + ex, v[1] + ny + ey),
                                (v[0] - nx + ex, v[1] - ny + ey), (v[0] - nx, v[1] - ny)])
    return out


class Paint:
    def __init__(self):
        self.type = 0x1B00
        self.color = (0.0, 0.0, 0.0, 1.0)
        self.linear = (0.0, 0.0, 1.0, 0.0)
        self.stops = []
        self.spread = 0x1C00


FAST = True                              # what a new Renderer starts with (see Renderer.fast)
PNG_LEVEL = 1                            # zlib level of save(): 720x480 takes 5.7 ms, level 6 took 22
PATHS_KEPT = 256                         # flattened paths kept at most (the menus have 65 paths alive)
STROKES_KEPT = 512                       # finished stroke coverages kept at most (Renderer._strokes)
# The graphics chip's two finished pictures (RAM addresses; the display register 0x7C050D20 holds
# one of them + 0x10000000 and alternates) [EMU; HW: both seen in the body's reads of that
# register, notes/SWEEP_2026-11-24.md finding 8]. ADDED 2026-11-24 (Q.MENU's frame copy).
GRAPHICS_BUFFERS = (0x05848D00, 0x05B48D00)


class Renderer:
    """fast = True (the default) paints fills, vgClear and save() the quick way; fast = False
    is the reference: the code as it was before 2026-11-20 evening, kept to check the quick
    way against (every pixel of img must come out the same, test_vg_render.py). It can be
    switched on an object at any time. What the quick way keeps between calls (flattened
    paths, the composed picture for save) is never saved with the object."""
    fast = True                          # for objects from an older saved state
    _CACHES = ('_flat', '_tok', '_serial', '_rgb', '_dirty', '_strokes', '_pieces')

    def __init__(self, w, h, fast=None):
        self.fast = FAST if fast is None else fast
        self.w, self.h = w, h
        self.img = np.zeros((h, w, 4), dtype=np.float32)       # RGBA, not premultiplied, y down
        self.mat = {m: ident() for m in (PATH, IMAGE, FILLP, STROKEP, GLYPH)}
        self.mode = PATH
        self.fill_rule = 0x1900
        self.blend = 0x2001
        self.sw, self.cap, self.join, self.miter = 1.0, 0x1700, 0x1800, 4.0
        self.scissoring, self.rects = 0, []
        self.clear = (0.0, 0.0, 0.0, 0.0)
        self.paints, self.paths = {}, {}
        self.images = {}                 # handle -> (width, height, RGBA float array, premultiplied)
        self.external = set()            # handles of images made from a RAM buffer (external_image)
        self.img2 = None                 # the second drawing sheet (second_sheet), made when first used
        self.main_surface = None         # the surface of the first eglSwapBuffers seen
        self._other_dirty = None
        self.fill_paint = self.stroke_paint = None
        self.default_paint = Paint()
        self.skipped = collections.Counter()
        self.painted = collections.Counter()
        self.notes = collections.Counter()
        self._fresh()

    def _fresh(self):
        self._flat = {}                  # path handle -> (token, flatten() of it, arrays for fills)
        self._tok = {}                   # path handle -> number of its last change
        self._serial = 0
        self._rgb = None                 # (bg, box, uint8 picture of that box) from the last save()
        self._dirty = None               # rows / columns of img written since then: [r0, r1, c0, c1]
        self._strokes = {}               # stroke key -> (coverage block, box): see vgDrawPath
        self._pieces = {}                # (path, change number, stroke settings) -> (pieces, their arrays)

    def __getstate__(self):
        return {k: v for k, v in self.__dict__.items() if k not in self._CACHES}

    def __setstate__(self, state):
        self.__dict__.update(state)
        self._fresh()
        # CORRECTED 2026-11-21 (later): a loaded painter's paths had no change number, and a
        # path without one is never kept (stroke_key): after the bench went on from its saved
        # state, every stroke of every path made before it was rasterised anew in each frame.
        # Each path alive gets a number now; what is kept is still empty.
        for handle in getattr(self, 'paths', {}):
            self.changed(handle)

    def sheet_of(self, swap):
        """Which sheet a frame was drawn on, told by its eglSwapBuffers record: False = the
        screen graphics (the surface of the first swap ever seen), True = any other surface.
        ADDED 2026-11-23 [EMU]: the firmware has a second EGL surface (swap argument
        0x5516C00 beside the screen's 0x5516700). Playback's thumbnail views draw their
        pictures on it, and the display's picture plane is then pointed at its buffers
        (0x7C050E20 = 0x162D3500 / 0x16393500, RAM 0x062D3500 / 0x06393500). [INF: all
        calls between two swaps belong to the surface of the second swap.]"""
        surface = swap['args'][1]
        if self.main_surface is None:
            self.main_surface = surface
        return surface != self.main_surface

    def paint_frames(self, records):
        """Paint whole frames (records up to and with an eglSwapBuffers), each on the sheet
        its swap names; a call that raises is counted, not passed on. Records after the
        last swap are not painted. -> number of frames"""
        start = frames = 0
        for i, rec in enumerate(records):
            if rec['name'] != 'eglSwapBuffers':
                continue
            self.second_sheet(self.sheet_of(rec))
            frame = records[start:i + 1]
            if any(one['name'] == 'vgCreateImageStandardDataDMP' and len(one['args']) > 4
                   and one['args'][4] & 0x0FFFFFFF in GRAPHICS_BUFFERS for one in frame):
                self.prev_frame = self.img.copy()    # the previous frame, for its copy (make_image)
            for one in frame:
                try:
                    self.call(one)
                except Exception as e:               # noqa: BLE001
                    self.skipped['error: %s' % type(e).__name__] += 1
            start, frames = i + 1, frames + 1
        self.second_sheet(False)
        return frames

    def second_sheet(self, on):
        """Paint on the second sheet (on=True) or on the screen graphics again. Paths,
        paints, images and settings are one set for both, as in one OpenVG context. The
        second sheet is kept in the same 1024 x 768 array; its 720 x 480 picture is the
        part at rows 288.. (bottom-left corner in common) [INF: a 12-view of 4 x 3
        pictures fits a sheet 480 high, not one 768 high]."""
        if bool(on) == getattr(self, '_on_second', False):
            return
        if self.img2 is None:
            self.img2 = np.zeros_like(self.img)
        self.img, self.img2 = self.img2, self.img
        self._dirty, self._other_dirty = self._other_dirty, self._dirty
        self._rgb = None
        self._on_second = bool(on)

    def second_picture(self, crop=(0, 288, 720, 480)):
        """The second sheet's picture as float RGBA (0..1), or None when nothing was drawn on it."""
        sheet = self.img if getattr(self, '_on_second', False) else self.img2
        if sheet is None:
            return None
        x, y, w, h = crop
        return sheet[y:y + h, x:x + w]

    # -- helpers ---------------------------------------------------------------------------
    def touched(self, r0, r1, c0, c1):
        """Every write to img says where: save() composes only that part again."""
        d = self._dirty
        if d is None:
            self._dirty = [r0, r1, c0, c1]
        else:
            d[0], d[1], d[2], d[3] = min(d[0], r0), max(d[1], r1), min(d[2], c0), max(d[3], c1)

    def changed(self, handle):
        """A path is new or got new contents: what is kept of it is stale."""
        self._serial += 1
        self._tok[handle] = self._serial

    def path_token(self, handle):
        return self._tok.get(handle)

    def stroke_key(self, handle):
        """What a stroke's coverage depends on, or None (reference painter, or a path with no
        change number): it is not kept then."""
        tok = self.path_token(handle) if self.fast else None
        if tok is None:
            return None
        return (handle, tok, self.mat[PATH].tobytes(), self.sw, self.cap, self.join, self.miter)

    def flat_path(self, handle, cmds):
        """flatten(cmds) and, for fills, the corner points of its polygons as arrays - kept
        until the path changes. (The scrolling description: 1,268 commands, 6,233 points,
        5.5 ms of flatten() per frame for the same answer.)"""
        tok = self.path_token(handle)
        got = self._flat.get(handle)
        if got is not None and got[0] == tok:
            return got[1], got[2]
        subs = flatten(cmds)
        geom = poly_arrays([p for p, _ in subs if len(p) > 2])
        self._flat.pop(handle, None)
        self._flat[handle] = (tok, subs, geom)
        while len(self._flat) > PATHS_KEPT:
            del self._flat[next(iter(self._flat))]
        return subs, geom

    def clip_rows(self):
        """Pixel rows and columns (r0, r1, c0, c1) outside which the scissor lets nothing
        show; the whole surface when scissoring is off. Same bounds as clip_mask()."""
        if not self.scissoring:
            return 0, self.h, 0, self.w
        r0, r1, c0, c1 = self.h, 0, self.w, 0
        for i in range(0, len(self.rects) - 3, 4):
            x, y, w, h = self.rects[i:i + 4]
            if w <= 0 or h <= 0:
                continue
            r0, r1 = min(r0, max(0, self.h - y - h)), max(r1, min(self.h, max(0, self.h - y)))
            c0, c1 = min(c0, max(0, x)), max(c1, min(self.w, max(0, x + w)))
        return r0, r1, c0, c1

    def clip_mask(self):
        if not self.scissoring:
            return None
        m = np.zeros((self.h, self.w), dtype=bool)
        for i in range(0, len(self.rects) - 3, 4):
            x, y, w, h = self.rects[i:i + 4]
            if w <= 0 or h <= 0:
                continue
            m[max(0, self.h - y - h):max(0, self.h - y), max(0, x):max(0, x + w)] = True
        return m

    def to_surface(self, pts):
        return [(x, self.h - y) for x, y in apply(self.mat[PATH], pts)]

    def to_surface_xy(self, ux, uy):
        """to_surface() for arrays of x and y: the same products and sums in the same order
        (another order moves a corner by a rounding step, and a pixel's sum with it)."""
        m = self.mat[PATH]
        return m[0, 0] * ux + m[0, 1] * uy + m[0, 2], self.h - (m[1, 0] * ux + m[1, 1] * uy + m[1, 2])

    def paint_colors(self, paint, which, ys, xs):
        """RGBA for the pixels (ys, xs) of a boolean region."""
        if paint.type == 0x1B00:
            return np.array(paint.color, dtype=np.float32)[None, :].repeat(len(xs), 0)
        if paint.type != 0x1B01 or not paint.stops:
            self.notes['paint type %#x painted as its colour' % paint.type] += 1
            return np.array(paint.color, dtype=np.float32)[None, :].repeat(len(xs), 0)
        inv = np.linalg.inv(self.mat[PATH] @ self.mat[which])
        sx, sy = xs + 0.5, self.h - (ys + 0.5)
        px = inv[0, 0] * sx + inv[0, 1] * sy + inv[0, 2]
        py = inv[1, 0] * sx + inv[1, 1] * sy + inv[1, 2]
        x0, y0, x1, y1 = paint.linear
        dx, dy = x1 - x0, y1 - y0
        den = dx * dx + dy * dy
        g = ((px - x0) * dx + (py - y0) * dy) / den if den else np.ones_like(px)
        if paint.spread == 0x1C01:
            g = g - np.floor(g)
        elif paint.spread == 0x1C02:
            g = np.abs(((g + 1) % 2) - 1)
        g = np.clip(g, 0.0, 1.0)
        st = sorted(paint.stops)
        offs = np.array([s[0] for s in st])
        out = np.zeros((len(xs), 4), dtype=np.float32)
        for ch in range(4):
            out[:, ch] = np.interp(g, offs, np.array([s[1 + ch] for s in st]))
        return out

    def composite(self, cov, paint, which):
        clip = self.clip_mask()
        if clip is not None:
            cov = cov * clip
        ys, xs = np.nonzero(cov > 0)
        if not len(xs):
            return
        self.blend_pixels(ys, xs, cov[ys, xs], paint, which)

    def composite_block(self, cov, row, col, paint, which):
        """composite() for a block of coverage whose top left pixel is (row, col): the same
        pixels in the same order, without a pass over the whole surface (clip, product and
        search over 1024 x 768 cost about 3 ms per shape)."""
        clip = self.clip_mask()
        if clip is not None:
            cov = cov * clip[row:row + cov.shape[0], col:col + cov.shape[1]]
        ys, xs = np.nonzero(cov > 0)
        if not len(xs):
            return
        self.blend_pixels(ys + row, xs + col, cov[ys, xs], paint, which)

    def blend_pixels(self, ys, xs, c, paint, which):
        """Paint the pixels (ys, xs) with coverage c."""
        self.touched(int(ys.min()), int(ys.max()) + 1, int(xs.min()), int(xs.max()) + 1)
        src = self.paint_colors(paint, which, ys, xs)
        dst = self.img[ys, xs]
        sa = src[:, 3] * c
        if self.blend == 0x2000:                               # VG_BLEND_SRC
            out_a = src[:, 3] * c + dst[:, 3] * (1 - c)
            rgb = src[:, :3] * c[:, None] + dst[:, :3] * (1 - c[:, None])
        else:
            if self.blend != 0x2001:
                self.notes['blend mode %#x painted as source-over' % self.blend] += 1
            out_a = sa + dst[:, 3] * (1 - sa)
            num = src[:, :3] * sa[:, None] + dst[:, :3] * (dst[:, 3] * (1 - sa))[:, None]
            rgb = np.where(out_a[:, None] > 1e-6, num / np.maximum(out_a, 1e-6)[:, None], 0.0)
        self.img[ys, xs, :3] = rgb
        self.img[ys, xs, 3] = out_a

    def fill_fast(self, geom, nonzero, paint):
        """The fill of vgDrawPath the quick way. False = not done (the caller then takes the
        reference way): numbers that are not finite, which the reference answers with an error."""
        ux, uy, nxt, first, count = geom
        if not len(ux):
            return True                                        # no polygon: nothing covered
        x, y = self.to_surface_xy(ux, uy)
        if not (np.isfinite(x).all() and np.isfinite(y).all()):
            return False
        r0, r1, c0, c1 = self.clip_rows()
        if r1 <= r0 or c1 <= c0:
            return True                                        # the scissor lets nothing show
        x0, y0, x1, y1 = x, y, x[nxt], y[nxt]
        with np.errstate(all='ignore'):                        # a slope too steep for a float64:
            slope = (x1 - x0) / np.where(y1 == y0, 1.0, y1 - y0)   # the reference's business
        if not np.isfinite(slope).all():
            return False
        if self.scissoring:
            # A polygon wholly left or right of the scissor box is left out: it crosses a
            # sample row an even number of times with turns that add up to 0, all of them
            # outside the box, so inside the box no span, winding number or sum changes.
            # (Above / below needs nothing: only the box's rows are rasterised.) On the
            # scrolling description that is 60 to 68 of 139 outlines.
            # CORRECTED 2026-11-21 (review, claim 8): the test is on the corners, but a
            # crossing is x0 + (y - y0) * slope and can come out a rounding step past the
            # outermost corner - a polygon ending at 100.00000000000006 put 2e-12 of
            # coverage into column 99 of a box ending at 100 in the reference and nothing
            # here. So a polygon within one pixel of the box is kept (keeping more is
            # always right; a rounding step is far less than a pixel).
            keep = np.repeat((np.maximum.reduceat(x, first) >= c0 - 1) & (np.minimum.reduceat(x, first) <= c1 + 1), count)
            x0, y0, x1, y1 = x0[keep], y0[keep], x1[keep], y1[keep]
        try:
            got = coverage_rows(x0, y0, x1, y1, self.w, self.h, nonzero, r0, r1)
        except ArithmeticError:
            return False
        if got is not None:
            self.composite_block(got[0], got[1], got[2], paint, FILLP)
        return True

    # -- calls -----------------------------------------------------------------------------
    def seti(self, t, v):
        if t == 0x1100:
            self.mode = v
        elif t == 0x1101:
            self.fill_rule = v
        elif t == 0x1104:
            self.blend = v
        elif t == 0x1111:
            self.cap = v
        elif t == 0x1112:
            self.join = v
        elif t == 0x1131:
            self.scissoring = v
        elif t in (0x1102, 0x1103, 0x1105):
            pass                                               # quality / image mode: no effect here
        else:
            self.notes['setting %#x ignored' % t] += 1

    def setf(self, t, v):
        if t == 0x1110:
            self.sw = v
        elif t == 0x1113:
            self.miter = v
        else:
            self.seti(t, int(v))

    def call(self, r):
        n, a = r['name'], r['args']
        m = self.mat.get(self.mode)
        if n in ('vgGetError', 'vgGeti', 'vgGetf', 'vgGetMatrix', 'vgFinish', 'vgFlush', 'eglSwapBuffers',
                 'vgGetString', 'vgHardwareQuery', 'vgGetParameterfv', 'vgRemovePathCapabilities'):
            return
        if n == 'vgSeti':
            self.seti(a[0], a[1])
        elif n == 'vgSetf':
            self.setf(a[0], f32(a[1]))
        elif n == 'vgSetfv':
            v = r.get('values') or []
            if a[0] == 0x1121 and len(v) == 4:
                self.clear = tuple(v)
            elif a[0] == 0x1114:
                if v:
                    self.notes['dashed stroke painted solid'] += 1
            elif len(v) == 1:
                self.setf(a[0], v[0])
            else:
                self.notes['setting %#x ignored' % a[0]] += 1
        elif n == 'vgSetiv':
            v = r.get('values') or []
            if a[0] == 0x1106:
                self.rects = [x - (1 << 32) if x & 0x80000000 else x for x in v]
            elif len(v) == 1:
                self.seti(a[0], v[0])
            else:
                self.notes['setting %#x ignored' % a[0]] += 1
        elif n == 'vgLoadIdentity':
            self.mat[self.mode] = ident()
        elif n == 'vgLoadMatrix':
            self.mat[self.mode] = vgmat(r['matrix'])
        elif n == 'vgMultMatrix':
            self.mat[self.mode] = m @ vgmat(r['matrix'])
        elif n == 'vgTranslate':
            self.mat[self.mode] = m @ np.array([[1, 0, f32(a[0])], [0, 1, f32(a[1])], [0, 0, 1]])
        elif n == 'vgScale':
            self.mat[self.mode] = m @ np.diag([f32(a[0]), f32(a[1]), 1.0])
        elif n == 'vgShear':
            self.mat[self.mode] = m @ np.array([[1, f32(a[0]), 0], [f32(a[1]), 1, 0], [0, 0, 1]])
        elif n == 'vgRotate':
            t = math.radians(f32(a[0]))
            self.mat[self.mode] = m @ np.array([[math.cos(t), -math.sin(t), 0], [math.sin(t), math.cos(t), 0], [0, 0, 1]])
        elif n == 'vgCreatePath':
            if r.get('ret'):
                self.changed(r['ret'])
                self.paths[r['ret']] = []
        elif n == 'vgClearPath':
            self.changed(a[0])
            self.paths[a[0]] = []
        elif n == 'vgDestroyPath':
            self._tok.pop(a[0], None)                          # (a new path with this handle gets
            self._flat.pop(a[0], None)                         # a number no path had before)
            self.paths.pop(a[0], None)
        elif n == 'vgAppendPathData':
            if isinstance(r.get('coords'), list) and r.get('segs') is not None:
                self.changed(a[0])
                self.paths.setdefault(a[0], []).extend(to_abs(r['segs'], r['coords']))
            else:
                self.skipped['vgAppendPathData without data'] += 1
        elif n == 'vgAppendPath':
            self.changed(a[0])
            self.paths.setdefault(a[0], []).extend(self.paths.get(a[1], []))
        elif n == 'vgTransformPath':
            self.changed(a[0])
            mm = self.mat[PATH]
            self.paths.setdefault(a[0], []).extend(
                (c[0], apply(mm, c[1])) if len(c) > 1 else c for c in list(self.paths.get(a[1], [])))
        elif n == 'vgCreatePaint':
            if r.get('ret'):
                self.paints[r['ret']] = Paint()
        elif n == 'vgDestroyPaint':
            pass                                               # may still be the current paint
        elif n == 'vgSetPaint':
            p = self.paints.get(a[0])
            if a[1] & 2:
                self.fill_paint = p
            if a[1] & 1:
                self.stroke_paint = p
        elif n == 'vgSetColor':
            p = self.paints.setdefault(a[0], Paint())
            p.color = tuple(((a[1] >> s) & 0xFF) / 255.0 for s in (24, 16, 8, 0))
        elif n == 'vgSetParameteri':
            p = self.paints.get(a[0])
            if p is None:
                self.notes['parameter on unknown object %#x' % (a[0] >> 28)] += 1
            elif a[1] == 0x1A00:
                p.type = a[2]
            elif a[1] == 0x1A02:
                p.spread = a[2]
            else:
                self.notes['paint parameter %#x ignored' % a[1]] += 1
        elif n == 'vgSetParameterfv':
            p, v = self.paints.get(a[0]), r.get('values') or []
            if p is None:
                self.notes['parameter on unknown object %#x' % (a[0] >> 28)] += 1
            elif a[1] == 0x1A01 and len(v) == 4:
                p.color = tuple(v)
            elif a[1] == 0x1A04 and len(v) == 4:
                p.linear = tuple(v)
            elif a[1] == 0x1A03:
                p.stops = [tuple(v[i:i + 5]) for i in range(0, len(v) - 4, 5)]
            else:
                self.notes['paint parameter %#x ignored' % a[1]] += 1
        elif n == 'vgClear':
            x, y, w, h = [v - (1 << 32) if v & 0x80000000 else v for v in a[:4]]
            r0, r1 = min(self.h, max(0, self.h - y - h)), min(self.h, max(0, self.h - y))
            c0, c1 = min(self.w, max(0, x)), min(self.w, max(0, x + w))
            clip = self.clip_mask()
            if not self.fast:
                reg = np.zeros((self.h, self.w), dtype=bool)
                reg[max(0, self.h - y - h):max(0, self.h - y), max(0, x):max(0, x + w)] = True
                if clip is not None:
                    reg &= clip
                self.img[reg] = self.clear
            elif r1 > r0 and c1 > c0:
                # the rectangle itself, not a mask over the whole surface (3.7 ms per vgClear)
                if clip is None:
                    self.img[r0:r1, c0:c1] = self.clear
                else:
                    self.img[r0:r1, c0:c1][clip[r0:r1, c0:c1]] = self.clear
            if r1 > r0 and c1 > c0:
                self.touched(r0, r1, c0, c1)
            self.painted[n] += 1
        elif n == 'vgDrawPath':
            cmds = self.paths.get(a[0])
            if not cmds:
                self.skipped['vgDrawPath of an empty or unknown path'] += 1
                return
            subs, geom = self.flat_path(a[0], cmds) if self.fast else (flatten(cmds), None)
            if a[1] & 2:
                paint, nonzero = self.fill_paint or self.default_paint, self.fill_rule == 0x1901
                if geom is None or not self.fill_fast(geom, nonzero, paint):
                    polys = [self.to_surface(p) for p, _ in subs if len(p) > 2]
                    cov = coverage(polys, self.w, self.h, nonzero)
                    self.composite(cov, paint, FILLP)
            if a[1] & 1 and self.sw > 0:
                # SPEED 2026-11-21: the coverage of a stroke depends only on the path (handle
                # and its change number), the path matrix and the stroke settings; a frame
                # redraws most strokes unchanged (touch tabs sliding out: 72 % of the stroke
                # time was such repeats, 28 ms a stroke). The quick way keeps the finished
                # block and its place and composites it again; scissor and paint are applied
                # after, as before. A path with no change number is never kept.
                skey = self.stroke_key(a[0])
                hit = self._strokes.get(skey) if skey is not None else None
                if hit is not None:
                    if hit[1] is not None:
                        self.composite_block(hit[0], hit[1][0], hit[1][2],
                                             self.stroke_paint or self.default_paint, STROKEP)
                    self.painted[n] += 1
                    return
                # SPEED 2026-11-20: each piece is rasterised inside its own bounding box
                # only. It used to get a pass over a full-surface array (a shooting screen
                # has about 4,400 pieces: 9 s per frame). Same samples, same union by
                # maximum, so the picture is the same (checked pixel by pixel on a frame
                # with strokes; a first try that filled all pieces in one non-zero pass was
                # NOT the same: self-crossing join pieces cancelled their neighbours).
                cov = np.zeros((self.h, self.w), dtype=np.float32)
                box = None                                     # rows / columns the pieces lie in
                # SPEED 2026-11-21 (later): a stroke's pieces are made in the path's own
                # coordinates, before the matrix: a path that only moves (the touch tabs)
                # gives the same pieces every frame. Kept by path, change number and stroke
                # settings, with their arrays for the C loop (12 ms a frame saved there).
                pkey = None if skey is None else (skey[0], skey[1]) + skey[3:]
                kept = self._pieces.get(pkey) if pkey is not None else None
                if kept is None:
                    pieces = stroke_pieces(subs, self.sw, self.cap, self.join, self.miter)
                    kept = (pieces, piece_arrays(pieces) if pieces else None)
                    if pkey is not None:
                        self._pieces[pkey] = kept
                        while len(self._pieces) > STROKES_KEPT:
                            del self._pieces[next(iter(self._pieces))]
                pieces, arrays = kept
                # SPEED 2026-11-21 (later): the loop below in C (ccore/vgcover.c), the same
                # arithmetic piece by piece: about 80 microseconds of Python a piece, and a
                # frame of the touch tabs sliding out has about 4,400 pieces (330 ms). The
                # quick way only; the loop stays as the reference and as the way without clang.
                lib = cover_lib() if self.fast else None
                done = stroke_cover_c(lib, pieces, self.to_surface_xy, cov, arrays) if lib is not None and pieces else False
                box = done if done is not False else stroke_cover_py(pieces, self.to_surface, cov)
                paint = self.stroke_paint or self.default_paint
                if not self.fast:
                    self.composite(cov, paint, STROKEP)
                elif box is not None:                          # nothing is covered outside the box
                    self.composite_block(cov[box[0]:box[1], box[2]:box[3]], box[0], box[2], paint, STROKEP)
                if skey is not None:
                    block = None if box is None else cov[box[0]:box[1], box[2]:box[3]].copy()
                    self._strokes[skey] = (block, box)
                    while len(self._strokes) > STROKES_KEPT:
                        del self._strokes[next(iter(self._strokes))]
            self.painted[n] += 1
        elif n == 'vgCreateImageStandardDataDMP':
            self.make_image(r)
        elif n == 'vgDestroyImage':
            self.images.pop(a[0], None)
            self.external.discard(a[0])
        elif n == 'vgDrawImage':
            self.draw_image(a[0], n)
        elif n == 'vg_unnamed_9fba30':
            self.external_image(r)
        elif n == 'vgDrawSubImageDMP' and a[0] in self.external:
            self.draw_external(a[0], n, a[3], a[4])
        elif n == 'vgDrawSubImageDMP' and a[0] in self.images:
            self.draw_sub_image(a[0], n, a[1], a[2], a[3], a[4])
        else:
            self.skipped[n] += 1

    def draw_sub_image(self, handle, n, sx, sy, w, h):
        """ADDED 2026-11-24. vgDrawSubImageDMP(image, x, y, width, height, ..) of an ordinary
        image: that part of it, drawn as vgDrawImage would draw an image of that size [EMU:
        Q.MENU copies rows 0-73 with the image matrix (1, -1, translate 0, 768) to the top of the
        screen and rows 406-479 with (1, -1, 0, 362) to rows 406-479 - so x, y name the part in
        the image's own rows as they lie in memory, top row first]."""
        im = self.images.get(handle)
        if im is None or not (0 < w <= 4096 and 0 < h <= 4096):
            self.skipped[n + ' of an unknown image'] += 1
            return
        iw, ih, rgba, pre = im
        part = rgba[max(0, sy):min(ih, sy + h), max(0, sx):min(iw, sx + w)]
        if not part.size:
            self.skipped[n + ' outside its image'] += 1
            return
        key = ('sub', handle)
        self.images[key] = (part.shape[1], part.shape[0], part, pre)
        try:
            self.draw_image(key, n)
        finally:
            del self.images[key]

    def external_image(self, r):
        """ADDED 2026-11-23. The call at 0x9FBA30 (no name found) makes an image from a
        picture buffer in RAM and returns its handle; vgDrawSubImageDMP then draws it
        [EMU, Playback's thumbnail views: (0x15, 512, 120, 0xF000, 0xF000, buffer, buffer +
        0x100, 4) -> handle, then vgDrawSubImageDMP(handle, 0, 0, 160, 120, ..)]. The pixel
        format of that buffer is not known and the buffer is empty in the emulator, so the
        pixels come from the viewer (vglog puts its own decode beside the call as
        'viewer_pixels'). The picture is laid at the image matrix, whole, top row first;
        the part and scale arguments of vgDrawSubImageDMP are not used (seen: the whole
        160 x 120, scale 1)."""
        px, handle = r.get('viewer_pixels'), r.get('ret')
        if not handle or not px:
            self.skipped['image from a RAM buffer without a viewer picture'] += 1
            return
        w, h, data = px
        rgba = np.ones((h, w, 4), np.float32)
        rgba[:, :, :3] = np.frombuffer(data, np.uint8).reshape(h, w, 3) / 255.0
        self.images[handle] = (w, h, rgba, False)
        self.external.add(handle)

    def draw_external(self, handle, n, part_w, part_h):
        """An image made from a RAM buffer, laid into the box the image matrix gives it
        (scaled; the buffer's first row is the image's row 0, which the firmware's own
        negative y scale puts at the top [EMU]). Opaque, nearest dot. A matrix that also
        turns or shears (the slide between Playback's two thumbnail views tilts the
        pictures a little [EMU]; owner 2026-11-23: the body shows "a little animation"
        there) goes through draw_external_turned."""
        from PIL import Image
        # The picture fills the part the call names (seen: 160 x 120 from 0, 0). The viewer's
        # picture may be larger - for a file without a small picture inside, the firmware
        # has its image processor make one from the large decode, and ours is that decode.
        rgba = self.images[handle][2]
        w, h = (part_w, part_h) if 0 < part_w <= 4096 and 0 < part_h <= 4096 else rgba.shape[1::-1]
        m = self.mat[IMAGE]
        if abs(m[0, 1]) > 1e-6 or abs(m[1, 0]) > 1e-6:
            return self.draw_external_turned(rgba, w, h, m, n)
        if abs(m[0, 0]) < 1e-6 or abs(m[1, 1]) < 1e-6:
            self.skipped[n + ' with a flat matrix'] += 1
            return
        xa, xb = sorted((m[0, 2], m[0, 0] * w + m[0, 2]))
        ya, yb = sorted((m[1, 2], m[1, 1] * h + m[1, 2]))
        c0, c1 = int(round(xa)), int(round(xb))
        r0, r1 = self.h - int(round(yb)), self.h - int(round(ya))
        if c1 <= c0 or r1 <= r0:
            return
        top_first = rgba[::-1] if m[1, 1] > 0 else rgba         # [EMU: the views use a negative y scale]
        if m[0, 0] < 0:
            top_first = top_first[:, ::-1]
        small = Image.fromarray((top_first[:, :, :3] * 255 + 0.5).astype(np.uint8)).resize((c1 - c0, r1 - r0))
        pic = np.asarray(small, np.float32) / 255.0
        rr0, rr1, cc0, cc1 = max(0, r0), min(self.h, r1), max(0, c0), min(self.w, c1)
        if rr1 <= rr0 or cc1 <= cc0:
            return
        part = pic[rr0 - r0:rr1 - r0, cc0 - c0:cc1 - c0]
        new = np.concatenate([part, np.ones(part.shape[:2] + (1,), np.float32)], axis=2)
        clip = self.clip_mask()
        if clip is not None:
            new = np.where(clip[rr0:rr1, cc0:cc1][:, :, None], new, self.img[rr0:rr1, cc0:cc1])
        self.img[rr0:rr1, cc0:cc1] = new
        self.touched(rr0, rr1, cc0, cc1)
        self.painted[n] += 1

    def draw_external_turned(self, rgba, w, h, m, n):
        """The same for any 2 x 3 matrix: every dot of the box the picture's four corners
        span is looked up in the picture (nearest dot). The picture is w x h user units,
        its first stored row at y = 0."""
        from PIL import Image
        det = m[0, 0] * m[1, 1] - m[0, 1] * m[1, 0]
        if abs(det) < 1e-9:
            self.skipped[n + ' with a flat matrix'] += 1
            return
        xs = [m[0, 0] * x + m[0, 1] * y + m[0, 2] for x in (0, w) for y in (0, h)]
        ys = [m[1, 0] * x + m[1, 1] * y + m[1, 2] for x in (0, w) for y in (0, h)]
        c0, c1 = max(0, int(math.floor(min(xs)))), min(self.w, int(math.ceil(max(xs))))
        r0, r1 = max(0, self.h - int(math.ceil(max(ys)))), min(self.h, self.h - int(math.floor(min(ys))))
        if c1 <= c0 or r1 <= r0:
            return
        ph, pw = rgba.shape[:2]
        # Pillow hands AFFINE the middle of each output dot (X + 0.5, Y + 0.5); user x = c0 + that,
        # user y = self.h - r0 - that. CORRECTED 2026-11-23 (review): a further half dot was added
        # here, so a tilted picture lay one dot off and lost its last row and column.
        ia, ib, ic, id_ = m[1, 1] / det, -m[0, 1] / det, -m[1, 0] / det, m[0, 0] / det
        ux, uy = c0 - m[0, 2], self.h - r0 - m[1, 2]
        ku, kv = pw / float(w), ph / float(h)
        coeffs = (ia * ku, -ib * ku, (ia * ux + ib * uy) * ku,
                  ic * kv, -id_ * kv, (ic * ux + id_ * uy) * kv)
        src = Image.fromarray((np.concatenate([rgba[:, :, :3], np.ones((ph, pw, 1), np.float32)], axis=2) * 255 + 0.5).astype(np.uint8), 'RGBA')
        out = np.asarray(src.transform((c1 - c0, r1 - r0), Image.AFFINE, coeffs, resample=Image.NEAREST), np.float32) / 255.0
        inside = out[:, :, 3] > 0.5
        clip = self.clip_mask()
        if clip is not None:
            inside &= clip[r0:r1, c0:c1]
        dst = self.img[r0:r1, c0:c1]
        dst[inside] = np.concatenate([out[:, :, :3], np.ones(out.shape[:2] + (1,), np.float32)], axis=2)[inside]
        self.touched(r0, r1, c0, c1)
        self.painted[n] += 1

    def make_image(self, r):
        """32-bit formats only (sRGBX / sRGBA / sRGBA_PRE = 0 / 1 / 2: one word per pixel, red in
        the top byte). Row length is taken from the byte count [INF]."""
        a, px = r['args'], r.get('pixels')
        fmt, w, h, nbytes = a[0], a[1], a[2], a[3]
        if r.get('ret') and (w, h) == (self.w, self.h) and len(a) > 4 and a[4] & 0x0FFFFFFF in GRAPHICS_BUFFERS:
            # ADDED 2026-11-24: an image made from one of the graphics chip's own two finished
            # pictures (the display's double buffer, 0x7C050D20 alternates between them) - the
            # menus and Q.MENU copy parts of the previous frame back onto the new one this way
            # [EMU]. Its pixels are this painter's picture as it stood when the previous frame
            # was finished (paint_frames keeps it) [INF: the buffer named is the one shown during
            # this frame, i.e. the previous frame - the display's address register points at the
            # other one after this frame's swap]. vglog keeps only 256 KB of the 3 MB, so the
            # firmware's bytes are not used.
            prev = getattr(self, 'prev_frame', None)
            if prev is None:
                self.skipped['image of the previous frame, none kept'] += 1
                return
            self.images[r['ret']] = (w, h, prev, False)
            return
        if not r.get('ret') or not px or fmt not in (0, 1, 2) or not h or not w:
            self.skipped['vgCreateImageStandardDataDMP (format %#x)' % fmt] += 1
            return
        # ADDED 2026-11-20: the buffer is padded - rows to a multiple of 16 pixels, and whole
        # rows are added at the end to a multiple of 8 [EMU: 92 x 1218 comes as 96 x 1224,
        # 72 x 54 as 80 x 56, 508 x 64 as 512 x 64]. Before, a buffer that was not exactly
        # height x row length was skipped: the menu's tab icons were missing.
        stride = (w + 15) & ~15
        if nbytes % (4 * stride) or nbytes // (4 * stride) < h:
            stride = nbytes // (4 * h)              # the old reading: no spare rows
            if nbytes % (4 * h) or stride < w:
                self.skipped['vgCreateImageStandardDataDMP (format %#x, odd size)' % fmt] += 1
                return
        rows = nbytes // (4 * stride)
        words = np.frombuffer(px[:nbytes], dtype='<u4').reshape(rows, stride)[:h, :w]
        rgba = np.stack([(words >> s) & 0xFF for s in (24, 16, 8, 0)], axis=-1).astype(np.float32) / 255.0
        if fmt == 0:
            rgba[:, :, 3] = 1.0
        self.images[r['ret']] = (w, h, rgba, fmt == 2)

    def draw_image(self, handle, n):
        im = self.images.get(handle)
        m = self.mat[IMAGE]
        if im is None:
            self.skipped[n + ' of an unknown image'] += 1
            return
        if abs(m[0, 1]) > 1e-6 or abs(m[1, 0]) > 1e-6 or abs(abs(m[0, 0]) - 1) > 1e-6 or abs(abs(m[1, 1]) - 1) > 1e-6:
            self.skipped[n + ' with a scaling or turning matrix'] += 1
            return
        w, h, rgba, pre = im
        # image row 0 is its bottom row; pixel (i, j) covers user (i..i+1, j..j+1)
        xs = np.arange(w) if m[0, 0] > 0 else -np.arange(w) - 1
        ys = np.arange(h) if m[1, 1] > 0 else -np.arange(h) - 1
        sx = np.round(xs + m[0, 2]).astype(int)
        sy = self.h - 1 - np.round(ys + m[1, 2]).astype(int)
        clip = self.clip_mask()
        r0, r1 = max(0, int(sy.min())), min(self.h, int(sy.max()) + 1)
        c0, c1 = max(0, int(sx.min())), min(self.w, int(sx.max()) + 1)
        if r1 > r0 and c1 > c0:
            self.touched(r0, r1, c0, c1)
        if self.fast and (np.diff(sy) != 0).all() and (np.diff(sx) != 0).all():
            # SPEED 2026-11-20: all rows of the image in one go (the row loop below took 6 ms
            # per image, 65 ms of a menu frame). Each pixel gets the same sums; that needs
            # every image pixel to land on a pixel of its own, which the test above makes
            # sure of (a translation ending in .5 can round two rows onto one: then the
            # second row must see the first, so the loop it is).
            rows = np.nonzero((sy >= 0) & (sy < self.h))[0]
            cols = np.nonzero((sx >= 0) & (sx < self.w))[0]
            if len(rows) and len(cols):
                iy, ix = np.ix_(sy[rows], sx[cols])
                src = rgba[np.ix_(rows, cols)]
                sa = src[:, :, 3]
                dst = self.img[iy, ix]
                rgb_s = src[:, :, :3] if pre else src[:, :, :3] * sa[:, :, None]
                out_a = sa + dst[:, :, 3] * (1 - sa)
                num = rgb_s + dst[:, :, :3] * (dst[:, :, 3] * (1 - sa))[:, :, None]
                new = np.empty_like(dst)
                new[:, :, :3] = np.where(out_a[:, :, None] > 1e-6, num / np.maximum(out_a, 1e-6)[:, :, None], 0.0)
                new[:, :, 3] = out_a
                if clip is not None:
                    new = np.where(clip[iy, ix][:, :, None], new, dst)
                self.img[iy, ix] = new
            self.painted[n] += 1
            return
        for j in range(h):
            y = sy[j]
            if not 0 <= y < self.h:
                continue
            ok = (sx >= 0) & (sx < self.w)
            if clip is not None:
                ok &= clip[y, np.clip(sx, 0, self.w - 1)]
            x = sx[ok]
            src = rgba[j][ok]
            sa = src[:, 3]
            dst = self.img[y, x]
            rgb_s = src[:, :3] if pre else src[:, :3] * sa[:, None]
            out_a = sa + dst[:, 3] * (1 - sa)
            num = rgb_s + dst[:, :3] * (dst[:, 3] * (1 - sa))[:, None]
            self.img[y, x, :3] = np.where(out_a[:, None] > 1e-6, num / np.maximum(out_a, 1e-6)[:, None], 0.0)
            self.img[y, x, 3] = out_a
        self.painted[n] += 1

    def compose(self, img, bg):
        """RGBA float pixels over the background colour -> 8-bit RGB."""
        lib = cover_lib() if self.fast else None
        if lib is not None and img.dtype == np.float32 and img.ndim == 3 and img.shape[2] == 4 and img.strides[1] == 16:
            # SPEED 2026-11-21 (later): the same float sums in C (13 ms -> about 1 for 720 x 480;
            # the firmware clears and redraws the whole screen for every frame of a slide)
            out = np.empty((img.shape[0], img.shape[1], 3), dtype=np.uint8)
            if out.size:
                lib.vg_compose(img.ctypes.data, img.strides[0] // 4, img.shape[0], img.shape[1],
                               np.array(bg, dtype=np.float32).ctypes.data, out.ctypes.data, out.strides[0])
            return out
        a = img[:, :, 3:4]
        rgb = img[:, :, :3] * a + np.array(bg, dtype=np.float32)[None, None, :] / 255.0 * (1 - a)
        return (np.clip(rgb, 0, 1) * 255 + 0.5).astype(np.uint8)

    def picture(self, crop=None, bg=(0, 0, 0)):
        """The 8-bit picture of save(), as an image object."""
        box = (0, 0, self.w, self.h) if not crop else (crop[0], crop[1], crop[0] + crop[2], crop[1] + crop[3])
        x0, y0, x1, y1 = box
        if not self.fast or not (0 <= x0 < x1 <= self.w and 0 <= y0 < y1 <= self.h):
            im = Image.fromarray(self.compose(self.img, bg), 'RGB')        # the reference
            return im.crop(box) if crop else im
        # SPEED 2026-11-20: only the box that is asked for is composed, and after the first
        # time only the part of it that was painted on since (composing all 1024 x 768 took
        # 34 ms per picture; a scroll step touches a strip of 580 x 60). Each pixel goes
        # through the same sum as before, so the picture is the same.
        key, d = (tuple(bg), box), self._dirty
        if self._rgb is None or self._rgb[0] != key:
            self._rgb = (key, self.compose(self.img[y0:y1, x0:x1], bg))
        elif d is not None:
            r0, r1, c0, c1 = max(d[0], y0), min(d[1], y1), max(d[2], x0), min(d[3], x1)
            if r1 > r0 and c1 > c0:
                self._rgb[1][r0 - y0:r1 - y0, c0 - x0:c1 - x0] = self.compose(self.img[r0:r1, c0:c1], bg)
        self._dirty = None
        return Image.fromarray(self._rgb[1], 'RGB')

    def save(self, out, crop=None, bg=(0, 0, 0)):
        im = self.picture(crop, bg)
        im.save(out, compress_level=PNG_LEVEL)
        return im


def render(calls, w=1024, h=768, upto=None, fast=None):
    r = Renderer(w, h, fast)
    for rec in calls[:upto]:
        r.call(rec)
    return r


def report(r):
    print('painted: %s' % (dict(r.painted) or 'nothing'))
    print('not painted: %s' % (dict(r.skipped) or 'nothing skipped'))
    for k, v in r.notes.most_common():
        print('  note: %s x%d' % (k, v))
    used = int((r.img[:, :, 3] > 0).sum())
    print('pixels touched: %d of %d' % (used, r.w * r.h))


def main():
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    opt = {sys.argv[i]: sys.argv[i + 1] for i in range(1, len(sys.argv) - 1) if sys.argv[i].startswith('--')}
    w, h = (int(v) for v in opt.get('--size', '1024x768').split('x'))
    crop = tuple(int(v) for v in opt['--crop'].split(',')) if '--crop' in opt else None
    bg = tuple(bytes.fromhex(opt.get('--bg', '000000')))
    calls = pickle.load(open(args[0], 'rb'))
    r = render(calls, w, h, int(opt['--upto']) if '--upto' in opt else None)
    r.save(args[1], crop, bg)
    report(r)
    print('saved %s' % args[1])
    return 0


if __name__ == '__main__':
    sys.exit(main())
