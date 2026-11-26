"""Test: the lens mount stand-ins (exp_lens.py) against the body's lens reads.

Part A, lens '15mm' (bench.Rig(playback=True, lens='15mm')), 2 pretend s, against read r1 /
L1 / S1 (notes/BODY_READ_lens*.md, 15 mm on [HW]):
  1. the lens-attached byte 0x1F48DFF = 1 and 0x1C7A6F4 = 1;
  2. the lens job list ran to the body's step pointer 0x63A7B4 (the end of the one-step list
     0x63A7B0; on the body job 0x10 was running at the read) and 0x1C7A674 = 0x06000404;
  3. the firmware polls with 0x81E3 as the body does (block 0x1EC4340 + 4);
  4. REPLY CONTENTS LANDED: 0x59D00 = 0A 12 C4 09 (the body's, read L1; the review found 0A 12
     C4 01 when the dropped last byte was not sent) and the status reply at 0x1EC4724 = the
     body's 40 kept bytes (read S1);
  5. no core stopped.
Part B, lens 'none' (bench.Rig(playback=True, lens='none')), 4 pretend s, against read r2
(lens off, focal-length question on screen [HW]):
  6. text 0x715 ("Current focal length setting ...") is looked up and the screen word is 0x10CF;
  7. 0x1C7A674 = 0000FFFF, job word 0x1EC4818 / +4 = 0 / 0, step pointer 0x63A45C,
     0x1F48DFF = 0.
--wrong nolens   part A without the stand-in (lens left alone): must fail.
--wrong empty    part A with a stand-in that answers every command empty: must fail (4).
--wrong pin0     part B with the contact input left at 0: must fail.
Offline. Run:  C:\\Python314\\python -P tools/emu/test_lens.py [--wrong nolens|empty|pin0]
"""
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(__file__))
import bench  # noqa: E402
import exp_lens  # noqa: E402
import lens_data_15mm  # noqa: E402
from unicorn import UC_HOOK_CODE  # noqa: E402
from unicorn.arm_const import UC_ARM_REG_R0  # noqa: E402

TEXT_LOOKUP = 0xA344AA       # postboot1 FUN_00a344aa(text id)
SCREEN = 0x1C6DBC8
bad = []


def check(name, ok, detail):
    print('%-4s %-50s %s' % ('ok' if ok else 'FAIL', name, detail))
    if not ok:
        bad.append(name)


def run(rig, seconds):
    m = rig.m
    while m.timers.clock / 27e6 < seconds:
        rig.controls.pump()
        if not m.run(5, until=rig.until).startswith('turn budget'):
            break
    return m


def part_a(wrong):
    print('-- A: 15 mm')
    if wrong == 'nolens':
        rig = bench.Rig(card=True, playback=True)
    elif wrong == 'empty':
        rig = bench.Rig(card=True, playback=True)
        rig.lens = exp_lens.attach(rig.m, answers={})
    else:
        rig = bench.Rig(card=True, playback=True, lens='15mm')
    m = run(rig, 2.0)
    u32 = lambda a: struct.unpack_from('<I', m.ram, a)[0]  # noqa: E731
    check('lens attached (0x1F48DFF = 1, 0x1C7A6F4 = 1)', m.ram[0x1F48DFF][0] == 1 and u32(0x1C7A6F4) == 1,
          '%d, %d' % (m.ram[0x1F48DFF][0], u32(0x1C7A6F4)))
    check('lens job list at the body\'s step pointer', u32(0x1C7A7C8) == 0x63A7B4 and u32(0x1C7A674) == 0x06000404,
          'step %#x, 0x1C7A674 %#010x' % (u32(0x1C7A7C8), u32(0x1C7A674)))
    code = struct.unpack_from('<H', m.ram, 0x1EC4344)[0]
    check('polls with 0x81E3 as the body', code == 0x81E3, 'block code %#x' % code)
    got = bytes(m.ram[0x59D00:0x59D04])
    st = bytes(m.ram[0x1EC4724:0x1EC4724 + 40])
    check('replies landed (0x59D00, status reply)', got == bytes.fromhex('0a12c409') and st == lens_data_15mm.ANSWERS[0x81E3],
          '0x59D00 %s, status reply %s' % (got.hex(), 'equal' if st == lens_data_15mm.ANSWERS[0x81E3] else 'DIFFERENT'))
    dead = [(c.n, c.why) for c in m.cores if c.state in ('dead', 'parked')]
    check('no core stopped', not dead, str(dead))


def part_b(wrong):
    print('-- B: no lens')
    rig = bench.Rig(card=True, playback=True, lens=None if wrong == 'pin0' else 'none')
    m = rig.m
    asked = []
    for c in m.cores:
        c.uc.hook_add(UC_HOOK_CODE, lambda uc, a, s, u: asked.append(uc.reg_read(UC_ARM_REG_R0))
                      if uc.reg_read(UC_ARM_REG_R0) == 0x715 else None, begin=TEXT_LOOKUP, end=TEXT_LOOKUP + 1)
    run(rig, 4.0)
    u32 = lambda a: struct.unpack_from('<I', m.ram, a)[0]  # noqa: E731
    scr = struct.unpack_from('<H', m.ram, SCREEN)[0]
    check('focal-length question (text 0x715, screen 0x10CF)', bool(asked) and scr == 0x10CF,
          'looked up %d times, screen %#06x' % (len(asked), scr))
    ok = (u32(0x1C7A674) == 0x0000FFFF and u32(0x1EC4818) == 0 and u32(0x1EC481C) == 0
          and u32(0x1C7A7C8) == 0x63A45C and m.ram[0x1F48DFF][0] == 0)
    check('lens words as the lens-off body (read r2)', ok, '674 %#010x job %#x/%#x step %#x 4AB %d' % (
        u32(0x1C7A674), u32(0x1EC4818), u32(0x1EC481C), u32(0x1C7A7C8), m.ram[0x1F48DFF][0]))


def main():
    wrong = sys.argv[sys.argv.index('--wrong') + 1] if '--wrong' in sys.argv else None
    if wrong not in (None, 'nolens', 'empty', 'pin0'):
        raise SystemExit('--wrong nolens | empty | pin0')
    if wrong != 'pin0':
        part_a(wrong)
    if wrong in (None, 'pin0'):
        part_b(wrong)
    if bad:
        print('FAILED: %s' % ', '.join(bad))
        sys.exit(1)
    print('all ok')


if __name__ == '__main__':
    main()
