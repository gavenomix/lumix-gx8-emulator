"""Walk the emulated camera's screens and keep a picture of each.   [EMU]

Drives the bench rig (bench.Rig) by button names and touches, paints what the firmware draws
with the bench's own painter (vgrender + the second screen layer, in this process) and saves
a PNG per stop with a line of facts beside it: the keys that led there, the firmware's screen
word (0x1C6DBC8; 0x1001 = shooting screen, 0x0001 = menu) and message word (0x1C6DBD2), how
many frames were drawn, what the painter could not paint, any error the firmware reported.

  Walker(out_dir)        boots to the shooting screen (about 10 s)
  w.tap('menu')          press and release a button (gx8controls.BUTTONS), then let it settle
  w.touch(x, y)          a finger on the 720 x 480 picture
  w.dial('mode', 'A')    mode dial / exposure dial / focus lever
  w.turn('rear', 'left') one click of a click wheel (gx8controls.WHEELS)
  w.shot('label')        save the picture and its facts; returns the facts
  w.home()               back to the shooting screen (Delete up to four times)

Run as a script, it plays the keys given on the command line and saves a shot after each:
  C:/Python314/python -P tools/emu/walk.py out_dir menu down down right delete
(`touch:700,315`, `dial:mode=A`, `wheel:rear=left`, `wait:1.5` are also understood.)
Pictures show the firmware's own graphics: they go under dev/*/out/ (git-ignored).
Offline; nothing here talks to a camera.
"""
import collections
import hashlib
import inspect            # noqa: F401
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import unicorn            # noqa: E402,F401
import numpy as np        # noqa: E402
from PIL import Image     # noqa: E402
import bench              # noqa: E402
import osdlayer           # noqa: E402
import picplane           # noqa: E402
import vgrender           # noqa: E402

CLOCK = 27e6
SCREEN, MESSAGE = 0x1C6DBC8, 0x1C6DBD2
CROP, BG = (0, 0, 720, 480), (48, 48, 48)


class Walker:
    def __init__(self, out, mode='P', card=True, settle=0.7, playback=False, lens=None, live=False):
        self.out = out
        os.makedirs(out, exist_ok=True)
        self.rig = bench.Rig(mode=mode, card=card, playback=playback, lens=lens, live=live)
        self.m = self.rig.m
        self.r = vgrender.Renderer(1024, 768)
        self.settle = settle
        self.keys = []                  # what was pressed since the last home()
        self.shots = []
        self.frames = 0
        self._skipped = collections.Counter()
        while not self.rig.keys_ready():
            self._step()
        self.run(1.2)

    def now(self):
        return self.m.timers.clock / CLOCK

    def u16(self, addr):
        return int.from_bytes(self.m.ram[addr:addr + 2], 'little')

    def _step(self):
        rig = self.rig
        rig.controls.pump()
        rig.touch.pump()
        stop = self.m.run(5, until=rig.until)
        rig.count_messages()
        calls = rig.vg.calls
        cuts = [i for i, c in enumerate(calls) if c['name'] == 'eglSwapBuffers']
        if cuts:
            self.frames += self.r.paint_frames(calls[:cuts[-1] + 1])     # each frame on its own sheet
            del calls[:cuts[-1] + 1]
        if not stop.startswith('turn budget'):
            raise RuntimeError('the machine stopped: %s' % stop)

    def run(self, seconds):
        end = self.now() + seconds
        while self.now() < end:
            self._step()

    def _busy(self):
        c = self.rig.controls
        return bool(c.tapping or c.taps or c.held)

    def tap(self, name, settle=None):
        self.rig.controls.tap(name)
        self.keys.append(name)
        while self._busy():
            self._step()
        self.run(self.settle if settle is None else settle)

    def touch(self, x, y, hold=0.08, settle=None):
        self.rig.touch.press(x, y)
        self.run(hold)
        self.rig.touch.release()
        self.keys.append('touch:%d,%d' % (x, y))
        self.run(self.settle if settle is None else settle)

    def turn(self, wheel, direction, settle=None):
        self.rig.controls.turn(wheel, direction)
        self.keys.append('%s wheel %s' % (wheel, direction))
        self.run(self.settle if settle is None else settle)

    def dial(self, which, value, settle=None):
        self.rig.controls.set(which, value)
        self.keys.append('dial:%s=%s' % (which, value))
        self.run(self.settle if settle is None else settle)

    def played(self):
        """The picture on the firmware's picture plane (picplane.py: the plane's address is the
        firmware's, the pixels are our PC decode) while it is in Playback - else None."""
        if getattr(self, '_shown', None) is None:
            self._shown = picplane.Shown()             # remembers the picture a zoom began on
        return self._shown.look(self.m, self.u16(SCREEN))[0]

    def second_sheet_shown(self):
        """True while the firmware has its picture plane on the graphics chip's second sheet
        (Playback's thumbnail views): the plane's address register holds an address of the
        graphics chip's kind (top digit 1, as the screen's own 0x15848D00), not a picture
        buffer's (top digit 8) [EMU, registers compared between the views; INF the rule]."""
        return self.u16(SCREEN) >> 12 == 3 and picplane.on_second_sheet(self.m)

    def picture(self):
        pic = self.played()
        sheet = self.r.second_picture() if self.second_sheet_shown() else None
        if sheet is not None:
            x0, y0, w, h = CROP
            im = Image.fromarray(picplane.compose_sheet(self.r.img[y0:y0 + h, x0:x0 + w].astype(np.float32), sheet,
                                                        picplane.ground(self.m)), 'RGB')
        elif pic is not None:
            x0, y0, w, h = CROP
            im = Image.fromarray(picplane.compose(self.r.img[y0:y0 + h, x0:x0 + w].astype(np.float32), pic,
                                                  picplane.window(self.m), picplane.ground(self.m)), 'RGB')
        else:
            im = self.r.picture(crop=CROP, bg=BG)
        snap = osdlayer.snapshot(self.m)
        if snap:
            layer = osdlayer.to_rgba(snap[2], snap[3])
            if layer.shape[:2] == (im.height, im.width):
                im = Image.fromarray(osdlayer.blend_at(np.asarray(im), layer, osdlayer.solid_places(layer)), 'RGB')
        return im

    def shot(self, label):
        im = self.picture()
        n = len(self.shots)
        name = '%03d_%s.png' % (n, ''.join(ch if ch.isalnum() else '_' for ch in label)[:60])
        im.save(os.path.join(self.out, name))
        arr = np.asarray(im)
        new = self.r.skipped - self._skipped
        self._skipped = collections.Counter(self.r.skipped)
        facts = {'n': n, 'label': label, 'file': name, 'keys': list(self.keys),
                 'screen': '%#06x' % self.u16(SCREEN), 'message': '%#06x' % self.u16(MESSAGE),
                 'pretend_s': round(self.now(), 2), 'frames': self.frames,
                 'hash': hashlib.md5(arr.tobytes()).hexdigest()[:12],
                 'hash_top': hashlib.md5(arr[:400].tobytes()).hexdigest()[:12],
                 'not_painted': dict(new),
                 'fw_error': self.rig.fw_error and [self.rig.fw_error[0], '%#x' % self.rig.fw_error[1]],
                 'cores': [c.state for c in self.m.cores]}
        facts.update(self.sweep_facts(pic_shown=self.played() is not None))
        self.frames = 0
        self.shots.append(facts)
        with open(os.path.join(self.out, 'catalogue.json'), 'w') as f:
            json.dump(self.shots, f, indent=1)
        return facts

    DISPLAY_PAGE = 0x7C050000
    PLANE_REGS = (('A', 0x7C050E20), ('B', 0x7C050E80))

    def sweep_facts(self, pic_shown):
        """ADDED 2026-11-24 for the register / layer sweep (dev/walk/sweep.py) [EMU]:
        'display'   every non-zero 32-bit word of the display controller's register page
                    0x7C050000, as {offset hex: value hex};
        'planes'    for the two picture planes' address registers: the value, and for an
                    address of the 0x8xxxxxxx kind (RAM + 0x80000000) the share of zero bytes
                    in the first 64 KB of that RAM now. All zero = nothing has written there
                    that the emulator models (it cannot tell zeros the firmware wrote);
        'viewer'    what the viewers lay under the screen graphics now: 'picture' (a PC
                    decode, picplane.Shown), 'sheet' (the second drawing sheet) or None;
        'isp_jobs'  the image-processor jobs started since the last shot (exp_isp.jobs):
                    output, output size, source size, source words C000 / C002;
        'ground'    picplane.ground (the background register, 0-255)."""
        page = bytes(self.m.hw_page(self.DISPLAY_PAGE))
        disp = {}
        for off in range(0, 0x1000, 4):
            v = int.from_bytes(page[off:off + 4], 'little')
            if v:
                disp['%03x' % off] = '%x' % v
        planes = {}
        for name, reg in self.PLANE_REGS:
            v = int.from_bytes(page[reg - self.DISPLAY_PAGE:reg - self.DISPLAY_PAGE + 4], 'little')
            zero = None
            if 0x80000000 <= v < 0x90000000:
                a = v - 0x80000000
                if a + 0x10000 <= len(self.m.ram):
                    zero = round(bytes(self.m.ram[a:a + 0x10000]).count(0) / 0x10000, 3)
            planes[name] = {'addr': '%x' % v, 'ram_zero': zero}
        sheet = self.second_sheet_shown()
        isp = getattr(self.m, 'isp', None)
        jobs = []
        if isp is not None:
            k = getattr(self, '_isp_seen', 0)
            jobs = [dict(j) for j in isp.jobs[k:]]
            self._isp_seen = len(isp.jobs)
        return {'display': disp, 'planes': planes,
                'viewer': 'sheet' if sheet else ('picture' if pic_shown else None),
                'isp_jobs': jobs, 'ground': round(picplane.ground(self.m) * 255)}

    def at_home(self):
        return self.u16(SCREEN) == 0x1001 and self.u16(MESSAGE) == 0

    def home(self):
        """Back to the shooting screen. True when it got there."""
        for _ in range(4):
            if self.at_home():
                break
            self.tap('delete')
        ok = self.at_home()
        self.keys = [] if ok else self.keys + ['(not home)']
        return ok


def main():
    out, steps = sys.argv[1], sys.argv[2:]
    w = Walker(out)
    print(w.shot('start'))
    for s in steps:
        if s.startswith('touch:'):
            x, y = s[6:].split(',')
            w.touch(int(x), int(y))
        elif s.startswith('dial:'):
            k, v = s[5:].split('=')
            w.dial(k, v)
        elif s.startswith('wheel:'):
            k, v = s[6:].split('=')
            w.turn(k, v)
        elif s.startswith('wait:'):
            w.run(float(s[5:]))
            w.keys.append(s)
        else:
            w.tap(s)
        f = w.shot(s)
        print(f['file'], f['screen'], f['message'], 'frames', f['frames'], f['not_painted'] or '')


if __name__ == '__main__':
    main()
