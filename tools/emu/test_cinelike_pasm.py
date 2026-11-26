"""Test: CineLike D / V selectable in P / A / S / M (dev/cinelike_pasm), all [EMU].

  decrypted/program.bin -> 12 bytes changed (the "allowed styles" pointer of the four
  P / A / S / M mode records -> null) -> the emulator boots that program -> in mode P the
  Q.MENU Photo Style list offers CineLike D and V, a touch selects them, and the style
  stays through the other three modes. A stock boot beside it, with the same keys.

Both boots run on Machine(tlb='cpu') (the rule for patch tests; checked).

T1  the patch. The four records are those of mode ids 0x0B / 0x10 / 0x11 / 0x12 (the mode
    dial's own bytes for P / A / S / M, gx8controls.MODES); their list pointer is 0x605F9E =
    the list 0..6; the model records 28-31 (same ids, variant 1) hold a null pointer. The
    builder refuses wrong old bytes and an output in decrypted/; the built file differs
    from decrypted/program.bin in exactly the 12 bytes.
T2  the two boots, same keys. Facts read from the firmware's RAM: the live Photo Style
    (0x1E5C529), the saved one (0x4007D), the current mode's list pointer (0x1E53B60+0x48).
      start, mode P           stock: live 0 (Standard) although the body's saved style is 8;
                              patched: live 8 (CineLike V)
      Q.MENU, touch Vivid     both: live 1
      Q.MENU closed, opened   the two pictures differ only on the CNED / CNEV buttons
      touch CineLike D        stock: nothing changes; patched: live 7, saved 7
      touch CineLike V        stock: nothing changes; patched: live 8, saved 8
      Q.MENU closed; mode dial A, S, M, P    stock: live 1 in all; patched: live 8 in all,
                              and the mode's list pointer is null in each
      mode dial Creative Video, touch CineLike D    both: the firmware uses a variant-1 record
                              with a null list and selects style 7 - the emulator agrees
                              with the one fact known from the body [HW]: stock offers
                              CineLike there
      mode dial P             stock: live is not 7 any more; patched: live 7 stays
    No core stopped; the shooting screen is back at the end.

Ways to see it fail (each was run once, 2026-11-22):
  --wrong stock   the unpatched program stands in for the patched one  -> T1 and T2 fail
  --wrong notp    records 1-3 patched, record 0 (P) left alone         -> T1 and T2 fail
What this does NOT show: anything about the camera, and anything about the PICTURE. The
emulator has no sensor and no image pipeline: "CineLike is live in P" means the firmware's
style bytes say so and its menu offers it. Whether a photo or a video shot in P then gets
CineLike's tone curve is not shown (notes/IMAGE_PATH.md: the style -> hardware link is not
found). `program` cannot be put on a chip image by our builder; nothing here is cleared for
a write (CLAUDE.md Level 2).

Offline. Run:  C:\\Python314\\python -P tools/emu/test_cinelike_pasm.py [--wrong stock|notp]
exit 0 = pass. About a minute and a half.
Writes only into dev/cinelike_pasm/out/ (git-ignored): its own program copy (deleted at the
end) and the pictures list_stock.png / list_patched.png (the firmware's own graphics).
"""
import ctypes
import gc
import importlib.util
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(__file__))
import walk  # noqa: E402
import gx8smp  # noqa: E402
import gx8controls  # noqa: E402
import numpy as np  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
_spec = importlib.util.spec_from_file_location('cinelike_pasm_build',
                                               os.path.join(ROOT, 'dev', 'cinelike_pasm', 'build.py'))
cp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cp)

OUT_DIR = cp.OUT_DIR
TEST_PROG = os.path.join(OUT_DIR, 'test_program.bin')            # rebuilt by every run
REFUSED = os.path.join(OUT_DIR, 'test_refused.bin')             # must never appear
LIVE, LIVE2, SAVED = 0x1E5C529, 0x1E59A88 + 0x2B0, 0x40000 + 0x7D
MODE_REC = 0x1E53B60                                             # the current mode's record in RAM
VIVD, CNED, CNEV = (260, 178), (405, 239), (501, 239)           # touch points on the 720 x 480 picture
BOX = (356, 208, 550, 268)                                       # x0, y0, x1, y1 around the CNED + CNEV buttons
BAD = []


def check(name, ok, detail=''):
    print('%-4s %-56s %s' % ('ok' if ok else 'FAIL', name, detail), flush=True)
    if not ok:
        BAD.append(name)
    return ok


# ---------------------------------------------------------------- T1
def t1(wrong):
    print('T1  the patch')
    with open(cp.STOCK, 'rb') as fh:
        prog = fh.read()
    stat = (os.path.getsize(cp.STOCK), os.path.getmtime(cp.STOCK))
    rec = lambda n: prog[cp.TABLE + n * cp.STRIDE - cp.BASE:][:cp.STRIDE]            # noqa: E731
    ptr = lambda n: struct.unpack_from('<I', rec(n), cp.OFF_LIST)[0]                  # noqa: E731
    dial = [gx8controls.MODES[k][2] for k in ('P', 'A', 'S', 'M')]
    check('records 0-3 = mode ids of the dial\'s P, A, S, M, variant 0',
          [rec(n)[0] for n in range(4)] == dial == [cp.MODE_IDS[n] for n in range(4)]
          and all(rec(n)[2] == 0 for n in range(4)), 'ids %s' % [hex(rec(n)[0]) for n in range(4)])
    lst = prog[cp.STYLE_LIST - cp.BASE:][:16]
    check('their list pointer = 0x605F9E = styles 0..6', all(ptr(n) == cp.STYLE_LIST for n in range(4))
          and struct.unpack('<8H', lst) == (0, 1, 2, 3, 4, 5, 6, 0xFFFF), lst.hex())
    check('model: records 28-31 = the same ids, variant 1, null list',
          [rec(n)[0] for n in cp.MODEL] == dial and all(rec(n)[2] == 1 and ptr(n) == 0 for n in cp.MODEL))
    same_rest = all(rec(n)[cp.OFF_FLAG:cp.OFF_FLAG + 4] == rec(n + 28)[cp.OFF_FLAG:cp.OFF_FLAG + 4]
                    and rec(n)[cp.OFF_LIST + 4:cp.OFF_LIST + 12] == rec(n + 28)[cp.OFF_LIST + 4:cp.OFF_LIST + 12]
                    for n in range(4))
    check('flag (+0x44) and the words behind the pointer equal the model\'s', same_rest)
    for f in (TEST_PROG, REFUSED):
        if os.path.exists(f):
            os.remove(f)                      # this test's own earlier files only
    a, old, new = cp.PATCHES[0]
    bad_table = [(a, '9f' + old[2:], new)] + cp.PATCHES[1:]
    try:
        cp.build(out=REFUSED, table=bad_table)
        ok, why = False, 'was NOT refused'
    except cp.PatchError as e:
        ok, why = 'OLD BYTES' in str(e), str(e)[:60]
    check('refuses wrong old bytes', ok and not os.path.exists(REFUSED), why)
    try:
        cp.build(out=os.path.join(ROOT, 'decrypted', 'x.bin'))
        ok = False
    except cp.PatchError:
        ok = True
    check('refuses an output in decrypted/', ok and not os.path.exists(os.path.join(ROOT, 'decrypted', 'x.bin')))
    if wrong == 'stock':
        print('     --wrong stock: the unpatched program stands in for the patched one')
        image = cp.STOCK
    else:
        table = cp.PATCHES[1:] if wrong == 'notp' else None
        if wrong == 'notp':
            print('     --wrong notp: record 0 (mode P) is left alone')
        cp.build(out=TEST_PROG, table=table)
        image = TEST_PROG
    with open(image, 'rb') as fh:
        new = fh.read()
    d = [i for i in range(len(prog)) if prog[i] != new[i]] if len(new) == len(prog) else None
    want = sorted(a - cp.BASE + i for a, o, n in cp.PATCHES
                  for i, (x, y) in enumerate(zip(bytes.fromhex(o), bytes.fromhex(n))) if x != y)
    check('built program differs from decrypted/ in exactly the patch', d == want,
          '%s bytes differ (intended %d)' % (len(d) if d is not None else 'size!', len(want)))
    check('decrypted/program.bin untouched (size, time)',
          (os.path.getsize(cp.STOCK), os.path.getmtime(cp.STOCK)) == stat)
    return image


# ---------------------------------------------------------------- one walk
def walk_one(label, program, pic=None):
    """Boot with `program` as the main program (None = decrypted/), press the same keys."""
    orig = gx8smp.Machine.__init__

    def init(self, *a, **k):
        orig(self, *a, **dict(k, tlb='cpu'))
        if program:
            with open(program, 'rb') as fh:
                data = fh.read()
            ctypes.memmove(ctypes.addressof(self.ram) + cp.BASE, data, len(data))   # before the first instruction
    gx8smp.Machine.__init__ = init
    try:
        w = walk.Walker(os.path.join(OUT_DIR, 'walk_' + label))
    finally:
        gx8smp.Machine.__init__ = orig
    m = w.m
    out = {'tlb': m.tlb_mode, 'steps': {}}

    def facts(name):
        out['steps'][name] = {
            'live': m.ram[LIVE][0], 'live2': m.ram[LIVE2][0], 'saved': m.ram[SAVED][0],
            'mode': m.ram[MODE_REC][0], 'variant': m.ram[MODE_REC + 2][0],
            'list': struct.unpack('<I', bytes(m.ram[MODE_REC + cp.OFF_LIST:MODE_REC + cp.OFF_LIST + 4]))[0],
            'screen': w.u16(walk.SCREEN)}

    facts('start')
    w.tap('qmenu')
    w.touch(*VIVD)
    facts('vivid')
    w.tap('qmenu')
    w.tap('qmenu')                            # opened again: the whole list is drawn anew
    out['picture'] = np.asarray(w.picture()).astype(np.int16)
    w.picture().save(os.path.join(OUT_DIR, 'list_%s.png' % (pic or label)))
    facts('list')
    w.touch(*CNED)
    facts('cned')
    w.touch(*CNEV)
    facts('cnev')
    w.tap('qmenu')
    for pos in ('A', 'S', 'M', 'P'):
        w.dial('mode', pos)
        facts('mode ' + pos)
    w.dial('mode', 'VID')                     # Creative Video: which record does the firmware use?
    facts('mode VID')
    w.tap('qmenu')
    w.touch(*CNED)
    facts('vid cned')
    w.tap('qmenu')
    w.dial('mode', 'P')
    facts('back in P')
    out['home'] = w.home()
    out['dead'] = [(c.n, c.state, c.why) for c in m.cores if c.state in ('dead', 'parked')]
    del w, m
    gc.collect()
    return out


def t2(s, x):
    print('T2  stock and patched, the same keys')
    for label, r in (('stock', s), ('patched', x)):
        check('%s: tlb=\'cpu\', no core stopped, shooting screen at the end' % label,
              r['tlb'] == 'cpu' and not r['dead'] and r['home'], '%s %s' % (r['tlb'], r['dead']))
    f = lambda r, k: (r['steps'][k]['live'], r['steps'][k]['saved'])                  # noqa: E731
    ss, xs = s['steps'], x['steps']
    check('both: live style = the second live byte at every step',
          all(v['live'] == v['live2'] for r in (ss, xs) for v in r.values()))
    check('start, mode P: the mode record in RAM is P\'s', ss['start']['mode'] == 0x0B and xs['start']['mode'] == 0x0B
          and ss['start']['variant'] == 0 and xs['start']['variant'] == 0)
    check('stock  : mode P holds the 0..6 list; live 0 though saved 8',
          ss['start']['list'] == cp.STYLE_LIST and f(s, 'start') == (0, 8),
          'list %#x, live %d, saved %d' % (ss['start']['list'], *f(s, 'start')))
    check('patched: mode P holds a null list; live 8 = saved 8 (CineLike V)',
          xs['start']['list'] == 0 and f(x, 'start') == (8, 8),
          'list %#x, live %d, saved %d' % (xs['start']['list'], *f(x, 'start')))
    check('both: a touch on Vivid selects style 1', f(s, 'vivid') == (1, 1) and f(x, 'vivid') == (1, 1),
          'stock %s, patched %s' % (f(s, 'vivid'), f(x, 'vivid')))
    check('both: the Q.MENU panel is up for the list picture', ss['list']['screen'] == xs['list']['screen'] == 0x10AD,
          '%#x / %#x' % (ss['list']['screen'], xs['list']['screen']))
    a, b = s['picture'], x['picture']
    diff = np.any(a != b, axis=2)
    box = np.zeros(diff.shape, bool)
    box[BOX[1]:BOX[3], BOX[0]:BOX[2]] = True
    n_in, n_out = int((diff & box).sum()), int((diff & ~box).sum())
    check('list pictures differ on the CNED / CNEV buttons only', n_in > 1000 and n_out == 0,
          '%d pixels differ inside the two buttons\' box, %d outside' % (n_in, n_out))
    # greyed = a lighter button face: compare a face pixel of CNED / CNEV with CUST's (enabled in both)
    face = lambda p, bx: tuple(int(v) for v in p[258, bx])                            # noqa: E731
    cust_s, cned_s, cnev_s = face(a, 272), face(a, 368), face(a, 464)
    cust_x, cned_x, cnev_x = face(b, 272), face(b, 368), face(b, 464)
    check('stock  : CNED / CNEV button faces are not CUST\'s (greyed)', cned_s != cust_s and cnev_s != cust_s,
          'CUST %s CNED %s CNEV %s' % (cust_s, cned_s, cnev_s))
    check('patched: CNED / CNEV button faces = CUST\'s (enabled)', cned_x == cust_x == cnev_x == cust_s,
          'CUST %s CNED %s CNEV %s' % (cust_x, cned_x, cnev_x))
    check('stock  : touches on CineLike D, then V change nothing', f(s, 'cned') == (1, 1) and f(s, 'cnev') == (1, 1),
          'after D %s, after V %s' % (f(s, 'cned'), f(s, 'cnev')))
    check('patched: touch CineLike D -> live 7, saved 7', f(x, 'cned') == (7, 7), str(f(x, 'cned')))
    check('patched: touch CineLike V -> live 8, saved 8', f(x, 'cnev') == (8, 8), str(f(x, 'cnev')))
    ids = {'A': 0x10, 'S': 0x11, 'M': 0x12, 'P': 0x0B}
    modes_ok = all(r['mode ' + k]['mode'] == v and r['mode ' + k]['variant'] == 0 for r in (ss, xs) for k, v in ids.items())
    check('both: the dial reaches A, S, M, P (mode record in RAM)', modes_ok,
          'stock %s' % [hex(ss['mode ' + k]['mode']) for k in ids])
    check('stock  : live stays 1 in A, S, M, P; each mode holds the 0..6 list',
          all(f(s, 'mode ' + k) == (1, 1) and ss['mode ' + k]['list'] == cp.STYLE_LIST for k in ids),
          str([f(s, 'mode ' + k) for k in ids]))
    check('patched: live stays 8 in A, S, M, P; each mode holds a null list',
          all(f(x, 'mode ' + k) == (8, 8) and xs['mode ' + k]['list'] == 0 for k in ids),
          '%s lists %s' % ([f(x, 'mode ' + k) for k in ids], [hex(xs['mode ' + k]['list']) for k in ids]))
    v, vx = ss['mode VID'], xs['mode VID']
    print('     Creative Video, stock: mode id %#x variant %d list %#x; after a touch on CNED live %d saved %d; '
          'back in P live %d' % (v['mode'], v['variant'], v['list'], *f(s, 'vid cned'), ss['back in P']['live']))
    check('stock  : Creative Video uses a variant-1 record with a null list', v['variant'] == 1 and v['list'] == 0,
          'mode id %#x variant %d list %#x' % (v['mode'], v['variant'], v['list']))
    check('stock  : in Creative Video a touch on CineLike D selects it (as on the body)',
          ss['vid cned']['live'] == 7, 'live %d' % ss['vid cned']['live'])
    check('stock  : back in P the live style is not CineLike D', ss['back in P']['live'] != 7,
          'live %d' % ss['back in P']['live'])
    check('patched: Creative Video as stock; back in P CineLike D stays',
          (vx['mode'], vx['variant'], vx['list']) == (v['mode'], v['variant'], v['list'])
          and xs['vid cned']['live'] == 7 and xs['back in P']['live'] == 7,
          'VID live %d, back in P live %d' % (xs['vid cned']['live'], xs['back in P']['live']))
    print('     pictures: %s' % ', '.join(os.path.join(OUT_DIR, 'list_%s.png' % n) for n in ('stock', 'patched')))


def main():
    wrong = sys.argv[sys.argv.index('--wrong') + 1] if '--wrong' in sys.argv else None
    if wrong not in (None, 'stock', 'notp'):
        print('--wrong takes stock or notp')
        return 2
    image = t1(wrong)
    s = walk_one('stock', None)
    x = walk_one('patched', image, pic='wrong_%s' % wrong if wrong else None)   # a --wrong run keeps list_patched.png
    t2(s, x)
    if os.path.exists(TEST_PROG):
        os.remove(TEST_PROG)
    print('RESULT: %s' % ('PASS' if not BAD else 'FAIL (%d): %s' % (len(BAD), '; '.join(BAD))))
    if wrong:
        print('(this was a --wrong %s run: FAIL is the expected result)' % wrong)
    return 1 if BAD else 0


if __name__ == '__main__':
    sys.exit(main())
