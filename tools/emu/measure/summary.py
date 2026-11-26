"""Summary of the harness runs in ./results.   Run: C:/Python314/python -P summary.py"""
import bisect
import collections
import glob
import json
import os
import statistics

HERE = os.path.dirname(os.path.abspath(__file__))
RES = os.path.join(HERE, 'results')


def spread(xs):
    if not xs:
        return 'n/a'
    mean = statistics.fmean(xs)
    return '%.3f (min %.3f max %.3f, spread %.0f%%, n=%d)' % (mean, min(xs), max(xs),
                                                             100 * (max(xs) - min(xs)) / mean if mean else 0, len(xs))


def load(pattern):
    out = []
    for fn in sorted(glob.glob(os.path.join(RES, pattern))):
        r = json.load(open(fn))
        r['file'] = os.path.basename(fn)
        out.append(r)
    return out


def main():
    groups = collections.OrderedDict([
        ('off   (no logger)', load('off_r?.json')),
        ('noop  (hooks, empty)', load('noop_r?.json')),
        ('on    (logger)', load('on_r?.json')),
        ('bench (no page)', load('bench_r?.json')),
        ('bench + page client', load('bench_c?.json')),
    ])
    print('=== emulator speed, pretend seconds per real second ===')
    for phase in ('idle', 'open', 'scroll'):
        print('-- phase %s' % phase)
        for name, runs in groups.items():
            xs = [r['phases'][phase]['speed'] for r in runs]
            print('   %-22s %s   = %.2fx slower than the body' % (name, spread(xs), 1 / statistics.fmean(xs) if xs else 0))
    print('=== is the logger passive? (turn, frame number at the end of each phase must agree) ===')
    sig = collections.defaultdict(set)
    for name, runs in groups.items():
        for r in runs:
            sig[tuple((p, ph['turn1'], ph['frame_no'], round(ph['clock1'], 5)) for p, ph in r['phases'].items())].add(r['file'])
    for s, files in sig.items():
        print('   %s: %s' % (sorted(files), s))
    print('=== frames (firmware redraws ending in eglSwapBuffers) ===')
    for name, runs in groups.items():
        for r in runs[:1]:
            for phase in ('idle', 'open', 'scroll'):
                ph = r['phases'][phase]
                print('   %-22s %-6s %d frame events, %d swaps, %d logged calls in %.3f pretend s = %.1f frames per pretend s' % (
                    name, phase, ph['frames'], ph['swaps'], ph['calls'], ph['pretend'], ph['swaps'] / ph['pretend']))
    print('=== main thread, scroll phase: real seconds per pretend second, by part ===')
    for name, runs in groups.items():
        for key in ('real', 't_run', 't_msgs', 't_put', 't_pub'):
            xs = [r['phases']['scroll'][key] / r['phases']['scroll']['pretend'] for r in runs]
            print('   %-22s %-7s %s' % (name, key, spread(xs)))
        xs = [r['phases']['scroll']['pubs'] / r['phases']['scroll']['real'] for r in runs]
        if any(xs):
            print('   %-22s publishes per real second %s; one publish costs %s ms' % (name, spread(xs), spread(
                [1e3 * r['phases']['scroll']['t_pub'] / r['phases']['scroll']['pubs'] for r in runs if r['phases']['scroll']['pubs']])))
    print('=== painter and page, scroll phase (bench modes) ===')
    for name, runs in groups.items():
        for r in runs:
            if 'painter' not in r:
                continue
            ph = r['phases']['scroll']
            w0, w1 = ph['wall0'], ph['wall1']
            real = w1 - w0
            puts = r['painter']['puts']                      # (wall, sent number, calls, pretend s)
            pics = r['painter']['pics']                      # (wall, painter frame count, calls, png bytes)
            put_times = [p[0] for p in puts]
            base = pics[0][1] if pics else 0
            # painter's frame counter counts paint messages; the first answer is the loaded state
            inwin = [p for p in pics if w0 <= p[0] <= w1]
            steps = [b[1] - a[1] for a, b in zip(pics, pics[1:]) if w0 <= b[0] <= w1]
            gaps = [b[0] - a[0] for a, b in zip(pics, pics[1:]) if w0 <= b[0] <= w1]
            # latency: picture k holds everything up to put number (frames - offset)
            off = puts[0][1] - 1 - (0)                        # sent number of the first put minus one = messages before it
            lat, behind = [], []
            first_frames = None
            for t, frames, _calls, _png in inwin:
                # number of paint messages done = frames; sent numbers include one 'load' message when a state was loaded
                k = frames - (base if False else 0)
                idx = None
                # find the put whose paint count equals `frames`: puts are in order, paint count of put i = i + 1 (+ frames before)
                i = frames - 1 - r['painter'].get('frames_before', 0)
                if 0 <= i < len(puts):
                    lat.append(t - puts[i][0])
                    behind.append(bisect.bisect_right(put_times, t) - (i + 1))
            nput = sum(1 for p in puts if w0 <= p[0] <= w1)
            line = '   %-22s %s: %.2f real s; frames sent %d (%.1f/real s); pictures out %d (%.1f/real s)' % (
                name, r['file'], real, nput, nput / real, len(inwin), len(inwin) / real)
            print(line)
            if steps:
                print('        frames per picture: %s; time between pictures: median %.0f ms, max %.0f ms' % (
                    sorted(collections.Counter(steps).items()), 1e3 * statistics.median(gaps), 1e3 * max(gaps)))
            if lat:
                print('        newest frame in a picture is %.0f ms old when the picture is stored (median; max %.0f ms); '
                      'frames sent but not yet in the picture then: median %d, max %d' % (
                          1e3 * statistics.median(lat), 1e3 * max(lat), statistics.median(behind), max(behind)))
            print('        at the end of the window: sent %d, painted %d; the painter needed %.2f s more to catch up' % (
                r['painter']['sent_at_end'], r['painter']['done_at_end'], r['painter']['drain_s']))
            cl = os.path.join(RES, 'client_' + r['file'])
            if os.path.exists(cl):
                c = json.load(open(cl))
                cp = [p for p in c['pics'] if w0 <= p[0] <= w1]
                fp = [p for p in c['frame_polls'] if w0 <= p[0] <= w1]
                sp = [p for p in c['state_polls'] if w0 <= p[0] <= w1]
                cg = [b[0] - a[0] for a, b in zip(cp, cp[1:])]
                print('        page client: %d /frame polls (%.1f/s, answer in %.1f ms median), %d /state polls (answer %.1f ms), '
                      '%d picture fetches = %.1f per real second, repeats of the same picture included (fetch %.1f ms median; %s)' % (
                          len(fp), len(fp) / real, 1e3 * statistics.median(p[1] for p in fp) if fp else 0, len(sp),
                          1e3 * statistics.median(p[1] for p in sp) if sp else 0, len(cp), len(cp) / real,
                          1e3 * statistics.median(p[4] for p in cp) if cp else 0,
                          'gap median %.0f ms max %.0f ms' % (1e3 * statistics.median(cg), 1e3 * max(cg)) if cg else ''))
                fs = [b[1] - a[1] for a, b in zip(cp, cp[1:])]
                print('        scroll steps between two pictures on the page: %s' % sorted(collections.Counter(fs).items()))


if __name__ == '__main__':
    main()
