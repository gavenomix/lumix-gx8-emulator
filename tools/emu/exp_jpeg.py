"""Experiment: make the JPEG block answer "done" (it decodes nothing yet).

Block 0 = 0x7C060000 (control) + 0x7C064000 (codec); block 1 = 0x7C070000 + 0x7C074000 [OBS].
What the firmware does with it (task 35, FUN_003473bc / 0x347042-0x3473ba; driver 0x186CCE,
0x1A80A4.., 0x1A8CE4; interrupt entries 0x2AF7C.. = interrupts 231-236 for block 0, 237-242
for block 1) [OBS]:
  * sets up registers, then sets bit 15 of control+2 = start, and waits up to 3,000 ms for a
    message on mailbox 0x3B (block 1: 0x42);
  * the 3,000 ms wait is on mailbox 0x3A (block 1: 0x41), posted by interrupt 231 (block 1:
    237) -> 0x1B2298 [EMU: a message on 0x3B alone did not wake task 35];
  * interrupt 234 (block 1: 240) -> handler 0x1B23B8: needs control+0 bit 8, copies bits 8-13
    of codec+8 into 0x1C7A294 (a state code), acknowledges, posts that message;
  * task 35 then reads the state code and codec+0x10: codes 0x34-0x3A mean "not finished"
    (it feeds more data or fails); otherwise bit 2 of codec+0x10 set = finished.
Model: every start is answered after 1 ms with state code 0x31, codec+0x10 = 4, interrupt
234 and, a moment later, interrupt 231. NO PICTURE IS DECODED; where the pixels should go is not known yet. Every start is
recorded with the request the firmware made (registers at that moment).

ADDED 2026-11-22: decode=True (bench.Rig(playback=True)) - a picture for the VIEWER.
  What the firmware does when it plays a picture [EMU, real GX8 files on the card]: it reads
  the file's header and then the large preview inside the file (JPEG file: the second
  picture of its MPF block, 1920 x 1440; RW2 raw file: the JPEG inside it) into one of
  several file buffers (seen: 0x0D000000, 0x0D600000, 0x0D900000), and starts this block
  with, in the control registers [EMU: found by comparing eleven starts of four files]:
     +0x0E          low 16 bits of the input address
     +0x10          bits 11:0 = bits 27:16 of the input address (the top nibble was 1)
     +0x1A / +0x1C  the same for the END of the input (0x1C's top nibble was 8)
     +0x22 / +0x24  output width - 1, height - 1: 1440 x 1088 (a JPEG file's preview) or
                    1920 x 1440 (a raw file's, or a test picture) in Playback; 640 x 480
                    only in two jobs at power-on (CORRECTED 2026-11-23, logged again)
  Input address and length were checked against the files: the bytes there are the file's
  preview stream. Where the block is told its OUTPUT was not found here; the picture goes
  on through the image processor, whose job names a buffer (exp_isp).
  The stand-in decodes the bytes between the two addresses on the PC (Pillow), scales the
  result to the size asked for and keeps it in `pictures`; it writes no pixel into the
  emulated memory. exp_isp ties the picture to the buffer, picplane.py shows it when the
  display controller points there.

CORRECTED 2026-11-23: WHEN the job's registers are read. Bit 15 of control+2 is the FIRST
  write of a job, not the last [EMU: every access to the block around one job was logged]:
  the firmware sets it, clears the codec's tables, clears it again, and only THEN writes the
  size (+0x22 / +0x24) and the input start and end (+0x0E .. +0x1C); its last two writes are
  control+0 = 0x0135 and codec+2 = 1. Until this date the stand-in copied the registers at
  bit 15, so every decode used the input and size of the job BEFORE it: with several files
  in play the viewer showed the wrong file behind a buffer (four real files: two buffers
  held the same picture and one file never showed; six test pictures: Left went 1, 3, 6,
  5 ..). Now the registers are copied, and the input decoded, at the write codec+2 bit 0
  (or, if that never comes, when the stand-in answers). Checked with the card model's log:
  the file a job names is then always the one the firmware loaded into that buffer just
  before, and the whole of it is there [EMU, four real files and six test pictures]. So the
  two sentences that said the firmware "starts the block when only the first 16 KB are in
  the buffer" were an effect of the same fault and are struck; the late decode `fill` that
  stood in for it is gone (a late read of a file buffer can find another file there).
  The answer "done" still comes 1 ms after bit 15. Whether bit 15 or codec+2 is the
  hardware's real start was not looked for in the code [INF: bit 15 = reset].

THIS IS NOT THE CAMERA. It answers one question: what does the firmware do after the decode?

Offline. Use:  import exp_jpeg; exp_jpeg.attach(machine)      (see vglog.run / viewer.py)
"""
import functools
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import gx8smp  # noqa: E402

BLOCKS = ((0x7C060000, 0x7C064000, 234), (0x7C070000, 0x7C074000, 240))
STATE_DONE = 0x31
IN_LO, IN_HI, END_LO, END_HI = 0x0E, 0x10, 0x1A, 0x1C   # control + ..: input start and end [EMU]
SIZE_W, SIZE_H = 0x22, 0x24                        # control + ..: output width - 1, height - 1 [EMU]
MAX_INPUT = 0x00800000                             # we never read more than 8 MB of input
GO_OFF = 0x02                                      # codec + 2, bit 0: the last write of a job's set-up [EMU]
# ADDED 2026-11-24: the firmware's own pictures. At power-on (and again when the calendar
# opens) the firmware has this block decode two 640 x 480 JPEGs of its own, both read from
# RAM 0x0F168000 (4,096 and 2,560 bytes) [EMU]: a dark picture with a bevelled band - our PC
# decode equals the body's RAM buffer 0x0F000000 exactly (notes/SWEEP_2026-11-24.md, finding
# 5) [HW = EMU] - and a flat dark one (brightness 29). The menus draw one of them as their
# full-screen backdrop (vglog EXTERNAL_IMAGE from RAM 0x0F0B4000). These are decoded on every
# rig, even with decode=False (they are small and few), and kept in `own`, apart from the
# photos' decodes (which keep only the last 8).
OWN_INPUT = 0x0F168000


def decode(buf):
    """Decode the JPEG at the start of `buf` (a few bytes of lead-in are skipped). -> image or None."""
    import io
    from PIL import Image
    k = buf.find(b'\xff\xd8\xff', 0, 64)
    if k < 0:
        return None
    try:
        im = Image.open(io.BytesIO(buf[k:]))
        if im.format != 'JPEG':
            return None
        im.load()
        return im.convert('RGB')
    except Exception:                                # noqa: BLE001  (truncated or no picture)
        return None


class Jpeg:
    DONE_COUNTS = 27000                              # 1 ms on our clock
    EARLY = False                                    # True = read the registers at bit 15 (wrong; see CORRECTED)

    def __init__(self, machine, ctl, codec, irq):
        self.m, self.ctl, self.codec, self.irq = machine, ctl, codec, irq
        self.RANGE = (ctl, codec + 0x1000)
        self.r = {}
        self.starts = []                             # (turn, copy of the registers)
        self.decode = False                          # see "ADDED 2026-11-22" in the module text
        self.pictures = []                           # the last few: dict(turn, clock, size, source, image)
        self.own = []                                # the firmware's own pictures (input OWN_INPUT), not evicted by photos
        self.state = 0
        self.flags = 0

    def read(self, addr, size):
        if addr == self.codec + 8:
            return (self.r.get(addr, 0) & ~0x3F00) | (self.state << 8)
        if addr == self.codec + 0x10:
            return self.flags
        return self.r.get(addr, 0)

    def write(self, addr, size, value):
        old = self.r.get(addr, 0)
        self.r[addr] = value
        if addr == self.ctl + 2 and value & 0x8000 and not old & 0x8000 and self.r.get(self.ctl, 0) & 0x100:
            self.starts.append((self.m.turn, dict(self.r)))
            self.armed = True                        # the job's own registers are written AFTER this
            if self.EARLY:                           # the old fault, for the test's --wrong early
                self._go()
            self.m.timers.after(self.DONE_COUNTS, self._done)
        elif addr == self.codec + GO_OFF and value & 1 and getattr(self, 'armed', False):
            self._go()

    def _go(self):
        """The job's registers are all written now (see "CORRECTED 2026-11-23")."""
        self.armed = False
        self.starts[-1] = (self.starts[-1][0], dict(self.r))
        if getattr(self, 'decode', False) or self.input_span()[0] == OWN_INPUT:
            self._decode()

    def input_span(self):
        """(start, end) of the input in RAM, from the control registers."""
        g = lambda off: self.r.get(self.ctl + off, 0)          # noqa: E731
        return (g(IN_HI) & 0x0FFF) << 16 | g(IN_LO), (g(END_HI) & 0x0FFF) << 16 | g(END_LO)

    def _decode(self):
        size = (self.r.get(self.ctl + SIZE_W, 0) + 1, self.r.get(self.ctl + SIZE_H, 0) + 1)
        start, end = self.input_span()
        rec = {'turn': self.m.turn, 'clock': self.m.timers.clock, 'size': size, 'source': start, 'end': end,
               'image': None}
        if 0x01000000 <= start < end <= 0x10000000 and end - start <= MAX_INPUT and size[0] > 1 and size[1] > 1:
            im = decode(bytes(self.m.ram[start:end]))
            if im is not None:
                rec['native'] = im.size
                rec['image'] = im.resize(size)       # stretched to the size asked for, as a decoder would fill it
        self.pictures.append(rec)
        del self.pictures[:-8]
        if start == OWN_INPUT and rec['image'] is not None:  # the firmware's own pictures: kept apart
            rec['own'] = True                                 # (ADDED 2026-11-24, see the module text)
            self.own.append(rec)
            del self.own[:-4]
        isp = getattr(self.m, 'isp', None)
        if isp is not None and size[0] >= 1000:      # screen-size decodes only (640 x 480: two jobs at power-on)
            isp.tie(rec)

    def _done(self):
        if getattr(self, 'armed', False):            # no "go" write was seen: take the registers as they are
            self._go()
        self.state, self.flags = STATE_DONE, 4
        self.r[self.ctl + 2] = self.r.get(self.ctl + 2, 0) & ~0x8000
        self.m.gic.raise_irq(self.irq, 0)            # state code -> 0x1C7A294, message to 0x3B
        self.m.timers.after(self.DONE_COUNTS // 4, functools.partial(self.m.gic.raise_irq, self.irq - 3, 0))


def attach(m):
    """Add both JPEG blocks to a machine that is already built. Returns the two models."""
    out = []
    for ctl, codec, irq in BLOCKS:
        j = Jpeg(m, ctl, codec, irq)
        out.append(j)
        for lo, hi in ((ctl, ctl + 0x1000), (codec, codec + 0x1000)):
            m.devices.append((lo, hi, j))
            for c in m.cores:
                c.add_device_pages(lo, hi)
    m.jpeg = out
    return out
