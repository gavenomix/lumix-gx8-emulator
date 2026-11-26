"""The picture plane for the viewers: which decoded picture the firmware has on the screen,
and that picture laid under the screen graphics.

What is the firmware's own [OBS + EMU, 2026-11-22, real GX8 files on the card]:
  * the picture plane's buffer address is written to the display controller, 0x7C050E20
    (and three copies, and 0x7C050E80..): a bus address, RAM address + 0x80000000. It
    changes with every Left / Right in Playback and takes the values the image processor
    was given as output address shortly before (exp_isp, OUT_LO / OUT_HI);
  * on entering Playback the firmware decodes the picture to show and its neighbours at
    once (with four files: all four) and keeps each in a buffer of its own; Left / Right
    then only point the plane at another buffer, nothing is decoded again.
What is OURS:
  * exp_jpeg decodes on the PC; exp_isp ties "the picture decoded last" to the output
    address of the image-processor job around it (the two starts are 1-3 ms apart), without
    writing a pixel into the emulated memory. So the pointer is the firmware's, the pixels
    behind it are ours. A wrong tie would show the wrong picture - and did until
    2026-11-23 (exp_jpeg read each job's registers one job too early); since then
    test_playback_start.py compares every picture with a PC decode of the card's files;
  * the placement inside the plane's window: the picture keeps its shape and is fitted
    into the window, black beside it. The window itself (size and place) is the firmware's,
    read from its registers since 2026-11-23 (window()); the body's own framing was not
    compared.

  current(machine)            -> the decode record on the plane now, or None
  window(machine)             -> (x, y, w, h) of the plane on the screen, from the firmware's registers
  compose(osd, image, win)    -> 8-bit RGB array: screen graphics (float RGBA, 0..1) over the picture
"""
import numpy as np

import exp_look      # loaded here, not at first use: snapshot.source_key hashes the modules that are loaded
import exp_sensor    # when a state is saved, so a module pulled in later would make every state unusable

PLANE_ADDR = 0x7C050E20
WINDOW = 0x7C050F44                                # size, left, top of the picture plane [EMU]
ORIGIN = (0x20, 0x0D)
BUS = 0x80000000


def plane_address(m):
    page = PLANE_ADDR & ~0xFFF
    v = int.from_bytes(bytes(m.hw_page(page)[PLANE_ADDR - page:PLANE_ADDR - page + 4]), 'little')
    return v - BUS if v >= BUS else None


def window(m):
    """Where the firmware puts the picture plane on the 720 x 480 screen: (x, y, w, h).
    0x7C050F44 = width << 16 | height, 0x7C050F48 = left edge + 0x20, 0x7C050F4C (low half)
    = top edge + 0x0D [EMU, 2026-11-23: full screen is 720 x 480 at 0x20 / 0x0D; in the two
    DISP. states with detailed information the firmware writes 360 x 240 at 0x170 / 0x1D,
    that is x 336, y 16. INF: 0x20 / 0x0D are the screen's own origin]. None when the
    registers hold nothing usable."""
    page = WINDOW & ~0xFFF
    b = bytes(m.hw_page(page))
    size, left, top = (int.from_bytes(b[a - page:a - page + 4], 'little') for a in (WINDOW, WINDOW + 4, WINDOW + 8))
    w, h, x, y = size >> 16, size & 0xFFFF, left - ORIGIN[0], (top & 0xFFFF) - ORIGIN[1]
    if not (0 < w <= 720 and 0 < h <= 480 and 0 <= x <= 720 - w and 0 <= y <= 480 - h):
        return None
    return x, y, w, h


def on_second_sheet(m):
    """True while the plane's address register holds an address of the graphics chip's kind
    (top digit 1, as the screen's own 0x15848D00) and not a picture buffer's (top digit 8):
    the firmware then shows the graphics chip's SECOND drawing sheet on the plane - Playback's
    thumbnail views [EMU, 2026-11-23: registers compared between the views; INF the rule].
    The caller checks that the firmware is in Playback."""
    page = PLANE_ADDR & ~0xFFF
    return int.from_bytes(bytes(m.hw_page(page)[PLANE_ADDR - page:PLANE_ADDR - page + 4]), 'little') >> 28 == 1


# ---- the ground under the planes (ADDED 2026-11-23; a stand-in for ONE screen) ------------
# THE THUMBNAIL VIEWS NEED NOTHING HERE. What the firmware draws on the second sheet is
# what the body shows [owner, comparing the bench with the body, 2026-11-23: on the body the
# grey ground is dark, "the thumbnails have no treatment on them: normal contrast, and the
# yellow is more saturated"]. The firmware's own drawing calls say the same [EMU]: the ground
# is one solid panel of colour 39 / 40 / 40, the small pictures are drawn as they are, the
# frame is 245 / 189 / 62, every one fully solid, and the colour-transform setting
# (0x1170 / 0x1171) is the identity in the resting frames.
# Two readings of mine were built on a phone photograph of that screen and were WRONG:
# "plane A half solid over a light ground" (thumbnails washed out) and "the sheet shown
# through a linear-to-sRGB curve" (ground too light, thumbnails and frame changed). The
# photograph showed the ground at 130 where the firmware draws 39: a phone lifts the dark
# end of a screen in a dark room. A photograph gives the lay-out, not the levels.
#
# THE CALENDAR is the one screen where the body shows something the firmware's drawing
# does not: its ground is "light grey" [owner, HW], and here the screen graphics are
# see-through outside the cells, the marks and the small picture, with only black under
# them. What the registers say [EMU; the same code path on the body]: plane B's window
# (0x7C050EA8) is the whole screen there and on the histogram page it is plane A's small
# one (black ground on the body, owner). So: where plane B's window is the whole screen
# and B is not off (0x7C050EC0 = 0x80 on the shooting screen), a flat grey is laid under
# plane A [INF medium]. It shows on the calendar only (elsewhere plane A covers the
# screen). WHAT plane B shows there is not known - its buffer is empty in the emulator.
# The grey's VALUE is the weakest part: the photograph has the ground at 226 with the blue
# cells at 76 / 153 / 205, which the firmware draws as 54 / 104 / 133 - the photograph is
# about 1.45 times too bright there, so the ground is about 155. The nearest grey the
# firmware itself uses on this screen is 160 (a paint of the calendar's own drawing, and
# entry 4 of the colour table): that is taken. (Earlier values here, 217 and 218, were
# scaled by the yellow cell, which is clipped in the photograph.)
#
# CORRECTED 2026-11-24: the ground is the display controller's own BACKGROUND register,
# 0x7C050EEC (low byte), set by the firmware per screen - not plane B and not a fitted grey.
# Evidence: in the emulator it is 0x0D on the shooting screen, the picture, the 12-view and
# the Delete list (0 in the menus, on the MENU screens inside Playback and a few others:
# notes/SWEEP_2026-11-24.md), 0xB0 on the calendar and 0x60 on Delete Multi - exactly the two screens
# the owner sees grey ground on (calendar "light grey", Delete Multi grey [owner, HW]). The
# body's own reads of the page agree [HW, ram/]: calendar 0xB0 (r1_R, = the emulator),
# histogram page 0x0D (r3_R1_3, =), zoom 4.0X 0x0D (r3a_R, =), and 0x60 on the cable-in
# 12-view (r4_R / r4b_R), the one body screen read whose plane A is a 0xB8000000 sheet of
# boxes, as Delete Multi's is (the emulator's cable-in 12-view had 0x0D there:
# BODY_READ_playback2.md, not explained). The value is taken as a brightness, 0-255, full
# range, no colour [INF medium: the planes' brightness is full range - the body's flat
# picture reads 29 for about 30 on screen, BODY_READ_playback2.md - and 0x7C050EE0-EE8 next
# to it are a window, nothing like colour]. So the calendar's ground is 176 (the stand-in
# was 160) and Delete Multi's 96.
PLANE_B_WINDOW, PLANE_B_OFF = 0x7C050EA8, 0x7C050EC0
FULL_SCREEN = 0x02D001E0
BACKGROUND = 0x7C050EEC


def _reg(m, addr):
    page = addr & ~0xFFF
    return int.from_bytes(bytes(m.hw_page(page)[addr - page:addr - page + 4]), 'little')


def ground(m):
    """The grey (0..1) where no picture plane covers the screen: the firmware's background
    register 0x7C050EEC (CORRECTED 2026-11-24, see the text above; until then a flat 160 on
    the calendar only). What plane B shows when it is on is still not drawn."""
    return (_reg(m, BACKGROUND) & 0xFF) / 255.0


def compose_sheet(osd, sheet, ground=0.0):
    """osd, sheet: float RGBA (0..1) of the same size - the screen graphics over the second
    sheet as the firmware drew it, over a flat `ground` grey where the sheet is not solid.
    -> 8-bit RGB array"""
    sa = sheet[:, :, 3:4]
    under = sheet[:, :, :3] * sa + ground * (1.0 - sa)
    a = osd[:, :, 3:4]
    return (np.clip(osd[:, :, :3] * a + under * (1.0 - a), 0, 1) * 255 + 0.5).astype(np.uint8)


def current(m):
    isp = getattr(m, 'isp', None)
    if isp is None:
        return None
    addr = plane_address(m)
    rec = isp.buffers.get(addr) if addr is not None else None
    return rec if rec and rec.get('image') is not None else None


# ---- zoom (ADDED 2026-11-23) ---------------------------------------------------------------
# In Playback's zoom (screen word 0x300A) the firmware keeps the part of the picture that is
# on show as four plain numbers [EMU, RAM compared across wheel clicks and cursor presses,
# six test pictures and the owner's RW2 files alike]:
#   0x1C782B0  left, top, width, height     e.g. 2.0X: 420, 360, 1080, 720; 4.0X: 690, 540,
#              540, 360; 8.0X: 824, 630, 270, 180; 16.0X: 892, 674, 136, 90; one cursor
#              press moves it by 48
#   0x3F67844  the zoom x 100 (200, 400, 800, 1600), 0x3F67850 the middle (960, 720 at first)
# The numbers are dots of a 1920 x 1440 picture - the size the firmware asked the JPEG block
# for with these files [INF: the decode's own size; not seen with a file whose large decode
# is another size]. At 1x the part would be 2160 x 1440: a 3 : 2 screen round a 4 : 3 picture.
# The image processor's zoom jobs (notes/PLAYBACK_2026-11-22.md UPDATE 11) decode nothing,
# so no picture is tied to the plane's buffer then: the viewers keep the picture that was on
# show when the zoom began and cut this part out of it. OURS: the cut and the enlarging are
# done on the PC; what the body's own enlarging looks like was not compared.
ZOOM_SCREEN = 0x300A
ZOOM_RECT = 0x1C782B0


def zoom_rect(m):
    """(left, top, width, height) of the part on show, in dots of the decoded picture; None
    when the numbers are not a usable rectangle."""
    x, y, w, h = (int.from_bytes(m.ram[ZOOM_RECT + 4 * i:ZOOM_RECT + 4 * i + 4], 'little', signed=True) for i in range(4))
    return (x, y, w, h) if 0 < w <= 8192 and 0 < h <= 8192 and -8192 < x < 8192 and -8192 < y < 8192 else None


def zoomed(image, rect):
    """That part of `image` (PIL RGB), black where the part reaches past the picture."""
    x, y, w, h = rect
    return image.crop((x, y, x + w, y + h))


def newest_large_decode(m):
    """The newest decode at screen size or more (1,000 dots wide and up), or None. In zoom
    this is the file on show [EMU]: the firmware decodes a file again when the zoom begins
    on it (one JPEG job at the first zoom step) and when the front wheel brings up another
    file while zoomed; the zoom's own image-processor jobs decode nothing."""
    best = None
    for j in getattr(m, 'jpeg', ()):
        for p in getattr(j, 'pictures', ()):
            if p.get('image') is not None and p['size'][0] >= 1000 and (best is None or p['clock'] > best['clock']):
                best = p
    return best


# ---- Delete Multi's small pictures (ADDED 2026-11-24) -----------------------------------------
# On Delete Multi the firmware points plane A at 0xB8000000 (0xB8032000 two rows down) with a
# 402 x 288 window at (228, 88), and has the image processor lay the boxes into RAM from
# 0x08000000 (exp_isp.py, "ADDED 2026-11-24") [EMU]. The plane's address is read here as RAM
# 0x08000000 + the same offset: 0xB8000000 is not RAM + 0x80000000 as the other planes' are,
# and the top bits are taken to be ignored [INF medium: the offsets match the boxes exactly,
# and the body's 12-view had plane A at 0xB8000000 too, BODY_READ_playback2.md]. plane_address()
# is left as it was. OURS: the pixels (exp_isp.mosaic, our PC decodes).
MOSAIC_PLANE = 0xB8000000


def mosaic_view(m):
    """(PIL RGB picture of the plane's window, key) on Delete Multi's sheet, or None."""
    isp = getattr(m, 'isp', None)
    v = _reg(m, PLANE_ADDR)
    if isp is None or isp.mosaic is None or v & 0xF0000000 != MOSAIC_PLANE & 0xF0000000:
        return None
    import exp_isp
    off = v - MOSAIC_PLANE
    win = window(m)
    if win is None or not 0 <= off < exp_isp.MOSAIC_STRIDE * exp_isp.MOSAIC_ROWS:
        return None
    y, x = divmod(off, exp_isp.MOSAIC_STRIDE)
    w, h = win[2], win[3]
    if x + w > exp_isp.MOSAIC_DOTS or y + h > exp_isp.MOSAIC_ROWS:
        return None
    from PIL import Image
    import numpy as np
    part = isp.mosaic[y:y + h, x:x + w].copy()
    g = int(round(ground(m) * 255))
    if isp.mosaic_pic is not None:                   # the wipe's and fills' parts: the screen's ground
        part[~isp.mosaic_pic[y:y + h, x:x + w]] = g  # shows there (exp_isp, ADDED 2026-11-24, later) [INF]
    return Image.fromarray(part, 'RGB'), ('mosaic', isp.mosaic_jobs, v, win, g)


class Shown:
    """Which picture a viewer should lay on the plane, zoom included. look(m, screen word) ->
    (PIL image, key) or (None, None); the key changes when the picture or its part does.
    CORRECTED 2026-11-23 (review): the first version cut the zoom's part out of "the picture
    this object last saw before the zoom" - wrong when the picture changed without a look
    (Left, then zoom) or while zoomed (front wheel). Now the file comes from the machine
    alone (newest_large_decode); nothing is remembered between looks."""

    def look(self, m, screen):
        if screen >> 12 != 3:
            # ADDED 2026-11-25: outside Playback the plane can show a live buffer (exp_sensor.py:
            # the firmware's pointer and window, our still picture). Nothing without a sensor.
            pic = exp_sensor.live(m)
            if pic is not None:
                if getattr(m.sensor, 'look', True):  # our guess at the style's numbers (exp_look.py)
                    pic, lkey = exp_look.apply(m, pic)
                    return pic, ('live', m.sensor.source, lkey)
                return pic, ('live', m.sensor.source)
            return None, None
        if screen == ZOOM_SCREEN:
            rect, rec = zoom_rect(m), newest_large_decode(m)
            if rect and rec is not None:
                return zoomed(rec['image'], rect), (rec['clock'], rec['source'], rect)
        mv = mosaic_view(m)                          # Delete Multi (ADDED 2026-11-24)
        if mv is not None:
            return mv
        rec = current(m)
        if rec is None:
            return None, None
        return rec['image'], (rec['clock'], rec['source'], None)


def fitted(image, w, h):
    """`image` fitted into w x h, keeping its shape, on black. -> float RGB array 0..1"""
    out = np.zeros((h, w, 3), np.float32)
    iw, ih = image.size
    scale = min(w / iw, h / ih)
    pw, ph = max(1, round(iw * scale)), max(1, round(ih * scale))
    x, y = (w - pw) // 2, (h - ph) // 2
    out[y:y + ph, x:x + pw] = np.asarray(image.resize((pw, ph)), np.float32) / 255.0
    return out


def compose(osd, image, win=None, ground=0.0):
    """osd: float RGBA (0..1, not premultiplied) of the screen graphics; image: PIL RGB;
    win: (x, y, w, h) from window(), or None = the whole screen; ground: the grey outside
    the window (ground())."""
    h, w = osd.shape[:2]
    if win and (win[2], win[3]) != (w, h):
        x, y, ww, wh = win
        under = np.full((h, w, 3), ground, np.float32)
        under[y:y + wh, x:x + ww] = fitted(image, ww, wh)
    else:
        under = fitted(image, w, h)
    a = osd[:, :, 3:4]
    out = osd[:, :, :3] * a + under * (1.0 - a)
    return (np.clip(out, 0, 1) * 255 + 0.5).astype(np.uint8)
