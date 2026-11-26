"""Test: with the body's own input readings the firmware reaches the body's state [EMU vs HW].

The stand-ins in gx8smp.py give the firmware what the camera's RAM showed it had read
(battery level, button / switch words, clock). After 600 turns these program variables must
equal the bytes read from the body on 2026-11-19 (ram/vars_a, values copied here so the test
does not need the private file):
  0x1C77BFC  controller state        1   (6 = "battery empty" when the battery level reads 0)
  0x1C77AF0  button / switch inputs  1d a3 0e 7e   (00 00 00 00 = every button held)
  0x1C79254  three more input words  d8 00 e6 00 2d 00
  0x1C77970  date and time           ea 07 0b 13 0c 36 12 = 2026-11-19 12:54:18
                                     (df 07 01 01 = 2015-01-01 when the clock is not valid)
Run with --no-inputs to see it fail: the same boot with the old all-zero readings.

Offline. Run:  python -P tools/emu/test_body_inputs.py [--no-inputs]     exit 0 = pass
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import gx8smp  # noqa: E402

WANT = [(0x1C77BFC, '01', 'controller state'),
        (0x1C77AF0, '1da30e7e', 'button / switch inputs'),
        (0x1C79254, 'd800e6002d00', 'three more input words'),
        (0x1C77970, 'ea070b130c3612', 'date and time')]


def main():
    if '--no-inputs' in sys.argv:
        m = gx8smp.Machine(pins={0x7F081080: 0x0020})
        m.power_chip.regs = {0x29: 0x01}
    else:
        m = gx8smp.Machine()
    stop = m.run(600)
    bad = []
    for addr, want, name in WANT:
        got = m.ram[addr:addr + len(want) // 2].hex()
        ok = got == want
        print('%-4s %-24s %#x = %s (body %s)' % ('ok' if ok else 'FAIL', name, addr, got, want))
        if not ok:
            bad.append(name)
    dead = [c.n for c in m.cores if c.state in ('dead', 'parked')]
    if dead:
        bad.append('cores stopped: %s' % dead)
    print('stop: %s' % stop)
    print('RESULT: %s' % ('PASS' if not bad else 'FAIL: ' + ', '.join(bad)))
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
