"""Experiment: make the drawing engine answer "done" and record the lists it is given.

Engine block 0x7C168000-0x7C169FFF (graphics tasks 156 / 152 in postboot1) [OBS]:
  +0x10D4 / +0x10DC / +0x10D0  list 0: address, length, start (0x10001)
  +0x10E4 / +0x10EC / +0x10E0  list 1: address, length, start (1)
  +0x34                        event status, read by all three interrupt handlers
  interrupt 256 (handler 0x975596) clears +0x1020 and +0x1800
  interrupt 257 (handler 0x9755F4) clears +0x1C
  interrupt 258 (handler 0x9755CC) clears +0xC18
  the waiter FUN_0097562c turns status 0x80000000 / 0x04000000 / 0x40000000 into results 1/2/3.
Which interrupt and which status mean "list finished" is not known. This script tries one
pairing per run (arguments) on top of the fake-frames experiment and reports how far the
graphics task gets. Every list handed to the engine is saved.

ADDED 2026-11-22: a second kind of job, seen when Playback starts [EMU]. The firmware writes
+0x10, +0x14, +0x18 (0x16108D00, 0x1625A500, 0 the first time) and then +0x1C = 0x0F100201,
and task 152 waits in FUN_0097562c; with plain registers nothing answers and the graphics
task 156 stands behind it. [INF low: a copy or fill between two surfaces; +0x1C looks like a
command word with a start bit.] Engine.answer_1c = True answers every non-zero write to
+0x1C after 1 ms with interrupt 257 (its handler 0x9755F4 is the one that clears +0x1C
[OBS]) and status 0x04000000. Interrupt 258 with 0x40000000 let the firmware go on just the
same in one run each, so which pairing is the real one is NOT settled. Nothing is copied or
filled. Off by default: bench.Rig(playback=True) switches it on.

Offline. Run:  python -P tools/emu/exp_gfx.py <irq> <status hex> [turns] [save dir]
"""
import io
import contextlib
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import gx8smp  # noqa: E402
import exp_frames  # noqa: E402
from check_robust import tasks  # noqa: E402

BASE = 0x7C168000


class Engine:
    RANGE = (BASE, BASE + 0x2000)
    DONE_COUNTS = 27000                       # 1 ms on our clock

    def __init__(self, machine, irq, status, save=None):
        self.m, self.irq, self.done_status, self.save = machine, irq, status, save
        self.r = {}
        self.status = 0
        self.jobs = []                        # (turn, channel, address, length)
        self.recent = []                      # last few lists: (job number, channel, bytes)
        self.events = 0
        self.answer_1c = False                # see "ADDED 2026-11-22" in the module text
        self.jobs_1c = []                     # (turn, +0x1C, +0x10, +0x14, +0x18)

    def read(self, addr, size):
        off = addr - BASE
        if off == 0x34:
            v, self.status = self.status, 0   # [INF] read clears
            return v
        return self.r.get(off, 0)

    def write(self, addr, size, value):
        off = addr - BASE
        self.r[off] = value
        for ch, (start, ptr, ln) in enumerate(((0x10D0, 0x10D4, 0x10DC), (0x10E0, 0x10E4, 0x10EC))):
            if off == start and value & 1:
                a, n = self.r.get(ptr, 0), self.r.get(ln, 0)
                self.jobs.append((self.m.turn, ch, a, n))
                data = bytes(self.m.ram[a & 0x0FFFFFFF:(a & 0x0FFFFFFF) + n])
                self.recent.append((len(self.jobs), ch, data))    # as it was when started
                del self.recent[:-8]
                if self.save:
                    ra = a & 0x0FFFFFFF
                    name = 'job%03d_ch%d_%08x_%x.bin' % (len(self.jobs), ch, a, n)
                    open(os.path.join(self.save, name), 'wb').write(bytes(self.m.ram[ra:ra + n]))
                self.m.timers.after(self.DONE_COUNTS, self._done)
        if off == 0x1C and value and getattr(self, 'answer_1c', False):
            self.jobs_1c.append((self.m.turn, value, self.r.get(0x10), self.r.get(0x14), self.r.get(0x18)))
            self.m.timers.after(self.DONE_COUNTS, self._done_1c)

    def _done_1c(self):
        self.status |= 0x04000000
        self.m.gic.raise_irq(257, 0)

    def _done(self):
        self.status |= self.done_status
        self.events += 1
        self.m.gic.raise_irq(self.irq, 0)


def attach(m, irq=256, status=0x80000000, save=None):
    """Add the engine stand-in to a machine that is already built."""
    m.engine = Engine(m, irq, status, save)
    m.devices.append((Engine.RANGE[0], Engine.RANGE[1], m.engine))
    for c in m.cores:                          # device added after the cores were built
        c.add_device_pages(*Engine.RANGE)
    return m.engine


def run(irq, status, turns, save=None):
    orig = gx8smp.Machine.__init__

    def init(self, *a, **k):
        orig(self, *a, **k)
        attach(self, irq, status, save)
    gx8smp.Machine.__init__ = init
    try:
        sys.argv = ['exp_frames', str(turns)]
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            m = exp_frames.main()
    finally:
        gx8smp.Machine.__init__ = orig
    return m, buf.getvalue()


def main():
    irq, status = int(sys.argv[1]), int(sys.argv[2], 16)
    turns = int(sys.argv[3]) if len(sys.argv) > 3 else 3000
    save = sys.argv[4] if len(sys.argv) > 4 else None
    if save:
        os.makedirs(save, exist_ok=True)
    m, text = run(irq, status, turns, save)
    t = tasks(m)
    e = m.engine
    print('irq %d status %#x: %d jobs, %d done-events, task156 runs %d, task152 %d, task105 %d, '
          'task104 %d, ran %d, state %d, cores %s' % (
              irq, status, len(e.jobs), e.events, t.get('156', 0), t.get('152', 0), t.get('105', 0),
              t.get('104', 0), sum(1 for n in t.values() if n), m.ram[exp_frames.STATE][0],
              ''.join(c.state[0] for c in m.cores)))
    for j in e.jobs[:12]:
        print('   turn %d channel %d list at %#x, %d bytes' % j)
    for c in m.cores:
        if c.state in ('dead', 'parked'):
            print('   core %d %s: %s' % (c.n, c.state, c.why))
    if '--text' in sys.argv:
        print(text)


if __name__ == '__main__':
    main()
