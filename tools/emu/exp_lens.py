"""Stand-in: the lens mount. Three states (2026-11-24): 'none', '15mm', or left alone.

Why: with nothing done the emulated camera believes an electronic lens is mounted - the lens
contact input 0x7F0B9100 bit 6 reads 0 as on the body with its lens on - but nothing answers
on the lens link: the firmware sends its first lens command (0xB0F2) at 0.32 s and waits for
ever, neither the lens-on nor the lens-off body's state, and it never asks the focal-length
question a lens-off body asks (notes/LENS_OFF_2026-11-24.md, notes/LENS_2026-11-24.md).

'none' (attach_none): the lens contact input reads "no contacts" (0x7F0B9100 bit 6 = 1, active
  low; scanner 0x11DA60 -> 0x1E50F4A -> FUN_000E7AB8 state 0) [OBS]. The firmware takes its
  no-lens path and asks "Current focal length setting ... Change the setting?" (screen 0x10CF,
  text 0x715) at power-on; its lens words then equal the lens-off body's (read r2 / r3) [EMU vs
  HW, test_lens.py]. Same input for a lens without contacts (the camera cannot tell) [INF].
'15mm' (attach): contacts present and the link answers as the owner's LEICA DG SUMMILUX 15 /
  F1.7, from body RAM reads (lens_data_15mm.py). The firmware reaches the lens-on body's lens
  state and Q.MENU reads F1.7 [EMU vs HW].

What the firmware does with the link [OBS, program; EMU: every access logged; checked by an
independent review, notes/REVIEW_RESULT_lens_2026-11-24.md]:
  * a command is built in the block 0x1EC4340 (+4 code, +0xC destination, +0x10 the reply
    length once known) and written to the link registers 0x7C080AA0.. (+0xAA0 code); every
    send ends with FUN_000E5FAC(0x38) - or 0x18 when byte 0x1C7A67C is set (polling) - which
    writes +0xAAC (the send). (+0xAE0 is a mode field, not "start".)
  * interrupts 273 / 274 (handler 0xE6292) mean "received": the first carries the reply's
    length (width from the table at program 0x63A248: 1 byte for class 0xB, 2 for 0x8 / 0xC;
    none for 0xA / 0x6), then one per 64-byte chunk; the data sit in two receive buffers of
    32 16-bit words, 0x7C080A20 and 0x7C080A60, two bytes a word, low byte first;
  * for classes 0x8 / 0xC / 0xE and 0xD3 the firmware drops the LAST byte of the reply (the
    copy of a short last chunk is one byte short, and a last chunk of exactly 64 is not copied)
    [OBS 0xE632E - 0xE637E]: so the lens sends one byte more than is kept, and this stand-in
    adds one (value 0: what it really is - a check byte? - is not known);
  * interrupt 278 (0xE67B2) ends the command; 280 (0xE6C64) checks a status at 0x7C080A06
    (not used here: the lens-on body never took it either, byte 0x1C7A676 = 0 [HW]).
Model [OURS]: a code hook on 0xE5FAC (r0 = 0x38 or 0x18) takes the command code and plans: 1 ms
later interrupt 273 (length), then one 273 per 64-byte chunk 0.3 ms apart, then 278, all to the
sending core. Timer callbacks are bound methods / partials so that a saved state can be taken
(snapshot.py). The receive words answer from the reply in progress (empty for a code we have
no answer for: the firmware takes an empty reply and goes on). No device range on page
0x7C080000 (it also holds keys, battery and the motors): machine.pins entries only.

NOT the camera / NOT done: a replay of one lens at rest (no focus or aperture movement, the
status reply never changes); five reply lengths are guessed (C0F6, C0F4, C1FE, 81E4, C3F0);
8110 / 81E0 / 81E1 get empty replies; Q.MENU's AFC and AF-area item are still missing (the
reason is open - the review found the "gate test" of section 10 too weak to rule lens data out).

Offline. Use:  exp_lens.attach(machine) / exp_lens.attach_none(machine)
               (bench.Rig(lens='15mm' | 'none'), bench.py --lens)
"""
import functools
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from unicorn import UC_HOOK_CODE  # noqa: E402
from unicorn.arm_const import UC_ARM_REG_R0  # noqa: E402

import lens_data_15mm  # noqa: E402

BLOCK = 0x1EC4340            # command block: +4 code
SEND_END = 0xE5FAC           # FUN_000E5FAC(0x38 / 0x18) ends every send
RX_BUF = (0x7C080A20, 0x7C080A60)
STATUS = 0x7C080A06
CONTACTS = 0x7F0B9100        # bit 6, active low: 0 = lens contacts present
NO_CONTACTS = 0x0040
IRQ_RX, IRQ_DONE = 273, 278
FIRST = 27000                # 1 ms (27 MHz counts) after the send
STEP = 8100                  # 0.3 ms between interrupts
CHUNK = 64


def drops_last_byte(code):
    """Classes whose last reply byte the firmware does not keep [OBS 0xE632E - 0xE635C]."""
    cls = code & 0xF000
    return cls in (0x8000, 0xC000, 0xE000) or (code & 0xFF00) == 0xD300


class Lens:
    def __init__(self, m, answers=None):
        self.m = m
        self.answers = lens_data_15mm.ANSWERS if answers is None else answers
        self.data = b''
        self.phase = None            # None, 'len', or the chunk number
        self.sent = []               # command codes in order (for tests)

    def _reply(self, code):
        data = self.answers.get(code, b'')
        if data and drops_last_byte(code):
            data = data + b'\x00'
        return data

    def _on_send(self, uc, core, v):
        if v not in (0x38, 0x18):
            return
        code = int.from_bytes(bytes(self.m.ram[BLOCK + 4:BLOCK + 6]), 'little')
        self.sent.append(code)
        data = self._reply(code)
        plan = ['len'] + list(range((len(data) + CHUNK - 1) // CHUNK))
        for j, phase in enumerate(plan):
            self.m.timers.after(FIRST + j * STEP, functools.partial(self.rx, core, phase, data))
        self.m.timers.after(FIRST + len(plan) * STEP, functools.partial(self.done, core))

    def rx(self, core, phase, data, *a):
        self.data, self.phase = data, phase
        self.m.gic.raise_irq(IRQ_RX, core)

    def done(self, core, *a):
        self.phase = None
        self.m.gic.raise_irq(IRQ_DONE, core)

    def status(self, mm, addr, size):
        return 0

    def word(self, mm, addr, size):
        if self.phase == 'len':
            return len(self.data) & 0xFFFF
        if self.phase is None:
            return 0
        b = 1 if addr >= RX_BUF[1] else 0
        j = self.phase * CHUNK + 2 * ((addr - RX_BUF[b]) // 2)
        d = self.data
        return (d[j] if j < len(d) else 0) | ((d[j + 1] if j + 1 < len(d) else 0) << 8)


def attach(m, answers=None):
    """Contacts present (the input left at 0) and the link answering as the 15 mm."""
    lens = Lens(m, answers)
    for c in m.cores:
        c.uc.hook_add(UC_HOOK_CODE, lambda uc, a, s, u, c=c: lens._on_send(uc, c.n, uc.reg_read(UC_ARM_REG_R0)),
                      begin=SEND_END, end=SEND_END + 1)
    m.pins[STATUS] = lens.status
    for b in RX_BUF:
        for a in range(b, b + 0x40, 2):
            m.pins[a] = lens.word
    return lens


def attach_none(m):
    """No lens contacts: the camera's no-lens path (focal-length question at power-on)."""
    m.pins[CONTACTS] = NO_CONTACTS
    return None
