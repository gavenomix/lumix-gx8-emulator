/* vgcover - the painter's stroke coverage in C.
 *
 * A line-by-line port of what vgrender.py does for the stroke of vgDrawPath: every piece of
 * the stroke (a convex polygon in surface pixels) is rasterised inside its own bounding box
 * by coverage() (four sample rows a pixel, non-zero rule), and the pieces are joined by
 * maximum. The Python code stays: it is the reference (Renderer(fast=False)), and
 * tools/emu/test_vg_render.py wants the two bit for bit the same. Why C: a shooting screen
 * has thousands of pieces, about 80 microseconds of Python each; the touch tabs sliding out
 * cost 330 ms a frame there [EMU, measured 2026-11-21, measure/paint_slide.py].
 *
 * What "the same" takes (see coverage() and coverage_rows() in vgrender.py):
 *   - every crossing as the same double sum, x0 + (y - y0) * slope (compiled with
 *     -ffp-contract=off: no fused multiply-add);
 *   - an edge pixel gets its part as float(double(pixel) + part), the pixels between
 *     get 0.25 as a float sum; sample rows downwards, spans from the left;
 *   - crossings sorted by x, then by direction, as Python sorts the pairs.
 * Emulator only [EMU]; nothing here knows about a camera.
 */
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#define EXPORT __declspec(dllexport)
#define SS 4
#define MAXCORN 64

typedef struct { double y0, y1, x0, slope; int d; } edge;
typedef struct { double x; int d; } cross;

static int cmp_cross(const void *a, const void *b) {
    const cross *p = (const cross *)a, *q = (const cross *)b;
    if (p->x < q->x) return -1;
    if (p->x > q->x) return 1;
    return (p->d > q->d) - (p->d < q->d);
}

EXPORT int vg_version(void) { return 2; }

/* Renderer.compose(): float RGBA over a background colour -> 8-bit RGB, pixel by pixel in
 * float arithmetic as numpy does it: rgb * a + (bg / 255) * (1 - a), cut to 0..1, * 255 + 0.5,
 * cut off to a byte. src: the first pixel of the box; src_step: floats from one row to the
 * next; dst_step: bytes from one row to the next. */
EXPORT void vg_compose(const float *src, int src_step, int rows, int cols, const float *bg, uint8_t *dst, int dst_step) {
    const float b0 = bg[0] / 255.0f, b1 = bg[1] / 255.0f, b2 = bg[2] / 255.0f;
    for (int r = 0; r < rows; r++) {
        const float *p = src + (size_t)r * src_step;
        uint8_t *q = dst + (size_t)r * dst_step;
        for (int c = 0; c < cols; c++, p += 4, q += 3) {
            const float a = p[3], na = 1.0f - a;
            float v0 = p[0] * a + b0 * na, v1 = p[1] * a + b1 * na, v2 = p[2] * a + b2 * na;
            v0 = v0 < 0.0f ? 0.0f : v0 > 1.0f ? 1.0f : v0;
            v1 = v1 < 0.0f ? 0.0f : v1 > 1.0f ? 1.0f : v1;
            v2 = v2 < 0.0f ? 0.0f : v2 > 1.0f ? 1.0f : v2;
            q[0] = (uint8_t)(v0 * 255.0f + 0.5f);
            q[1] = (uint8_t)(v1 * 255.0f + 0.5f);
            q[2] = (uint8_t)(v2 * 255.0f + 0.5f);
        }
    }
}

/* xs, ys: the corners of all pieces one after the other (surface pixels); counts[i]: corners
 * of piece i. cov: h rows of w floats, zero where nothing was painted yet; a piece's
 * coverage is joined in by maximum. box: rows y0, y1 and columns x0, x1 that hold all the
 * pieces' boxes (untouched when no piece has one). scratch: room for (h + 1) * (w + 2)
 * floats. wrong != 0 is for the test only (a sample row then weighs too much).
 * Returns the number of pieces that had a box, or -1 for a piece with too many corners. */
EXPORT int vg_stroke_cover(const double *xs, const double *ys, const int32_t *counts, int npieces,
                           float *cov, int w, int h, int32_t *box, float *scratch, int wrong) {
    const double wgt = wrong ? 0.3 : 1.0 / SS;
    const float wgtf = (float)wgt;
    int done = 0, have = 0, at = 0;
    for (int p = 0; p < npieces; p++, at += counts[p - 1]) {
        int n = counts[p];
        const double *px = xs + at, *py = ys + at;
        if (n > MAXCORN) return -1;
        if (n < 1) continue;
        double xmin = px[0], xmax = px[0], ymin = py[0], ymax = py[0];
        for (int i = 1; i < n; i++) {
            if (px[i] < xmin) xmin = px[i];
            if (px[i] > xmax) xmax = px[i];
            if (py[i] < ymin) ymin = py[i];
            if (py[i] > ymax) ymax = py[i];
        }
        int bx0 = (int)floor(xmin), bx1 = (int)ceil(xmax) + 1, by0 = (int)floor(ymin), by1 = (int)ceil(ymax) + 1;
        if (bx0 < 0) bx0 = 0;
        if (bx1 > w) bx1 = w;
        if (by0 < 0) by0 = 0;
        if (by1 > h) by1 = h;
        if (bx1 <= bx0 || by1 <= by0) continue;
        int pw = bx1 - bx0, ph = by1 - by0, stride = pw + 1;
        if (!have) { box[0] = by0; box[1] = by1; box[2] = bx0; box[3] = bx1; have = 1; }
        else {
            if (by0 < box[0]) box[0] = by0;
            if (by1 > box[1]) box[1] = by1;
            if (bx0 < box[2]) box[2] = bx0;
            if (bx1 > box[3]) box[3] = bx1;
        }
        done++;
        /* coverage([[(x - bx0, y - by0) ...]], pw, ph, nonzero) */
        edge ed[MAXCORN];
        int ne = 0;
        double emin = 0, emax = 0;
        for (int i = 0; i < n; i++) {
            int j = (i + 1) % n;
            double x0 = px[i] - bx0, y0 = py[i] - by0, x1 = px[j] - bx0, y1 = py[j] - by0;
            int d = 1;
            if (y0 == y1) continue;
            if (y0 > y1) { double t = x0; x0 = x1; x1 = t; t = y0; y0 = y1; y1 = t; d = -1; }
            ed[ne].y0 = y0; ed[ne].y1 = y1; ed[ne].x0 = x0; ed[ne].slope = (x1 - x0) / (y1 - y0); ed[ne].d = d;
            if (!ne || y0 < emin) emin = y0;
            if (!ne || y1 > emax) emax = y1;
            ne++;
        }
        if (!ne) continue;                          /* all zero: the maximum changes nothing */
        int r0 = (int)floor(emin), r1 = (int)ceil(emax);
        if (r0 < 0) r0 = 0;
        if (r1 > ph) r1 = ph;
        if (r1 <= r0) continue;
        memset(scratch + (size_t)r0 * stride, 0, (size_t)(r1 - r0) * stride * sizeof(float));
        for (int row = r0 * SS; row < r1 * SS; row++) {
            double y = (row + 0.5) / SS;
            cross c[MAXCORN];
            int nc = 0;
            for (int i = 0; i < ne; i++)
                if (ed[i].y0 <= y && y < ed[i].y1) { c[nc].x = ed[i].x0 + (y - ed[i].y0) * ed[i].slope; c[nc].d = ed[i].d; nc++; }
            if (nc < 2) continue;
            qsort(c, (size_t)nc, sizeof(cross), cmp_cross);
            float *line = scratch + (size_t)(row / SS) * stride;
            int wind = 0;
            for (int k = 0; k < nc - 1; k++) {
                wind += c[k].d;
                if (!wind) continue;
                double a = c[k].x > 0.0 ? c[k].x : 0.0;
                double b = c[k + 1].x < (double)pw ? c[k + 1].x : (double)pw;
                if (b <= a) continue;
                int ia = (int)a, ib = (int)b;
                if (ia == ib) line[ia] = (float)((double)line[ia] + (b - a) * wgt);
                else {
                    line[ia] = (float)((double)line[ia] + (ia + 1 - a) * wgt);
                    for (int i = ia + 1; i < ib; i++) line[i] = line[i] + wgtf;
                    line[ib] = (float)((double)line[ib] + (b - ib) * wgt);
                }
            }
        }
        /* np.clip(part, 0, 1), then np.maximum into the surface */
        for (int r = r0; r < r1; r++) {
            const float *line = scratch + (size_t)r * stride;
            float *out = cov + (size_t)(by0 + r) * w + bx0;
            for (int i = 0; i < pw; i++) {
                float v = line[i];
                if (v < 0.0f) v = 0.0f;
                if (v > 1.0f) v = 1.0f;
                if (v > out[i]) out[i] = v;
            }
        }
    }
    return done;
}
