"""Test: our first own code inside the firmware (dev/hello_code), all [EMU].

  hello.c -> 64 bytes of Thumb code in the unused tail of the postboot1 slot + the firmware's
  `bl eglSwapBuffers` of the screen redraw (0x965392) turned into `bl hello` -> patched chip image -> the firmware's own
  storage mount and plug-in loader -> RAM -> the first painted frame has one more rectangle.

Every boot here runs on Machine(tlb='cpu'): the default virtual TLB can keep running old code
(CLAUDE.md "Tool traps"); the test checks that the machine really got that mode.

T1  the code and the image. The pinned bytes are what clang makes from hello.c (skipped with
    a note if clang is not on this PC); read with capstone: every call in the code goes to
    vgSetfv, vgClear or eglSwapBuffers and nothing else leaves it; the hook's old bytes are
    `bl eglSwapBuffers`, its new bytes `bl hello`; the code sits in bytes that are 0xFF in
    decrypted/ behind the end of the plug-in. The builder refuses wrong old bytes. Then the
    image is built and patch_image.verify shows that exactly the intended bytes changed.
T2  both images boot (stock and hello): no erase, no ECC error in any chunk read, block map
    as worked out, all five plug-ins loaded, run-in-place parts = decrypted/ (+ the 4 hook
    bytes), no core stopped. RAM at the code's address holds 0xFF (stock) / the code (hello),
    also at the END of the run.
T3  the first frame. The hello log = the stock log, record for record, plus exactly TWO new
    records just before eglSwapBuffers: vgSetfv(VG_CLEAR_COLOR, 4, magenta) and
    vgClear(300, 488, 120, 80), both called from inside our code; eglSwapBuffers gets the
    same arguments as in the stock boot and is called from inside our code. Our painter's
    two pictures differ in the rectangle and nowhere else.
    The run goes on to the SECOND finished frame: the firmware carried on after our code
    returned (stack and registers in order), and the second frame is again the stock
    frame's records plus the same three calls from our code. (Not compared there: the
    registers left over at vgGetError, which takes no arguments; they differ, see t3.)

Ways to see it fail (each was run once, 2026-11-22):
  --wrong stock    the unpatched image stands in for the hello image   -> T2 and T3 fail
  --wrong nohook   the code is on the chip but the call is left alone  -> T2 and T3 fail
What this does NOT show: anything about the camera. The DMP graphics engine is not emulated
(our painter reads the calls by the OpenVG standard), so "the rectangle shows" means "the
firmware's OpenVG entry points got the calls". Whether the body's MMU lets code run at
0xCB2900 is not shown either: the emulator ran it [EMU]. Nothing here is cleared for a write.

Offline. Run:  C:\\Python314\\python -P tools/emu/test_hello_code.py [--wrong stock|nohook]
exit 0 = pass. About two minutes.
Writes only into dev/hello_code/out/ (git-ignored, PRIVATE: derived from the body's image):
its own image copy (deleted at the end) and the pictures frame_stock.png / frame_hello.png.
"""
import gc
import importlib.util
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(__file__))
import bench  # noqa: E402
import gx8smp  # noqa: E402
import gx8boot  # noqa: E402
import vgnames  # noqa: E402
import vgrender  # noqa: E402
import test_mount_dupes as tm  # noqa: E402
import test_patched_boot as tp  # noqa: E402  (strict_ecc, xip_part, same)
import numpy as np  # noqa: E402
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB  # noqa: E402
from unicorn import UC_HOOK_CODE  # noqa: E402
from unicorn.arm_const import UC_ARM_REG_R0  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
sys.path.insert(0, os.path.join(ROOT, 'tools', 'nand'))
import patch_image as pi  # noqa: E402

_spec = importlib.util.spec_from_file_location('hello_code_build',
                                               os.path.join(ROOT, 'dev', 'hello_code', 'build.py'))
hc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(hc)

OUT_DIR = hc.OUT_DIR
TEST_IMG = os.path.join(OUT_DIR, 'test_hello_code.bin')         # rebuilt by every run
REFUSED_IMG = os.path.join(OUT_DIR, 'test_refused.bin')         # must never appear
PLUGINS = gx8smp.IMAGE[1:]
LIMIT = 4000
BLOB_LEN = len(bytes.fromhex(hc.BLOB_HEX))
SURFACE_H = 768                                                  # vgrender's surface, y down
BAD = []


def check(name, ok, detail=''):
    print('%-4s %-52s %s' % ('ok' if ok else 'FAIL', name, detail), flush=True)
    if not ok:
        BAD.append(name)
    return ok


def in_blob(addr):
    return hc.BLOB <= (addr & ~1) < hc.BLOB + BLOB_LEN


# ---------------------------------------------------------------- T1
def t1(wrong):
    print('T1  the code and the image')
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
    blob = bytes.fromhex(hc.BLOB_HEX)
    if hc.have_clang():
        try:
            got = hc.compile_blob()
            check('pinned code = clang\'s output for hello.c', got == blob, '%d bytes' % len(got))
        except Exception as e:
            check('pinned code = clang\'s output for hello.c', False, repr(e)[:120])
    else:
        print('note clang not found in %s: pinned bytes not compared with a fresh build' % hc.LLVM)
    ins = list(md.disasm(blob, hc.BLOB))
    calls = [int(i.op_str.lstrip('#'), 16) for i in ins if i.mnemonic in ('bl', 'blx') and i.op_str.startswith('#')]
    other = [i for i in ins if (i.mnemonic.startswith('b') and i.mnemonic not in ('bl', 'bic', 'bics'))
             or i.mnemonic in ('blx', 'bx', 'cbz', 'cbnz', 'tbb', 'tbh', 'svc')
             or (i.mnemonic.startswith('ldr') and 'pc' in i.op_str)]
    end = ins[-1].address + ins[-1].size if ins else 0
    # the last 2 bytes are the linker's padding (d4d4) behind the final `pop {.., pc}`
    code = [i for i in ins if i.address < hc.BLOB + BLOB_LEN - 2]
    check('code calls vgSetfv, vgClear, eglSwapBuffers only',
          calls == [hc.VG_SETFV, hc.VG_CLEAR, hc.SWAP] and
          not [i for i in other if i.address < hc.BLOB + BLOB_LEN - 2],
          'calls %s; other jumps: %s' % ([hex(c) for c in calls],
                                         ['%s %s' % (i.mnemonic, i.op_str) for i in other
                                          if i.address < hc.BLOB + BLOB_LEN - 2] or 'none'))
    check('code decodes to its end and ends with pop {.., pc}',
          end == hc.BLOB + BLOB_LEN and code and code[-1].mnemonic == 'pop' and 'pc' in code[-1].op_str,
          '%d instructions, last: %s %s' % (len(code), code[-1].mnemonic if code else '', code[-1].op_str if code else ''))
    check('addresses = vgnames', hc.VG_SETFV == vgnames.BY_NAME['vgSetfv'] and
          hc.VG_CLEAR == vgnames.BY_NAME['vgClear'] and hc.SWAP == vgnames.SWAP)
    (a_blob, old_blob, _), (a_hook, old_hook, new_hook) = hc.PATCHES
    dec = lambda hx: ['%s %s' % (i.mnemonic, i.op_str) for i in md.disasm(bytes.fromhex(hx), hc.HOOK)]  # noqa: E731
    check('hook: `bl eglSwapBuffers` -> `bl hello`', a_hook == hc.HOOK and dec(old_hook) == ['bl #%#x' % hc.SWAP]
          and dec(new_hook) == ['bl #%#x' % hc.BLOB], '%s -> %s' % (dec(old_hook), dec(new_hook)))
    with open(os.path.join(gx8smp.DEC, 'postboot1.bin'), 'rb') as fh:
        pb1 = fh.read()
    slot_off, slot_size, base = pi.SLOTS['postboot1']
    last = len(pb1.rstrip(b'\xff'))                       # first byte of the 0xFF tail
    off = hc.BLOB - base
    check('code sits in the 0xFF tail of the postboot1 slot',
          last <= off and off + BLOB_LEN <= slot_size and pb1[off:off + BLOB_LEN] == b'\xff' * BLOB_LEN
          and hc.BLOB % 4 == 0,
          'plug-in ends at %#x, code %#x-%#x, slot ends at %#x' % (base + last, hc.BLOB, hc.BLOB + BLOB_LEN - 1,
                                                                    base + slot_size))
    check('hook site in decrypted/ = the old bytes', pb1[hc.HOOK - base:hc.HOOK - base + 4].hex() == old_hook)

    stock_stat = (os.path.getsize(hc.STOCK), os.path.getmtime(hc.STOCK))
    check('builder reads the emulator\'s default image', os.path.normcase(hc.STOCK) ==
          os.path.normcase(gx8boot.DEFAULT_NAND), os.path.relpath(hc.STOCK, ROOT))
    for f in (TEST_IMG, REFUSED_IMG):
        if os.path.exists(f):
            os.remove(f)                      # this test's own earlier files only
    tampered = [hc.PATCHES[0], (a_hook, '%02x' % (int(old_hook[:2], 16) ^ 1) + old_hook[2:], new_hook)]
    ok, why = tp.refuses(lambda: hc.build(out=REFUSED_IMG, t=tampered), 'OLD BYTES')
    check('refuses wrong old bytes at the hook', ok and not os.path.exists(REFUSED_IMG), why)
    tampered = [(a_blob - 0x100, old_blob, hc.PATCHES[0][2]), hc.PATCHES[1]]      # into the plug-in's tail data
    ok, why = tp.refuses(lambda: hc.build(out=REFUSED_IMG, t=tampered), 'OLD BYTES')
    check('refuses code over bytes that are not 0xFF', ok and not os.path.exists(REFUSED_IMG), why)

    if wrong == 'stock':
        print('     --wrong stock: the unpatched image stands in for the hello image')
        image, table = hc.STOCK, hc.PATCHES
    else:
        table = hc.table(hook=False) if wrong == 'nohook' else hc.PATCHES
        if wrong == 'nohook':
            print('     --wrong nohook: the code is put on the chip, the call is left alone')
        rep = hc.build(out=TEST_IMG, t=table)
        image = TEST_IMG
        check('image built', os.path.getsize(TEST_IMG) == stock_stat[0],
              '%d data bytes in %d chunks: %s' % (rep['data_bytes_changed'], len(rep['chunks']), ', '.join(
                  'block %d page %d chunk %d' % (c['block'], c['page_in_block'], c['chunk']) for c in rep['chunks'])))
    with open(hc.STOCK, 'rb') as fh:
        stock = fh.read()
    with open(image, 'rb') as fh:
        new = fh.read()
    ok, rep = pi.verify(stock, new, hc.patches(), full_ecc=True)       # always against the REAL patch
    check('verify: exactly the intended bytes changed', ok,
          '%d bytes differ (data %d, ECC %d, tag %d, pad %d) in %d chunks%s' % (
              rep.get('bytes_differ', -1), rep['by_field']['data'], rep['by_field']['ecc'],
              rep['by_field']['tag'], rep['by_field']['pad'], len(rep['chunks']),
              ('; ' + rep['problems'][0][:90]) if rep['problems'] else ''))
    fe = rep.get('full_ecc', {})
    check('whole new image passes gx8ecc.check',
          bool(fe) and not (fe['single_bit'] or fe['multi_bit'] or fe['uncorrectable']),
          '%s chunks: %s clean, %s single-bit, %s multi-bit, %s uncorrectable' % tuple(
              fe.get(k) for k in ('chunks', 'clean', 'single_bit', 'multi_bit', 'uncorrectable')))
    check('stock image untouched (size, time)',
          (os.path.getsize(hc.STOCK), os.path.getmtime(hc.STOCK)) == stock_stat)
    return image, pi.Layout(stock)


# ---------------------------------------------------------------- one boot
def boot(image):
    """Boot `image` on Machine(tlb='cpu') with the bench rig to the first finished frame."""
    orig = gx8smp.Machine.__init__
    gx8smp.Machine.__init__ = lambda self, *a, **k: orig(self, *a, **dict(k, nand=image, tlb='cpu'))
    try:
        rig = bench.Rig()
    finally:
        gx8smp.Machine.__init__ = orig
    m = rig.m
    ecc = tp.strict_ecc(m.nand)
    seen = {}

    def all_loaded(uc, addr, size, _):
        if 'r0' in seen:
            return
        seen['r0'], seen['turn'] = uc.reg_read(UC_ARM_REG_R0), m.turn
        seen['xip'] = {fn: bytes(m.ram[base:base + len(tp.xip_part(open(os.path.join(gx8smp.DEC, fn), 'rb').read(), base))])
                       for fn, base in PLUGINS}
        seen['blob'] = bytes(m.ram[hc.BLOB:hc.BLOB + BLOB_LEN])
    for c in m.cores:
        c.uc.hook_add(UC_HOOK_CODE, all_loaded, begin=tp.ALL_LOADED, end=tp.ALL_LOADED)
    stop = m.run(LIMIT, until=lambda mm: rig.until(mm) or rig.vg.frame >= 2)   # two finished frames
    ctl = m.nand.ctl
    out = {
        'tlb': m.tlb_mode, 'stop': stop, 'turn': m.turn, 'frame_at': m.vd_from, 'loaded': seen, 'ecc': ecc,
        'erases': list(ctl.erases), 'unexpected': list(ctl.unexpected), 'underflow': ctl.underflow,
        'l2p': struct.unpack('<917H', bytes(m.ram[tm.L2P:tm.L2P + 2 * 917])),
        'mounted': bool(m.ram[tm.STATE][0] & 0x40), 'settings': m.ram[0x1C7BB74] == b'\x01',
        'magic': [bytes(m.ram[b:b + 4]) == b'LOAD' for _, b in PLUGINS],
        'blob_end': bytes(m.ram[hc.BLOB:hc.BLOB + BLOB_LEN]),
        'hook_end': bytes(m.ram[hc.HOOK:hc.HOOK + 4]),
        'dead': [(c.n, c.state, c.why) for c in m.cores if c.state in ('dead', 'parked')],
        'calls': [r for r in rig.vg.calls if r['frame'] == 0],
        'calls1': [r for r in rig.vg.calls if r['frame'] == 1],
        'frames': rig.vg.frame,
    }
    del rig, m
    gc.collect()
    return out


# ---------------------------------------------------------------- T2
def t2_one(label, b, lay, patched):
    check('%s: machine ran with tlb=\'cpu\'' % label, b['tlb'] == 'cpu', str(b['tlb']))
    check('%s: two frames finished' % label, b['frame_at'] is not None and b['frames'] >= 2,
          '%s; %d frames' % (b['stop'], b['frames']))
    check('%s: no erase, no unknown command, no underflow' % label,
          not b['erases'] and not b['unexpected'] and not b['underflow'],
          'erases %s unknown %s underflow %d' % (b['erases'][:4], b['unexpected'][:4], b['underflow']))
    e = b['ecc']
    check('%s: no ECC error in any chunk read' % label, not e['bad'] and not e['corrected'],
          '%d chunks checked, %d bad %s, %d corrected' % (e['chunks'], len(e['bad']), e['bad'][:3], len(e['corrected'])))
    want = tuple(lay.l2p.get(lb, 0xFFFF) for lb in range(917))
    n = sum(1 for x, y in zip(b['l2p'], want) if x != y)
    check('%s: storage mounted, block map = patch_image\'s' % label, b['mounted'] and b['settings'] and n == 0,
          'mounted %s, settings loaded %s, %d of 917 entries differ' % (b['mounted'], b['settings'], n))
    ld = b['loaded']
    check('%s: flag 0x42 completed, five plug-ins loaded' % label, ld.get('r0') == 0 and all(b['magic']),
          'set_flg result %s at turn %s, LOAD magic %s' % (ld.get('r0'), ld.get('turn'), b['magic']))
    exp_diff = {}
    if patched:
        a, old, new = hc.PATCHES[1]
        exp_diff = {a + i: y for i, (x, y) in enumerate(zip(bytes.fromhex(old), bytes.fromhex(new))) if x != y}
    got_diff, others = {}, []
    for fn, base in PLUGINS:
        ref = tp.xip_part(open(os.path.join(gx8smp.DEC, fn), 'rb').read(), base)
        ram = ld.get('xip', {}).get(fn)
        if ram is None:
            others.append('%s not seen' % fn)
            continue
        d = np.nonzero(np.frombuffer(ram, np.uint8) != np.frombuffer(ref, np.uint8))[0]
        for o in d.tolist():
            got_diff[base + o] = ram[o]
    check('%s: plug-ins in RAM = decrypted/%s' % (label, ' + exactly the hook' if patched else ''),
          got_diff == exp_diff and not others,
          '%d bytes differ from decrypted/ (expected %d) %s' % (len(got_diff), len(exp_diff), ' '.join(others)))
    blob = bytes.fromhex(hc.BLOB_HEX) if patched else b'\xff' * BLOB_LEN
    check('%s: RAM at %#x = %s, when loaded and at the end' % (label, hc.BLOB, 'our code' if patched else '0xFF'),
          ld.get('blob') == blob and b['blob_end'] == blob,
          'loaded: %s..., end: %s...' % ((ld.get('blob') or b'').hex()[:16], b['blob_end'].hex()[:16]))
    hook = bytes.fromhex(hc.PATCHES[1][2 if patched else 1])
    check('%s: RAM at the hook = %s' % (label, '`bl hello`' if patched else '`bl eglSwapBuffers`'),
          b['hook_end'] == hook, b['hook_end'].hex())
    check('%s: no core stopped' % label, not b['dead'], str(b['dead']))


# ---------------------------------------------------------------- T3
def strip(r):
    return {k: v for k, v in r.items() if k not in ('turn', 'i')}


def t3(stock, new, wrong):
    print('T3  the first painted frame')
    a, b = stock['calls'], new['calls']
    shapes = sum(1 for r in a if r['name'] == 'vgDrawPath')
    check('stock frame is the shooting screen', shapes >= 30 and a and a[-1]['name'] == 'eglSwapBuffers',
          '%d calls, %d shapes' % (len(a), shapes))
    check('stock: no drawing call comes from our code\'s address', not [r for r in a if in_blob(r['lr'])])
    check('hello frame has exactly two more calls', len(b) == len(a) + 2, '%d / %d' % (len(a), len(b)))
    ours = [r for r in b if in_blob(r['lr'])]
    names = [r['name'] for r in ours]
    check('three calls come from inside our code', names == ['vgSetfv', 'vgClear', 'eglSwapBuffers'],
          '%s' % [(r['name'], hex(r['lr'])) for r in ours])
    setfv = ours[0] if len(ours) == 3 else {}
    clear = ours[1] if len(ours) == 3 else {}
    swap = ours[2] if len(ours) == 3 else {}
    check('vgSetfv(VG_CLEAR_COLOR, 4, magenta)', setfv.get('args', [0, 0])[:2] == [hc.VG_CLEAR_COLOR, 4]
          and setfv.get('values') == list(hc.COLOR), 'args %s values %s' % (
              [hex(v) for v in setfv.get('args', [])[:2]], setfv.get('values')))
    check('vgClear(300, 488, 120, 80)', tuple(clear.get('args', [])[:4]) == hc.RECT, str(clear.get('args')))
    check('the three are the last records of the frame, in that order',
          len(ours) == 3 and [r['i'] for r in ours] == [b[-3]['i'], b[-2]['i'], b[-1]['i']],
          'records %s of %d' % ([r.get('i') for r in ours], len(b)))
    check('eglSwapBuffers gets the stock arguments', bool(swap) and a and swap['args'][:2] == a[-1]['args'][:2],
          'stock %s (from %#x), hello %s (from %#x)' % (
              [hex(v) for v in a[-1]['args'][:2]], a[-1]['lr'], [hex(v) for v in swap.get('args', [])[:2]],
              swap.get('lr', 0)))
    rest = [r for r in b if not in_blob(r['lr'])]
    differ = [x['i'] for x, y in zip(a[:-1], rest) if not tp.same(strip(x), strip(y))]
    check('every other record = the stock record', len(rest) == len(a) - 1 and not differ,
          '%d records compared, differ: %s' % (min(len(rest), len(a) - 1), differ[:5] or 'none'))
    # the second frame: the firmware went on after our code returned, and came through it again
    a1, b1 = stock['calls1'], new['calls1']
    ours1 = [r for r in b1 if in_blob(r['lr'])]
    rest1 = [r for r in b1 if not in_blob(r['lr'])]
    # vgGetError takes no arguments: what the log calls its 'args' is whatever the registers
    # held. In the hello boot two of them (r1, r2) are higher by a fixed amount in the second
    # frame - they look like the engine's own counters, moved on by our two calls [INF].
    noargs = lambda r: {k: v for k, v in strip(r).items() if not (r['name'] == 'vgGetError' and k == 'args')}  # noqa: E731
    differ1 = [x['i'] for x, y in zip(a1[:-1], rest1) if not tp.same(noargs(x), noargs(y))]
    left = [x['i'] for x, y in zip(a1[:-1], rest1) if not tp.same(strip(x), strip(y))]
    check('second frame: stock records + the same three calls from our code',
          len(a1) > 100 and a1[-1]['name'] == 'eglSwapBuffers' and len(rest1) == len(a1) - 1 and not differ1
          and [r['name'] for r in ours1] == ['vgSetfv', 'vgClear', 'eglSwapBuffers']
          and [r['i'] for r in ours1] == [r['i'] for r in b1[-3:]]
          and tuple(ours1[1]['args'][:4]) == hc.RECT and ours1[2]['args'][:2] == a1[-1]['args'][:2],
          'stock %d calls, hello %d; from our code: %s; other records that differ: %s '
          '(not counted: leftover registers at %d vgGetError calls)' % (
              len(a1), len(b1), [r['name'] for r in ours1], differ1[:5] or 'none', len(left) - len(differ1)))
    # pictures
    ra, rb = vgrender.render(a), vgrender.render(b)
    os.makedirs(OUT_DIR, exist_ok=True)
    names = ('frame_stock.png', 'frame_wrong_%s.png' % wrong if wrong else 'frame_hello.png')
    ra.save(os.path.join(OUT_DIR, names[0]), crop=(0, 0, 720, 480), bg=(48, 48, 48))
    rb.save(os.path.join(OUT_DIR, names[1]), crop=(0, 0, 720, 480), bg=(48, 48, 48))
    ia, ib = ra.img.astype(np.float64), rb.img.astype(np.float64)
    x, y, w, h = hc.RECT
    top = SURFACE_H - y - h                               # the painter's picture has y down
    box = np.zeros(ia.shape[:2], bool)
    box[top:top + h, x:x + w] = True
    diff = np.any(ia != ib, axis=2)
    n_in, n_out = int((diff & box).sum()), int((diff & ~box).sum())
    inside = ib[top:top + h, x:x + w].reshape(-1, 4)
    magenta = bool(np.all(inside == np.array(hc.COLOR)))
    check('picture: the rectangle is magenta, nothing else changed',
          magenta and n_out == 0 and n_in > 0.9 * w * h,
          '%d of %d pixels in the rectangle changed, %d outside; all magenta inside: %s' % (n_in, w * h, n_out, magenta))
    check('painter skipped the same things', ra.skipped == rb.skipped,
          'skipped %d / %d' % (sum(ra.skipped.values()), sum(rb.skipped.values())))
    print('     pictures: %s' % ', '.join(os.path.join(OUT_DIR, f) for f in names))


def main():
    wrong = sys.argv[sys.argv.index('--wrong') + 1] if '--wrong' in sys.argv else None
    if wrong not in (None, 'stock', 'nohook'):
        print('--wrong takes stock or nohook')
        return 2
    if not os.path.exists(gx8boot.DEFAULT_NAND):
        print('SKIP: no NAND image at %s' % gx8boot.DEFAULT_NAND)
        return 2
    image, lay = t1(wrong)
    stock = boot(hc.STOCK)
    new = boot(image)
    print('T2  boot through the firmware\'s own mount and loader')
    t2_one('stock', stock, lay, False)
    t2_one('hello', new, lay, True)
    t3(stock, new, wrong)
    if os.path.exists(TEST_IMG):              # 138 MB; the kept build is build.py's own
        os.remove(TEST_IMG)
    print('RESULT: %s' % ('PASS' if not BAD else 'FAIL (%d): %s' % (len(BAD), '; '.join(BAD))))
    if wrong:
        print('(this was a --wrong %s run: FAIL is the expected result)' % wrong)
    return 1 if BAD else 0


if __name__ == '__main__':
    sys.exit(main())
