"""Painter replay: time vgrender on the frames a harness run recorded (--record), offline.

Seeds the Renderer from the bench state's painter blob (so handles and images exist), then
for every recorded frame times  r.call over its records  and  r.save (compose + crop + PNG)
separately, plus pickle.dumps of the frame's records (what Painter.put sends through the
queue). Writes a few PNGs to ./out for looking at.

Run:  C:/Python314/python -P replay.py explore.pkl [png every N frames]
"""
import io
import os
import pickle
import statistics
import sys
import time

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
EMU = os.path.normpath(os.path.join(HERE, '..'))


def stats(xs):
    xs = sorted(xs)
    return 'min %.1f  median %.1f  mean %.1f  max %.1f ms (n=%d)' % (
        xs[0] * 1e3, statistics.median(xs) * 1e3, statistics.fmean(xs) * 1e3, xs[-1] * 1e3, len(xs))


def main():
    sys.path.insert(0, EMU)
    import numpy as np
    import vgrender
    every = int(sys.argv[2]) if len(sys.argv) > 2 else 0
    d = pickle.load(open(sys.argv[1], 'rb'))
    if d['blob'] is not None:
        r, frames, calls = pickle.loads(d['blob'])
        print('painter state from the saved bench state: %d frames, %d calls painted before' % (frames, calls))
    else:
        r = vgrender.Renderer(1024, 768)
    crop, bg = (0, 0, 720, 480), (48, 48, 48)
    os.makedirs(os.path.join(HERE, 'out'), exist_ok=True)
    rows = {}
    last_png = None
    distinct = {}
    for i, (phase, clk, recs) in enumerate(d['frames']):
        t0 = time.perf_counter()
        blob = pickle.dumps(recs, protocol=pickle.HIGHEST_PROTOCOL)
        t1 = time.perf_counter()
        pickle.loads(blob)
        t2 = time.perf_counter()
        for rec in recs:
            try:
                r.call(rec)
            except Exception as e:
                r.skipped['error: %s' % type(e).__name__] += 1
        t3 = time.perf_counter()
        buf = io.BytesIO()
        buf.name = 'screen.png'
        r.save(buf, crop=crop, bg=bg)
        t4 = time.perf_counter()
        png = buf.getvalue()
        changed = png != last_png
        last_png = png
        rows.setdefault(phase, []).append((t3 - t2, t4 - t3, t1 - t0, t2 - t1, len(blob), len(recs), len(png), changed))
        if changed:
            distinct[phase] = distinct.get(phase, 0) + 1
        if every and (i % every == 0 or phase != 'scroll' and len(recs) > 200):
            with open(os.path.join(HERE, 'out', 'frame_%03d_%s_%.2f.png' % (i, phase, clk)), 'wb') as f:
                f.write(png)
    for phase, xs in rows.items():
        print('== %s: %d frames, %d with a picture different from the one before' % (phase, len(xs), distinct.get(phase, 0)))
        print('   records per frame: min %d median %d max %d' % (min(x[5] for x in xs), statistics.median(x[5] for x in xs), max(x[5] for x in xs)))
        print('   paint (r.call):      %s' % stats([x[0] for x in xs]))
        print('   save (PNG encode):   %s' % stats([x[1] for x in xs]))
        print('   paint + save:        %s' % stats([x[0] + x[1] for x in xs]))
        print('   pickle.dumps:        %s' % stats([x[2] for x in xs]))
        print('   pickle.loads:        %s' % stats([x[3] for x in xs]))
        print('   pickle size: median %d bytes; PNG size: median %d bytes' % (
            statistics.median(x[4] for x in xs), statistics.median(x[6] for x in xs)))
    # where does the save time go? (one frame, parts timed apart)
    t0 = time.perf_counter()
    a = r.img[:, :, 3:4]
    rgb = r.img[:, :, :3] * a + np.array(bg, dtype=np.float32)[None, None, :] / 255.0 * (1 - a)
    arr = (np.clip(rgb, 0, 1) * 255 + 0.5).astype(np.uint8)
    t1 = time.perf_counter()
    from PIL import Image
    im = Image.fromarray(arr, 'RGB').crop((0, 0, 720, 480))
    b = io.BytesIO()
    t2 = time.perf_counter()
    im.save(b, 'PNG')
    t3 = time.perf_counter()
    im.save(io.BytesIO(), 'PNG', compress_level=1)
    t4 = time.perf_counter()
    print('save, parts: compose 1024x768 float %.1f ms, PNG encode 720x480 %.1f ms (compress_level=1: %.1f ms)' % (
        (t1 - t0) * 1e3, (t3 - t2) * 1e3, (t4 - t3) * 1e3))
    print('painted: %s' % dict(r.painted.most_common(8)))
    print('skipped: %s' % dict(r.skipped.most_common(8)))


if __name__ == '__main__':
    main()
