"""Experiment: the display's frame tick (interrupt 196), 60 times a pretend second.

What the firmware does with it [OBS]: interrupt entry 0x2AEEA (interrupt 196) calls
FUN_002c9fce -> FUN_000d0e3c, which counts frames in 0x1C767A0 and (FUN_002beb9e) sets the
event flag the graphics task 156 waits for after every finished frame (0xDD7BC: clear flag 3,
wait for it). Without the tick the firmware draws one frame and never another. The body's
frame counter held 3,435 when its RAM was read [HW].

Model: the tick starts when the firmware finishes its first frame (first eglSwapBuffers) and
then comes every 450,000 timer counts = 1/60 s on our 27 MHz clock [INF: 60 per second; the
real rate was not measured]. Started from power-on instead, the start-up stalled before the
first frame [EMU] - on the camera the tick only exists once the display runs.

SOLVED 2026-11-19 (third session): with this tick running, task 14 (buttons, sensors) used to
stop and never scan again. Cause [EMU, found by sampling the cores]: after the first tick
task 9 (display / AVIO) runs the loop at 0xD9CE8-0xD9CF4 - register script 0x35 (a read of the
byte register 0x7F009020), repeated until bit 0 of the byte it keeps at +0x121 is set [OBS].
There is no timeout and no wait in that loop; with the register reading 0 task 9 held core 0
for ever, and task 14 (lower priority, same core) was ready but never ran. The earlier note
"waits for event flag 8 which never comes" was the symptom: the flag was set, the task was
never dispatched.
Stand-in: 0x7F009020 reads 1 (bit 0 set) from the start. What the bit means is not known
[INF: a "ready" / "locked" status of the display-side block at 0x7F009000]. With it task 14
keeps scanning, the I2C traffic goes on and the frame counter keeps counting [EMU].

ADDED 2026-11-22: the second display controller's tick, interrupt 224 [OBS + EMU].
  * Interrupt 224's handler is FUN_002ca062 -> 0xD0E6A -> FUN_002bee12, the twin of the
    routine above for the block 0x7C052000 (it reads 0x7C052EF0 where the first reads
    0x7C050EF0). Interrupt 196's entry (0x2AEEA) also runs it when 224 is pending.
  * The graphics task waits after each frame for event flag 3 with BOTH bits (0xDD7BC:
    FUN_0030dc4(3, 3, 0)). On the shooting screen the first tick sets both (FUN_002beb9e:
    pattern 3 while 0x1C76814 is 0). When Playback starts the firmware asks for display
    set-up 3 (FUN_00282baa, mode 2), which switches the second controller on (0x7C052EF0
    0 -> 0x2113, 0x1C76814 = 1); from then on the first tick sets bit 0 only and bit 1
    comes from the second routine (FUN_002beb9e(1, ..) -> pattern 2). Without interrupt
    224 the graphics task draws a few frames and then waits for ever [EMU].
  Model (second_tick): interrupt 224 every 1/60 s, from 1.5 periods after power-on (196
  starts later, at the first finished frame; the two are not locked to each other).
  It cannot wait for the firmware to switch the second controller on: the routine that
  writes 0x7C052EF0 = 0x2113 is the tick's own (FUN_002bee12), so with a tick that waited
  for bit 0 of that register the register stayed 0 and the graphics task stopped after
  three frames [EMU, tried]. With the tick always running the shooting screen and the
  menu behave as before in the runs made (same pictures by eye, MENU opens) [EMU]; on the
  body the second controller's tick may well be off until it is switched on - not known.
  [INF: what the second output is on the body - the path the played picture takes, the
  viewfinder, a TV - is not known.] Off by default: bench.Rig(playback=True) switches it on.

THIS IS NOT THE CAMERA: no display controller is modelled, only its interrupt and that one
status bit.

Offline. Use:  import exp_vd; exp_vd.attach(machine)
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from unicorn import UC_HOOK_CODE  # noqa: E402

IRQ, PERIOD, SWAP = 196, 450000, 0x97867E
IRQ2, CTRL2 = 224, 0x7C052EF0           # the second display controller: its tick and its control word
FRAME_COUNTER = 0x1C767A0
READY_REG = 0x7F009020                  # polled by task 9 until bit 0 is set (see above)


def attach(m, ready=True):
    """Start the tick at the first eglSwapBuffers. Sets m.vd_from (turn) when it starts.
    ready=False leaves READY_REG reading 0: the old behaviour, task 14 stops (for tests)."""
    m.vd_from = None
    if ready:
        m.pins[READY_REG] = 1

    def on_swap(uc, addr, size, _):
        if m.vd_from is None:
            m.vd_from = m.turn
            m.timers.add_periodic(IRQ, PERIOD)
    for c in m.cores:
        c.uc.hook_add(UC_HOOK_CODE, on_swap, begin=SWAP, end=SWAP)
    return m


class SecondTick:
    """Interrupt 224 every PERIOD counts (see the module text). A class, not a closure, so
    that a saved state (snapshot.py) can keep it. `on` = bit 0 of the second controller's
    control word, as the firmware last wrote it (for reports; the tick does not depend on it)."""

    def __init__(self, machine):
        self.m = machine
        self.fired = 0

    @property
    def on(self):
        page = CTRL2 & ~0xFFF
        return bool(bytes(self.m.hw_page(page)[CTRL2 - page:CTRL2 - page + 1])[0] & 1)

    def __call__(self):
        self.fired += 1
        self.m.gic.raise_irq(IRQ2, 0)
        self.m.timers.after(PERIOD, self)


def second_tick(m):
    """Start the second display's tick (call once, before machine.run()). Returns the model."""
    m.vd2 = SecondTick(m)
    m.timers.after(PERIOD + PERIOD // 2, m.vd2)
    return m.vd2
