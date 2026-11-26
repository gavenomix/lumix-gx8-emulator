"""Watch the emulator run: a page in your browser that refreshes by itself.

Runs the Stage 3 emulator (with the fake-frames experiment, see exp_frames.py) and rewrites
one HTML file every few turns:

    dev/viewer/out/index.html        (open it in a browser; it reloads every 2 seconds)

The page shows: how far the boot has got (a checklist), the four cores, the busiest tasks, the
firmware's own log lines, the last messages between tasks, and the screen: the picture our
painter (vgrender.py) makes from the firmware's drawing calls. The button panel is a
placeholder; the page with working controls is tools/emu/bench.py (since 2026-11-19).

Everything on the page comes from the emulator [EMU]. It is not the camera.

Offline. Run:  C:/Python314/python -P tools/emu/viewer.py [--turns N] [--no-frames] [--no-log]
Stop with Ctrl-C.
"""
import argparse
import html
import os
import struct
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))
import gx8smp  # noqa: E402
import msglog  # noqa: E402
import exp_frames  # noqa: E402
import exp_gfx  # noqa: E402
import gfxlist  # noqa: E402
import exp_jpeg  # noqa: E402
import exp_vd  # noqa: E402
import exp_wake  # noqa: E402
import vglog  # noqa: E402
import vgrender  # noqa: E402
from check_robust import tasks  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
OUT = os.path.join(ROOT, 'dev', 'viewer', 'out')
PLUGINS = [(fn.replace('.bin', ''), base) for fn, base in gx8smp.IMAGE[1:]]

CSS = """
:root{--bg:#f4f5f7;--card:#fff;--ink:#1c2330;--dim:#667085;--line:#dfe3ea;--ok:#12805c;
--wait:#a15c07;--bad:#b42318;--body:#23262d;--key:#343944;--keyink:#e9ecf2;
--mono:ui-monospace,Consolas,Menlo,monospace}
@media (prefers-color-scheme:dark){:root{--bg:#0f1217;--card:#181c24;--ink:#e6e9ef;--dim:#98a2b3;
--line:#2a313d;--ok:#4ad295;--wait:#f5a65b;--bad:#f97066;--body:#1d2027;--key:#2c313b}}
*{box-sizing:border-box}
body{margin:0;padding:20px 16px 40px;background:var(--bg);color:var(--ink);
font:15px/1.5 system-ui,Segoe UI,sans-serif}
.wrap{max-width:1120px;margin:0 auto}
header{display:flex;flex-wrap:wrap;align-items:baseline;gap:6px 14px;margin-bottom:14px}
h1{font-size:20px;margin:0}
.state{font-weight:600}
.dim{color:var(--dim)}
h2{font-size:12px;margin:0 0 8px;color:var(--dim);text-transform:uppercase;letter-spacing:.07em;
font-weight:600}
.hero{display:grid;gap:14px;grid-template-columns:minmax(0,1fr) 250px;align-items:start}
@media (max-width:820px){.hero{grid-template-columns:1fr}}
.camera{background:var(--body);border-radius:14px;padding:14px}
.lcd{background:#000;border-radius:6px;aspect-ratio:3/2;display:flex;align-items:center;
justify-content:center;overflow:hidden;color:#8a93a6;text-align:center;font-size:13px}
.lcd img{width:100%;height:100%;object-fit:contain;display:block}
.lcd div{padding:18px}
.caption{color:#aab2c0;font-size:12.5px;margin-top:10px}
.keys{background:var(--body);border-radius:14px;padding:14px;color:var(--keyink)}
.keys h2{color:#aab2c0}
.pad{display:grid;grid-template-columns:repeat(3,1fr);gap:6px;margin:6px 0 12px}
.row{display:grid;grid-template-columns:repeat(2,1fr);gap:6px;margin-bottom:6px}
button{font:600 12.5px system-ui,Segoe UI,sans-serif;color:var(--keyink);background:var(--key);
border:1px solid #454b58;border-radius:8px;min-height:40px;padding:6px 4px}
button:disabled{opacity:.55}
button.set{border-radius:999px}
.note{font-size:12px;color:#aab2c0;margin:10px 0 0}
.steps{display:flex;flex-wrap:wrap;gap:6px;margin:16px 0 4px;padding:0;list-style:none}
.steps li{background:var(--card);border:1px solid var(--line);border-radius:999px;
padding:4px 11px;font-size:13px}
.steps b{font-weight:600}
.ok{color:var(--ok)}.wait{color:var(--wait)}.bad{color:var(--bad)}
details{background:var(--card);border:1px solid var(--line);border-radius:10px;margin-top:10px;
padding:0 14px}
summary{cursor:pointer;padding:11px 0;font-weight:600}
details>div{padding:0 0 14px}
.two{display:grid;gap:18px;grid-template-columns:repeat(auto-fit,minmax(260px,1fr))}
.mono,pre{font-family:var(--mono);font-size:12.5px}
pre{margin:0;white-space:pre-wrap;word-break:break-word;max-height:320px;overflow:auto}
table{border-collapse:collapse;width:100%}td,th{text-align:left;padding:2px 10px 2px 0;
font-size:13px}th{color:var(--dim);font-weight:500}
.num{font-variant-numeric:tabular-nums}
"""

# The buttons on the page. Not wired to the emulator yet (dev/viewer/BUTTONS_PLAN.md).
KEYS_HTML = """<div class="keys"><h2>Camera buttons</h2>
<div class="pad"><span></span><button disabled>&#9650;</button><span></span>
<button disabled>&#9664;</button><button class="set" disabled>MENU / SET</button>
<button disabled>&#9654;</button>
<span></span><button disabled>&#9660;</button><span></span></div>
<div class="row"><button disabled>DISP.</button><button disabled>Q.MENU</button></div>
<div class="row"><button disabled>Play</button><button disabled>Delete / Back</button></div>
<div class="row"><button disabled>Shutter half</button><button disabled>Shutter full</button></div>
<p class="note">Not connected yet. These will send button presses to the pretend camera.</p>
</div>"""

KEEP_OPEN = """<script>
for (const d of document.querySelectorAll('details')) {
  try { if (localStorage.getItem('open:' + d.id) === '1') d.open = true; } catch (e) {}
  d.addEventListener('toggle', () => {
    try { localStorage.setItem('open:' + d.id, d.open ? '1' : '0'); } catch (e) {}
  });
}
</script>"""


def esc(s):
    return html.escape(str(s))


def page(m, state):
    t = tasks(m)
    names = {'run': 'running', 'sleep': 'asleep (waiting for an interrupt)',
             'spin': 'resting (no task to run)', 'parked': 'stopped itself', 'dead': 'crashed'}
    virt = m.timers.clock / 27e6
    loaded = [n for n, b in PLUGINS if m.ram[b:b + 4] == b'LOAD']
    log_text = ' '.join(l[5] for l in m.fwlog)
    lists = m.engine.jobs
    steps = [
        ('Storage opened and settings loaded', m.ram[0x1C7BB74] == b'\x01', ''),
        ('Plug-ins loaded', len(loaded) == len(PLUGINS), '%d of %d' % (len(loaded), len(PLUGINS))),
        ('LCD switched on (firmware says so)', 'ChangeVFmt return SUCCESS' in log_text
         if m.log_sites else None, '' if m.log_sites else 'needs the log to tell'),
        ('Fake frames switched on', state['armed'], 'experiment, not the camera'
         if state['frames'] else 'off (--no-frames)'),
        ('Live-view start finished', state['armed'] and m.u32(exp_frames.FLAGS + 0x18) == 0, ''),
        ('Drawing orders sent to the graphics chip', bool(lists), '%d list(s)' % len(lists)),
        ('Outline sketch of the drawing orders', bool(state.get('sketch')), 'outlines only'),
        ('Picture painted from the drawing calls', bool(state.get('picture')),
         'our own painter' if state.get('picture') else ''),
        ('Picture checked against the real camera', False, 'needs a photo of the real screen'),
    ]
    li, pills = [], []
    for name, done, note in steps:
        cls, mark = ('ok', 'done') if done else ('wait', 'not yet') if done is not None else ('wait', '?')
        li.append('<tr><td><b class="%s">%s</b></td><td>%s</td><td class="dim">%s</td></tr>' % (
            cls, mark, esc(name), esc(note)))
    for name, done in (('Started up', steps[1][1]), ('Screen on', steps[4][1]),
                       ('Picture', steps[7][1]), ('Checked against camera', steps[8][1])):
        pills.append('<li><b class="%s">%s</b> %s</li>' % (
            'ok' if done else 'wait', 'Yes' if done else 'Not yet', esc(name)))
    cores = ''.join('<tr><td>core %d</td><td class="%s">%s</td><td class="mono">%#x</td></tr>' % (
        c.n, 'bad' if c.state in ('dead', 'parked') else 'ok', esc(names.get(c.state, c.state)),
        c.pc()) for c in m.cores)
    prev = state.get('prev_tasks', {})
    busy = sorted(((n - prev.get(k, 0), n, k) for k, n in t.items() if n), reverse=True)[:12]
    state['prev_tasks'] = t
    task_rows = ''.join('<tr><td>task %s</td><td class="num">%d</td><td class="num">+%d</td></tr>' % (
        k, n, d) for d, n, k in busy)
    fw = '\n'.join('%6d  task %-3s  %s' % (l[0], l[3], l[5][:120]) for l in m.fwlog[-28:]) or (
        '(log is off)' if not m.log_sites else '(nothing yet)')
    msgs = [e for e in state['msgs'] if e[3] not in (3, 5, 7, 8, 0x9C)][-16:]
    mt = '\n'.join('%6d  task %-3s -> task %-3s  id %#x' % (
        e[0], e[2], state['owner'].get(e[3], '?'), e[4][2]) for e in msgs) or '(nothing yet)'
    jobs = m.engine.jobs
    lists = jobs
    sketch = state.get('sketch')
    pic = state.get('picture')
    caption = ''
    if pic:
        screen = '<img src="screen.png?%d" alt="what the pretend camera shows">' % m.turn
        caption = ('Painted from %d drawing calls the firmware made (%d shapes, %d not painted). '
                   'No live image and no card in here. Not checked against the real camera.' % pic)
    elif sketch:
        screen = '<img src="screen.png?%d" style="image-rendering:pixelated" alt="outline sketch">' % m.turn
        caption = 'Outline sketch of drawing list %d of %d (%d shapes). Outlines only.' % (
            sketch[0], len(jobs), sketch[1])
    elif jobs:
        screen = '<div>No picture yet.<br>The firmware has sent %d list(s) of drawing orders.</div>' % len(jobs)
    else:
        screen = '<div>No picture yet.<br>The firmware has not asked for anything to be drawn.</div>'
    done_n = sum(1 for _, d, _ in steps if d)
    return """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="refresh" content="2"><title>GX8 emulator</title><style>%s</style></head><body>
<div class="wrap">
<header><h1>GX8 on the PC</h1><span class="state">%s</span>
<span class="dim">pretend time %.2f s &nbsp;·&nbsp; updated %s &nbsp;·&nbsp; emulator, not the
camera</span></header>
<div class="hero">
<div class="camera"><div class="lcd">%s</div><div class="caption">%s</div></div>
%s
</div>
<ul class="steps">%s</ul>
<details id="steps"><summary>How far it got: %d of %d steps</summary><div><table>%s</table></div></details>
<details id="hood"><summary>Under the hood: cores and tasks</summary><div class="two">
<div><h2>The four cores</h2><table>%s</table>
<p class="dim" style="font-size:12.5px">Turn %d &nbsp;·&nbsp; %d of 210 tasks have run<br>
Interrupts so far: %s</p></div>
<div><h2>Busiest tasks</h2><table><tr><th>task</th><th>runs</th><th>since last update</th></tr>%s
</table></div></div></details>
<details id="fwlog"><summary>The firmware's own log</summary><div><pre>%s</pre></div></details>
<details id="msgs"><summary>Messages between tasks</summary><div><pre>%s</pre></div></details>
</div>%s</body></html>""" % (
        CSS, esc(state['status']), virt, time.strftime('%H:%M:%S'), screen, caption, KEYS_HTML,
        ''.join(pills), done_n, len(steps), ''.join(li), cores, m.turn,
        sum(1 for n in t.values() if n),
        esc(', '.join('%d x%d' % kv for kv in sorted(m.timers.fired.items()))), task_rows,
        esc(fw), esc(mt), KEEP_OPEN)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--turns', type=int, default=200000)
    ap.add_argument('--every', type=int, default=25, help='turns between page updates')
    ap.add_argument('--no-frames', action='store_true', help='do not fake the frame reports')
    ap.add_argument('--no-log', action='store_true', help='faster, but no firmware log')
    a = ap.parse_args()
    os.makedirs(OUT, exist_ok=True)
    path = os.path.join(OUT, 'index.html')
    m = gx8smp.Machine(log=not a.no_log)
    exp_gfx.attach(m)                 # stand-in for the graphics engine ("done" + list capture)
    exp_jpeg.attach(m)                # JPEG block answers "done" (decodes nothing yet)
    exp_vd.attach(m)                  # display tick after the first finished frame
    exp_wake.attach(m)                # normal power-on path (else the first screen is "Sleep Cancel")
    log, owner = msglog.attach(m)
    vg = vglog.attach(m)              # ordered log of the OpenVG calls, painted by vgrender
    state = {'msgs': log, 'owner': owner, 'armed': False, 'frames': not a.no_frames,
             'status': 'starting'}

    def update_sketch():
        jobs = m.engine.jobs
        if len(jobs) == state.get('sketched'):
            return
        state['sketched'] = len(jobs)
        for idx, ch, data in reversed(m.engine.recent):   # newest list that holds outlines
            paths = gfxlist.outlines(gfxlist.parse(data))
            if len(paths) > 1:
                gfxlist.sketch(paths, os.path.join(OUT, 'screen.png'), 900, 500)
                state['sketch'] = (idx, len(paths))
                return

    def update_picture():
        n = len(vg.calls)
        if n == state.get('painted_calls'):
            return False
        state['painted_calls'] = n
        r = vgrender.render(vg.calls)
        shapes = sum(r.painted.values())
        if not shapes:
            return False
        r.save(os.path.join(OUT, 'screen.png'), crop=(0, 0, 720, 480), bg=(48, 48, 48))
        state['picture'] = (n, shapes, sum(r.skipped.values()))
        return True

    def write(status):
        state['status'] = status
        if not update_picture() and not state.get('picture'):
            update_sketch()
        tmp = path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            f.write(page(m, state))
        os.replace(tmp, path)

    def until(mm):
        if state['frames'] and not state['armed'] and mm.u32(exp_frames.FLAGS + 0x18) == 1:
            exp_frames.install(mm)
            exp_frames.poke(mm, exp_frames.TABLE + 8 * exp_frames.IRQ + 4,
                            struct.pack('<I', exp_frames.STUB | 1))
            mm.gic.enabled.add(exp_frames.IRQ)
            mm.timers.add_periodic(exp_frames.IRQ, 900000)
            mm.timers.add_periodic(193, 900000)
            state['armed'] = True
        if mm.turn % a.every == 0:
            write('running')
        return any(c.state in ('dead', 'parked') for c in mm.cores)

    print('Open this file in a browser:\n  %s\nCtrl-C to stop.' % path)
    write('starting')
    try:
        stop = m.run(a.turns, until=until)
    except KeyboardInterrupt:
        stop = 'stopped by you'
    write('stopped: %s' % stop)
    print('stopped: %s' % stop)


if __name__ == '__main__':
    main()
