"""Live check of the real bench.py on port 8739: acts like the page (long-poll /frame?after=N,
then GET /screen.png), taps MENU and Up, counts distinct pictures per real second while the
description scrolls, and the pretend clock's speed from /state."""
import json
import sys
import time
import urllib.request

B = 'http://127.0.0.1:8739'


def get(path, timeout=15):
    with urllib.request.urlopen(B + path, timeout=timeout) as r:
        return r.read()


def post(obj):
    req = urllib.request.Request(B + '/input', data=json.dumps(obj).encode(),
                                 headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=15) as r:
        return r.read()


def state():
    return json.loads(get('/state'))


# wait for the bench
t0 = time.time()
while True:
    try:
        s = state()
        if s.get('ready') or (s.get('picture') or {}).get('frames'):
            break
    except Exception:
        pass
    if time.time() - t0 > 180:
        print('bench did not come up'); sys.exit(1)
    time.sleep(1)
print('up after %.0f s; state keys: %s' % (time.time() - t0, sorted(s.keys())))
print({k: s[k] for k in s if k not in ('controls', 'log')})
time.sleep(8)
s = state()
print({k: s[k] for k in s if k not in ('controls', 'log')})


def watch(seconds, label):
    n = json.loads(get('/frame'))['frames']
    pics = 0
    sizes = []
    first = n
    t = time.time()
    while time.time() - t < seconds:
        f = json.loads(get('/frame?after=%d' % n, timeout=20))['frames']
        if f != n:
            n = f
            png = get('/screen.png?f=%d' % n)
            assert png[:8] == b'\x89PNG\r\n\x1a\n', 'not a PNG'
            sizes.append(len(png))
            pics += 1
    dt = time.time() - t
    print('%s: %.1f s, %d pictures (%.1f per s), frames %d -> %d (%.1f per s), PNG bytes median %s'
          % (label, dt, pics, pics / dt, first, n, (n - first) / dt,
             sorted(sizes)[len(sizes) // 2] if sizes else '-'))
    return png if sizes else None


watch(4, 'idle shooting screen')
print('tap menu:', post({'type': 'tap', 'id': sys.argv[1] if len(sys.argv) > 1 else 'menu'}))
watch(4, 'after MENU')
print('tap up:', post({'type': 'tap', 'id': 'up'}))
time.sleep(2)
png = watch(8, 'scrolling description')
if png:
    open(sys.argv[2] if len(sys.argv) > 2 else 'live_menu.png', 'wb').write(png)
s = state()
print({k: s[k] for k in s if k not in ('controls', 'log')})
