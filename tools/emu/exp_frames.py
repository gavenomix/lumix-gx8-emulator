"""Experiment: pretend the image pipeline reports frames.

On the body, task 45 finishes "start live view" only after task 46 has been told a few times
that a frame arrived (message 0x2D102 to mailbox 0x5A, built by FUN_0025a1dc as
FUN_00258c26(0x2D102, 0x1D1A2D4, 1)). The emulator has no sensor, so that never happens.

Here we deliver that message ourselves, the way the firmware would from an interrupt:
  * a tiny routine is placed in unused RAM (0x01F80000) that makes exactly that call;
  * it is registered as the handler of an unused interrupt number (300) in the firmware's own
    table (0x1C1AA98), so the firmware's normal interrupt entry/exit and scheduler are used;
  * the interrupt is raised 30 times a virtual second once task 45 has taken request 0x2D301,
    together with interrupt 193 (the sync tick task 46 waits for between frames).
The frame-information block at 0x1D1A2D4 is filled with the bytes read from the body
(ram/vars_b_2026-11-19.bin) if that file is there, else left as the emulator has it.

ADDED 2026-11-19 (third session): a second interrupt per frame, 192, raised just before 193.
Task 46 then waits (FUN_001f184e) for event flag 0x15; the only setters are the handlers of
192 and 193 working as a pair [OBS]: 192 (entry 0x2AE9E -> FUN_000a82d8 -> FUN_0026e4fc) sets
the byte 0x1C6F9A7, and 193 (FUN_0025c526 -> FUN_0026e506) sets the flag only when that byte
is set. With 193 alone task 46 ran 6 times and stopped at 0x1F185D; with both it runs once
per frame and talks to task 47 [EMU]. The firmware itself enables both interrupts.
[INF: 192 = start and 193 = end of a frame on the sensor side.] Use arm() for all three.

ADDED 2026-11-25: `live=True` (install / arm; notes/LIVE_VIEW_2026-11-25.md sections 10 - 11).
Task 46's dispatcher FUN_000eba9c sorts the frame messages [OBS]: 0x2D101 and 0x2D103 go to the
normal frame handler FUN_001261ec(ctx, 1 / 0); 0x2D102 - the one sent here until now - goes to
FUN_00126490, which steps the live-view code with frame kind 3; 0x2D104 with kind 2. Only a
frame of kind 0 gets a frame record (FUN_001d789a), and the handler calls a frame "normal"
(FUN_00125e4e) only when the frame-information block has non-zero words at + 0x280 / 0x284 /
0x288. The body has 1 / 1 / 1 there on the shooting screen [HW, ram/liveview/s_VB.bin].
With live=True the message is 0x2D103 and those three words are set to 1. The emulated
firmware then runs its live view by itself: it clears the lens "busy" word, lifts the picture
mute, switches the display's plane A on with the body's own register values (address
0x90000000 / 0x900E0000, 640 x 480 at x = 40) and sends the image processor a job per frame
[EMU; the register values HW = EMU]. All three senders of these messages are in the frame
sequencer FUN_0025a1dc, which does not run here; which of 0x2D101 / 0x2D103 the body sends
per frame is not shown [INF: 0x2D103, the plain case of the handler].
The default (live=False) is the experiment as it was: the older tests are built on it.

THIS IS NOT THE CAMERA. It forces one message; everything the real pipeline would also have
done (statistics, buffers) is missing. It answers one question: does the start-up go on?

Offline. Run:  python -P tools/emu/exp_frames.py [turns] [--log]
"""
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(__file__))
import gx8smp  # noqa: E402
import msglog  # noqa: E402
from check_robust import tasks  # noqa: E402

STUB, IRQ, TABLE = 0x01F80000, 300, 0x01C1AA98
FRAME_INFO, POSTER, MSG = 0x01D1A2D4, 0x00258C26, 0x0002D102
LIVE_MSG = 0x0002D103                    # the normal frame message (see ADDED 2026-11-25)
VALID_OFF, VALID = 0x280, (1, 1, 1)      # frame information + 0x280 / 284 / 288: the body's values [HW]
STATE, FLAGS = 0x01C77BFC, 0x01C7B9FC
# CHANGED 2026-11-25 / 26: WITH THE TIMER RULE ON (gx8smp.RELOAD_RESTARTS; the default since
# 2026-11-26, GX8_TIMER_RELOAD=0 = off) our frame message is not sent. Then the firmware's own frame sequencer (FUN_0025c386, on
# interrupt 192) leaves its start-up hold at 0.45 pretend s and posts the frame messages
# itself: 0x2D101 once, then 0x2D102 / 0x2D103 per frame, 0x2D104 / 0x2D106 in Playback,
# 0x2D105 when it is told to stop [EMU]. What this module still supplies is the two
# interrupts per frame (192, 193) and, with live=True, the three "valid" words of the frame
# information. The routine at STUB is still installed but its interrupt is not raised.
# ADDED 2026-11-26 [EMU]: with the rule the firmware also sets the three "valid" words itself
# (1 / 1 / 1 with ours left at 0), so what this module supplies then is the two interrupts.
# GX8_FRAME_MSG=1 sends our message as before (needed with GX8_TIMER_RELOAD=0, the old timer
# model, where the sequencer stays on hold); the text above describes that older state.
# WITHOUT interrupt 192 (irq192=False: the plain bench rig, the experiment as it was before
# 2026-11-19) the firmware's sequencer never runs - it lives in that interrupt's handler - so
# there our message is still sent, as it always was.
SEND_MESSAGE = os.environ.get('GX8_FRAME_MSG')        # '1' / '0' = forced; None = by the rule above
BODY = os.path.join(gx8smp.ROOT if hasattr(gx8smp, 'ROOT') else os.path.join(
    os.path.dirname(__file__), '..', '..'), 'ram', 'vars_b_2026-11-19.bin')


def poke(m, addr, data):
    import ctypes
    ctypes.memmove(ctypes.addressof(m.ram) + addr, data, len(data))


def install(m, use_body=True, live=False):
    code = bytes.fromhex('10b5' '0348' '0349' '0122' '034b' '9847' '10bd' '0000')
    code += struct.pack('<III', LIVE_MSG if live else MSG, FRAME_INFO, POSTER | 1)
    poke(m, STUB, code)
    got = False
    if use_body and os.path.exists(BODY):
        b = open(BODY, 'rb').read()
        off = FRAME_INFO - 0x1CA8000
        poke(m, FRAME_INFO, b[off:off + 0x40])
        got = True
    if live:
        poke(m, FRAME_INFO + VALID_OFF, struct.pack('<3I', *VALID))
    return got


def arm(m, period=900000, use_body=True, irq192=True, live=False):
    """Switch the fake frames on: per frame interrupt 192, the frame message (interrupt 300 ->
    our routine) and interrupt 193, in that order. Call once, when task 45 is waiting
    (m.u32(FLAGS + 0x18) == 1). irq192=False leaves 192 out (the experiment as it was before
    2026-11-19: task 46 then stops after six runs). live=True: the normal frame message and a
    "valid" frame information (ADDED 2026-11-25 in the text above). Returns True when the
    body's frame information was used."""
    got = install(m, use_body, live)
    poke(m, TABLE + 8 * IRQ + 4, struct.pack('<I', STUB | 1))
    m.gic.enabled.add(IRQ)
    send = (SEND_MESSAGE != '0') if SEND_MESSAGE is not None else (not gx8smp.RELOAD_RESTARTS or not irq192)
    irqs = ([192] if irq192 else []) + ([IRQ] if send else []) + [193]
    for irq in irqs:
        m.timers.add_periodic(irq, period)
    return got


def main():
    turns = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 6000
    m = gx8smp.Machine(log='--log' in sys.argv)
    log, owner = msglog.attach(m)
    armed = [False]
    before = None

    def until(mm):
        nonlocal before
        if not armed[0] and mm.u32(FLAGS + 0x18) == 1:
            got = install(mm)
            poke(mm, TABLE + 8 * IRQ + 4, struct.pack('<I', STUB | 1))
            mm.gic.enabled.add(IRQ)
            mm.timers.add_periodic(IRQ, 900000)
            # task 46 also waits for event flag 0x19 before it handles a frame message; the
            # only setter is FUN_0025c526, called from interrupt 193's handler [OBS]. So the
            # frame message and interrupt 193 belong together: one of each per frame.
            mm.timers.add_periodic(193, 900000)
            armed[0] = True
            before = tasks(mm)
            print('turn %d: task 45 is waiting -> frames on (body frame info: %s)' % (mm.turn, got))
        return any(c.state in ('dead', 'parked') or c.pc() >= 0x60000000 for c in mm.cores)
    stop = m.run(turns, until=until)
    after = tasks(m)
    print('stop: %s; virtual %.2f s; frames delivered: %d' % (
        stop, m.timers.clock / 27e6, m.timers.fired[IRQ]))
    for c in m.cores:
        print('  core %d %s %s pc=%#x' % (c.n, c.state, c.why or '', c.pc()))
    print('controller state byte %#x = %d (body: 1, before: 6)' % (STATE, m.ram[STATE][0]))
    print('task 45 flags +0x00=%d +0x04=%d +0x18=%d +0x38=%d (body: 2 2 0 0)' % tuple(
        m.u32(FLAGS + o) for o in (0, 4, 0x18, 0x38)))
    if before:
        new = sorted(k for k, n in after.items() if n and not before.get(k))
        print('tasks that ran for the first time after frames started: %s' % new)
        busy = sorted(((after[k] - before.get(k, 0)), k) for k in after if after[k] - before.get(k, 0) > 20)
        print('busiest since then: %s' % [(k, n) for n, k in reversed(busy)][:25])
    print('--- messages after frames started (per-frame ones hidden) ---')
    start = next((i for i, e in enumerate(log) if e[4][2] == MSG), len(log))
    msglog.show([e for e in log[max(0, start - 3):] if e[3] not in (3, 5, 7, 8)
                 and e[4][2] != MSG][:120], owner)
    if m.fwlog:
        print('--- firmware log after frames started ---')
        t0 = log[start][0] if start < len(log) else 0
        for l in [l for l in m.fwlog if l[0] >= t0][:80]:
            print('  %6d t%s %s' % (l[0], l[3], l[5][:110]))
    return m


if __name__ == '__main__':
    main()
