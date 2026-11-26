"""Does the picture fall further behind while the description scrolls?
For every picture the painter stored in the scroll window: how many frames it bundles, how
many sent frames are not yet in it (backlog), how old its newest frame is. Shown per part of
the window (first / last half, or more parts with a number as 2nd argument).

Run: C:/Python314/python -P lag.py results/bench_long1.json [parts]
"""
import bisect
import json
import statistics
import sys

for fn in [a for a in sys.argv[1:] if not a.isdigit()]:
    parts = next((int(a) for a in sys.argv[1:] if a.isdigit()), 2)
    r = json.load(open(fn))
    ph = r['phases']['scroll']
    w0, w1 = ph['wall0'], ph['wall1']
    puts, pics = r['painter']['puts'], r['painter']['pics']
    put_t = [p[0] for p in puts]
    rows = []
    for a, b in zip(pics, pics[1:]):
        t, frames = b[0], b[1]
        if not w0 <= t <= w1:
            continue
        i = frames - 1                       # index of the newest put in this picture (painter count starts at 0 here)
        if not 0 <= i < len(puts):
            continue
        sent = bisect.bisect_right(put_t, t)
        rows.append((t - w0, frames - a[1], sent - frames, t - puts[i][0], t - a[0]))
    print('%s: scroll window %.1f real s (%.1f pretend s), %d pictures, speed %.3f' % (
        fn, w1 - w0, ph['pretend'], len(rows), ph['speed']))
    for k in range(parts):
        lo, hi = (w1 - w0) * k / parts, (w1 - w0) * (k + 1) / parts
        sel = [x for x in rows if lo <= x[0] < hi]
        if not sel:
            continue
        print('   part %d of %d: %2d pictures; frames per picture mean %.1f; backlog when stored mean %.1f max %d; '
              'newest frame age when stored median %.0f ms; on screen until the next one %.0f ms -> up to %.0f ms behind' % (
                  k + 1, parts, len(sel), statistics.fmean(x[1] for x in sel), statistics.fmean(x[2] for x in sel),
                  max(x[2] for x in sel), 1e3 * statistics.median(x[3] for x in sel),
                  1e3 * statistics.median(x[4] for x in sel),
                  1e3 * (statistics.median(x[3] for x in sel) + statistics.median(x[4] for x in sel))))
    print('   at the end: sent %d, painted %d, %.2f s to catch up' % (
        r['painter']['sent_at_end'], r['painter']['done_at_end'], r['painter']['drain_s']))
