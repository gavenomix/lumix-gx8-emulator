"""Test: the second screen layer (osdlayer.py) is read from the machine and turned into a
picture the way its text says. All [EMU]; the reading of the colour table is INF there.

  1. colour table: entry 0 shows nothing; black, white and grey entries come out black,
     white and grey; half solid is half; the entry the firmware has as number 3 comes out
     red with the (red, blue) order the module assumes (this pins the assumption down, it
     does not prove it);
  2. picture: one dot becomes 2 x 2 screen dots at twice its place, only the visible
     360 x 240 part is used, and blend() leaves the picture alone where the layer shows
     nothing, replaces it where the layer is solid and mixes where it is half solid;
  3. bench rig, power-on to 0.6 pretend s: the firmware has put a buffer on show
     (0xD0000000 or 0xD0030000), the table's entries 1, 2, 4 are the firmware's black,
     white and grey, the cross in the middle of the focus area is at dot (180, 120) - where
     it is on the body [HW, notes/BODY_READ_d0_block.md] - and snapshot()'s key changes
     when a dot of the buffer changes;
  4. only when the body's own read is on this PC (ram/d0/bufA.bin, private): its cross is
     at the same dot. Skipped otherwise.
Way to see it fail:
  --wrong   one dot becomes one screen dot (osdlayer.SCALE = 1) -> check 2 fails.
  --wrong-blend   blend_at() is given only half the covered places -> its check fails.

Offline. Run:  python -P tools/emu/test_osdlayer.py [--wrong]      exit 0 = pass
"""
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(__file__))
import numpy as np  # noqa: E402
import osdlayer  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
bad = []


def check(name, ok, detail=''):
    print('%-4s %s %s' % ('ok' if ok else 'FAIL', name, detail), flush=True)
    if not ok:
        bad.append(name)


def table(entries):
    t = [0] * 256
    for i, v in entries.items():
        t[i] = v
    return struct.pack('<256I', *t)


def main():
    if '--wrong' in sys.argv:
        osdlayer.SCALE = 1
        print('--wrong: one dot = one screen dot; check 2 must fail')
    W, VW, VH, S = osdlayer.WIDTH, osdlayer.VIS_W, osdlayer.VIS_H, 2

    # 1. the colour table
    t = table({1: 0x40010000, 2: 0x40FF0000, 3: 0x405C51E0, 4: 0x40A00000, 9: 0x20FF0000, 10: 0xFFFF0000})
    c = osdlayer.colours(t)
    check('entry 0 shows nothing', c[0, 3] == 0)
    check('black, white, grey', [int(round(v * 255)) for v in c[1, :3]] == [1, 1, 1] and
          [int(round(v * 255)) for v in c[2, :3]] == [255, 255, 255] and
          [int(round(v * 255)) for v in c[4, :3]] == [160, 160, 160] and c[2, 3] == 1.0,
          str([[int(round(v * 255)) for v in c[i]] for i in (1, 2, 4)]))
    check('0x20 is half solid, more than 0x40 is still solid', c[9, 3] == 0.5 and c[10, 3] == 1.0)
    check('entry 3 (0x405C51E0) is red with the assumed order', c[3, 0] > 0.7 and c[3, 1] < 0.3 and c[3, 2] < 0.3,
          str([int(round(v * 255)) for v in c[3, :3]]))

    # 2. the picture
    rows = bytearray(VH * W)
    rows[5 * W + 7] = 2                              # a white dot at (7, 5)
    rows[5 * W + VW] = 2                             # a dot just right of the visible part
    rows[9 * W + 3] = 9                              # a half solid white dot at (3, 9)
    pic = osdlayer.to_rgba(bytes(rows), t)
    lit = np.argwhere(pic[:, :, 3] == 1.0).tolist()
    check('one dot = 2 x 2 screen dots at twice its place; the hidden part is left out',
          pic.shape == (VH * S, VW * S, 4) and lit == [[10, 14], [10, 15], [11, 14], [11, 15]],
          'picture %s, solid dots %s' % (pic.shape, lit[:6]))
    if pic.shape == (VH * S, VW * S, 4):
        base = np.full((VH * S, VW * S, 3), 100, dtype=np.uint8)
        out = osdlayer.blend(base, pic)
        check('blend: nothing / solid / half', out[0, 0].tolist() == [100, 100, 100] and
              out[10, 14].tolist() == [255, 255, 255] and out[18, 6].tolist() == [178, 178, 178],
              '%s %s %s' % (out[0, 0].tolist(), out[10, 14].tolist(), out[18, 6].tolist()))
        # ADDED 2026-11-21: blend_at() (only where the layer covers something) = blend(), on
        # this layer and on 20 random ones over random pictures (every alpha from 0 to 1,
        # colours also outside 0..1 as the colour table can give them)
        rng = np.random.default_rng(20261121)
        cases, diff = [(base, pic)], 0
        for _ in range(20):
            lay = np.zeros((48, 64, 4))
            n = int(rng.integers(0, 400))
            ys, xs = rng.integers(0, 48, n), rng.integers(0, 64, n)
            lay[ys, xs, :3] = rng.uniform(-0.2, 1.2, (n, 3))
            lay[ys, xs, 3] = rng.choice([0.0, 0.25, 0.5, 1.0, 0.333], n)
            cases.append((rng.integers(0, 256, (48, 64, 3), dtype=np.uint8), lay))
        if '--wrong-blend' in sys.argv:              # the quick way forgets half the covered places
            real = osdlayer.solid_places
            osdlayer.solid_places = lambda layer: tuple(v[::2] for v in real(layer))
        for b, lay in cases:
            diff += int((osdlayer.blend_at(b, lay, osdlayer.solid_places(lay)) != osdlayer.blend(b, lay)).sum())
        check('blend_at() = blend() on %d layers' % len(cases), diff == 0, '%d bytes differ' % diff)
    else:
        check('blend: nothing / solid / half', False, 'no picture of the right size to blend')

    # 3. the bench rig
    import inspect  # noqa: F401  (Python's own `dis` before tools/re is on the path)
    import bench
    rig = bench.Rig(paint=False)
    m = rig.m
    check('nothing on show at power-on', osdlayer.snapshot(m) is None)
    while m.timers.clock / 27e6 < 0.6:
        rig.controls.pump()
        m.run(5, until=rig.until)
    snap = osdlayer.snapshot(m)
    check('a buffer is on show at 0.6 pretend s', snap is not None and snap[1] in (0xD0000000, 0xD0030000),
          'base %s' % (hex(snap[1]) if snap else None))
    if snap:
        key, base, rows, tab = snap
        words = struct.unpack('<256I', tab)
        check("the firmware's black, white, grey are entries 1, 2, 4", words[0] == 0 and
              words[1:3] == (0x40010000, 0x40FF0000) and words[4] == 0x40A00000,
              ' '.join('%#x' % w for w in words[:5]))
        idx = np.frombuffer(rows, dtype=np.uint8).reshape(VH, W)
        dots = int((idx[:, :VW] != 0).sum())
        check('the cross is at dot (180, 120), as on the body', idx[120, 180] != 0 and dots > 500,
              'value %d there, %d dots lit in the visible part' % (idx[120, 180], dots))
        page = base + 120 * W + 181                  # one dot of the buffer changes ...
        buf = m._hw[page & ~0xFFF]
        old = buf[page & 0xFFF]
        buf[page & 0xFFF] = bytes([(old[0] + 1) & 0xFF])
        check('the key changes when a dot changes', osdlayer.snapshot(m)[0] != key)
        buf[page & 0xFFF] = old
        check('and is the same again when it is put back', osdlayer.snapshot(m)[0] == key)

    # 4. the body's own buffer, if it is here
    body = os.path.join(HERE, '..', '..', 'ram', 'd0', 'bufA.bin')
    if os.path.exists(body):
        b = np.frombuffer(open(body, 'rb').read(), dtype=np.uint8).reshape(384, W)
        check('body read: its cross is at dot (180, 120) too', b[120, 180] != 0, 'value %d' % b[120, 180])
    else:
        print('skip the body read is not on this PC (ram/d0/bufA.bin)')
    print('RESULT: %s' % ('PASS' if not bad else 'FAIL: ' + ', '.join(bad)))
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
