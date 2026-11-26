"""Named camera controls for the Stage 3 emulator: press a button, turn a dial.

Every entry says where the control enters the firmware and how we know:
  [HW]  read on the body's RAM while the owner held / set the control (2026-11-19,
        notes/BODY_READ_buttons_results.md). The emulator feeds the firmware the reading the
        body showed for that control.
  [EMU] found by trying values in the emulator only (marked per entry).
What the firmware then DOES with a control is a separate question; this module only makes the
firmware's input variables take the body's values. Test: tools/emu/test_keys.py.

Not here because their inputs are not found: shutter (half / full), motion picture button,
eye sensor, card, lens, HDMI. The power lever is here since 2026-11-25 (POWER, Controls.power). The touch screen has its own module, touch.py
(since 2026-11-21). The two click wheels are here since 2026-11-23 (WHEELS, Controls.turn).

Offline. Use:  import gx8controls; c = gx8controls.Controls(machine); c.tap('menu')
"""
import collections

IDLE = 0x3FF
LADDER_REG = {0: 0x7C080B0A, 2: 0x7C080B0E, 3: 0x7C080B10}     # converter channel -> register
LADDER_SAMPLE = {0: 0x1EC41EC, 2: 0x1EC41F0, 3: 0x1EC41F2}     # where the scanner keeps it
CHIP_BYTE = {0x49: 0, 0x4B: 1, 0x4D: 2, 0x4F: 3}               # chip register -> byte of 0x1C77AF0
CHIP_INPUTS = 0x1C77AF0
SCAN = 0x1C7A2A8
MODE_BYTE, EV_BYTE, FOCUS_BYTE, MASK = SCAN + 0x06, SCAN + 0x10, 0x1EC4122, SCAN + 0x28
SCAN_WORD, KEY_WORD, STATUS = 0x1EC40BC, 0x1EC4100, 0x1EC4120      # scanner result, key word, 12 status bytes

# Buttons [HW]. ladder: (channel, reading while held); chip: (register, bit; 0 = pressed).
# 'scan' = the scanner's raw result word 0x1EC40BC while held, 'key' = the key word 0x1EC4100
# the firmware makes of it (both read on the body; the Fn button in the focus lever showed in
# neither, only in the chip byte).
BUTTONS = collections.OrderedDict([
    ('up',        {'label': 'Up (ISO)', 'ladder': (0, 0x0B5), 'scan': 0x08, 'key': 0x04}),
    ('down',      {'label': 'Down (drive mode)', 'ladder': (0, 0x25A), 'scan': 0x10, 'key': 0x08}),
    ('left',      {'label': 'Left (AF mode)', 'ladder': (0, 0x180), 'scan': 0x40, 'key': 0x01}),
    ('right',     {'label': 'Right (WB)', 'ladder': (0, 0x000), 'scan': 0x20, 'key': 0x02}),
    ('menu',      {'label': 'MENU/SET', 'ladder': (2, 0x0B4), 'scan': 0x1000, 'key': 0x10}),
    ('disp',      {'label': 'DISP.', 'ladder': (2, 0x000), 'scan': 0x800, 'key': 0x40}),
    ('play',      {'label': 'Playback', 'ladder': (2, 0x180), 'scan': 0x100, 'key': 0x20}),
    ('delete',    {'label': 'Delete / return', 'ladder': (3, 0x000), 'scan': 0x80, 'key': 0x80}),
    ('fn_back',   {'label': 'Fn, back, bottom right', 'ladder': (3, 0x0B6), 'scan': 0x100000, 'key': 0x200000}),
    ('qmenu',     {'label': 'Q.MENU', 'ladder': (3, 0x182), 'scan': 0x20000, 'key': 0x100000}),
    ('afae',      {'label': 'AF/AE LOCK', 'chip': (0x49, 0), 'scan': 0x400, 'key': 0x400}),
    ('fn_top',    {'label': 'Fn, top plate', 'chip': (0x49, 2), 'scan': 0x80000, 'key': 0x80000}),
    ('rear_push', {'label': 'Rear dial, pushed', 'chip': (0x49, 3), 'scan': 0x8000, 'key': 0x1000}),
    ('lvf',       {'label': 'LVF', 'chip': (0x4F, 2), 'scan': 0x4000, 'key': 0x4000}),
    ('fn_lever',  {'label': 'Fn in the focus lever', 'chip': (0x4F, 6), 'scan': 0, 'key': 0}),
])

# The two click wheels (added 2026-11-23). Each click rings a pin interrupt; its entry reads a
# second pin for the direction and adds +1 or -1 to a 16-bit count in the scan block [OBS]:
#   rear:  interrupt 170 (entry 0x2ADC8, table word 0x26070; acknowledges 0x7F0DE41C = 4),
#          direction = bit 1 of the 16-bit register 0x7F082008: clear -> +1, set -> -1
#          (FUN_0011dcb4 adds to SCAN + 0x0C);
#   front: interrupt 160 (entry 0x2AC72, table word 0x26048; acknowledges 0x7F0DD41C = 1),
#          direction = bit 6 of the 16-bit register 0x7F081100: set -> +1, clear -> -1
#          (FUN_0011dcaa adds to SCAN + 0x0A).
# (Interrupt numbers: the entry table runs on from the touch pin's word 0x26068 = 168.)
# [HW, 2026-11-19] one click RIGHT gave rear count 0 -> 1 (and 0x1EC40E2 0 -> 1), front
# count 0 -> 0xFFFF (and 0x1EC40E6 0 -> 0xFFFF). So 'right' is "direction bit clear" on both.
# [INF] one interrupt for one click (the body's counts moved by one for one click); which
# edge, and whether a real wheel bounces, is not known.
# WHICH WAY IS WHICH on the body, rear wheel - SETTLED 2026-11-23 in thumb terms (owner
# [HW]): "to go from full picture to thumbnails, my thumb pushes the wheel to the left so
# it's turning clockwise" (seen from above). In the emulator count + 1 goes from the picture
# out to the thumbnails and the calendar, count - 1 zooms in [EMU]. So count + 1 = THUMB TO
# THE LEFT = clockwise from above; count - 1 = thumb to the right = zoom in [INF high: same
# firmware]. (Two earlier sentences of the owner's the same day gave it once each way; an
# earlier version of this text had 'ccw' = count + 1: CORRECTED.) The 2026-11-19 read called
# its one click "right" without saying which way; by the above it was a thumb-left click.
# turn() takes, for the rear wheel, 'thumb_left' / 'cw' (count + 1) and 'thumb_right' / 'ccw'
# (count - 1) as well as the read's 'right' / 'left' (count + 1 / - 1; kept for the tests).
# The front wheel's two ways are not tied to a turning sense.
# 'count' = the scan block's count, 'copy' = the copy the body read showed moving with it.
WHEELS = {
    'rear':  {'label': 'Rear dial', 'irq': 170, 'pin': 0x7F082008, 'bit': 1, 'right': +1,
              'count': SCAN + 0x0C, 'copy': 0x1EC40E2},
    'front': {'label': 'Front dial', 'irq': 160, 'pin': 0x7F081100, 'bit': 6, 'right': -1,
              'count': SCAN + 0x0A, 'copy': 0x1EC40E6},
}

# The power lever [EMU; the owner's description of the body's power-off fits, 2026-11-25]:
# pin 0x7F081080 bit 5 reads 1 with the lever at ON (the start-up test of task 2, gx8smp.PINS).
# Taken low on the running camera, the scanner sees it and the firmware powers off by itself:
# request 0xF, the live view is stopped, the LUMIX logo is drawn, the settings and the
# adjustment data are saved to the chip, and core 0 leaves for the shut-down routine at
# 0x60008000 (notes/RESTORE_REHEARSAL_2026-11-25.md section 9). Controls.power(False).
POWER = (0x7F081080, 5)

# Monitor folded shut [HW]: chip register 0x49 bit 5 reads 1 (open = 0).
MONITOR = (0x49, 5)
# A cable in the USB / AV socket [INF high, 2026-11-22]: chip register 0x49 bit 1 reads 0 with a
# cable in, 1 without. Evidence: the bit is the scanner's byte +0x0B (FUN_0011d8a4, 0x11DA9E),
# whose inverse is bit 7 of the status byte 0x1EC4120 (0x11D2CA) [OBS]; the body's value 0x1D
# (bit 1 = 0) was read with the USB cable in [HW]; with bit 7 set and the "USB power" input
# (0x7C342C9C bit 18) clear the firmware takes the cable for a TV lead on entering Playback:
# display set-up for a second output and the notice "Picture is displayed for 16:9 TV"
# [EMU]; the owner: the body never shows that notice, Playback shows the first picture
# full screen [HW, cable out]. With bit 1 = 1 the notice is gone [EMU].
CABLE = (0x49, 1)

# Dials and the lever [HW]: readings of the second converter (gx8smp.DialAdc channel = slot of
# the sample array 0x1EC41D4) and the byte the firmware made of them on the body.
MODE_SLOTS = (0, 1)
MODES = collections.OrderedDict([              # position: (ladder A, ladder B, byte 0x1C7A2AE)
    ('P',    (0x329, IDLE, 0x0B)), ('A',    (0x26B, IDLE, 0x10)), ('S',   (0x1A6, IDLE, 0x11)),
    ('M',    (0x0BB, IDLE, 0x12)), ('VID',  (0x000, IDLE, 0x0D)), ('C1',  (IDLE, 0x34D, 0x17)),
    ('C2',   (IDLE, 0x2A3, 0x18)), ('C3',   (IDLE, 0x1EC, 0x1A)), ('PANO', (IDLE, 0x13E, 0x1E)),
    ('ART',  (IDLE, 0x09B, 0x09)), ('iA',   (IDLE, 0x000, 0x16)),
])
MODE_NAMES = {'P': 'Program AE', 'A': 'Aperture-Priority', 'S': 'Shutter-Priority',
              'M': 'Manual Exposure', 'VID': 'Creative Video', 'C1': 'Custom 1', 'C2': 'Custom 2',
              'C3': 'Custom 3', 'PANO': 'Panorama Shot', 'ART': 'Creative Control',
              'iA': 'Intelligent Auto'}
FOCUS_SLOT = 11
FOCUS = collections.OrderedDict([              # position: (reading, byte 0x1EC4122)
    ('AFS', (0x20A, 0x00)), ('AFC', (IDLE, 0x10)), ('MF', (0x000, 0x20)),
])
# Exposure dial: only three positions have their raw readings [HW] (slots 3 and 6). At both
# ends the body read 0x3FF on both while the byte held 0x12 / 0x03, so the ends and the
# in-between clicks cannot be fed yet (notes/BODY_READ_buttons_results.md).
EV_SLOTS = (3, 6)
EV = collections.OrderedDict([                 # position: (slot 3, slot 6, byte 0x1C7A2B8)
    ('-1', (IDLE, 0x1A6, 0x08)), ('0', (0x32C, IDLE, 0x0B)), ('+1', (0x0BB, IDLE, 0x0E)),
])

MS = 27000                                     # timer counts per pretend millisecond (gx8smp)


class Controls:
    """Drives the input stand-ins of one gx8smp.Machine by name.

    press / release change what the hardware stand-in answers from now on; the firmware sees
    it at its next scan (every 10-20 pretend ms once task 14 runs). tap() queues a press and a
    release in pretend time; taps run one after the other, because a resistor ladder can only
    report one button at a time. If `ready` is set (a function), taps wait until it returns
    True - bench.py uses it to hold taps while the firmware still ignores keys.
    """
    # CHANGED 2026-11-20 from 120 / 60: a 30 ms press already registers (test_menu.py passes
    # with 30 / 30); 60 keeps a margin of two. Every pretend millisecond costs real time.
    HOLD_MS, GAP_MS = 60, 30

    def __init__(self, machine):
        self.m = machine
        self.held = set()
        self.pos = {'mode': None, 'ev': None, 'focus': None}
        self.monitor_shut = False
        self.taps = collections.deque()            # waiting: (name, hold ms)
        self.tapping = None                        # the tap in progress
        self.ready = None                          # optional callable: taps wait until it is true
        self.log = collections.deque(maxlen=200)   # (clock, text)
        a = machine.dial_adc
        if a is not None:                          # which positions do the readings mean?
            for dial, table, slots in (('mode', MODES, MODE_SLOTS), ('ev', EV, EV_SLOTS)):
                for name, v in table.items():
                    if (a.values[slots[0]], a.values[slots[1]]) == v[:2]:
                        self.pos[dial] = name
            for name, v in FOCUS.items():
                if a.values[FOCUS_SLOT] == v[0]:
                    self.pos['focus'] = name

    def _note(self, text):
        self.log.append((self.m.timers.clock, text))

    # ---- buttons ----
    def press(self, name):
        b = BUTTONS[name]
        if name in self.held:
            return
        if 'ladder' in b:
            ch, value = b['ladder']
            other = [n for n in self.held if BUTTONS[n].get('ladder', (None,))[0] == ch]
            if other:
                raise ValueError('%s and %s share one ladder; release %s first' % (name, other[0], other[0]))
            self.m.pins[LADDER_REG[ch]] = value
        else:
            reg, bit = b['chip']
            self.m.power_chip.regs[reg] &= ~(1 << bit)
        self.held.add(name)
        self._note('press %s' % name)

    def release(self, name):
        b = BUTTONS[name]
        if name not in self.held:
            return
        if 'ladder' in b:
            self.m.pins[LADDER_REG[b['ladder'][0]]] = IDLE
        else:
            reg, bit = b['chip']
            self.m.power_chip.regs[reg] |= 1 << bit
        self.held.discard(name)
        self._note('release %s' % name)

    def tap(self, name, hold_ms=None):
        if name not in BUTTONS:
            raise KeyError(name)
        self.taps.append((name, hold_ms or self.HOLD_MS))
        self._next()

    def pump(self):
        """Start the next waiting tap if nothing is held (call now and then when `ready` is used)."""
        self._next()

    def _next(self):
        if self.tapping or not self.taps:
            return
        if self.ready is not None and not self.ready():
            return
        name, hold = self.taps.popleft()
        try:
            self.press(name)
        except ValueError as e:
            self._note('skipped %s: %s' % (name, e))
            return self._next()
        self.tapping = name

        def up():
            self.release(name)
            self.m.timers.after(self.GAP_MS * MS, done)

        def done():
            self.tapping = None
            self._next()
        self.m.timers.after(hold * MS, up)

    # ---- click wheels ----
    def turn(self, wheel, direction):
        """One click of 'rear' or 'front' to the 'right' or 'left' (see WHEELS)."""
        w = WHEELS[wheel]
        if wheel == 'rear':
            direction = {'thumb_left': 'right', 'cw': 'right', 'thumb_right': 'left', 'ccw': 'left'}.get(direction, direction)
        if direction not in ('right', 'left'):
            raise KeyError(direction)
        self.m.pins[w['pin']] = 0 if direction == 'right' else 1 << w['bit']
        self.m.gic.raise_irq(w['irq'], 0)
        self._note('%s wheel one click %s' % (wheel, direction))

    # ---- dials, lever, monitor ----
    def set(self, dial, position):
        a = self.m.dial_adc
        if a is None:
            raise ValueError('this machine was built without the second converter (dials=False)')
        if dial == 'mode':
            a.values[MODE_SLOTS[0]], a.values[MODE_SLOTS[1]] = MODES[position][:2]
        elif dial == 'ev':
            a.values[EV_SLOTS[0]], a.values[EV_SLOTS[1]] = EV[position][:2]
        elif dial == 'focus':
            a.values[FOCUS_SLOT] = FOCUS[position][0]
        else:
            raise KeyError(dial)
        self.pos[dial] = position
        self._note('%s -> %s' % (dial, position))

    def power(self, on):
        """The power lever: False = flipped to OFF (the firmware then powers off by itself)."""
        pin, bit = POWER
        if on:
            self.m.pins[pin] |= 1 << bit
        else:
            self.m.pins[pin] &= ~(1 << bit)
        self._note('power lever %s' % ('ON' if on else 'OFF'))

    def set_monitor(self, shut):
        reg, bit = MONITOR
        if shut:
            self.m.power_chip.regs[reg] |= 1 << bit
        else:
            self.m.power_chip.regs[reg] &= ~(1 << bit)
        self.monitor_shut = bool(shut)
        self._note('monitor %s' % ('shut' if shut else 'open'))

    # ---- what the firmware has taken in ----
    def seen(self):
        m = self.m
        u16 = lambda a: int.from_bytes(m.ram[a:a + 2], 'little')        # noqa: E731
        return {'chip': bytes(m.ram[CHIP_INPUTS:CHIP_INPUTS + 4]).hex(' '),
                'ladders': {ch: u16(a) for ch, a in LADDER_SAMPLE.items()},
                'mask': m.u32(MASK), 'scan': m.u32(SCAN_WORD), 'key': m.u32(KEY_WORD),
                'status': bytes(m.ram[STATUS:STATUS + 12]).hex(' '), 'mode_byte': m.ram[MODE_BYTE][0], 'ev_byte': m.ram[EV_BYTE][0],
                'focus_byte': m.ram[FOCUS_BYTE][0],
                'dial_samples': [u16(0x1EC41D4 + 2 * i) for i in range(12)]}

    def mode_seen(self):
        """The mode-dial position the firmware's byte stands for, or None."""
        b = self.m.ram[MODE_BYTE][0]
        return next((n for n, v in MODES.items() if v[2] == b), None)
