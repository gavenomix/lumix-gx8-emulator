"""Test: the named controls give the firmware the values the body showed [EMU vs HW].

For every control in gx8controls.py: operate it, let the firmware scan, and compare the
firmware's own input variables with what was read from the body's RAM on 2026-11-19 while the
owner held / set that control (notes/BODY_READ_buttons_results.md; values are copied into
gx8controls.py, so the private files are not needed):
  * 10 ladder buttons: the sample slot holds the body's reading; for the four cursor buttons
    the word 0x1C7A2D0 holds the body's mask; released -> 0x3FF and 0;
  * 5 chip buttons + the monitor switch: the body's bit of 0x1C77AF0 changes; released -> back;
  * all 15 buttons: the scanner's result word 0x1EC40BC and the key word 0x1EC4100 equal the
    body's while held, and are 0 again after release;
  * mode dial, 11 positions: byte 0x1C7A2AE = the body's byte;
  * focus lever, 3 positions: upper half of byte 0x1EC4122 = 0 / 1 / 2 (the lower half is 0
    on the body and 4 in the emulator: another, unknown input shares the byte - printed);
  * exposure dial, the 3 positions whose raw readings are known: byte 0x1C7A2B8 = 08 / 0B / 0E.
  * the two click wheels (added 2026-11-23): one click right gives the body's values - rear
    count 0x1C7A2B4 and its copy 0x1EC40E2 = 1, front count 0x1C7A2B2 and its copy 0x1EC40E6
    = 0xFFFF - and one click left takes each back to 0 (the way back is from the code, not
    read on the body).
This checks the INPUT side only: that the firmware reads what the body read. It says nothing
about what the firmware does next (menus, redraws).

--wrong   use a deliberately wrong table (ladder readings shifted, mode ladders swapped,
          chip bits moved); the test must then FAIL. Run once to see that it can.

Offline. Run:  python -P tools/emu/test_keys.py [--wrong]      exit 0 = pass
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import gx8smp  # noqa: E402
import gx8controls as gc  # noqa: E402

BOOT_TURNS, WAIT_TURNS = 600, 400


def u16(m, a):
    return int.from_bytes(m.ram[a:a + 2], 'little')


def wait(m, cond):
    """Run until cond() holds (or WAIT_TURNS are used up). True when it held."""
    if cond():
        return True
    m.run(WAIT_TURNS, until=lambda mm: cond())
    return cond()


def main():
    wrong = '--wrong' in sys.argv
    if wrong:
        for b in gc.BUTTONS.values():
            if 'ladder' in b:
                b['ladder'] = (b['ladder'][0], min(0x3F0, b['ladder'][1] + 0x60))
            else:
                b['chip'] = (b['chip'][0], (b['chip'][1] + 1) % 8)
        for k, (a, b2, byte) in list(gc.MODES.items()):
            gc.MODES[k] = (b2, a, byte)
        for k, (v, byte) in list(gc.FOCUS.items()):
            gc.FOCUS[k] = ((v + 0x100) & 0x3FF, byte)
        for k, (a, b2, byte) in list(gc.EV.items()):
            gc.EV[k] = (b2, a, byte)
        gc.MONITOR = (0x49, 6)
        for w in gc.WHEELS.values():                 # the other pin level for "left" ...
            w['bit'] = 15 - w['bit']
        # ... and each wheel rings the other's interrupt, so the "right" checks (the body's
        # values) fail too: with the bits alone they passed under --wrong (review 2026-11-23).
        gc.WHEELS['rear']['irq'], gc.WHEELS['front']['irq'] = gc.WHEELS['front']['irq'], gc.WHEELS['rear']['irq']
    m = gx8smp.Machine()
    m.run(BOOT_TURNS)
    c = gc.Controls(m)
    bad, n = [], 0
    idle_chip = bytes(m.ram[gc.CHIP_INPUTS:gc.CHIP_INPUTS + 4])

    def check(name, ok, detail):
        nonlocal n
        n += 1
        if not ok:
            bad.append(name)
        if not ok or '-v' in sys.argv:
            print('%-4s %-28s %s' % ('ok' if ok else 'FAIL', name, detail))

    check('idle', idle_chip.hex() == '1da30e7e' and all(u16(m, a) == gc.IDLE for a in gc.LADDER_SAMPLE.values()),
          'chip %s ladders %s' % (idle_chip.hex(), ['%x' % u16(m, a) for a in gc.LADDER_SAMPLE.values()]))
    # The body's values with the camera idle: the three true originals [HW].
    HW_CHIP = {'afae': (0, 0x1C), 'fn_top': (0, 0x19), 'rear_push': (0, 0x15),
               'lvf': (3, 0x7A), 'fn_lever': (3, 0x3E)}
    HW_LADDER = {'up': (0, 0x0B5, 0x08), 'down': (0, 0x25A, 0x10), 'left': (0, 0x180, 0x40),
                 'right': (0, 0x000, 0x20), 'menu': (2, 0x0B4, None), 'disp': (2, 0x000, None),
                 'play': (2, 0x180, None), 'delete': (3, 0x000, None), 'fn_back': (3, 0x0B6, None),
                 'qmenu': (3, 0x182, None)}
    # scanner result word 0x1EC40BC and key word 0x1EC4100 on the body while held [HW]
    HW_WORDS = {'up': (0x08, 0x04), 'down': (0x10, 0x08), 'left': (0x40, 0x01), 'right': (0x20, 0x02),
                'menu': (0x1000, 0x10), 'disp': (0x800, 0x40), 'play': (0x100, 0x20),
                'delete': (0x80, 0x80), 'fn_back': (0x100000, 0x200000), 'qmenu': (0x20000, 0x100000),
                'afae': (0x400, 0x400), 'fn_top': (0x80000, 0x80000), 'rear_push': (0x8000, 0x1000),
                'lvf': (0x4000, 0x4000), 'fn_lever': (0, 0)}
    for name in gc.BUTTONS:
        c.press(name)
        if name in HW_LADDER:
            ch, value, mask = HW_LADDER[name]
            a = gc.LADDER_SAMPLE[ch]
            ok = wait(m, lambda: u16(m, a) == value and (mask is None or m.u32(gc.MASK) == mask)
                      and m.u32(gc.SCAN_WORD) == HW_WORDS[name][0] and m.u32(gc.KEY_WORD) == HW_WORDS[name][1])
            check('press ' + name, ok, 'sample %#x (body %#x) mask %#x (body %s) scan %#x key %#x (body %#x %#x)' % (
                u16(m, a), value, m.u32(gc.MASK), 'not seen' if mask is None else '%#x' % mask,
                m.u32(gc.SCAN_WORD), m.u32(gc.KEY_WORD), *HW_WORDS[name]))
            c.release(name)
            ok = wait(m, lambda: u16(m, a) == gc.IDLE and m.u32(gc.MASK) == 0 and m.u32(gc.SCAN_WORD) == 0
                      and m.u32(gc.KEY_WORD) == 0)
            check('release ' + name, ok, 'sample %#x mask %#x scan %#x key %#x' % (
                u16(m, a), m.u32(gc.MASK), m.u32(gc.SCAN_WORD), m.u32(gc.KEY_WORD)))
        else:
            byte, value = HW_CHIP[name]
            ok = wait(m, lambda: m.ram[gc.CHIP_INPUTS + byte][0] == value
                      and m.u32(gc.SCAN_WORD) == HW_WORDS[name][0] and m.u32(gc.KEY_WORD) == HW_WORDS[name][1])
            check('press ' + name, ok, 'chip byte %d = %02x (body %02x) scan %#x key %#x (body %#x %#x)' % (
                byte, m.ram[gc.CHIP_INPUTS + byte][0], value, m.u32(gc.SCAN_WORD), m.u32(gc.KEY_WORD),
                *HW_WORDS[name]))
            c.release(name)
            ok = wait(m, lambda: bytes(m.ram[gc.CHIP_INPUTS:gc.CHIP_INPUTS + 4]) == idle_chip
                      and m.u32(gc.SCAN_WORD) == 0 and m.u32(gc.KEY_WORD) == 0)
            check('release ' + name, ok, 'chip %s' % bytes(m.ram[gc.CHIP_INPUTS:gc.CHIP_INPUTS + 4]).hex())
    c.set_monitor(True)
    ok = wait(m, lambda: m.ram[gc.CHIP_INPUTS][0] == 0x3D)
    check('monitor shut', ok, 'chip byte 0 = %02x (body 3d)' % m.ram[gc.CHIP_INPUTS][0])
    c.set_monitor(False)
    check('monitor open', wait(m, lambda: m.ram[gc.CHIP_INPUTS][0] == 0x1D), 'chip byte 0 = %02x' % m.ram[gc.CHIP_INPUTS][0])
    HW_MODE = {'P': 0x0B, 'A': 0x10, 'S': 0x11, 'M': 0x12, 'VID': 0x0D, 'C1': 0x17, 'C2': 0x18,
               'C3': 0x1A, 'PANO': 0x1E, 'ART': 0x09, 'iA': 0x16}
    for pos in list(HW_MODE)[1:] + ['P']:
        c.set('mode', pos)
        ok = wait(m, lambda: m.ram[gc.MODE_BYTE][0] == HW_MODE[pos])
        check('mode dial ' + pos, ok, 'byte %02x (body %02x)' % (m.ram[gc.MODE_BYTE][0], HW_MODE[pos]))
    low = set()
    for pos, byte in (('AFC', 0x10), ('MF', 0x20), ('AFS', 0x00)):
        c.set('focus', pos)
        ok = wait(m, lambda: m.ram[gc.FOCUS_BYTE][0] & 0xF0 == byte)
        low.add(m.ram[gc.FOCUS_BYTE][0] & 0x0F)
        check('focus lever ' + pos, ok, 'byte %02x (body %02x, upper half compared)' % (
            m.ram[gc.FOCUS_BYTE][0], byte))
    if low != {0}:
        # Known difference, not a control: the lower half of this byte was 0 on the body and is
        # 4 here. Another input shares the byte; which one is not known (BUTTONS_PLAN.md).
        print('note focus byte lower half = %s here, 0 on the body (another input, not the lever)'
              % sorted(low))
    for pos, byte in (('+1', 0x0E), ('-1', 0x08), ('0', 0x0B)):
        c.set('ev', pos)
        ok = wait(m, lambda: m.ram[gc.EV_BYTE][0] == byte)
        check('exposure dial ' + pos, ok, 'byte %02x (body %02x)' % (m.ram[gc.EV_BYTE][0], byte))
    for name, w in gc.WHEELS.items():
        body = w['right'] & 0xFFFF                   # the body's count after one click right [HW]
        for direction, want in (('right', body), ('left', 0)):
            c.turn(name, direction)
            ok = wait(m, lambda: u16(m, w['count']) == want and u16(m, w['copy']) == want)
            check('%s wheel one click %s' % (name, direction), ok, 'count %#x, copy %#x (%s %#x)' % (
                u16(m, w['count']), u16(m, w['copy']), 'body' if direction == 'right' else 'want', want))
    dead = [k.n for k in m.cores if k.state in ('dead', 'parked')]
    if dead:
        bad.append('cores stopped: %s' % dead)
    print('%d checks, turn %d' % (n, m.turn))
    print('RESULT: %s' % ('PASS' if not bad else 'FAIL: ' + ', '.join(bad)))
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
