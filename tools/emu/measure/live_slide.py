"""Measure: what does the bench page get to see when the "<" tab is touched?   [EMU, live bench]

Starts the real bench (bench.py) on a private port, waits until it is on the shooting screen,
then acts like the page: touch down at (700, 315), up 80 ms later, and from then on the
page's own loop (long-poll /frame?after=N, then GET /screen.png). For every picture that
arrives: real seconds since the touch, the picture's number, how many firmware frames it
holds (from /state, sampled), and whether it differs from the one before.
The body opens that tab "near instantaneous" and smoothly [owner, by eye]; the firmware
draws it as 6 frames in 0.2 pretend s [EMU].

Nothing is saved (--no-save); the bench writes its usual files under dev/viewer/out/.
Run:  C:/Python314/python -P live_slide.py [--port 8739] [--taps 3] [--bench-args "..."]
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
EMU = os.path.dirname(HERE)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--port', type=int, default=8739)
    ap.add_argument('--taps', type=int, default=3)
    ap.add_argument('--watch', type=float, default=2.5, help='real seconds watched after each touch')
    ap.add_argument('--bench-args', default='')
    a = ap.parse_args()
    base = 'http://127.0.0.1:%d' % a.port

    def get(path, timeout=15):
        with urllib.request.urlopen(base + path, timeout=timeout) as r:
            return r.read()

    def post(obj):
        req = urllib.request.Request(base + '/input', data=json.dumps(obj).encode(),
                                     headers={'Content-Type': 'application/json'})
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.read()

    def state():
        return json.loads(get('/state'))

    proc = subprocess.Popen([sys.executable, '-P', os.path.join(EMU, 'bench.py'), '--port', str(a.port), '--no-save']
                            + a.bench_args.split(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        t0 = time.time()
        s = {}
        while True:
            try:
                s = state()
                if s.get('status') == 'running' and s.get('virt', 0) > 1.6:
                    break
            except Exception:                       # noqa: BLE001
                pass
            if proc.poll() is not None or time.time() - t0 > 240:
                raise SystemExit('bench did not come up (status %r)' % s.get('status'))
            time.sleep(0.5)
        print('bench up after %.0f real s at %.2f pretend s; speed shown %s turns a real s' % (
            time.time() - t0, s['virt'], s.get('speed')), flush=True)
        time.sleep(3)

        samples = []                                # (real time, pretend s, frames in the picture)
        stop = threading.Event()

        def sampler():
            while not stop.is_set():
                try:
                    st = state()
                    samples.append((time.time(), st.get('virt'), (st.get('picture') or {}).get('frames')))
                except Exception:                   # noqa: BLE001
                    pass
                time.sleep(0.05)
        threading.Thread(target=sampler, daemon=True).start()

        for tap in range(a.taps):
            n = json.loads(get('/frame'))['frames']
            v0 = state().get('virt')
            t_tap = time.time()
            post({'type': 'touch', 'action': 'down', 'x': 700, 'y': 315})
            threading.Timer(0.08, lambda: post({'type': 'touch', 'action': 'up'})).start()
            rows, last = [], None
            while time.time() - t_tap < a.watch:
                try:
                    f = json.loads(get('/frame?after=%d' % n, timeout=a.watch))['frames']
                except Exception:                   # noqa: BLE001
                    break
                if f != n:
                    n = f
                    png = get('/screen.png?f=%d' % n)
                    h = hashlib.md5(png).hexdigest()[:8]
                    rows.append((time.time() - t_tap, n, h != last))
                    last = h
            v1 = state().get('virt')
            new = [r for r in rows if r[2]]
            print('\ntouch %d: pretend clock %.2f -> %.2f in %.1f real s (%.2f pretend s per real s)' % (
                tap + 1, v0, v1, a.watch, (v1 - v0) / a.watch))
            print('   pictures that reached the page: %d (%d different from the one before)' % (len(rows), len(new)))
            print('   arrival, real s after the touch: ' + '  '.join('%.2f' % r[0] for r in new))
            if len(new) > 1:
                gaps = [y[0] - x[0] for x, y in zip(new, new[1:])]
                print('   first change after %.2f s, last after %.2f s; gaps between changes: longest %.2f s, median %.2f s' % (
                    new[0][0], new[-1][0], max(gaps), sorted(gaps)[len(gaps) // 2]))
            time.sleep(0.4)
            tm = state().get('timing') or {}
            puts = [t - t_tap for t in tm.get('put', []) if t_tap <= t <= t_tap + a.watch]
            pics = [(f, t - t_tap) for f, t in tm.get('pic', []) if t_tap <= t <= t_tap + a.watch + 0.3]
            if puts:
                print('   frame finished by the emulator, real s after the touch: ' + '  '.join('%.2f' % t for t in puts))
                print('   picture stored by the painter (frames in it @ s):          ' + '  '.join('%d@%.2f' % ft for ft in pics))
            fr = [s for s in samples if t_tap <= s[0] <= t_tap + a.watch and s[2] is not None]
            if fr:
                print('   firmware frames painted in that time: %d (picture count %d -> %d)' % (fr[-1][2] - fr[0][2], fr[0][2], fr[-1][2]))
            time.sleep(2.5)                         # the tab closes by itself? leave time before the next touch
        stop.set()
    finally:
        proc.terminate()


if __name__ == '__main__':
    main()
