"""GX8 Bench: the emulator behind a page whose controls work.

Starts the Stage 3 emulator with its four experiments (fake frames, graphics engine "done",
JPEG "done", display tick) and serves one page on this PC only:

    http://127.0.0.1:8731/

  GET  /            the page (tools/emu/bench_page.html, after dev/viewer/design/gx8-bench.html)
  GET  /state       what the page shows, as JSON (rebuilt about twice a second)
  GET  /screen.png  the screen: our painter's picture of the firmware's drawing calls
  GET  /frame       {"frames": n}: how many frames are in the picture. With ?after=N the
                    answer waits until that is no longer N (10 s at most): the page asks
                    again as soon as it has an answer, so a new picture shows at once
  POST /input       one control: {"type": "tap" | "press" | "release", "id": "<button>"}
                    {"type": "dial", "id": "mode" | "ev" | "focus", "value": "<position>"}
                    {"type": "monitor", "shut": true | false}   {"type": "pause", "on": bool}

The emulator runs in the main thread and is the only thing that touches the machine; the
web server thread only puts requests in a queue and hands out the last published state.
Controls and where they enter the firmware: gx8controls.py (each tagged [HW] / not found).

Everything shown is the emulator [EMU], with stand-ins for the sensor, the graphics engine,
the JPEG block and the display. It is not the camera, and nothing here talks to a camera.

WHERE IT STANDS (2026-11-20) [EMU]. The menus open: MENU/SET, the cursor buttons, Delete /
Back and Q.MENU work (test_menu.py). The pretend camera has a card in its slot (sdcard.py:
our model of an 8 GB FAT32 card; the firmware mounts it and shows the number of pictures
left); with --no-card the slot is empty and the firmware shows "No memory card" for the
first seconds. Buttons are accepted from about 0.3 pretend seconds. Until 2026-11-20 two
inputs were wrong and the firmware showed "Insert SD card again" for ever (gx8smp.PINS, the
comment above it), and a fault in the chip model turned some labels into rows of squares. With --frames-192 the frame task
runs once per frame instead of stopping after six runs, and at 2.8 s it reports error
0x28000020: "Please turn camera off and then on again".

Offline. Run:  C:/Python314/python -P tools/emu/bench.py [--port N] [--log] [--no-tick]
                                                        [--mode P] [--turns N] [--as-saved]
                                                        [--frames-192] [--no-card] [--fresh] [--no-save]
Stop with Ctrl-C.
"""
import argparse
import collections
import io
import json
import multiprocessing
import os
import queue
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

sys.path.insert(0, os.path.dirname(__file__))
import gx8smp  # noqa: E402
import gx8controls as gc  # noqa: E402
import msglog  # noqa: E402
import osdlayer  # noqa: E402
import picplane  # noqa: E402
import paintproc  # noqa: E402
import sdcard  # noqa: E402
import snapshot  # noqa: E402
import touch  # noqa: E402
import exp_axes  # noqa: E402
import exp_frames  # noqa: E402
import exp_gfx  # noqa: E402
import exp_hist  # noqa: E402
import exp_lens  # noqa: E402
import exp_sensor  # noqa: E402
import exp_isp  # noqa: E402
import exp_jpeg  # noqa: E402
import exp_vd  # noqa: E402
import exp_wake  # noqa: E402
import vglog  # noqa: E402
import vgrender  # noqa: E402
from check_robust import tasks  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
OUT = os.path.join(ROOT, 'dev', 'viewer', 'out')
PAGE = os.path.join(os.path.dirname(__file__), 'bench_page.html')
PLUGINS = [(fn.replace('.bin', ''), base) for fn, base in gx8smp.IMAGE[1:]]
KEY_REPORT = 0xCB001                    # task 14 -> controller (task 203): "an input changed"
# Five words the controller's key code tests before it accepts any key (FUN_002203f2 ->
# FUN_002efa14: any word not 0 = keys are ignored) [OBS]. At start-up the controller sends
# request 0xF0010001 to the card task 204 and sets a count in the second word (FUN_003777a6);
# it is cleared when the card task answers. With no card that takes about 3.1 pretend
# seconds here: 30 commands (rounds of CMD0 / CMD8 / CMD0 / CMD55 / CMD1) get no reply [EMU].
KEY_GATE = 0x1E668E8
SCREEN_WORD = 0x1C6DBC8              # the firmware's screen word; 0x3xxx = Playback (walk.py)
# A setting byte in the firmware's RAM copy of the settings (0x1E59A88 + 0x2CC0). When it is 1
# the controller, on entering Playback, sends a request through the Wi-Fi application's
# request layer (FUN_002906ea -> FUN_0033e628 -> FUN_0035ae9a -> FUN_003c500a(0x2000D, 3, ..))
# and shuts the key gate (word 3, bit 29) until that application's event handler
# (FUN_00225e26, at 0x22754C -> FUN_0033e684) opens it again [OBS]. The emulator has no Wi-Fi
# part, nothing answers, and no key works inside Playback [EMU]. Rig(playback=True) keeps the
# byte at 0: that stands for the owner having that function switched off. WHICH menu item
# it is was not identified [INF low: NFC Operation, or another Wi-Fi function that is made
# ready when pictures are played]. The body's saved value is 1.
WIFI_IN_PLAYBACK = 0x1E5C748
MENU_BOXES = (0x73, 0x74)               # mailboxes of the menu tasks 104 / 105

# Controls the page shows but that cannot be driven: (id, label, why).
NOT_WIRED = [
    ('shutter_half', 'Shutter, half press', 'input not found (body read: only a state it leaves behind)'),
    ('shutter_full', 'Shutter, full press', 'not read on the body (a candidate pin is known, gx8smp.PINS)'),
    ('movie', 'Motion picture button', 'input not found (not read on the body)'),
    ('power', 'Power lever', 'input not read on the body'),
    ('lens_release', 'Lens release', 'not read on the body'),
    ('eye', 'Eye sensor', 'seen on the body (status byte 0x1EC4121 bit 5); it is an I2C chip the emulator does not model'),
    ('card', 'Card in / out', 'set when the bench starts: a card is in unless you start it with --no-card'),
    ('lens', 'Lens with contacts', 'set when the bench starts: --lens none (default, no lens) or 15mm (the owner lens answering, exp_lens.py)'),
    ('hdmi', 'HDMI plugged in', 'not looked at'),
]


class Rig:
    """One machine with the experiments attached, plus the picture and the controls."""

    def __init__(self, log=False, tick=True, mode='P', paint=True, wake=True, irq192=False,
                 tick_ready=True, card=True, playback=False, lens=None, live=False, chain=False):
        """card=True puts an 8 GB FAT32 card in the slot (sdcard.py), the body's normal state;
        card=False leaves the slot empty (the firmware shows "No memory card" for a few
        seconds, then the shooting screen); card=<image> puts that card in
        (cardfiles.picture_card() = a card with pictures).
        playback=True (2026-11-22, EXPERIMENT, off by default) adds what the firmware needs
        to get from the shooting screen into Playback: the frame task alive (interrupt 192
        + exp_axes), the image processor answering (exp_isp), the drawing engine's second
        kind of job answering (exp_gfx, answer_1c), and "no cable in the USB / AV socket"
        (gx8controls.CABLE; the default readings are the body's with the USB cable in, which
        the firmware takes for a TV lead when Playback starts), a decoded picture for the
        viewer (exp_jpeg, decode), the histogram unit's counts made from that picture
        (exp_hist, 2026-11-23) and one setting kept "off" in the firmware's RAM
        (WIFI_IN_PLAYBACK above: without a Wi-Fi part the keys stay shut in Playback).
        exp_vd.second_tick (the second display's tick, needed on that TV path) is no longer
        switched on.
        See tools/emu/test_playback_start.py for what works and what does not.
        lens (2026-11-24; exp_lens.py, test_lens.py): None = left alone (the default here, which
        the older tests were built on: the camera believes a lens is mounted and nothing answers,
        a state no body has); 'none' = no lens contacts (the focal-length question at power-on, as
        the body without a lens); '15mm' = the owner's 15 mm F1.7 answering on the lens link
        (needs playback=True: the lens talk runs in the frame task). bench.py defaults to 'none'
        (owner, 2026-11-24).
        live=True (2026-11-25, off by default; needs playback=True; test_live_view.py): the
        firmware's own live view - the normal frame message with a "valid" frame information
        (exp_frames, live), the image processor's live starts answered (exp_isp.answer_armed),
        and a still picture for the viewers where the firmware shows a live buffer
        (exp_sensor.py). With a lens that never gets ready (lens=None) the firmware keeps the
        picture muted; with 'none' and '15mm' it shows.
        chain=True (2026-11-25, off by default; test_boot_chain.py): a start from the chip alone -
        the camera's own loaders run first (gx8loader.py), the machine gets the DMA controller
        (pl330.py) and begins with only what loader3 left in RAM; the firmware reads the rest
        of `program` from the chip itself. Adds about a minute to the start. chain=[1, 0, 0, 0]:
        the same after a restart the firmware asked for (the four words it leaves at 0x7C015088)."""
        if live and not playback:
            raise ValueError('live=True needs playback=True (the frame task and the image processor stand-in)')
        self.live = live
        self.playback = playback
        self.irq192 = irq192 or playback
        self.m = m = gx8smp.Machine(log=log)
        self.chain = chain
        if chain:
            import gx8loader
            self.loaders = gx8loader.from_chip(m, scratch=chain if isinstance(chain, (list, tuple)) else None)
        self.card = (sdcard.attach(m) if card is True else sdcard.attach(m, card)) if card is not False else None
        exp_gfx.attach(m).answer_1c = playback
        for j in exp_jpeg.attach(m):
            j.decode = playback                       # a decoded picture for the viewer (walk.py)
        if playback:
            exp_axes.attach(m)
            exp_isp.attach(m)
            exp_hist.attach(m)                        # counts for the Playback histogram page
            if live:
                m.isp.answer_armed = True
                exp_sensor.attach(m)                  # m.sensor: the picture the viewers show (exp_sensor.py)
            reg, bit = gc.CABLE
            m.power_chip.regs[reg] |= 1 << bit        # no cable in the socket
        if lens not in (None, 'none', '15mm'):
            raise ValueError('lens %r' % (lens,))
        if lens == '15mm' and not playback:
            raise ValueError("lens='15mm' needs playback=True (the lens talk runs in the frame task)")
        self.lens_kind = lens
        self.lens = exp_lens.attach(m) if lens == '15mm' else (exp_lens.attach_none(m) if lens == 'none' else None)
        if wake:
            exp_wake.attach(m)            # normal power-on path, not "woken from sleep"
        else:
            m.sleep_flag_was = None
        if tick:
            exp_vd.attach(m, ready=tick_ready)
        else:
            m.vd_from = None
        self.msgs, self.owner = msglog.attach(m)
        self.vg = vglog.attach(m, returns='handles') if paint else None
        self.controls = gc.Controls(m)
        self.controls.ready = self.keys_ready
        self.touch = touch.Touch(m)       # the touch chip (I2C bus 1, 0x90) and interrupt 168
        if mode != 'P':
            self.controls.set('mode', mode)
        self.armed = False
        self.key_reports = 0
        self.menu_msgs = 0
        self.fw_error = None            # (pretend seconds, code) of the first error task 46 reports
        self._msg_seen = 0

    def roots(self):
        """What a saved state must keep besides the machine (snapshot.py)."""
        r = {'rig': self, 'controls': self.controls, 'touch': self.touch}
        if self.lens is not None:
            r['lens'] = self.lens
        if self.vg:
            r['vglog'] = self.vg
        return r

    def until(self, mm):
        if self.playback and mm.ram[WIFI_IN_PLAYBACK] == bytes([1]):
            mm.ram[WIFI_IN_PLAYBACK] = bytes([0])   # see WIFI_IN_PLAYBACK
            self.wifi_off_writes = getattr(self, 'wifi_off_writes', 0) + 1
        if not self.armed and mm.u32(exp_frames.FLAGS + 0x18) == 1:
            exp_frames.arm(mm, irq192=self.irq192, live=self.live)
            self.armed = True
        return any(c.state in ('dead', 'parked') for c in mm.cores)

    def keys_ready(self):
        """True when the controller's key code would accept a key (see KEY_GATE)."""
        return self.armed and not any(self.m.u32(KEY_GATE + 4 * i) for i in range(5))

    def count_messages(self):
        """Tally the new messages; keep the list short."""
        new = self.msgs[self._msg_seen:]
        for e in new:
            if e[4][2] == KEY_REPORT:
                self.key_reports += 1
            if e[3] in MENU_BOXES:
                self.menu_msgs += 1
            if self.fw_error is None and e[2] == '046' and e[4][2] == 2 and e[4][3] >> 24 == 0x28:
                # the frame task tells the controller about an error; the firmware then draws
                # "Please turn camera off and then on again" (dev/viewer/BUTTONS_PLAN.md)
                self.fw_error = (round(e[1] / 27e6, 2), e[4][3])
        if len(self.msgs) > 4000:
            del self.msgs[:-400]
        self._msg_seen = len(self.msgs)
        return new


class Painter:
    """Hands the firmware's drawing calls, frame by frame, to the painter process
    (paintproc.py) and publishes the pictures that come back. A thread here only waits for
    answers; the painting itself must not share Python's lock with the emulator."""

    def __init__(self, shared):
        ctx = multiprocessing.get_context('spawn')
        self.inq, self.outq = ctx.Queue(), ctx.Queue()
        self.proc = ctx.Process(target=paintproc.worker, args=(self.inq, self.outq), daemon=True)
        self.shared = shared
        self.frames = self.calls = 0
        self.sent = self.done = 0
        self.idle = threading.Event()
        self.idle.set()
        self.dumps = queue.Queue()
        # for measuring (measure/live_slide.py): when each frame was handed over and when the
        # picture that holds it was stored - real time, the last 64 frames
        self.put_at = collections.deque(maxlen=64)       # time.time() of each hand-over
        self.pic_at = collections.deque(maxlen=64)       # (frames in the picture, time.time())

    def start(self):
        # The child starts with a copy of our module search path. tools/re (put there by
        # vglog) holds a dis.py that would shadow Python's own `dis` in a fresh interpreter
        # (the trap noted in CLAUDE.md), so the child must not see it before its own imports.
        keep = sys.path[:]
        sys.path[:] = [p for p in keep if os.path.basename(os.path.normpath(p)) != 're']
        try:
            self.proc.start()
        finally:
            sys.path[:] = keep
        threading.Thread(target=self._answers, daemon=True).start()

    def put(self, calls):
        """One finished frame's drawing calls."""
        self.sent += 1
        self.idle.clear()
        self.put_at.append(time.time())
        self.inq.put(('paint', calls))

    def under(self, png):
        """The picture on the firmware's picture plane changed: (PNG bytes, window) or None
        for none (picplane.py; window = where the firmware puts it, picplane.window()). The painter lays the screen graphics over it from now on."""
        self.sent += 1
        self.idle.clear()
        self.inq.put(('under', png))

    def sheet(self, on, ground=0.0):
        """The firmware's picture plane is (or is no longer) on the graphics chip's second
        drawing sheet (picplane.on_second_sheet: Playback's thumbnail views), and the grey
        under the planes (picplane.ground: the calendar)."""
        self.sent += 1
        self.idle.clear()
        self.inq.put(('sheet', (bool(on), float(ground))))

    def overlay(self, data):
        """The second screen layer changed: (visible rows, colour table), or None for none
        (osdlayer.snapshot). The painter lays it over every picture from now on."""
        self.sent += 1
        self.idle.clear()
        self.inq.put(('overlay', data))

    def load(self, blob):
        """The painter's state from a saved bench state."""
        self.sent += 1
        self.idle.clear()
        self.inq.put(('load', blob))

    def dump(self):
        """The painter's state (bytes) once everything sent so far is painted."""
        self.idle.wait(120)
        self.inq.put(('dump', None))
        return self.dumps.get(timeout=120)

    def _answers(self):
        path = os.path.join(OUT, 'screen.png')
        while True:
            msg = self.outq.get()
            if msg[0] == 'dump':
                self.dumps.put(msg[1])
                continue
            _kind, png, stats, covered = msg
            self.frames, self.calls = stats['frames'], stats['calls']
            if png:
                self.pic_at.append((stats['frames'], time.time()))
                try:
                    with open(path, 'wb') as f:
                        f.write(png)
                except OSError:
                    pass
                with self.shared['lock']:
                    self.shared['png'] = png
                    self.shared['picture'] = stats
                    waiting = self.shared.get('new_pic')     # pages waiting in GET /frame?after=
                    if waiting is not None:
                        waiting.notify_all()
            self.done += covered
            if self.done >= self.sent:
                self.idle.set()


def control_table(rig):
    """Every control on the page with how real it is. status: wired / none."""
    c, out = rig.controls, []
    for name, b in gc.BUTTONS.items():
        where = ('ladder channel %d = %#05x' % b['ladder']) if 'ladder' in b else (
            'chip register %#x bit %d' % b['chip'])
        out.append({'id': name, 'label': b['label'], 'kind': 'button', 'status': 'wired',
                    'tag': 'HW', 'where': where, 'held': name in c.held})
    for dial, table, extra in (('mode', gc.MODES, ''), ('focus', gc.FOCUS, ''),
                               ('ev', gc.EV, ' (3 of its positions; the rest have no reading yet)')):
        out.append({'id': dial, 'label': {'mode': 'Mode dial', 'focus': 'Focus mode lever',
                                          'ev': 'Exposure dial'}[dial] + extra, 'kind': 'dial',
                    'status': 'wired', 'tag': 'HW', 'where': 'second converter',
                    'positions': list(table), 'position': c.pos[dial]})
    out.append({'id': 'monitor', 'label': 'Monitor folded shut', 'kind': 'switch', 'status': 'wired',
                'tag': 'HW', 'where': 'chip register 0x49 bit 5', 'shut': c.monitor_shut})
    out.append({'id': 'touch', 'label': 'Touch screen (click or drag on the picture)', 'kind': 'touch',
                'status': 'wired', 'tag': 'HW',
                'where': 'chip 0x90 on I2C bus 1, interrupt 168 (one finger; touch.py). HW: the chip and '
                         'the bytes after a lift; INF: the finger-on bit, idle count 0, 10 ms reports',
                'down': rig.touch.down})
    for wheel, w in gc.WHEELS.items():
        out.append({'id': wheel + '_dial', 'label': w['label'] + ', turning (one click a press)', 'kind': 'wheel',
                    'status': 'wired', 'tag': 'OBS',
                    'where': 'interrupt %d, direction pin %#x bit %d (from the code; one click right gives the '
                             'body\'s count [HW])' % (w['irq'], w['pin'], w['bit'])})
    out.append({'id': 'battery', 'label': 'Battery level (fixed at the body\'s reading)',
                'kind': 'state', 'status': 'wired', 'tag': 'HW', 'where': 'converter 0x7C080B18 = 0x33F'})
    for name, label, why in NOT_WIRED:
        out.append({'id': name, 'label': label, 'kind': 'none', 'status': 'none', 'why': why})
    return out


def build_state(rig, status, paused, shared, speed):
    m, c = rig.m, rig.controls
    t = tasks(m)
    loaded = [n for n, b in PLUGINS if m.ram[b:b + 4] == b'LOAD']
    with shared['lock']:
        pic = dict(shared.get('picture') or {})
    names = {'run': 'running', 'sleep': 'asleep', 'spin': 'resting', 'parked': 'stopped itself',
             'dead': 'crashed'}
    steps = [
        ['Storage opened and settings loaded', m.ram[0x1C7BB74] == b'\x01'],
        ['Plug-ins loaded (%d of %d)' % (len(loaded), len(PLUGINS)), len(loaded) == len(PLUGINS)],
        ['Fake frames switched on (experiment)', rig.armed],
        ['Live-view start finished', rig.armed and m.u32(exp_frames.FLAGS + 0x18) == 0],
        ['First frame drawn', bool(pic)],
        ['Display tick running (experiment)', m.vd_from is not None],
        ['Card check finished: the firmware accepts buttons', rig.keys_ready()],
        ['Picture checked against the real camera', False],
    ]
    seen = c.seen()
    msgs = [e for e in rig.msgs if e[3] not in (3, 5, 7, 8, 0x9C)][-14:]
    return {
        'status': status, 'paused': paused, 'turn': m.turn, 'virt': round(m.timers.clock / 27e6, 3),
        'speed': speed, 'updated': time.strftime('%H:%M:%S'),
        'ready': bool(pic), 'keys_ready': rig.keys_ready(), 'sleep_flag_was': m.sleep_flag_was,
        'frame_counter': m.u32(exp_vd.FRAME_COUNTER),
        'swaps': rig.vg.frame if rig.vg else 0, 'picture': pic,
        'controls': control_table(rig), 'tapping': c.tapping, 'waiting': [n for n, _ in c.taps],
        'mode_seen': c.mode_seen(), 'seen': seen,
        'key_reports': rig.key_reports, 'menu_msgs': rig.menu_msgs,
        'fw_error': rig.fw_error and [rig.fw_error[0], '%#x' % rig.fw_error[1]],
        'task_runs': {k: t.get(k, 0) for k in ('014', '104', '105', '156', '203')},
        'log': [[round(clk / 27e6, 3), text] for clk, text in list(c.log)[-40:]],
        'steps': steps,
        'cores': [[k.n, names.get(k.state, k.state), '%#x' % k.pc()] for k in m.cores],
        'tasks_ran': sum(1 for n in t.values() if n),
        'fwlog': ['%6d  task %-3s  %s' % (l[0], l[3], l[5][:110]) for l in m.fwlog[-24:]],
        'fwlog_on': bool(m.log_sites),
        'msgs': ['%6d  task %-3s -> task %-3s  id %#x' % (e[0], e[2], rig.owner.get(e[3], '?'), e[4][2])
                 for e in msgs],
        'modes': [[k, gc.MODE_NAMES[k]] for k in gc.MODES],
        'card_in': rig.card is not None, 'playback': bool(rig.playback),
    }


def apply(rig, cmd, flags):
    """One request from the page. Returns a line for the input log."""
    c, kind = rig.controls, cmd.get('type')
    if kind in ('tap', 'press', 'release'):
        name = cmd.get('id')
        if not isinstance(name, str) or name not in gc.BUTTONS:
            return 'refused: no such button %r' % (name,)
        try:
            getattr(c, kind)(name)
        except ValueError as e:
            return 'refused: %s' % e
        if name == 'play' and kind != 'release' and not rig.playback:
            return ('Playback: this bench was started without the Playback stand-ins, so the button does nothing '
                    'here. Close it and start start-bench.bat (Playback is on there since 2026-11-24)')
        return None
    if kind == 'dial':
        table = {'mode': gc.MODES, 'ev': gc.EV, 'focus': gc.FOCUS}.get(cmd.get('id'))
        if table is None or cmd.get('value') not in table:
            return 'refused: %r has no position %r' % (cmd.get('id'), cmd.get('value'))
        c.set(cmd['id'], cmd['value'])
        return None
    if kind == 'monitor':
        c.set_monitor(bool(cmd.get('shut')))
        return None
    if kind == 'wheel':
        try:
            c.turn(cmd.get('id'), cmd.get('dir'))    # KeyError: no such wheel or way (the thumb words are the rear wheel's)
        except (KeyError, TypeError, ValueError):
            return 'refused: wheel %r %r' % (cmd.get('id'), cmd.get('dir'))
        return None
    if kind == 'touch':                          # x, y: a point of the 720 x 480 picture
        action, t = cmd.get('action'), rig.touch
        if action == 'up':
            t.release()
            return None
        try:
            x, y = float(cmd['x']), float(cmd['y'])
        except (KeyError, TypeError, ValueError):
            return 'refused: touch without a point'
        if not (0 <= x < touch.WIDTH and 0 <= y < touch.HEIGHT):
            return 'refused: touch outside the picture'
        if action == 'down':
            t.press(x, y)
        elif action == 'move':
            t.move(x, y)
        else:
            return 'refused: touch action %r' % (action,)
        return None
    if kind == 'pause':
        flags['paused'] = bool(cmd.get('on'))
        return 'emulator %s' % ('paused' if flags['paused'] else 'running')
    return 'refused: unknown request'


FRAME_WAIT = 10.0                       # seconds GET /frame?after=N waits for a new picture
LAYER_EVERY_S = 0.05                    # how often the second screen layer is looked at (real seconds)


def make_handler(shared, cmds):
    # The page used to ask /frame every 120 ms: at most 8 pictures a second, each up to
    # 120 ms late. Now it says which picture it has and its request sleeps here until the
    # painter stores another one (Painter._answers wakes it): no asking in vain, no wait.
    new_pic = shared.setdefault('new_pic', threading.Condition(shared['lock']))

    def frames():
        # the number of the picture on offer: a picture made because the overlay layer
        # changed has the same 'frames' as the one before it, so its own number is used
        pic = shared.get('picture') or {}
        return pic.get('serial', pic.get('frames', 0))

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, ctype, body):
            try:
                self.send_response(code)
                self.send_header('Content-Type', ctype)
                self.send_header('Content-Length', str(len(body)))
                self.send_header('Cache-Control', 'no-store')
                self.end_headers()
                self.wfile.write(body)
            except OSError:                          # the page went away while it waited
                pass

        def do_GET(self):
            path, _, query = self.path.partition('?')
            if path == '/frame':                     # cheap: the page asks this for every picture
                try:
                    after = int(parse_qs(query)['after'][0])
                except (KeyError, ValueError):
                    after = None                     # no number: answer at once
                with shared['lock']:
                    if after is not None:
                        new_pic.wait_for(lambda: frames() != after, FRAME_WAIT)
                    n = frames()
                return self._send(200, 'application/json', b'{"frames": %d}' % n)
            if path == '/':
                with open(PAGE, 'rb') as f:
                    self._send(200, 'text/html; charset=utf-8', f.read())
            elif path == '/state':
                with shared['lock']:
                    body = shared['state']
                self._send(200, 'application/json', body)
            elif path == '/screen.png':
                with shared['lock']:
                    png = shared.get('png')
                if png:
                    self._send(200, 'image/png', png)
                else:
                    self._send(404, 'text/plain', b'no picture yet')
            else:
                self._send(404, 'text/plain', b'not found')

        def do_POST(self):
            if self.path != '/input':
                return self._send(404, 'text/plain', b'not found')
            n = int(self.headers.get('Content-Length') or 0)
            if not 0 < n < 4096:
                return self._send(400, 'text/plain', b'bad request')
            try:
                cmd = json.loads(self.rfile.read(n))
                assert isinstance(cmd, dict)
            except Exception:
                return self._send(400, 'text/plain', b'bad request')
            cmds.put(cmd)
            self._send(200, 'application/json', b'{"queued":true}')
    return Handler


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--port', type=int, default=8731)
    ap.add_argument('--log', action='store_true', help="keep the firmware's own log (slower)")
    ap.add_argument('--no-tick', action='store_true', help='no display tick: one frame only')
    ap.add_argument('--frames-192', action='store_true',
                    help='also raise interrupt 192 per frame: the frame task then runs, and fails at 2.8 s')
    ap.add_argument('--playback', action='store_true',
                    help='EXPERIMENT: the stand-ins that let the Playback button leave the shooting screen '
                         '(see test_playback_start.py; keeps a saved state of its own since 2026-11-24, '
                         'one per card folder content)')
    ap.add_argument('--live', action='store_true',
                    help='live view run by the firmware itself (needs --playback): the picture plane comes on on the '
                         'shooting screen and shows a still picture - the first picture file in sensor/, else a '
                         'test chart (exp_sensor.py; see test_live_view.py)')
    ap.add_argument('--lens', choices=('none', '15mm', 'unset'), default='none',
                    help='the lens mount (exp_lens.py): none = no lens, the camera asks for the focal length at '
                         'power-on, as the body does (default, owner 2026-11-24); 15mm = the owner 15 mm F1.7 '
                         'answering (needs --playback; Q.MENU reads F1.7); unset = as before 2026-11-24 (the camera '
                         'thinks a lens is on and nothing answers)')
    ap.add_argument('--files', nargs='*', default=[], metavar='FILE',
                    help='put a card holding copies of these files in the slot, named P1000001.. '
                         '(cardfiles.file_card; real camera JPEG / RW2 files); a fresh boot, no saved state')
    ap.add_argument('--card-folder', nargs='?', const='', default=None, metavar='DIR',
                    help='put a card holding a copy of this folder in the slot, names and folders kept '
                         '(default DIR: the project\'s sdcard/ folder; see sdcard/README.md)')
    ap.add_argument('--pictures', type=int, default=0, metavar='N',
                    help='put a card with N test pictures in the slot (cardfiles.py); a fresh boot, no saved state')
    ap.add_argument('--as-saved', action='store_true',
                    help='boot the saved settings as they are (first screen "Sleep Cancel"), see exp_wake.py')
    ap.add_argument('--mode', default='P', choices=list(gc.MODES), help='mode dial at start')
    ap.add_argument('--turns', type=int, default=0, help='stop after this many turns (0 = run on)')
    ap.add_argument('--chunk', type=int, default=5, help='turns between looks at the input queue')
    ap.add_argument('--fresh', action='store_true',
                    help='boot from power-on even if a saved state is there (and replace it)')
    ap.add_argument('--no-save', action='store_true', help='do not keep a saved state')
    ap.add_argument('--no-card', action='store_true', help='start with an empty card slot')
    ap.add_argument('--chain', action='store_true',
                    help="start from the chip alone: the camera's own loaders first, then the firmware "
                         'reads `program` from the chip itself (about a minute longer; no saved state)')
    ap.add_argument('--no-pace', action='store_true',
                    help='let the camera run as fast as the PC can (default: held to real time once buttons work)')
    a = ap.parse_args()
    os.makedirs(OUT, exist_ok=True)
    shared = {'lock': threading.Lock(), 'state': b'{"status":"starting"}', 'png': None}
    cmds = queue.Queue()
    srv = ThreadingHTTPServer(('127.0.0.1', a.port), make_handler(shared, cmds))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print('GX8 Bench: open  http://127.0.0.1:%d/   (Ctrl-C stops it)' % a.port, flush=True)
    card = not a.no_card
    if (a.pictures or a.files or a.card_folder is not None) and card:
        import cardfiles
        if a.card_folder is not None:
            card = cardfiles.folder_card(a.card_folder or cardfiles.CARD_FOLDER)
            print('card: a copy of %s (%d left out)' % (a.card_folder or cardfiles.CARD_FOLDER, len(card.left_out)), flush=True)
            for pc, why in card.left_out:
                print('   left out %s: %s' % (pc, why), flush=True)
        else:
            card = cardfiles.file_card(a.files) if a.files else cardfiles.picture_card(a.pictures)
    rig = Rig(log=a.log, tick=not a.no_tick, mode=a.mode, wake=not a.as_saved, irq192=a.frames_192,
              card=card, playback=a.playback, lens=None if a.lens == 'unset' else a.lens, live=a.live,
              chain=a.chain)
    painter = Painter(shared)
    m = rig.m
    flags = {'paused': False}
    status, last_pub, last_frame = 'starting up', 0.0, 0
    layer_key, layer_at = None, 0.0                  # the second screen layer last sent (osdlayer.py)
    under_key = None                                 # the played picture last sent (picplane.py)
    shown = picplane.Shown()                         # the picture for the plane, zoom included
    sheet_on = (False, 0.0)                          # (plane on the second sheet, ground): last sent
    notes = collections.deque(maxlen=20)
    # Saved state (snapshot.py): taken once, when the firmware first accepts buttons; the
    # next start with the same options goes on from there in a few seconds. A state is tied
    # to the emulator's sources and the chip image, so any change means one normal boot.
    os.makedirs(os.path.join(OUT, 'state'), exist_ok=True)
    # CHANGED 2026-11-24 (owner: one start file): the Playback bench with the sdcard/ folder as
    # its card keeps a saved state too. The state's name carries a fingerprint of the folder
    # (every file's card path, size and time), so a changed card means one normal boot.
    card_key = ''
    if a.card_folder is not None and not a.no_card:
        import hashlib
        import cardfiles
        take, _left = cardfiles.folder_files(a.card_folder or cardfiles.CARD_FOLDER)
        h = hashlib.sha256()
        for cpath, pc in take:
            st = os.stat(pc)
            h.update(('%s|%d|%d\n' % (cpath, st.st_size, int(st.st_mtime))).encode())
        card_key = '_card' + h.hexdigest()[:12]
    state_path = os.path.join(OUT, 'state', 'bench_%s%s%s%s%s%s%s%s%s.state' % (
        a.mode, '_notick' if a.no_tick else '', '_192' if a.frames_192 else '',
        '_assaved' if a.as_saved else '', '_log' if a.log else '', '_nocard' if a.no_card else '',
        '_play' if a.playback else '', '_lens' + a.lens, card_key)).replace('.state', '_live.state' if a.live else '.state')
    experiment = bool(a.pictures) or bool(a.files)   # these boot from power-on and keep no state
    saved = a.no_save or experiment or a.chain       # a chain start is a fresh boot every time
    painter.start()
    if not a.fresh and not experiment and os.path.exists(state_path):
        try:
            extra = snapshot.load(state_path, m, rig.roots())
            painter.load(extra['painter'])
            last_frame = rig.vg.frame if rig.vg else 0
            saved, status = True, 'running'
            notes.append([time.strftime('%H:%M:%S'), 'went on from the saved state (turn %d, %.2f pretend s)' % (
                m.turn, m.timers.clock / 27e6)])
            print('went on from the saved state %s (turn %d)' % (state_path, m.turn), flush=True)
        except ValueError as e:                      # other emulator version: boot normally
            print('saved state not used: %s' % e, flush=True)
    t0, turn0, speed = time.time(), m.turn, 0.0
    # Pacing (2026-11-21): since the engine got faster the idle camera ran about two pretend
    # seconds per real second on the bench [EMU, measure/live_slide.py], so everything timed
    # by the firmware (a slide, a scroll, a message that goes away) played too fast and its
    # frames reached the painter in a burst. Once the buttons work, the loop sleeps whenever
    # the camera's clock is ahead of the PC's. When it falls behind (heavy drawing, a pause)
    # the two clocks are set level again: it does not race to catch up.
    pace_on, pace_virt, pace_real = False, 0.0, 0.0

    def publish():
        st = build_state(rig, status, flags['paused'], shared, speed)
        st['timing'] = {'put': [round(t, 3) for t in painter.put_at], 'pic': [[f, round(t, 3)] for f, t in painter.pic_at]}
        st['notes'] = list(notes)
        body = json.dumps(st).encode()
        with shared['lock']:
            shared['state'] = body

    try:
        while True:
            while not cmds.empty():
                line = apply(rig, cmds.get(), flags)
                if line:
                    notes.append([time.strftime('%H:%M:%S'), line])
            rig.controls.pump()
            rig.touch.pump()
            if flags['paused'] or status.startswith('stopped'):
                publish()
                time.sleep(0.2)
                pace_on = False                              # clocks level again when it goes on
                continue
            stop = m.run(a.chunk, until=rig.until)
            if not a.no_pace:
                virt, real = m.timers.clock / 27e6, time.time()
                if not pace_on:
                    if rig.keys_ready():
                        pace_on, pace_virt, pace_real = True, virt, real
                else:
                    ahead = (virt - pace_virt) - (real - pace_real)
                    if ahead > 0.001:
                        time.sleep(min(ahead, 0.05))
                    elif ahead < -0.05:
                        pace_virt, pace_real = virt, real
            rig.count_messages()
            if rig.vg and rig.vg.frame != last_frame:        # a frame was finished: paint it
                last_frame = rig.vg.frame
                calls = rig.vg.calls                         # up to the last finished frame only:
                cut = max(i for i, r in enumerate(calls) if r['name'] == 'eglSwapBuffers') + 1
                painter.put(calls[:cut])                     # a later call may still be waiting
                del calls[:cut]                              # for its return value
            now = time.time()
            if now - layer_at >= LAYER_EVERY_S:              # the second screen layer: sent when it changes
                layer_at = now
                snap = osdlayer.snapshot(m)
                key = snap[0] if snap else None
                if key != layer_key:
                    layer_key = key
                    painter.overlay((snap[2], snap[3]) if snap else None)
                if rig.playback:                             # the played picture (picplane.py)
                    in_play = (m.u32(SCREEN_WORD) & 0xFFFF) >> 12 == 3
                    on2 = (in_play and picplane.on_second_sheet(m), picplane.ground(m) if in_play else 0.0)
                    if on2 != sheet_on:
                        sheet_on = on2
                        painter.sheet(*on2)
                    pic, pkey = shown.look(m, m.u32(SCREEN_WORD) & 0xFFFF)    # zoom included (picplane.Shown)
                    win = picplane.window(m) if pic is not None else None
                    key = (pkey, win) if pic is not None else None
                    if key != under_key:
                        under_key = key
                        png = None
                        if pic is not None:
                            buf = io.BytesIO()
                            if pic.size[0] > 960:            # smaller for the painter, shape kept (review 2026-11-23)
                                pic = pic.resize((960, max(1, round(pic.size[1] * 960 / pic.size[0]))))
                            pic.save(buf, format='PNG', compress_level=1)
                            png = buf.getvalue()
                        painter.under((png, win) if png else None)
            c = rig.controls
            if not saved and rig.keys_ready() and not (c.tapping or c.taps or c.held):
                try:                                         # dump() waits for the picture so far
                    snapshot.save(state_path, m, rig.roots(), extra={'painter': painter.dump()})
                    notes.append([time.strftime('%H:%M:%S'), 'state saved: the next start goes on from here'])
                except (RuntimeError, queue.Empty) as e:
                    notes.append([time.strftime('%H:%M:%S'), 'state not saved: %s' % (e or 'the painter did not answer')])
                saved = True
            if not stop.startswith('turn budget'):
                status = 'stopped: %s' % stop
            elif a.turns and m.turn >= a.turns:
                status = 'stopped: %d turns done' % m.turn
            else:
                status = 'running' if painter.frames else 'starting up'
            now = time.time()
            if now - last_pub > 0.25:
                speed = round((m.turn - turn0) / (now - t0), 1) if now > t0 else 0.0
                t0, turn0, last_pub = now, m.turn, now
                publish()
    except KeyboardInterrupt:
        print('stopped by you at turn %d' % m.turn)
    finally:
        srv.shutdown()


if __name__ == '__main__':
    main()
