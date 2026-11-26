"""Measure: what does the painter spend on the frames of the touch-tab slide?   [EMU]

Runs the rig to the shooting screen, painting every frame as the bench's painter process
does (vgrender.Renderer, then the 720 x 480 picture as PNG). Keeps the painter's state from
just before the "<" tab is touched and the drawing calls of the frames after it, then
paints those frames again from that state, several times:
  * per frame: drawing calls, seconds in Renderer.call, seconds for picture + PNG,
  * the calls by OpenVG name with their time,
  * with --profile: Python's profiler over one pass.
A frame the painter has painted before is cheaper (it keeps finished stroke coverages), so
the FIRST pass is the one the bench shows; later passes are printed beside it.
The recording is kept in the scratch file given with --keep, for replays without the rig.

Run:  C:/Python314/python -P paint_slide.py [--profile] [--keep file.pkl] [--from file.pkl]
"""
import argparse
import collections
import cProfile
import inspect            # noqa: F401
import io
import os
import pickle
import pstats
import sys
import time

os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
EMU = os.path.dirname(HERE)
CLOCK = 27e6
CROP, BG = (0, 0, 720, 480), (48, 48, 48)


def record(window):
    import unicorn                                   # noqa: F401
    import bench
    import vgrender
    rig = bench.Rig()
    m = rig.m
    r = vgrender.Renderer(1024, 768)
    frames = []                                      # the slide's frames, each a list of records
    state = {'blob': None, 'keep': False}

    def step():
        rig.controls.pump()
        rig.touch.pump()
        stop = m.run(5, until=rig.until)
        calls = rig.vg.calls
        cuts = [i for i, c in enumerate(calls) if c['name'] == 'eglSwapBuffers']
        last = 0
        for cut in cuts:
            frame = calls[last:cut + 1]
            last = cut + 1
            if state['keep']:
                frames.append(frame)
            else:
                for rec in frame:
                    try:
                        r.call(rec)
                    except Exception:                # noqa: BLE001
                        pass
        del calls[:last]
        if not stop.startswith('turn budget'):
            raise SystemExit('machine stopped: %s' % stop)

    def now():
        return m.timers.clock / CLOCK
    while not rig.keys_ready():
        step()
    t = now()
    while now() < t + 1.2:
        step()
    state['blob'] = pickle.dumps(r, protocol=pickle.HIGHEST_PROTOCOL)
    state['keep'] = True
    start = now()
    rig.touch.press(700, 315)
    up = False
    while now() < start + window:
        if not up and now() >= start + 0.08:
            rig.touch.release()
            up = True
        step()
    return state['blob'], frames


def paint(blob, frames, by_name=None):
    """One pass. Returns [(calls, seconds drawing, seconds picture + PNG, PNG bytes)]."""
    import vgrender
    r = pickle.loads(blob)
    out = []
    for frame in frames:
        t0 = time.perf_counter()
        for rec in frame:
            t1 = time.perf_counter()
            try:
                r.call(rec)
            except Exception:                        # noqa: BLE001
                pass
            if by_name is not None:
                e = by_name[rec['name']]
                e[0] += 1
                e[1] += time.perf_counter() - t1
        t2 = time.perf_counter()
        buf = io.BytesIO()
        r.picture(crop=CROP, bg=BG).save(buf, format='PNG', compress_level=vgrender.PNG_LEVEL)
        out.append((len(frame), t2 - t0, time.perf_counter() - t2, len(buf.getvalue())))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--window', type=float, default=0.5)
    ap.add_argument('--passes', type=int, default=3)
    ap.add_argument('--profile', action='store_true')
    ap.add_argument('--keep')
    ap.add_argument('--from', dest='src')
    a = ap.parse_args()
    sys.path.insert(0, EMU)
    if a.src:
        blob, frames = pickle.load(open(a.src, 'rb'))
    else:
        blob, frames = record(a.window)
        if a.keep:
            pickle.dump((blob, frames), open(a.keep, 'wb'), protocol=pickle.HIGHEST_PROTOCOL)
    print('%d frames after the touch, %d drawing calls; painter state %d KB' % (
        len(frames), sum(map(len, frames)), len(blob) // 1024))
    by_name = collections.defaultdict(lambda: [0, 0.0])
    passes = [paint(blob, frames, by_name if i == 0 else None) for i in range(a.passes)]
    print('frame  calls   pass 1: draw + picture = total ms      later passes, total ms')
    for i in range(len(frames)):
        n, d, p, size = passes[0][i]
        print('%5d  %5d   %7.1f + %5.1f = %7.1f  (PNG %d KB)    %s' % (
            i + 1, n, d * 1e3, p * 1e3, (d + p) * 1e3, size // 1024,
            '  '.join('%.1f' % ((x[i][1] + x[i][2]) * 1e3) for x in passes[1:])))
    print('all    %5d   %7.1f + %5.1f = %7.1f ms              %s' % (
        sum(x[0] for x in passes[0]), sum(x[1] for x in passes[0]) * 1e3, sum(x[2] for x in passes[0]) * 1e3,
        sum(x[1] + x[2] for x in passes[0]) * 1e3, '  '.join('%.1f' % (sum(y[1] + y[2] for y in x) * 1e3) for x in passes[1:])))
    print('\npass 1 by drawing call (count, ms):')
    for name, (n, t) in sorted(by_name.items(), key=lambda kv: -kv[1][1])[:12]:
        print('   %-28s %6d  %8.1f' % (name, n, t * 1e3))
    if a.profile:
        pr = cProfile.Profile()
        pr.enable()
        paint(blob, frames)
        pr.disable()
        s = io.StringIO()
        pstats.Stats(pr, stream=s).sort_stats('cumulative').print_stats(28)
        print(s.getvalue()[:6000])


if __name__ == '__main__':
    main()
