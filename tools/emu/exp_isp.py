"""Stand-in: the image processor answers "done" (it processes nothing).

Two engines, 0x7C020000 and 0x7C021000 [INF medium, notes/IMAGE_PATH.md]. What the firmware
does with engine 0 when Playback starts [OBS + EMU, 2026-11-22]:
  * task 20 (in postboot1) sends job 0x25102 to task 37, which sends job 0x21052 to task 33;
  * task 33 (job runner FUN_000f6e38) writes its register blocks (0x7C020000-0x7C02DFFF),
    sets bit 15 of +0x004 = start, and waits for a message on mailbox 0x36;
  * interrupt 222's handler (0xAE104) posts that message; 223 (0xAE10C) posts mailbox 0x37.
    [INF: 223 / 0x37 belong to engine 1 and task 34 in the same way; not seen running.]
  With plain registers nothing answers: task 33 waits, task 20 waits for task 37, and the
  switch to Playback stops there. With this stand-in six jobs go through in 6 ms and the
  firmware's screen word becomes 0x3001 (Playback) [EMU].
Model: every start (bit 15 written 1 to +0x004) is answered 1 ms later with interrupt 222
(engine 1: 223). The register writes are kept as plain registers. NOTHING IS PROCESSED: no
picture is resized, converted or shown. The six jobs are recorded with the time.

ADDED 2026-11-22 (same day): the job's output address, and which picture is in which buffer.
  The two 16-bit registers 0x7C02D06A (low half) and 0x7C02D06C (high half) hold a RAM address
  at the start of every second job; the addresses seen there (0x0F000000, 0x0F26FE00,
  0x0F4DFC00, 0x0F5BC400) are exactly the ones the display controller's picture-plane
  register 0x7C050E20 is pointed at later, + 0x80000000 [EMU]. [INF: the job's output
  buffer.] Around every JPEG start there are four image-processor starts within 3 ms, two
  of them with such an address: the decoded picture goes through this block into that
  buffer [INF]. So `buffers[address]` = the picture exp_jpeg decoded within TIE_COUNTS of a
  start that names the address (picplane.py shows it when the plane points there).
  Nothing is written into the emulated memory.
  CORRECTED 2026-11-23: the tie was right, the picture was not - exp_jpeg read each job's
  registers one job early (see its text). The order seen per job is: start naming
  0x0E800000, start naming the buffer (or the other way round), the JPEG job, start naming
  buffer + 0x28, start naming the buffer [EMU].

ADDED 2026-11-24: Delete Multi's sheet of small pictures (`mosaic`). What the firmware does on
  that screen [EMU, 13 numbered test pictures and the owner's three RW2 files]: it points the
  display's picture plane A at 0xB8000000 with a 402 x 288 window at (228, 88), and has this
  block lay the small pictures into RAM from 0x08000000: first one job of 448 x 900 there
  (a wipe [INF]), then for each file: the file's decode down to 480 x 360 (0x0BC00000), to a
  160 x 120 slot (0x04000000 + n x 0x12000), a 132 x 88 job at the box's place (a fill
  [INF]) and a 120 x 88 job at the box's place + 6 (the small picture). Places: three to a
  row, 136 apart (0x88), rows 0x19000 apart. Output size = words 0x7C02D086 / D088; the
  second output (D06E / D070) is always the first + 0x200. Read as a buffer of 1,024-byte
  rows, brightness in the left 512 and colour from +0x200 (as the body's 1,536-byte rows of
  the full-screen planes [HW, BODY_READ_playback2.md]), that is 136 dots apart and rows 100
  dots apart: the boxes on the screen [INF strong: the window's 402 dots hold exactly three
  120-dot pictures at 6, 142, 278]. Word 0x7C02C000 of a small-picture job = (its slot -
  0x04000000) >> 6 for all 13 [EMU]; the wipe and the fills name 0xB760 there, no slot
  (0x042DD800: not known) - painted black here [INF]. Going down past the second row, the
  firmware lays all the boxes again and moves the plane to 0xB8032000 (two rows on).
  OURS: `mosaic` is an RGB picture of that RAM (1,024 rows x 512 dots, brightness side only),
  painted job by job with our PC decodes (the slot's tie, as for the thumbnail views); the
  emulated memory stays empty. picplane.mosaic_view cuts the plane's window out of it.

ADDED 2026-11-25: `answer_armed` (off by default; bench.Rig(live=True) switches it on). In live
  view (exp_frames, live=True) the firmware does not start engine 0 with bit 15 of + 0x004: it
  once a frame it writes + 0x002 = 0x4F06 (bit 2 set; the idle value is 0x4F02) five times and
  then + 0x004 = 0x1904 five times, all at the same moment, and its job runner waits 50 ms for
  the engine [EMU, dev/liveview/probe_armed.py; the 50 ms: OBS, notes/IMAGE_PATH.md]. With
  answer_armed the first write of such a burst is taken as ONE start: noted in `jobs`
  ('armed': True) and answered with interrupt 222 one millisecond later; the job names a
  1,732 x 782 source (the body's live-view job: 1,728 x 778 [HW]). [INF low: bit 2 = "run with
  the next frame".] CORRECTED 2026-11-25 (review): at first every one of the five writes was
  counted and answered, which read as "about four jobs a frame"; it is one start a frame.
  The output words these jobs use were not looked for.

THIS IS NOT THE CAMERA. It answers one question: what does the firmware do after the job?

Offline. Use:  import exp_isp; exp_isp.attach(machine)
"""
import functools
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

ENGINES = ((0x7C020000, 222), (0x7C021000, 223))
START_OFF, START_BIT = 0x004, 0x8000
ARM_OFF, ARM_BIT = 0x002, 0x0004                 # live view's way to start engine 0 (ADDED 2026-11-25)
ARMED_KEPT = 4000                                # armed jobs kept in `jobs` (about half a minute of live view)
OUT_LO, OUT_HI = 0x7C02D06A, 0x7C02D06C          # the job's output address, two halves [INF]
TIE_COUNTS = 270000                              # 10 ms: a decode and a job this close belong together
OUT_W, OUT_H, SOURCE = 0x7C02D086, 0x7C02D088, 0x7C02C000   # output size; the source word (see ADDED 2026-11-24)
SRC_W, SRC_H = 0x7C02D05C, 0x7C02D05A            # the source picture's size [EMU: 160 x 120 for a slot; ADDED 2026-11-24]
SLOTS = 0x04000000                              # Delete Multi's 160 x 120 slots; SOURCE << 6 is the offset
MOSAIC = 0x08000000                              # Delete Multi's sheet: rows of 1,024 bytes [INF strong]
MOSAIC_STRIDE, MOSAIC_ROWS, MOSAIC_DOTS = 1024, 1024, 512


class Isp:
    DONE_COUNTS = 27000                              # 1 ms on our clock

    def __init__(self, machine):
        self.m = machine
        self.starts = []                             # (turn, clock, engine number)
        self.last_out = None                         # (clock, address) of the last start that named one
        self.buffers = {}                            # output address -> exp_jpeg's record of the picture
        self.outs = []                               # the last (clock, output address) pairs, for reports
        self.jobs = []                               # every start: output, sizes, source words (walk.py's sweep facts)
        self.mosaic = None                           # Delete Multi's sheet (RGB uint8), made on its first job
        self.mosaic_pic = None                       # True where a small picture was laid (else: the ground shows)
        self.mosaic_jobs = 0                         # jobs laid into it so far (a key for the viewers)
        self.mosaic_log = []                         # the last (clock, x, y, w, h, decode clock or None)
        self.answer_armed = False                    # live view's starts (ADDED 2026-11-25)
        self.armed = 0                               # how many of them were answered
        self.armed_at = None                         # the clock of the last one (a burst is one start)

    def read(self, addr, size):
        return None                                  # plain registers: reads give the last write

    def write(self, addr, size, value):
        for n, (base, irq) in enumerate(ENGINES):
            if addr == base + START_OFF and value & START_BIT:
                self.starts.append((self.m.turn, self.m.timers.clock, n))
                r = self._reg16
                self.jobs.append({'engine': n, 'clock': self.m.timers.clock,
                                  'out': '%x' % (r(OUT_HI) << 16 | r(OUT_LO)), 'out_size': [r(OUT_W), r(OUT_H)],
                                  'src_size': [r(SRC_W), r(SRC_H)], 'src_words': ['%x' % r(SOURCE), '%x' % r(SOURCE + 2)]})
                self._note_output()
                self._mosaic_job()
                self.m.timers.after(self.DONE_COUNTS, functools.partial(self.m.gic.raise_irq, irq, 0))
        if (self.answer_armed and addr == ENGINES[0][0] + ARM_OFF and value & ARM_BIT
                and (self.armed_at is None or self.m.timers.clock - self.armed_at >= self.DONE_COUNTS)):
            r = self._reg16
            self.armed += 1
            self.armed_at = self.m.timers.clock
            self.jobs.append({'engine': 0, 'clock': self.m.timers.clock, 'armed': True,
                              'out': '%x' % (r(OUT_HI) << 16 | r(OUT_LO)), 'out_size': [r(OUT_W), r(OUT_H)],
                              'src_size': [r(SRC_W), r(SRC_H)], 'src_words': ['%x' % r(SOURCE), '%x' % r(SOURCE + 2)]})
            if len(self.jobs) > 2 * ARMED_KEPT:
                del self.jobs[:-ARMED_KEPT]
            self.m.timers.after(self.DONE_COUNTS, functools.partial(self.m.gic.raise_irq, ENGINES[0][1], 0))

    def _reg16(self, addr):
        page = addr & ~0xFFF
        return int.from_bytes(bytes(self.m.hw_page(page)[addr - page:addr - page + 2]), 'little')

    def _note_output(self):
        addr = self._reg16(OUT_HI) << 16 | self._reg16(OUT_LO)
        if not 0x01000000 <= addr < 0x10000000:
            return
        now = self.m.timers.clock
        self.last_out = (now, addr)
        self.outs.append((now, addr))
        del self.outs[:-64]
        last = None
        for j in getattr(self.m, 'jpeg', ()):
            for p in getattr(j, 'pictures', ()):
                if last is None or p['clock'] > last['clock']:
                    last = p
        if last is not None and now - last['clock'] <= TIE_COUNTS:
            self.buffers[addr] = last

    def _mosaic_job(self):
        """A job whose output lies in Delete Multi's sheet: paint its box there - the slot's
        picture (our decode) when the source word names a slot that has one, else black."""
        addr = self._reg16(OUT_HI) << 16 | self._reg16(OUT_LO)
        off = addr - MOSAIC
        if not 0 <= off < MOSAIC_STRIDE * MOSAIC_ROWS:
            return
        y, x = divmod(off, MOSAIC_STRIDE)
        w, h = self._reg16(OUT_W), self._reg16(OUT_H)
        if x >= MOSAIC_DOTS or not (0 < w <= 2048 and 0 < h <= 2048):
            return
        import numpy as np
        if self.mosaic is None:
            self.mosaic = np.zeros((MOSAIC_ROWS, MOSAIC_DOTS, 3), np.uint8)
        w, h = min(w, MOSAIC_DOTS - x), min(h, MOSAIC_ROWS - y)
        rec = self.buffers.get(SLOTS + (self._reg16(SOURCE) << 6))
        if self.mosaic_pic is None:
            self.mosaic_pic = np.zeros((MOSAIC_ROWS, MOSAIC_DOTS), bool)
        if rec is not None and rec.get('image') is not None:
            self.mosaic[y:y + h, x:x + w] = np.asarray(rec['image'].convert('RGB').resize((self._reg16(OUT_W), self._reg16(OUT_H))))[:h, :w]
            self.mosaic_pic[y:y + h, x:x + w] = True
        else:
            # The wipe and the fills (ADDED 2026-11-24, later): their source is a small picture
            # (112 x 226 and 64 x 22, words 0x7C02D05C / D05A) that no job seen in the emulator
            # writes, so what they lay is not known; the same source also fills the full-screen
            # picture buffers before a photo is put in them. The owner [HW]: behind the boxes it
            # is "grey all the way", and the screen's background register says 0x60 there
            # (picplane.ground). So such a part is marked "no picture" and the viewer shows the
            # screen's ground through it [INF: the body may paint it that grey instead; it looks
            # the same].
            self.mosaic[y:y + h, x:x + w] = 0
            self.mosaic_pic[y:y + h, x:x + w] = False
            rec = None
        self.mosaic_jobs += 1
        self.mosaic_log.append((self.m.timers.clock, x, y, w, h, rec and rec['clock']))
        del self.mosaic_log[:-64]

    def tie(self, rec):
        """exp_jpeg calls this with a fresh decode: a job that named an output address just
        before it belongs to this picture."""
        if self.last_out and rec['clock'] - self.last_out[0] <= TIE_COUNTS:
            self.buffers[self.last_out[1]] = rec


def attach(m):
    """Add the stand-in to a machine that is already built. Returns it (also m.isp)."""
    m.isp = Isp(m)
    lo, hi = ENGINES[0][0], ENGINES[1][0] + 0x1000
    m.devices.append((lo, hi, m.isp))
    for c in m.cores:
        c.add_device_pages(lo, hi)
    return m.isp
