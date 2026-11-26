"""Stand-in: the two-motor block the frame task (46) homes at start-up, 0x7C08091C-0x7C080957.

Why it exists. With both frame interrupts on (192 and 193, exp_frames) task 46 runs once per
frame. Its job FUN_000e984c -> FUN_0024e048 -> FUN_0024dda8 -> FUN_0024bd60 starts a "find
the edge" run on two motors (FUN_00152390) and polls it every frame (FUN_001535de ->
FUN_0015336c per motor). With plain registers the position bit never changes, the run never
ends, and about 2.5 s later the firmware reports error 0x28000020 and draws "Please turn
camera off and then on again" [EMU, dev/viewer/BUTTONS_PLAN.md]. That is why the bench
leaves interrupt 192 out, which leaves task 46 stopped - and with it everything that needs
task 46 to answer, such as leaving live view for Playback (notes/PLAYBACK_2026-11-22.md).

What the firmware does with the block [OBS, program]:
  +0x00 (0x7C08091C) control of motor A, +0x02 (0x7C08091E) control of motor B
        FUN_0015a49c / FUN_0015a4ac: reg = (reg & mask) | value.
        stop:  FUN_00151de0 / FUN_00151dfa        value 1, mask 0xFE  -> bit 0 = 1
        go:    FUN_00151ce8 / FUN_00151d24 (dir, 1): first bit 0 = 1, then
               (reg & 0xF8) | dir << 2 | 1 << 1    -> bit 0 = 0, bit 1 = 1, bit 2 = direction
  +0x34 (0x7C080950) status A, +0x3A (0x7C080956) status B, read as 16 bits
        bit 1 = the position bit (FUN_00151da4 / FUN_00151dc2); bits 5:4 = a two-bit value
        the firmware also keeps (FUN_00151d60 / FUN_00151d82), meaning not known: 0 here.
  +0x32, +0x38: read and thrown away just before those (FUN_0015a4be / FUN_0015a4c8).
The per-motor routine (FUN_0015336c, state byte at +0x10 of 0x23AC59C / 0x23AC5D8) [OBS + EMU]:
  position bit 1 -> state 4: go until the bit reads 0;  bit 0 -> state 5: go until it reads
  1, then state 4. Then state 6, 7 = done. So it looks for the 1 -> 0 edge.

Model [OURS]: each motor turns something round; one turn is PERIOD units. The position
bit is 1 while the position is inside a window of WIDTH units (0 <= position < WIDTH) and 0
for the rest of the turn. While "go" is set and the power is on, the position moves SPEED
units per second, backwards for direction bit DOWN_DIR (the only direction the firmware
used in every run seen: it writes control = 6 both when it waits for the bit to become 1 and
when it waits for it to become 0 again [EMU]; a to-and-fro model made its second run fail).
Both motors start START units inside the window.
  START is chosen so that the firmware's own frame counter at 0x1C77024 ends at 14 after the
  first run, the value in the body's RAM read of 2026-11-19 [HW for that one number].
  PERIOD and WIDTH are chosen so that a whole turn fits well inside the firmware's patience
  (it gives up after 20 frames in one state [EMU]). Everything else is ours too: what the two
  motors are ([INF, low] two parts of the shutter or of the stabiliser unit), where they
  really stand at power-on, how fast they turn.
  Power: bit 0 of 0x7F094004 [OBS: FUN_001539f4 sets it when a motor is busy, FUN_0015393e
  clears it when neither is]. The firmware leaves "go" standing in the control word when a
  run is over and only takes this bit away [EMU], so a motor moves only while it is set.
  How it is wired in: the two status words, the two control words and the power word are
  entries of machine.pins whose value is a function (gx8smp asks pins before plain
  registers). The firmware changes a control or power word by read - change - write, so
  each change is announced by a read. At every such read the model first moves the
  positions for the time since the last read, with the control and power values the
  registers hold at that moment (= the ones in force since the last change), and then
  answers: the position bit for a status word, the stored value for the others.
  NOT a device range on purpose: the page 0x7C080000 also holds input pins (0x7C080B0A ..),
  and a device range on a page turns every other address of that page into plain memory
  (Core._on_hw_read), which kills those pins - the machine then crashes at turn 100.
  OPEN: the firmware starts the same run again about every 2.5 pretend seconds, for ever
  (power on, both motors once round, power off). Each run ends well; why it is asked for
  is not known.
NOT THE CAMERA: this answers "does the firmware get past its start-up run".

Offline. Use:  import exp_axes; exp_axes.attach(machine)      (bench.Rig(playback=True) does it)
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

BASE, END = 0x7C08091C, 0x7C080958
CTRL = (BASE + 0x00, BASE + 0x02)
STATUS = (BASE + 0x34, BASE + 0x3A)
POWER = 0x7F094004            # bit 0
CLOCK = 27e6
SPEED = 1.0                   # units per pretend second
PERIOD, WIDTH = 0.40, 0.15    # one turn; the part of it where the position bit reads 1
START = 0.085                 # position at power-on, inside the window (see the module text)
DOWN_DIR = 1                  # value of control bit 2 that moves a motor down: the firmware writes 6 in state 4 [EMU]


class Axes:
    def __init__(self, machine, start=START, speed=SPEED, down_dir=DOWN_DIR, period=PERIOD, width=WIDTH):
        self.m = machine
        self.speed, self.down_dir, self.period, self.width = speed, down_dir, period, width
        self.pos = [start, start]
        self.at = 0                         # clock of the last look
        self.seen = None                    # (control A, control B, power) at the last look
        self.log = []                       # (clock, control A, control B, power, pos A, pos B) at every change
        self.runs = 0                       # how often the power bit was found newly set

    def reg(self, addr, size=2):
        page = addr & ~0xFFF
        return int.from_bytes(self.m.hw_page(page)[addr - page:addr - page + size], 'little')

    def _look(self):
        now = self.m.timers.clock
        state = (self.reg(CTRL[0]), self.reg(CTRL[1]), self.reg(POWER) & 1)
        if state[2]:
            for i in (0, 1):
                v = state[i]
                if not v & 1 and v & 2:                                  # go
                    down = (v >> 2 & 1) == self.down_dir
                    self.pos[i] = (self.pos[i] + (-self.speed if down else self.speed)
                                   * (now - self.at) / CLOCK) % self.period
        self.at = now
        if state != self.seen:
            if state[2] and not (self.seen or (0, 0, 0))[2]:
                self.runs += 1
            self.seen = state
            if len(self.log) < 4000:
                self.log.append((now,) + state + tuple(self.pos))

    def status_a(self, m, addr, size):
        self._look()
        return 2 if self.pos[0] < self.width else 0

    def status_b(self, m, addr, size):
        self._look()
        return 2 if self.pos[1] < self.width else 0

    def plain(self, m, addr, size):
        """A control or power word is read (the firmware is about to change it)."""
        self._look()
        return self.reg(addr, size)


def attach(m, **kw):
    """Add the model to a machine that is already built. Returns it (also m.axes)."""
    ax = Axes(m, **kw)
    m.pins[STATUS[0]] = ax.status_a
    m.pins[STATUS[1]] = ax.status_b
    for addr in CTRL + (POWER,):
        m.pins[addr] = ax.plain
    m.axes = ax
    return ax
