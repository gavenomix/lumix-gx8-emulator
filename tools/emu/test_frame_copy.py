"""Test: the firmware's frame copy is painted - Q.MENU's top and bottom strips (ADDED 2026-11-24). [EMU]

On every Q.MENU frame after the first the firmware clears the whole screen and copies two
strips back from the previous finished frame: it makes an image from the graphics chip's
other finished picture (vgCreateImageStandardDataDMP, 1024 x 768, data 0x15B48D00 /
0x15848D00) and draws rows 0-73 and rows 406-479 of it with vgDrawSubImageDMP. Until
2026-11-24 the painter could do neither (vglog keeps 256 KB of the 3 MB; no sub-image
drawing), so the strips - the Q.MENU's top row of settings and the bottom row - were wiped
by the clear and stayed empty. Owner [HW]: Q.MENU showed bugs; on the body the top row holds
the settings. The painter now keeps its previous frame for such a copy
(vgrender.GRAPHICS_BUFFERS, Renderer.prev_frame, draw_sub_image).

Checks (plain bench rig, Q.MENU from the shooting screen):
  1. the painter skipped nothing and raised nothing in the Q.MENU frames;
  2. the top strip holds the setting labels: light dots (all channels > 180) between x 190
     and 430, y 10 and 60 (where "MP4 4K 24p", "4:3" and "RAW" are drawn), at least 400;
  3. the bottom strip holds ISO and AWB: light dots between x 380 and 540, y 420 and 470,
     at least 300 (the exposure values left of them are drawn in every frame, so they do not tell).
Ways to see it fail:
  --wrong nocopy   the frame-copy rule switched off (GRAPHICS_BUFFERS empty): all three fail.

Offline. Run:  C:/Python314/python -P tools/emu/test_frame_copy.py [--wrong nocopy]   exit 0 = pass. About 30 s.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import numpy as np        # noqa: E402
import vgrender           # noqa: E402
import walk               # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
OUT = os.path.join(ROOT, 'dev', 'viewer', 'out', 'test_frame_copy')
BAD = []


def check(name, ok, detail=''):
    print('%-4s %-62s %s' % ('ok' if ok else 'FAIL', name, detail), flush=True)
    if not ok:
        BAD.append(name)


def light(pic, x0, x1, y0, y1):
    box = pic[y0:y1, x0:x1]
    return int((box.min(axis=2) > 180).sum())


def main():
    wrong = sys.argv[sys.argv.index('--wrong') + 1] if '--wrong' in sys.argv else None
    if wrong not in (None, 'nocopy'):
        print('--wrong takes nocopy')
        return 2
    if wrong == 'nocopy':
        vgrender.GRAPHICS_BUFFERS = ()
    w = walk.Walker(OUT)
    w.shot('shooting screen')
    w.tap('qmenu', settle=3.0)
    f = w.shot('Q.MENU')
    pic = np.asarray(w.picture()).astype(int)
    bad = {k: v for k, v in f['not_painted'].items()}
    check('the painter skipped nothing in the Q.MENU frames', f['screen'] == '0x10ad' and not bad,
          'screen %s, not painted %s' % (f['screen'], bad))
    top, bottom = light(pic, 190, 430, 10, 60), light(pic, 380, 540, 420, 470)
    check('the top strip holds the setting labels (MP4 4K 24p, 4:3, RAW)', top >= 400, '%d light dots' % top)
    check("the bottom strip holds ISO and AWB (right of the exposure line)", bottom >= 300, '%d light dots' % bottom)
    print('RESULT: %s' % ('PASS' if not BAD else 'FAIL (%d): %s' % (len(BAD), '; '.join(BAD))))
    if wrong:
        print('(this was a --wrong %s run: FAIL is the expected result)' % wrong)
    return 1 if BAD else 0


if __name__ == '__main__':
    sys.exit(main())
