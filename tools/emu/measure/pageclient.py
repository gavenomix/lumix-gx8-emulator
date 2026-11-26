"""Stand-in for the bench page's two polling loops (bench_page.html), in its own process.

  pollFrame: GET /frame; if the number changed, GET /screen.png?f=N; then wait 120 ms.
  poll:      GET /state; if picture.frames changed, GET /screen.png?f=N; then wait 400 ms.
Logs every picture fetched (wall time when its bytes were all read, frame number, size).
Stops when the server stops answering; writes the log as JSON.

Run:  python -P pageclient.py <port> <log.json>
"""
import json
import sys
import threading
import time
import urllib.request


def main():
    port, out = int(sys.argv[1]), sys.argv[2]
    base = 'http://127.0.0.1:%d' % port
    log = {'pics': [], 'frame_polls': [], 'state_polls': [], 'errors': 0}
    last = [0]
    lock = threading.Lock()
    dead = threading.Event()

    def get(path):
        with urllib.request.urlopen(base + path, timeout=5) as r:
            return r.read()

    def picture(n, via):
        t0 = time.time()
        try:
            data = get('/screen.png?f=%d' % n)
        except Exception:
            return
        with lock:
            log['pics'].append((time.time(), n, len(data), via, round(time.time() - t0, 4)))

    def poll_frame():
        fails = 0
        while not dead.is_set():
            t0 = time.time()
            try:
                n = json.loads(get('/frame'))['frames']
                fails = 0
                with lock:
                    log['frame_polls'].append((t0, round(time.time() - t0, 4), n))
                    new = n and n != last[0]
                    if new:
                        last[0] = n
                if new:
                    picture(n, 'frame')
            except Exception:
                fails += 1
                log['errors'] += 1
                if fails >= 5:
                    dead.set()
            time.sleep(0.120)

    def poll_state():
        while not dead.is_set():
            t0 = time.time()
            try:
                s = json.loads(get('/state'))
                n = (s.get('picture') or {}).get('frames')
                with lock:
                    log['state_polls'].append((t0, round(time.time() - t0, 4), n))
                    new = n and n != last[0]
                    if new:
                        last[0] = n
                if new:
                    picture(n, 'state')
            except Exception:
                pass
            time.sleep(0.400)

    threads = [threading.Thread(target=poll_frame, daemon=True), threading.Thread(target=poll_state, daemon=True)]
    for t in threads:
        t.start()
    dead.wait()
    with open(out, 'w') as f:
        json.dump(log, f)


if __name__ == '__main__':
    main()
