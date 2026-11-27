"""Test: the Playback button gets the firmware out of the shooting screen (EXPERIMENT, all [EMU]).

Until 2026-11-22 the Playback button did nothing visible and afterwards no key worked. Why
[OBS + EMU]: the controller (task 203) first asks task 45 to stop live view (0x2D302);
that only finishes when the frame task 46 runs, and task 46 had been standing still since
power-on, waiting for a flag that needs interrupt 192. With 192 the frame task ran into its
own start-up run on two motors and reported error 0x28000020 after 2.8 s.
bench.Rig(playback=True) adds four stand-ins (each says in its own file what is known and
what is guessed): exp_axes (the two motors), exp_isp (image processor "done"), exp_gfx's
answer_1c (a second kind of drawing-engine job) - and one corrected input: "no cable in the
USB / AV socket" (gx8controls.CABLE). The bench's default readings are the body's with the
USB cable in; the firmware then takes the cable for a TV lead when Playback starts and
shows "Picture is displayed for 16:9 TV". The owner (2026-11-22): the body never shows
that; Playback shows the first picture of the card full screen [HW].

A  the bench as it is by default: Playback pressed -> the screen word stays 0x1001 and the
   card is not touched. (This is the old dead end; it also shows the test can tell.)
B  playback=True, empty card:
   * 3.2 pretend seconds on the shooting screen: no firmware error, no message; the
     firmware's start-up run on the two motors ended (state word 0x1D06E6C = 2, frame
     counter 0x1C77024 = 14 - both are the body's values [HW, RAM read 2026-11-19]);
   * MENU/SET still opens the menu and Delete closes it;
   * Playback: the frame task answers, the screen word becomes 0x3001, the image processor
     is started at least 3 times and every start is answered, the card is read, frames are
     drawn, the firmware puts up its message 8 - drawn as "No valid picture to play", what
     a camera with an empty card says - and asks for no second display output
     (0x1C76814 = 0), no core stops, no firmware error.
C  playback=True, a card with 6 test pictures (cardfiles.picture_card): the screen word
   becomes 0x3001, NO message is up (the firmware takes the card to hold pictures), and it
   starts the JPEG block and the image processor more often than with the empty card.
   The firmware asks the JPEG block for a picture at screen size (1,000 pixels wide or
   more); exp_jpeg (decode=True) finds a JPEG stream in the firmware's file buffer and
   decodes it on the PC, and walk.py's picture shows it under the screen graphics.
   (Tried by hand with real GX8 files from the web, not part of this test: the firmware
   reads the file's own 1920 x 1440 preview and that is what shows.)

C then walks the card (CHANGED 2026-11-23): Left six times, Right, DISP. four times, Left,
leave Playback, enter it again, Left. After every key the viewer's picture is compared with
a PC decode of each of the six files (ground truth from the PC alone): Left must go one file
number down each time and round to the first; DISP. must not change the file; coming back
must show the file that was left. Also checked: no screen graphics over the picture until
the first DISP. (then there are some), and in the two detailed DISP. states the firmware's
own plane window (picplane.window) is 360 x 240 at (336, 16), full screen otherwise.
ADDED 2026-11-23: on the third DISP. state (the histogram page) the firmware must ask the
histogram unit (exp_hist.py: a stand-in, its counts are made from our PC decode and its scale
is fitted to one picture of the body's screen) for red, green, blue and brightness, in that
order, and draw bars in all four boxes at the left; on the state before it draws none.
(Not checked: that the bars belong to the file on the plane.)
ADDED 2026-11-23 (later): the rear click wheel in Playback (gx8controls.WHEELS). Three clicks
"right" must bring up the 12-picture view, the 30-picture view (both screen word 0x3006, the
picture plane on the graphics chip's second sheet, small pictures painted there: many
colours in the top part of the screen) and the calendar (0x3007); three clicks "left" go
back to the picture (0x3001). The small pictures are our PC decodes laid where the
firmware draws its picture buffers (vglog 'viewer_pixels', vgrender.external_image).
(Not checked: that each small picture is the right file.) Between the two thumbnail views
the firmware slides and tilts the small pictures (owner: the body shows "a little animation"
[HW]); those frames must be painted too (until 2026-11-23 a tilted picture was left out).
ADDED 2026-11-23 (later still): zoom. One wheel click the other way and one Right press: the
screen word is 0x300A, the firmware's own rectangle (picplane.zoom_rect) is 468, 360, 1080,
720 (2.0X, moved 48 to the right), and the viewer's picture is exactly that part of the
file that was on show (a PC cut of the same file: ground truth from the PC alone); one
click back gives the whole picture again.
ADDED 2026-11-24: Delete Multi. Delete, Down, MENU/SET: the screen word is 0x300E, plane A
points at Delete Multi's sheet (picplane.mosaic_view: window 402 x 288 at 228, 88) and each
of the six boxes (three to a row, at 6 + 136 x column, 100 x row; 120 x 88) shows the file of
its number - compared with a PC decode of the card's file (ground truth from the PC alone).
The owner (2026-11-24): the body shows the small pictures there [HW]. The pixels are ours
(exp_isp.mosaic); the places are the firmware's.
B and C also press keys inside Playback: MENU/SET opens the menu, Delete goes back to
Playback, the Playback button returns to the shooting screen.

KNOWN, NOT SOLVED (printed as notes, not counted as failures):
   * keys work in Playback only because one setting byte is held at 0 in the firmware's
     RAM (bench.WIFI_IN_PLAYBACK): with the body's value 1 the firmware waits for its
     Wi-Fi application, which has no stand-in. Which menu item the byte is: not identified;
   * a Left pressed in the first second after the Playback button (first visit) does not
     move the picture: the firmware gets the key while the shooting screen is still up;
   * the picture is shown by the VIEWER only: nothing is written into the emulated memory
     (where the JPEG block is told its input and output was not found), the image processor
     still does nothing, and the plane the picture is on is not modelled.

Ways to see it fail (noaxes, noisp, cable, wifi: run on 2026-11-22; early: 2026-11-23; nohist, nosheet, nozoom:
run when they were added on 2026-11-23. NOT re-run after the later changes of that day (review).
Older wording:
after the histogram check was added, later on 2026-11-23, only nohist was run again):
  --wrong noaxes   playback=True without the motor stand-in -> error 0x28000020, B fails
  --wrong noisp    playback=True without the image processor's answer -> screen stays 0x1001
  --wrong cable    the cable input left as the body's reading (cable in) -> the TV notice
  --wrong wifi     the setting byte bench.WIFI_IN_PLAYBACK left at 1 -> no key works in Playback
  --wrong early    exp_jpeg reads a job's registers at bit 15, as it did until 2026-11-23 ->
                   wrong files behind the plane (Left goes 1, 3, 6, 5 ..)
  --wrong nosheet  the painter puts every frame on one sheet, as it did until 2026-11-23 ->
                   the thumbnails are wiped by the next screen frame
  --wrong nozoom   the viewer shows what is tied to the plane's buffer, as it did until
                   2026-11-23 -> not the zoomed part
  --wrong nohist   the histogram unit answers like plain registers (128 equal counts), as the
                   emulator did until 2026-11-23 -> the firmware gives up, no graphs
  --wrong nomosaic the viewer does not read Delete Multi's sheet, as until 2026-11-24 ->
                   empty boxes (added and run 2026-11-24)
What this does NOT show: anything about the camera. All four stand-ins are ours.

Offline. Run:  C:\\Python314\\python -P tools/emu/test_playback_start.py [--wrong noaxes|noisp|cable|wifi|early|nohist|nosheet|nozoom|nomosaic]
exit 0 = pass. About two minutes. Pictures go to dev/playback/out/test/ (git-ignored).
"""
import gc
import io
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import bench  # noqa: E402
import cardfiles  # noqa: E402
import exp_axes  # noqa: E402
import exp_hist  # noqa: E402
import exp_isp  # noqa: E402
import exp_jpeg  # noqa: E402
import gx8controls  # noqa: E402
import picplane  # noqa: E402
import vgrender  # noqa: E402
import walk  # noqa: E402
import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
OUT = os.path.join(ROOT, 'dev', 'playback', 'out', 'test')
GATE, MOTOR_STATE, MOTOR_COUNT = 0x1E668E8, 0x1D06E6C, 0x1C77024
SHOOT, PLAY, MENU = 0x1001, 0x3001, 0x0001
BAD = []


def check(name, ok, detail=''):
    print('%-4s %-58s %s' % ('ok' if ok else 'FAIL', name, detail), flush=True)
    if not ok:
        BAD.append(name)
    return ok


REF = {}


def file_of(rec, n=6):
    """The number of the test picture (cardfiles.picture) that `rec`'s picture is, None for
    no picture, '?' for a picture that is none of them. Ground truth from the PC alone."""
    if rec is None:
        return None
    for k in range(1, n + 1):
        key = (k, rec['size'])
        if key not in REF:
            REF[key] = Image.open(io.BytesIO(cardfiles.picture(k))).convert('RGB').resize(rec['size']).tobytes()
        if REF[key] == rec['image'].tobytes():
            return k
    return '?'


def run_one(label, playback, card=True, wrong=None, pictures=0):
    """Boot, wait, MENU, Playback. -> dict of what was seen."""
    exp_jpeg.Jpeg.EARLY = wrong == 'early'
    exp_hist.Hist.FLAT = wrong == 'nohist'
    if wrong == 'nosheet':
        vgrender.Renderer.sheet_of = lambda self, swap: False
    if wrong == 'nomosaic':
        picplane.mosaic_view = lambda mm: None
    if wrong == 'nozoom':
        def old_look(self, mm, screen):
            rec = picplane.current(mm) if screen >> 12 == 3 else None
            return (rec['image'], None) if rec else (None, None)
        picplane.Shown.look = old_look
    orig = bench.Rig.__init__
    saved = (exp_axes.attach, exp_isp.attach)
    if wrong == 'noaxes':
        exp_axes.attach = lambda m, **k: None
    if wrong == 'noisp':
        exp_isp.attach = lambda m: None
    # CHANGED 2026-11-26: the Playback rigs get the 15 mm stand-in. Until then they ran with
    # lens=None - a lens that is believed mounted and never answers, a state no body has - and
    # with the timer rule (the default since that day) the firmware then ends on the
    # focal-length question 0x10CF after the first leave of Playback: 8 checks of B / C failed.
    # With the 15 mm all pass under both timer models (notes/RESTORE_REHEARSAL_2026-11-25.md 10).
    bench.Rig.__init__ = lambda self, *a, **k: orig(self, *a, **dict(
        k, playback=playback, card=card, lens='15mm' if playback else None))
    try:
        w = walk.Walker(os.path.join(OUT, label))
    finally:
        bench.Rig.__init__ = orig
        exp_axes.attach, exp_isp.attach = saved
    m, rig = w.m, w.rig
    if wrong == 'wifi':
        rig.playback = False                       # the setting byte back to what the body saved (1)
        m.ram[bench.WIFI_IN_PLAYBACK] = bytes([1])
    if wrong == 'cable' and playback:
        reg, bit = gx8controls.CABLE
        m.power_chip.regs[reg] &= ~(1 << bit)      # the body's reading: a cable is in
    out = {}
    while w.now() < 3.2:                          # past the 2.8 s of the old error
        w.run(0.2)
    rig.count_messages()
    out['idle'] = {'screen': w.u16(walk.SCREEN), 'message': w.u16(walk.MESSAGE), 'error': rig.fw_error,
                   'motor_state': m.u32(MOTOR_STATE), 'motor_count': w.u16(MOTOR_COUNT),
                   'keys': rig.keys_ready()}
    if rig.keys_ready():
        w.tap('menu')
        out['menu'] = w.u16(walk.SCREEN)
        w.tap('delete')
        out['menu_back'] = w.u16(walk.SCREEN)
    w.shot('shooting')
    n_card = len(rig.card.log)
    isp = getattr(m, 'isp', None)
    jp0 = len(m.jpeg[0].starts)
    w.frames = 0
    t_play = m.timers.clock
    rig.controls.tap('play')
    w.run(5.0)
    f = w.shot('after playback')
    rig.count_messages()
    out['play'] = {'screen': w.u16(walk.SCREEN), 'message': w.u16(walk.MESSAGE), 'error': rig.fw_error,
                   'frames': f['frames'], 'card': len(rig.card.log) - n_card,
                   'isp': len(isp.starts) if isp else 0, 'jpeg': len(m.jpeg[0].starts) - jp0,
                   'gate': [m.u32(GATE + 4 * i) for i in range(5)], 'keys': rig.keys_ready(),
                   'second_output': m.u32(0x1C76814),
                   'decodes': [(p['size'], p['source'], p.get('native'), p['image'] is not None)
                               for j in m.jpeg for p in j.pictures if p['clock'] > t_play],
                   'shown': w.played() is not None,
                   'colours': len({tuple(px) for px in __import__('numpy').asarray(w.picture())[::16, ::16].reshape(-1, 3)}),
                   'dead': [(c.n, c.state, c.why) for c in m.cores if c.state in ('dead', 'parked')],
                   'not_painted': f['not_painted']}
    # Which FILE is on the picture plane (picplane.py), told by comparing the viewer's
    # picture with a PC decode of each file on the card, and where the firmware puts it.
    def on_plane():
        rec = picplane.current(m)
        return {'addr': picplane.plane_address(m), 'file': file_of(rec), 'win': picplane.window(m),
                'ink': int((w.r.img[:480, :720, 3] > 0.5).sum()), 'graphs': graphs()}

    # The histogram page: the four boxes at the left of the screen (x 72-265; y 36, 124, 212,
    # 300, 76 dots high: the body's own places [HW, notes/BODY_READ_histogram.md]). A bar is
    # a dot there that is brighter than the box's grey and, for R / G / B, coloured.
    seen = [0]

    def graphs():
        hist = getattr(m, 'hist', None)
        asked = [x[1] for x in hist.made[seen[0]:]] if hist else []
        seen[0] = len(hist.made) if hist else 0
        bars = []
        for k, y in enumerate((36, 124, 212, 300)):
            box = w.r.img[y:y + 76, 72:266, :3]
            lit = box.max(axis=2) > 0.4
            if k < 3:
                lit &= (box.max(axis=2) - box.min(axis=2)) > 0.3
            else:
                lit &= box.min(axis=2) > 0.9
            bars.append(int(lit.sum()))
        return {'asked': asked, 'bars': bars}
    out['walk'] = [on_plane()]
    out['early_left'] = None
    if rig.keys_ready() and pictures:
        for key in ('left',) * pictures + ('right', 'disp', 'disp', 'disp', 'disp', 'left'):
            w.tap(key, settle=2.5)
            out['walk'].append(dict(on_plane(), key=key))
        # leave Playback and come back: the picture left on must be there again
        w.tap('play', settle=4.0)
        out['left_screen'] = w.u16(walk.SCREEN)
        w.tap('play', settle=5.0)
        out['again'] = dict(on_plane(), screen=w.u16(walk.SCREEN))
        w.tap('left', settle=2.5)
        out['again_left'] = on_plane()
        # a Left 0.3 s after the Playback button (the firmware is still changing screens)
        w.tap('play', settle=4.0)
        w.tap('play', settle=0.3)
        rig.count_messages()
        k0, s0 = rig.key_reports, w.u16(walk.SCREEN)
        w.tap('left', settle=4.0)
        rig.count_messages()
        out['early_left'] = dict(on_plane(), reports=rig.key_reports - k0, screen_at_key=s0, before=out['again_left']['file'])
    # the rear click wheel: 12-view, 30-view, calendar, and back
    out['wheel'] = []
    if rig.keys_ready() and pictures and w.u16(walk.SCREEN) == PLAY:
        for d in ('right', 'right', 'right', 'left', 'left', 'left'):
            w.turn('rear', d, settle=4.0)
            top = np.asarray(w.picture())[56:300:4, 20:680:4].reshape(-1, 3)
            out['wheel'].append({'turn': d, 'screen': w.u16(walk.SCREEN), 'sheet': w.second_sheet_shown(),
                                 'colours': len({tuple(px) for px in top})})
        w.shot('after the wheel')
        out['wheel_sub'] = {'painted': w.r.painted.get('vgDrawSubImageDMP', 0),
                            'skipped': {k: v for k, v in w.r.skipped.items() if k.startswith('vgDrawSubImageDMP with')}}
    # zoom: one click in, one Right; the viewer's picture against a PC cut of the same file
    out['zoom'] = None
    if rig.keys_ready() and pictures and w.u16(walk.SCREEN) == PLAY:
        # CHANGED after the review of 2026-11-23: the viewer is NOT asked for the picture before
        # the zoom (it must find the right file by itself), the picture is changed just before
        # (Left, no look), and once more while zoomed (front wheel): each time the viewer's
        # picture must be the firmware's part of THAT file, by a PC cut of the card's file.
        def part_of(k, rect, got):
            if not (isinstance(k, int) and rect and got is not None):
                return False
            ref = Image.open(io.BytesIO(cardfiles.picture(k))).convert('RGB').resize((1920, 1440))
            return ref.crop((rect[0], rect[1], rect[0] + rect[2], rect[1] + rect[3])).tobytes() == got.convert('RGB').tobytes()
        k0 = file_of(picplane.current(m))
        w.tap('left', settle=2.5)                    # another picture; the viewer does not look
        k = (k0 - 2) % pictures + 1 if isinstance(k0, int) else None
        w.turn('rear', 'thumb_right', settle=3.0)
        w.tap('right', settle=2.5)
        rect, got = picplane.zoom_rect(m), w.played()
        same = part_of(k, rect, got)
        w.turn('front', 'right', settle=3.0)         # the next picture, still zoomed
        rect2, got2 = picplane.zoom_rect(m), w.played()
        k2 = k % pictures + 1 if isinstance(k, int) else None
        out['zoom'] = {'screen': w.u16(walk.SCREEN), 'rect': rect, 'same': same, 'file': k,
                       'wheel_screen': w.u16(walk.SCREEN), 'wheel_same': part_of(k2, rect2, got2), 'wheel_file': k2}
        w.turn('rear', 'thumb_left', settle=3.0)
        out['zoom']['back'] = w.u16(walk.SCREEN)
    # Delete Multi (ADDED 2026-11-24): each box against a PC decode of the card's files
    out['multi'] = None
    if rig.keys_ready() and pictures and w.u16(walk.SCREEN) == PLAY:
        w.tap('delete', settle=2.0)
        w.tap('down', settle=1.0)
        w.tap('menu', settle=6.0)
        got = w.played()
        boxes = []
        for i in range(pictures):
            r, c = divmod(i, 3)
            if got is None or got.size != (402, 288) or 100 * r + 88 > 288:
                boxes.append(None)
                continue
            box = np.asarray(got.crop((6 + 136 * c, 100 * r, 6 + 136 * c + 120, 100 * r + 88)), np.int16)
            best = None
            for k in range(1, pictures + 1):
                ref = np.asarray(Image.open(io.BytesIO(cardfiles.picture(k))).convert('RGB').resize((1920, 1440))
                                 .resize((120, 88)), np.int16)
                d = float(np.abs(ref - box).mean())
                if best is None or d < best[1]:
                    best = (k, d)
            boxes.append(best[0] if best[1] < 3 else '?')
        out['multi'] = {'screen': w.u16(walk.SCREEN), 'win': picplane.window(m), 'boxes': boxes}
        w.shot('delete multi')
        for _ in range(3):                           # back to the picture
            if w.u16(walk.SCREEN) == PLAY:
                break
            w.tap('delete', settle=2.0)
    # keys inside Playback: MENU opens the menu, Delete goes back to Playback, Playback leaves
    out['keys'] = {}
    if rig.keys_ready():
        w.tap('menu', settle=1.5)
        out['keys']['menu'] = w.u16(walk.SCREEN)
        w.tap('delete', settle=1.5)
        out['keys']['back'] = w.u16(walk.SCREEN)
        w.tap('play', settle=4.0)
        out['keys']['leave'] = w.u16(walk.SCREEN)
        out['keys']['ready'] = rig.keys_ready()
        out['keys']['dead'] = [(c.n, c.state, c.why) for c in m.cores if c.state in ('dead', 'parked')]
    del w, m, rig
    gc.collect()
    return out


def main():
    wrong = sys.argv[sys.argv.index('--wrong') + 1] if '--wrong' in sys.argv else None
    if wrong not in (None, 'noaxes', 'noisp', 'cable', 'wifi', 'early', 'nohist', 'nosheet', 'nozoom', 'nomosaic'):
        print('--wrong takes noaxes, noisp, cable, wifi, early, nohist, nosheet, nozoom or nomosaic')
        return 2
    if wrong:
        print('--wrong %s' % wrong)

    print('A  the default bench (no stand-ins)')
    a = run_one('A_default', False)
    p = a['play']
    check('A: before Playback the shooting screen is up, keys work', a['idle']['screen'] == SHOOT and a['idle']['keys'])
    check('A: Playback leaves the screen word at 0x1001 (the old dead end)', p['screen'] == SHOOT and p['card'] == 0,
          'screen %#06x, card commands %d, frames %d' % (p['screen'], p['card'], p['frames']))

    print('B  playback=True, empty card')
    b = run_one('B_empty', True, wrong=wrong)
    i, p = b['idle'], b['play']
    check('B: 3.2 s on the shooting screen: no error, no message', i['screen'] == SHOOT and i['message'] == 0
          and i['error'] is None, 'screen %#06x message %#06x error %s' % (i['screen'], i['message'], i['error']))
    check('B: the motor run ended as on the body (state 2, 14 frames)', i['motor_state'] == 2 and i['motor_count'] == 14,
          'state %d, frames %d' % (i['motor_state'], i['motor_count']))
    check('B: MENU/SET opens the menu, Delete closes it', b.get('menu') == MENU and b.get('menu_back') == SHOOT,
          '%s / %s' % (b.get('menu'), b.get('menu_back')))
    check('B: Playback: the screen word becomes 0x3001', p['screen'] == PLAY, '%#06x' % p['screen'])
    check('B: the image processor was started (and answered) 3 times or more', p['isp'] >= 3, '%d' % p['isp'])
    check('B: the card was read after Playback', p['card'] > 100, '%d card commands' % p['card'])
    check('B: frames were drawn in Playback', p['frames'] >= 4, '%d frames' % p['frames'])
    check('B: message 8 is up ("No valid picture to play"), no second output', p['message'] == 8 and p['second_output'] == 0,
          'message %#06x, second output %d' % (p['message'], p['second_output']))
    check('B: no core stopped, no firmware error', not p['dead'] and p['error'] is None, '%s %s' % (p['dead'], p['error']))

    print('C  playback=True, a card with 6 test pictures')
    c = run_one('C_pictures', True, card=cardfiles.picture_card(6), wrong=wrong, pictures=6)
    q = c['play']
    check('C: Playback: the screen word becomes 0x3001', q['screen'] == PLAY, '%#06x' % q['screen'])
    check('C: more JPEG starts than with the empty card', q['jpeg'] > p['jpeg'] >= 0,
          'pictures %d, empty %d' % (q['jpeg'], p['jpeg']))
    check('C: more image processor jobs than with the empty card', q['isp'] > p['isp'], 'pictures %d, empty %d' % (q['isp'], p['isp']))
    check('C: no message up, no second display output asked for', q['message'] == 0 and q['second_output'] == 0,
          'message %#06x, second output %d' % (q['message'], q['second_output']))
    big = [d for d in q['decodes'] if d[0][0] >= 1000]
    check('C: the firmware asks for one picture at screen size, and we can decode it',
          len(big) >= 1 and all(d[3] and d[1] and 0x0D000000 <= d[1] < 0x0E000000 for d in big),
          '%s' % [(d[0], hex(d[1] or 0), d[2]) for d in q['decodes']])
    check('C: the viewer shows a picture (many colours), B does not', q['shown'] and q['colours'] > 40 and not p['shown'],
          'colours sampled: pictures %d, empty card %d' % (q['colours'], p['colours']))
    check('C: no core stopped, no firmware error', not q['dead'] and q['error'] is None, '%s %s' % (q['dead'], q['error']))

    wk = c['walk']
    files = [x['file'] for x in wk]
    n = 6
    down = [(files[0] - 1 - i) % n + 1 for i in range(n + 1)] if isinstance(files[0], int) else None
    check('C: Left six times: each file once, one number down each time, round to the first',
          len(wk) == n + 7 and files[:n + 1] == down, 'files on the plane %s' % files[:n + 1])
    check('C: the plane moves to another buffer with every Left', len(wk) > n and all(
        wk[i]['addr'] != wk[i + 1]['addr'] for i in range(n)), '%s' % [x['addr'] and hex(x['addr']) for x in wk[:n + 1]])
    if len(wk) == n + 7:
        right, d1, d2, d3, d4, last = wk[n + 1:]
        check('C: Right goes one file up', isinstance(files[0], int) and right['file'] == files[0] % n + 1, '%s' % right['file'])
        check('C: no screen graphics over the picture until DISP. is pressed, then there are some',
              wk[0]['ink'] < 500 and right['ink'] < 500 and d1['ink'] > 5000, 'pixels drawn: %d, %d, then %d' % (wk[0]['ink'], right['ink'], d1['ink']))
        check('C: DISP. twice more: the firmware makes the picture small (360 x 240 at 336, 16), same file',
              d2['win'] == (336, 16, 360, 240) and d3['win'] == (336, 16, 360, 240) and d2['file'] == d3['file'] == right['file']
              and right['win'] == d1['win'] == (0, 0, 720, 480), 'windows %s %s %s %s, files %s %s' % (
                  right['win'], d1['win'], d2['win'], d3['win'], d2['file'], d3['file']))
        g2, g3 = d2['graphs'], d3['graphs']
        check('C: the histogram page: the unit is asked for R, G, B, brightness; bars in all four boxes',
              g3['asked'] == [1, 2, 3, 0] and min(g3['bars']) >= 150 and not g2['asked'] and max(g2['bars'][:3]) == 0,
              'asked %s, dots of bars %s; the page before: asked %s, %s' % (g3['asked'], g3['bars'], g2['asked'], g2['bars']))
        check('C: a fourth DISP.: full screen again, no graphics, same file',
              d4['win'] == (0, 0, 720, 480) and d4['file'] == right['file'] and d4['ink'] < 500, '%s file %s, %d pixels' % (d4['win'], d4['file'], d4['ink']))
        check('C: Left after the DISP. round: one file down', isinstance(right['file'], int) and last['file'] == (right['file'] - 2) % n + 1,
              '%s after %s' % (last['file'], right['file']))
        ag, al = c.get('again'), c.get('again_left')
        check('C: leave Playback and enter again: the same file is shown, Left goes one down',
              c.get('left_screen') == SHOOT and ag and ag['screen'] == PLAY and ag['file'] == last['file'] and isinstance(ag['file'], int)
              and al['file'] == (ag['file'] - 2) % n + 1, 'left on %s, back on %s, then Left %s' % (last['file'], ag and ag['file'], al and al['file']))
    wh = c.get('wheel') or []
    check('C: rear wheel right x3: 12-view, 30-view (small pictures on the second sheet), calendar; left x3: back',
          [x['screen'] for x in wh] == [0x3006, 0x3006, 0x3007, 0x3006, 0x3006, PLAY]
          and [x['sheet'] for x in wh] == [True, True, False, True, True, False]
          and min(wh[0]['colours'], wh[1]['colours'], wh[3]['colours'], wh[4]['colours']) >= 60,
          '%s' % [('%#06x' % x['screen'], x['sheet'], x['colours']) for x in wh])
    ws = c.get('wheel_sub') or {'painted': 0, 'skipped': {'not run': 1}}
    check('C: the slide between the two thumbnail views is painted (tilted pictures), none left out',
          ws['painted'] >= 60 and not ws['skipped'], 'small pictures painted %d, left out %s' % (ws['painted'], ws['skipped']))
    z = c.get('zoom') or {}
    check('C: zoom 2.0X + Right: the firmware\'s part is 468, 360, 1080 x 720 and the viewer shows that part of the file',
          z.get('screen') == 0x300A and z.get('rect') == (468, 360, 1080, 720) and z.get('same') and z.get('back') == PLAY,
          '%s' % z)
    check('C: front wheel while zoomed: the viewer shows the part of the NEXT file, not of the one the zoom began on',
          bool(z.get('wheel_same')), 'file %s, same %s' % (z.get('wheel_file'), z.get('wheel_same')))
    mu = c.get('multi') or {}
    check('C: Delete Multi: each of the six boxes shows the file of its number (PC decode)',
          mu.get('screen') == 0x300E and mu.get('win') == (228, 88, 402, 288) and mu.get('boxes') == [1, 2, 3, 4, 5, 6],
          '%s' % mu)
    for label, r in (('B', b), ('C', c)):
        k = r['keys']
        check('%s: in Playback MENU opens the menu, Delete goes back, Playback leaves' % label,
              k.get('menu') == MENU and k.get('back') == PLAY and k.get('leave') == SHOOT and k.get('ready')
              and not k.get('dead'),
              'menu %s, back %s, leave %s' % tuple('%#06x' % k[x] if x in k else 'no key taken' for x in ('menu', 'back', 'leave')))
    print('notes (known, not solved; not counted):')
    e = c.get('early_left')
    if e:
        print('   C: a Left 0.3 s after the Playback button (third visit): the firmware got it (%d key reports, screen '
              'word %#06x at that moment) and the picture %s (file %s, before %s). On the FIRST visit the switch takes '
              'about 1 pretend s and a Left inside it does not move the picture (probe, 2026-11-23): the firmware '
              'gets the key while the shooting screen is still up.' % (
                  e['reports'], e['screen_at_key'], 'moved' if e['file'] != e['before'] else 'did not move', e['file'], e['before']))
    for label, r in (('B', p), ('C', q)):
        print('   %s: message word %#06x; key gate %s; keys accepted %s; not painted %s' % (
            label, r['message'], [hex(g) for g in r['gate']], r['keys'], r['not_painted']))
    print('   pictures: %s' % OUT)
    print('RESULT: %s' % ('PASS' if not BAD else 'FAIL (%d): %s' % (len(BAD), '; '.join(BAD))))
    if wrong:
        print('(this was a --wrong %s run: FAIL is the expected result)' % wrong)
    return 1 if BAD else 0


if __name__ == '__main__':
    sys.exit(main())
