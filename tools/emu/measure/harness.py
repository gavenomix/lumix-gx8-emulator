"""Scratch harness: where does the time of the scrolling menu description go?  MEASURE ONLY.

Drives bench.Rig (card in, C core, the bench's defaults) from the bench's saved state, with
the bench's own main loop copied here, and times the same pretend windows in several modes:

  off    drawing-call logger hooks deleted (only its eglSwapBuffers hook kept, to count frames)
  noop   logger hooks installed, Log.on_call / on_return replaced by do-nothing functions
  on     logger as the bench has it; finished frames cut and dropped (no painter)
  bench  logger + painter process + /state publish + HTTP server (port 8739), as bench.main

Phases (pretend seconds): warm, idle (shooting screen), open (taps at its start), scroll.
Nothing is written into the project tree: bench.OUT is pointed at ./out, no state is saved.

Run:  C:/Python314/python -P harness.py --mode on --tag r1 [--client] [--profile] [--counts]
                                        [--record file.pkl] [--taps menu,down] [--scroll 4]
"""
import argparse
import collections
import cProfile
import inspect            # noqa: F401  (pulls in Python's own `dis` before tools/re is on the path)
import io
import json
import multiprocessing    # noqa: F401
import os
import pickle
import pstats
import queue
import subprocess
import sys
import threading
import time

os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
PROJ = os.path.normpath(os.path.join(HERE, '..', '..', '..'))
EMU = os.path.join(PROJ, 'tools', 'emu')
STATE = os.path.join(PROJ, 'dev', 'viewer', 'out', 'state', 'bench_P.state')
OUTDIR = os.path.join(HERE, 'out')
RESULTS = os.path.join(HERE, 'results')
SCREEN_WORD = 0x1C6DBC8


class Shared(dict):
    """The bench's `shared` dict; notes when the painter thread stores a new picture."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.pics = []

    def __setitem__(self, k, v):
        if k == 'picture':
            self.pics.append((time.time(), v['frames'], v['calls'], len(self.get('png') or b'')))
        super().__setitem__(k, v)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--mode', default='on', choices=['off', 'noop', 'on', 'bench'])
    ap.add_argument('--tag', default='x')
    ap.add_argument('--warm', type=float, default=0.3)
    ap.add_argument('--idle', type=float, default=1.5)
    ap.add_argument('--open', type=float, default=1.5)
    ap.add_argument('--scroll', type=float, default=4.0)
    ap.add_argument('--taps', default='menu')
    ap.add_argument('--record')
    ap.add_argument('--profile', action='store_true')
    ap.add_argument('--counts', action='store_true')
    ap.add_argument('--client', action='store_true')
    ap.add_argument('--port', type=int, default=8739)
    ap.add_argument('--fresh', action='store_true')
    a = ap.parse_args()
    os.makedirs(OUTDIR, exist_ok=True)
    os.makedirs(RESULTS, exist_ok=True)

    sys.path.insert(0, EMU)
    import unicorn
    from unicorn import UC_HOOK_CODE
    import bench
    import gx8smp
    import snapshot
    import vglog
    import vgnames
    bench.OUT = OUTDIR                       # Painter._answers writes screen.png there

    # ---- catch the logger's hook handles, so that 'off' can delete them ----
    handles = []
    orig_attach = vglog.attach

    def attach(m, returns='all'):
        Uc = unicorn.Uc
        orig = Uc.hook_add

        def hook_add(self, htype, cb, *args, **kw):
            h = orig(self, htype, cb, *args, **kw)
            handles.append((self, h, kw.get('begin')))
            return h
        Uc.hook_add = hook_add
        try:
            return orig_attach(m, returns)
        finally:
            Uc.hook_add = orig
    vglog.attach = attach

    if a.counts:                             # every register access through Python: machine.mmio counts all
        orig_init = gx8smp.Machine.__init__

        def init(self, *args, **kw):
            kw.setdefault('hw_in_python', True)
            orig_init(self, *args, **kw)
        gx8smp.Machine.__init__ = init

    t_build = time.perf_counter()
    rig = bench.Rig()
    m = rig.m
    info = {'mode': a.mode, 'tag': a.tag, 'core_kind': m.core_kind, 'irq_mode': m.irq_mode,
            'vg_hooks_per_core': len(handles) // len(m.cores), 'vg_return_sites': rig.vg.return_sites,
            'wfi_sites': len(m.wfi), 'mpidr_sites': len(m.mpidr), 'args': vars(a)}
    if a.mode == 'off':                      # before any code runs (nothing is translated yet)
        kept = 0
        for uc, h, begin in handles:
            if begin == vgnames.SWAP:
                kept += 1
            else:
                uc.hook_del(h)
        info['vg_hooks_kept'] = kept

    blob, loaded = None, False
    if not a.fresh:
        try:
            extra = snapshot.load(STATE, m, rig.roots())
            blob, loaded = extra['painter'], True
        except ValueError as e:
            info['state_refused'] = str(e)
    info['loaded_state'] = loaded
    info['build_and_load_s'] = round(time.perf_counter() - t_build, 2)
    if a.mode == 'noop':
        rig.vg.on_call = lambda uc, addr: None
        rig.vg.on_return = lambda uc, addr: None

    counters = collections.Counter()
    if a.counts:
        vg = rig.vg
        oc, orr, osw = vg.on_call, vg.on_return, vg.on_swap

        def c_call(uc, addr):
            counters['vg_call'] += 1
            oc(uc, addr)

        def c_ret(uc, addr):
            counters['vg_return_hook'] += 1
            orr(uc, addr)

        def c_swap(uc):
            counters['vg_swap'] += 1
            osw(uc)
        vg.on_call, vg.on_return, vg.on_swap = c_call, c_ret, c_swap
        for c in m.cores:                    # how often is the core number read? (extra hooks: untimed run)
            def mk(n):
                def hit(uc, addr, size, _):
                    counters['mpidr_read_core%d' % n] += 1
                return hit
            fn = mk(c.n)
            for addr, _thumb, _reg in m.mpidr:
                c.uc.hook_add(UC_HOOK_CODE, fn, begin=addr, end=addr)

    # ---- the bench's parts ----
    shared = Shared({'lock': threading.Lock(), 'state': b'{"status":"starting"}', 'png': None})
    cmds = queue.Queue()
    painter = srv = client = None
    puts = []
    frames_rec = []
    if a.mode == 'bench':
        from http.server import ThreadingHTTPServer
        srv = ThreadingHTTPServer(('127.0.0.1', a.port), bench.make_handler(shared, cmds))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        painter = bench.Painter(shared)
        painter.start()
        if blob is not None:
            painter.load(blob)
        t0 = time.time()
        painter.idle.wait(120)               # the child has started and holds the saved picture
        info['painter_start_s'] = round(time.time() - t0, 2)
        if a.client:
            client_log = os.path.join(RESULTS, 'client_%s_%s.json' % (a.mode, a.tag))
            client = subprocess.Popen([sys.executable, '-P', os.path.join(HERE, 'pageclient.py'),
                                       str(a.port), client_log])
            time.sleep(1.0)

    def now():
        return m.timers.clock / 27e6

    flags = {'paused': False}
    st = {'last_frame': rig.vg.frame, 'last_pub': 0.0, 'speed': 0.0, 't0': time.time(), 'turn0': m.turn}
    events = []                              # (phase, pretend s, wall s, calls in the cut, swaps in it)
    phases = collections.OrderedDict()
    mmio_before = {}

    def mmio_counts():
        return {k: e['n'] for k, e in m.mmio.items()}

    def publish():
        s = bench.build_state(rig, 'running', flags['paused'], shared, st['speed'])
        s['notes'] = []
        body = json.dumps(s).encode()
        with shared['lock']:
            shared['state'] = body

    def run_phase(name, dur=None, until=None, taps=()):
        pc = time.perf_counter
        ph = {'t_run': 0.0, 't_msgs': 0.0, 't_put': 0.0, 't_pub': 0.0, 'pubs': 0, 'frames': 0,
              'swaps': 0, 'calls': 0, 'iters': 0, 'msgs': 0}
        clock0, turn0, frame0, skips0 = now(), m.turn, rig.vg.frame, m.idle_skips
        insns0 = [c.insns for c in m.cores]
        irqs0 = [c.irqs_taken for c in m.cores]
        cnt0 = dict(counters)
        mm0 = mmio_counts() if a.counts else None
        for t in taps:
            rig.controls.tap(t)
        t_end = clock0 + dur if dur is not None else None
        wall0, real0 = time.time(), pc()
        while True:
            if t_end is not None and now() >= t_end:
                break
            if until is not None and until():
                break
            ph['iters'] += 1
            if a.mode == 'bench':
                while not cmds.empty():
                    bench.apply(rig, cmds.get(), flags)
            rig.controls.pump()
            t1 = pc()
            stop = m.run(5, until=rig.until)
            t2 = pc()
            ph['msgs'] += len(rig.count_messages())
            t3 = pc()
            ph['t_run'] += t2 - t1
            ph['t_msgs'] += t3 - t2
            if rig.vg.frame != st['last_frame']:
                nsw = rig.vg.frame - st['last_frame']
                st['last_frame'] = rig.vg.frame
                calls = rig.vg.calls
                cut = max(i for i, r in enumerate(calls) if r['name'] == 'eglSwapBuffers') + 1
                if painter:
                    painter.put(calls[:cut])
                    puts.append((time.time(), painter.sent, cut, now()))
                elif a.record:
                    frames_rec.append((name, now(), calls[:cut]))
                del calls[:cut]
                ph['t_put'] += pc() - t3
                ph['frames'] += 1
                ph['swaps'] += nsw
                ph['calls'] += cut
                events.append((name, round(now(), 5), time.time(), cut, nsw))
            if not stop.startswith('turn budget'):
                raise RuntimeError('machine stopped: %s' % stop)
            if a.mode == 'bench':
                t4 = time.time()
                if t4 - st['last_pub'] > 0.25:
                    st['speed'] = round((m.turn - st['turn0']) / (t4 - st['t0']), 1) if t4 > st['t0'] else 0.0
                    st['t0'], st['turn0'], st['last_pub'] = t4, m.turn, t4
                    t5 = pc()
                    publish()
                    ph['t_pub'] += pc() - t5
                    ph['pubs'] += 1
        real = pc() - real0
        ph.update(real=real, wall0=wall0, wall1=time.time(), pretend=now() - clock0, clock0=clock0,
                  clock1=now(), turn0=turn0, turn1=m.turn, turns=m.turn - turn0,
                  frame_no=rig.vg.frame, idle_skips=m.idle_skips - skips0,
                  insns=[c.insns - i for c, i in zip(m.cores, insns0)],
                  irqs=[c.irqs_taken - i for c, i in zip(m.cores, irqs0)],
                  screen_word=int.from_bytes(m.ram[SCREEN_WORD:SCREEN_WORD + 2], 'little'),
                  speed=(now() - clock0) / real if real else 0.0)
        if a.counts:
            mm1 = mmio_counts()
            d = collections.Counter()
            top = collections.Counter()
            for (addr, kind), n in mm1.items():
                dn = n - mm0.get((addr, kind), 0)
                if not dn:
                    continue
                dev = m.device(addr)
                label = type(dev).__name__ if dev is not None else ('pin' if addr in m.pins else 'plain/other')
                d[label] += dn
                top['%#010x %s %s' % (addr, kind, label)] += dn
            ph['hw_by_device'] = dict(d.most_common())
            ph['hw_top'] = top.most_common(25)
            ph['counters'] = {k: v - cnt0.get(k, 0) for k, v in counters.items()}
        phases[name] = ph
        print('%-7s %-6s pretend %.3f s in %.3f real s = %.3f pretend/real (%.2fx slower)  frames %d swaps %d '
              'calls %d  turns %d  screen %#06x' % (a.mode, name, ph['pretend'], real, ph['speed'],
                                                    1 / ph['speed'] if ph['speed'] else 0, ph['frames'],
                                                    ph['swaps'], ph['calls'], ph['turns'], ph['screen_word']),
              flush=True)
        return ph

    if not loaded:                           # power-on boot, as the bench does without a state
        run_phase('boot', until=lambda: rig.keys_ready() and now() >= 0.6 and not (
            rig.controls.tapping or rig.controls.taps or rig.controls.held))
    info['clock_start'] = now()
    info['turn_start'] = m.turn
    run_phase('warm', a.warm)
    run_phase('idle', a.idle)
    run_phase('open', a.open, taps=[t for t in a.taps.split(',') if t])
    prof = None
    if a.profile:
        prof = cProfile.Profile()
        prof.enable()
    run_phase('scroll', a.scroll)
    if prof:
        prof.disable()
        out = io.StringIO()
        ps = pstats.Stats(prof, stream=out)
        ps.sort_stats('cumulative').print_stats(45)
        ps.sort_stats('tottime').print_stats(45)
        with open(os.path.join(RESULTS, 'profile_%s_%s.txt' % (a.mode, a.tag)), 'w') as f:
            f.write(out.getvalue())

    res = {'info': info, 'phases': phases, 'events': events}
    if painter:
        sent_end, done_end, t_end = painter.sent, painter.done, time.time()
        painter.idle.wait(120)
        res['painter'] = {'sent_at_end': sent_end, 'done_at_end': done_end,
                          'drain_s': round(time.time() - t_end, 3), 'puts': puts, 'pics': shared.pics}
        painter.inq.put(('stop', None))
    if srv:
        time.sleep(0.5)                      # let the page client see the last picture
        srv.shutdown()
        srv.server_close()
    if client:
        try:
            client.wait(20)
        except subprocess.TimeoutExpired:
            client.kill()
    if a.record:
        with open(a.record, 'wb') as f:
            pickle.dump({'blob': blob, 'frames': frames_rec}, f, protocol=pickle.HIGHEST_PROTOCOL)
    with open(os.path.join(RESULTS, '%s_%s.json' % (a.mode, a.tag)), 'w') as f:
        json.dump(res, f, indent=1, default=str)
    print('final: turn %d clock %.5f frame %d' % (m.turn, now(), rig.vg.frame), flush=True)


if __name__ == '__main__':
    main()
