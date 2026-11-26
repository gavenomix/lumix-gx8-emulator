"""Touch screen for the Stage 3 emulator: a stand-in for the touch chip and its interrupt.

What the camera has (notes/BODY_READ_touch.md):
  * the touch chip is I2C bus 1, address byte 0x90 [HW 2026-11-21: its bytes in RAM changed
    with every tap on the body and with nothing else];
  * a finger rings interrupt 168: program 0x2AD88 clears pin-interrupt bit 0 (0x7F0DE41C = 1)
    and calls 0x33D2E6, which switches that pin interrupt (0x7F0DE410 bit 0) and interrupt 168
    off and sets the "touch waiting" byte 0x1C7D558 = 1 [OBS: table entry 0x26068];
  * a task (program 0x163818 -> 0x33CCC2) then reads the chip [OBS, traced]: write 0x0F,
    read 1 byte = how many bytes follow; write 0x10, read that many bytes into RAM
    0x1F4DB79..; write 0x2F, read 1 byte. Two state passes later it switches the pin interrupt
    and interrupt 168 on again (count at 0x1C7D558 + 8 from + 6 = 2);
  * the bytes, one finger [HW for the bytes the body left in RAM; the "finger on" bit INF high
    from the code]: S, YX, xx, yy, 0, 0 with
        S  = 0x21 | 0x80 while the finger touches (bit 7: the code turns "on" into state
             1 = down, then 3 = held, from the next report on; "off" after 1 / 3 into 2, then 0). The body showed
             0x21 after every lift. The meaning of 0x20 is not known.
        YX = y bits 11-8 in the top four bits, x bits 11-8 in the low four;
    a second finger would follow from the seventh byte on (not read on the body yet);
  * the firmware turns raw x, y into its record at 0x1F4DB86 [OBS, program 0x33CFBA..]:
        x = 639 - raw_x * 8 // 9,  y = 479 - raw_y   (when the flag in r11 is set; it was on
        the body: these formulas give the body's record exactly for its three taps [HW]).
    So raw x runs 0..719 and raw y 0..479 across the 720 x 480 screen, both reversed
    [INF high]: a point (px, py) of the 720 x 480 picture is raw (719 - px, 479 - py).

The stand-in: Touch(machine) registers itself with machine.i2c.chips as chip 0x90 of bus 1.
press(px, py) / move(px, py) / release() take picture coordinates (0..719, 0..479). While a
finger is down the chip has a report every REPORT_S pretend seconds, and one more after the
lift; a report rings interrupt 168 as soon as the firmware has the pin interrupt switched on
(0x7F0DE410 bit 0) [INF: the chip's own report rate is not known]. pump() must be called
from the run loop, as gx8controls.Controls.pump is (bench.py does both).

What is NOT modelled: two fingers, the chip's other registers, the line level the firmware
reads at 0x7F0B2004 bit 0 in one rarely taken branch (0x33CD52), gestures of the chip itself.
All [EMU]: our stand-in, fed the body's bytes.

Test: test_touch.py.
"""

IRQ = 168
BUS, ADDR = 1, 0x90
PIN_ENABLE = 0x7F0DE410                 # bit 0: the touch pin's interrupt is on [OBS]
STATE, RAW, RECORD = 0x1C7D558, 0x1F4DB78, 0x1F4DB86
WIDTH, HEIGHT = 720, 480
REPORT_S = 0.010                        # pretend seconds between reports while touching [INF]
CLOCK = 27e6


def to_raw(px, py):
    """Picture point -> the chip's raw x, y (see the module text)."""
    px = min(max(int(px), 0), WIDTH - 1)
    py = min(max(int(py), 0), HEIGHT - 1)
    return WIDTH - 1 - px, HEIGHT - 1 - py


class Touch:
    def __init__(self, machine, flip=True):
        """flip=False feeds the raw values unreversed (only for a test that must fail)."""
        self.m = machine
        self.flip = flip
        self.down = False
        self.lift_due = False           # a lift the firmware has not read yet
        self.raw = (0, 0)
        self.due = None                 # clock count of the next report, or None
        self.cmd = None                 # last command byte the firmware sent
        self.out = []                   # bytes still to answer in this read
        self.last = []                  # the last point bytes answered
        self.reports = 0                # reports whose bell rang
        self.reads = 0                  # point reads the firmware made (command 0x10)
        self.log = []                   # (clock, text) of presses and releases
        machine.i2c.chips[(BUS, ADDR)] = self

    # ---- the finger ----
    def press(self, px, py):
        self.raw = to_raw(px, py) if self.flip else (int(px), int(py))
        self.down = True
        self.due = self.m.timers.clock
        self.log.append((self.m.timers.clock, 'down %d %d' % (px, py)))

    def move(self, px, py):
        if self.down:
            self.raw = to_raw(px, py) if self.flip else (int(px), int(py))

    def release(self):
        if self.down:
            self.down = False
            self.lift_due = True
            self.due = self.m.timers.clock        # one more report: the lift
            self.log.append((self.m.timers.clock, 'up'))

    def pump(self):
        """Ring interrupt 168 when a report is due and the firmware listens."""
        if self.due is None or self.m.timers.clock < self.due or not self.listening():
            return
        self.m.gic.raise_irq(IRQ, 0)
        self.reports += 1
        self.due = self.m.timers.clock + int(REPORT_S * CLOCK) if self.down else None

    def listening(self):
        page = PIN_ENABLE & ~0xFFF
        buf = self.m._hw.get(page)
        if buf is None:
            return False
        off = PIN_ENABLE & 0xFFF
        return bool(int.from_bytes(bytes(buf[off:off + 4]), 'little') & 1)

    # ---- the chip, as machine.i2c sees it ----
    def points(self):
        """The point bytes the chip has: none when no finger is down and the lift was
        reported. [HW: on the body the record was all zero before the first tap; a chip
        that answered six bytes of zeros at start-up gave x 639, y 479 there instead.]"""
        if not self.down and not self.lift_due:
            return []
        x, y = self.raw
        return [0x21 | (0x80 if self.down else 0), (y >> 8 & 0xF) << 4 | (x >> 8 & 0xF), x & 0xFF, y & 0xFF, 0, 0]

    def i2c_start(self, read):
        if not read:
            self.cmd = None
            return
        if self.cmd == 0x0F:
            self.out = [len(self.points())]
        elif self.cmd == 0x10:
            # a read with nothing new gets the last bytes again [INF: chips keep their data
            # registers; the body's RAM held 0x21 after the lift in every read, and an extra
            # pass that read zeros here wiped it in the emulator (test_touch check 2)]
            pts = self.points()
            if pts:
                self.last = pts
                self.reads += 1
            self.out = list(pts or self.last)
            if not self.down:
                self.lift_due = False         # the lift has been read

        else:
            self.out = [0]

    def i2c_write(self, byte):
        if self.cmd is None:
            self.cmd = byte

    def i2c_read(self):
        return self.out.pop(0) if self.out else 0

    def record(self):
        """The firmware's record at 0x1F4DB86: x, y, state of the first point."""
        r = self.m.ram
        u16 = lambda a: int.from_bytes(r[a:a + 2], 'little')   # noqa: E731
        return u16(RECORD), u16(RECORD + 2), u16(RECORD + 8)
