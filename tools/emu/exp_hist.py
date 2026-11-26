"""Stand-in: the histogram unit beside the display controller (0x7C056800 - 0x7C056923).

Why: on the Playback histogram page (fourth DISP. state) the body shows four graphs (R, G, B,
Y) [HW, notes/BODY_READ_histogram.md]; the emulator's firmware drew none. Cause [OBS + EMU,
2026-11-23, notes/HISTOGRAM_2026-11-23.md]: the firmware reads its counts from a hardware
unit, gets 128 equal values (zeros) from plain registers, tries 17 times per graph and gives
up (FUN_00996948 in postboot1).

What the firmware does with the unit [OBS: FUN_002c9f7c, FUN_002dedc4, FUN_002df2f2,
FUN_002df29c, FUN_002ca130 in program; the page's state machine 0x996aa8 in postboot1;
EMU: every access logged on that page]:
  * per graph it writes, at a display tick:
      0x7C05691C = 0
      0x7C056900 = left << 16 | top + 1       (seen: 0x019E001F)
      0x7C056904 = width << 16 | height       (seen: 0x013100E0 = 305 x 224)
      0x7C056908 = which << 16 | divisor      (which: 1, 2, 3, 0 in that order; divisor 7)
      0x7C05690C = 1, 0x7C056910 = (6, 7, 6, 0 for which = 1, 2, 3, 0) << 16
      0x7C056920 = 1, 0x7C056914 = 0x1212
  * every tick after that (17 ms) it writes 0x7C056920 = 0, reads 64 words from 0x7C056800,
    puts 0x7C056920 back, and takes the 64 words as 128 16-bit counts; a count above 255
    becomes 255. If all 128 are equal it tries again, 16 times, then marks the graph
    "failed"; with one graph failed nothing is drawn.
  * left / top / width / height [OBS, 0x996b2e - 0x996b9c]: the shown picture's rectangle
    inside the picture plane, in the display's own coordinates (origin 32, 13 from the
    table at 0x52D44: the same origin picplane.py found), left rounded up to 16, plus a
    fixed 14 on the left that is taken off the width again (FUN_002ca412).
  * divisor = max(7, width * height * 9 / 86400) [OBS, 0x996bbc].  With it a flat picture
    gives 75 a bin whatever the window's size (window / 128 / divisor).

What is GUESSED here [INF], and what speaks for it:
  * WHICH DOTS ARE COUNTED (changed 2026-11-23 after the body read "playback 2" [HW]): on
    the body each of the four graphs of picture 102-0315 adds up to EXACTLY 2,464, for the
    same set-up the emulator's firmware writes (window 305 x 224, divisor 7). 2,464 = 11 x
    224: eleven dots a line. So the unit is taken to count ONE DOT IN EVERY 4 x divisor
    along each line of the window (every 28th here; 305 / 28 rounded up = 11), each such
    dot adding 1 to its bin - no dividing afterwards [INF medium: it gives the exact, equal
    sums; a count divided bin by bin would not. Which dots of the 28, and whether the
    step also runs down the lines, is not known: the first of each 28 is used].
    With the same file on the emulated card (the owner's card in sdcard/) the firmware's
    four count buffers here and on the body agree in shape: correlation 0.96 - 0.98 a graph
    when every dot is counted, 0.91 - 0.95 with this one-in-28 rule (two thin samples of the same
    picture differ more), against 0.5 - 0.7 for the two other files on the card [HW vs
    EMU]. History: first "dots / divisor" (bars ran into the top), then a fitted extra
    divisor 3.4, then 4 (measured on the body's screen picture of another file).
  * bin = value >> 1 (128 bins for 0..255).
  * which: 1 = red, 2 = green, 3 = blue, 0 = brightness. For it: the page's code maps its
    graphs 4 / 0x10 / 0x40 / 1 to 1 / 2 / 3 / 0 and the body shows R, G, B, Y. Brightness
    is taken as 0.299 R + 0.587 G + 0.114 B. What the words at 0x7C056910 mean: not known.
  * the window on the screen: left - 32 - 14, top - 13 (the "+ 1" taken off). The 14 is
    read as the unit sitting 14 dots later in the display chain than the plane [INF
    medium]: so read, the window lies inside the 4:3 picture (x 368..672 of 356..676);
    read as an inset it would run 11 dots past the picture's right edge into black, and
    the body's graphs have nothing in their darkest bins.
  * the dots themselves are OURS: the PC decode that picplane.py lays on the plane, fitted
    into the plane's window. Nothing is read from emulated memory. So the graphs belong
    to our decode of the file, not to the camera's own picture of it.
CHECKED against the body with the same file (102-0315, 2026-11-23): see the paragraph on which
dots are counted. One dot in 4 x divisor is one of several countings that give the body's exact
sum (every 14th dot of every second line, every 7th of every fourth ... do too) [review].

THIS IS NOT THE CAMERA'S UNIT. Offline. Use:  import exp_hist; exp_hist.attach(machine)
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import numpy as np        # noqa: E402
import picplane           # noqa: E402

BASE = 0x7C056800                                  # 64 result words
CTL = 0x7C056900
END = 0x7C056924
WIN_POS, WIN_SIZE, MODE = CTL + 0x00, CTL + 0x04, CTL + 0x08
CHAIN_DELAY = 14                                   # FUN_002ca412 [OBS the number, INF its meaning]
DOTS_PER_DIVISOR = 4                               # one dot in every 4 x divisor of a line is counted [INF, see above]
WHICH = {0: 'brightness', 1: 'red', 2: 'green', 3: 'blue'}


class Hist:
    FLAT = False                                   # for the test's --wrong: answer like plain registers

    def __init__(self, machine):
        self.m = machine
        self.r = {}                                # control registers as written
        self.key = None                            # what the counts below were made from
        self.counts = [0] * 128
        self.made = []                             # (clock, which, window on screen, divisor, sum): one per new result
        self.reads = 0

    # -- what the firmware asked for ------------------------------------------------------
    def request(self):
        """(which, divisor, (x, y, w, h) on the 720 x 480 screen) from the registers."""
        pos, size, mode = (self.r.get(a, 0) for a in (WIN_POS, WIN_SIZE, MODE))
        x = (pos >> 16) - picplane.ORIGIN[0] - CHAIN_DELAY
        y = (pos & 0xFFFF) - 1 - picplane.ORIGIN[1]
        return mode >> 16, mode & 0xFFFF, (x, y, size >> 16, size & 0xFFFF)

    def screen_picture(self, rec, win):
        """The picture plane as it lies on the 720 x 480 screen (8-bit RGB)."""
        out = np.zeros((480, 720, 3), np.uint8)
        x, y, w, h = win
        out[y:y + h, x:x + w] = (picplane.fitted(rec['image'], w, h) * 255 + 0.5).astype(np.uint8)
        return out

    def _make(self):
        which, divisor, (x, y, w, h) = self.request()
        rec = picplane.current(self.m)
        win = picplane.window(self.m) or (0, 0, 720, 480)
        key = (which, divisor, x, y, w, h, picplane.plane_address(self.m) if rec else None, win)
        if key == self.key:
            return
        self.key = key
        counts = [0] * 128
        if rec is not None and divisor and w > 0 and h > 0 and which in WHICH:
            pic = self.screen_picture(rec, win)
            part = pic[max(0, y):max(0, y + h), max(0, x):max(0, x + w)].astype(np.float32)
            if which == 0:
                v = part[:, :, 0] * 0.299 + part[:, :, 1] * 0.587 + part[:, :, 2] * 0.114
            else:
                v = part[:, :, which - 1]
            step = DOTS_PER_DIVISOR * divisor
            bins = np.bincount((np.clip(v[:, ::step] + 0.5, 0, 255).astype(np.uint8) >> 1).ravel(), minlength=128)
            counts = [min(0xFFFF, int(c)) for c in bins]
        self.counts = counts
        self.made.append((self.m.timers.clock, which, (x, y, w, h), divisor, sum(counts)))
        del self.made[:-64]

    # -- the device -----------------------------------------------------------------------
    def read(self, addr, size):
        if BASE <= addr < CTL and not self.FLAT:
            if addr == BASE:                       # the firmware reads the block from its start
                self._make()
                self.reads += 1
            i = (addr - BASE) // 4 * 2
            word = self.counts[i] | self.counts[i + 1] << 16
            return (word >> 8 * (addr & 3)) & ((1 << 8 * size) - 1)
        return self.r.get(addr, 0)

    def write(self, addr, size, value):
        self.r[addr] = value


def attach(m):
    """Add the stand-in to a machine that is already built. Returns it (also m.hist)."""
    m.hist = Hist(m)
    m.devices.append((BASE, END, m.hist))
    for c in m.cores:
        c.add_device_pages(BASE, END)
    return m.hist
