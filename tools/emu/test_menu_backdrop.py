"""Test: the menus' full-screen backdrop is shown (ADDED 2026-11-24).  [EMU]

Every menu screen (and Silent Mode) makes one image from RAM 0x0F0B4000 and draws it over the
whole screen behind the menu rows (notes/SWEEP_2026-11-24.md, finding 5). Nothing is decoded
into emulated memory, so the viewer gives that image the newest of the firmware's own
power-on pictures (exp_jpeg.OWN_INPUT, kept in Jpeg.own; vglog BACKDROP). The body's own
first rows of that buffer are brightness 29 [HW]; which of the two built-in pictures it is
stays an inference.

A  the plain bench rig (bench.Rig(), no Playback stand-ins - start-bench.bat's): MENU/SET.
   The painted picture at four places where only the backdrop shows (right of the rows, top
   and bottom) equals that decode's own dots there (within 2), and the painter reports no
   "image from a RAM buffer without a viewer picture" for the menu.
B  the Playback rig with 12 test pictures: Playback, Left x 10 (more than 8 decodes since
   power-on, so the photos' list no longer holds the power-on pictures), back, MENU inside
   Playback: the same check. (Owner [HW]: MENU in Playback covers the photo full screen.)

Ways to see it fail:
  --wrong nobackdrop   vglog's backdrop rule switched off (as until 2026-11-24): both fail.
  --wrong evicted      the own pictures not kept apart (Jpeg.own emptied before MENU): B fails.

Offline. Run:  C:/Python314/python -P tools/emu/test_menu_backdrop.py [--wrong nobackdrop|evicted]
exit 0 = pass. About two minutes.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import numpy as np        # noqa: E402
import cardfiles          # noqa: E402
import vglog              # noqa: E402
import walk               # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
OUT = os.path.join(ROOT, 'dev', 'playback', 'out', 'test_backdrop')
PLACES = ((700, 10), (700, 470), (660, 120), (650, 400))   # backdrop only: right of the rows [EMU, test picture]
BAD = []


def check(name, ok, detail=''):
    print('%-4s %-66s %s' % ('ok' if ok else 'FAIL', name, detail), flush=True)
    if not ok:
        BAD.append(name)


def own_picture(w):
    own = [p for j in w.m.jpeg for p in getattr(j, 'own', ())]
    return max(own, key=lambda p: p['clock']) if own else None


def look(w, label):
    """-> (ok, detail): the menu's picture at PLACES equals the newest own decode there."""
    f = w.shot(label)
    pic = np.asarray(w.picture()).astype(int)
    rec = own_picture(w)
    if rec is None:
        return False, 'no power-on picture decoded'
    ref = np.asarray(rec['image'].convert('RGB').resize((720, 480))).astype(int)
    got = [tuple(int(v) for v in pic[y, x]) for x, y in PLACES]
    want = [tuple(int(v) for v in ref[y, x]) for x, y in PLACES]
    near = all(max(abs(a - b) for a, b in zip(g, r)) <= 2 for g, r in zip(got, want))
    missing = f['not_painted'].get('image from a RAM buffer without a viewer picture', 0)
    return near and not missing and f['screen'] in ('0x0001',), 'screen %s, dots %s, own picture %s, missing %d' % (
        f['screen'], got, want, missing)


def main():
    wrong = sys.argv[sys.argv.index('--wrong') + 1] if '--wrong' in sys.argv else None
    if wrong not in (None, 'nobackdrop', 'evicted'):
        print('--wrong takes nobackdrop or evicted')
        return 2
    if wrong == 'nobackdrop':
        vglog.BACKDROP = -1
    print('A  the plain bench rig: MENU/SET')
    w = walk.Walker(os.path.join(OUT, 'A'))
    w.tap('menu', settle=3.0)
    ok, detail = look(w, 'menu')
    check('A: the menu shows the backdrop picture behind its rows', ok, detail)
    del w

    # Not through the thumbnail views: after them, MENU makes the firmware decode its own flat
    # picture again right before the draw [EMU, 2026-11-24], and the older "decode of the last
    # second" rule then finds it - the check could not fail. Left through the card gives the
    # photos' decodes instead, and MENU then decodes nothing new.
    print('B  Playback rig, 12 test pictures: Left x 10, then MENU inside Playback')
    w = walk.Walker(os.path.join(OUT, 'B'), card=cardfiles.picture_card(12), playback=True)
    while w.now() < 3.2:
        w.run(0.2)
    w.tap('play', settle=5.0)
    for _ in range(10):
        w.tap('left', settle=2.0)
    decodes = sum(1 for j in w.m.jpeg for _ in j.starts)
    gone = not any(p.get('own') for j in w.m.jpeg for p in j.pictures)
    own_now = sum(len(j.own) for j in w.m.jpeg)
    if wrong == 'evicted':
        for j in w.m.jpeg:
            j.own.clear()
    w.tap('menu', settle=3.0)
    ok, detail = look(w, 'menu in Playback')
    check('B: the power-on pictures are no longer among the last 8 decodes',
          decodes > 8 and gone and own_now == 2, '%d JPEG jobs, own pictures kept apart %d' % (decodes, own_now))
    check('B: MENU inside Playback shows the backdrop picture', ok, detail)

    print('RESULT: %s' % ('PASS' if not BAD else 'FAIL (%d): %s' % (len(BAD), '; '.join(BAD))))
    if wrong:
        print('(this was a --wrong %s run: FAIL is the expected result)' % wrong)
    return 1 if BAD else 0


if __name__ == '__main__':
    sys.exit(main())
