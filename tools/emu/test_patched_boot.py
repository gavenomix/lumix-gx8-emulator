"""Test: the first patched chip image (dev/first_patch) through the whole chain, all [EMU].

  patch -> patched image -> the firmware's own storage mount and plug-in loader -> RAM ->
  the first painted frame, each step compared with the unpatched image.

T1  the builder refuses: wrong old bytes (and writes nothing), a place outside the plug-in
    slots, the postboot5 slot, a LOAD header, an output that exists. The slot table in
    patch_image equals the loader's own table in program.bin. Then the image is built and
    patch_image.verify shows from the two files that exactly the intended bytes changed.
T2  the patched image boots: the mount erases nothing, no unknown command, the firmware's
    block map in RAM equals the map patch_image worked out, no chunk the firmware reads
    fails the ECC check (see STRICT ECC), event flag 0x42 is completed by task 146 (all five
    plug-ins loaded), each plug-in's run-in-place part in RAM equals decrypted/ except for
    exactly the patched bytes, RAM at the patch addresses holds the new bytes - and the same
    boot of the stock image holds the old ones.
T3  the first finished frame: the two drawing-call logs are equal record by record except
    ONE record, the vgSetParameterfv(paint, VG_PAINT_COLOR_RAMP_STOPS, 135, 0xAC361C) call,
    whose 27 blue values are 0.0 instead of the stock values; our painter's two pictures
    differ only in pixels whose blue went down while red and green stayed.

STRICT ECC. The emulator's chip model (gx8boot.NandChip) hands every chunk over as stored and
never reports an error. For this test each chunk the firmware reads is first checked with
gx8ecc (as test_mount_dupes.Nand does): a single-bit error is corrected and counted, anything
worse is counted and reported to the firmware through the controller's error bit. The model
of that bit is ours, not the camera's.

Ways to see it fail (each was run once, 2026-11-20):
  --wrong stock   the unpatched image is given as "patched"        -> T2 and T3 fail
  --wrong ecc     one ECC byte of a patched chunk is inverted      -> verify and T2 fail
  --wrong addr    the patch is built at another address (the 40-px gradient table) while
                  the test expects dev/first_patch                 -> verify, T2 and T3 fail
What this does NOT show: anything about the camera. The ECC arithmetic is gx8ecc's (learned
from the chip and checked on all its chunks), not the controller's; the hardware models are
ours; the painter is ours. Nothing here is cleared for a write (CLAUDE.md Level 2).

Offline. Run:  C:\\Python314\\python -P tools/emu/test_patched_boot.py [--wrong stock|ecc|addr]
exit 0 = pass. About a minute and a half.
Writes only into dev/first_patch/out/ (git-ignored, PRIVATE: derived from the body's image):
its own image copy (deleted at the end) and the two pictures frame_stock.png / frame_patched.png.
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
import vgrender  # noqa: E402
import test_mount_dupes as tm  # noqa: E402
import numpy as np  # noqa: E402
from unicorn import UC_HOOK_CODE  # noqa: E402
from unicorn.arm_const import UC_ARM_REG_R0  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
sys.path.insert(0, os.path.join(ROOT, 'tools', 'nand'))
import gx8ecc  # noqa: E402
import patch_image as pi  # noqa: E402

_spec = importlib.util.spec_from_file_location('first_patch_build',
                                               os.path.join(ROOT, 'dev', 'first_patch', 'build.py'))
fp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fp)

OUT_DIR = fp.OUT_DIR
TEST_IMG = os.path.join(OUT_DIR, 'test_patched_boot.bin')       # rebuilt by every run
WRONG_IMG = os.path.join(OUT_DIR, 'test_patched_boot_wrong.bin')
REFUSED_IMG = os.path.join(OUT_DIR, 'test_refused.bin')         # must never appear
ALL_LOADED = 0x151C00       # task 146, just behind its last set_flg(0x42, all): r0 = result
LIMIT = 4000
PLUGINS = gx8smp.IMAGE[1:]
STOPS_PARAM = 0x1A03        # VG_PAINT_COLOR_RAMP_STOPS
BAD = []


def check(name, ok, detail=''):
    print('%-4s %-52s %s' % ('ok' if ok else 'FAIL', name, detail), flush=True)
    if not ok:
        BAD.append(name)
    return ok


def refuses(fn, word):
    try:
        fn()
    except pi.PatchError as e:
        return word in str(e), str(e)[:70]
    return False, 'was NOT refused'


def xip_part(data, base):
    """The part of a plug-in that stays where the loader read it (test_smp_boot.py)."""
    tail = int.from_bytes(data[0x14:0x18], 'little')
    return data[:tail - base] if base < tail <= base + len(data) else data


# ---------------------------------------------------------------- T1
def t1(wrong):
    print('T1  builder and image')
    stock_stat = (os.path.getsize(fp.STOCK), os.path.getmtime(fp.STOCK))
    check('builder reads the emulator\'s default image', os.path.normcase(fp.STOCK) ==
          os.path.normcase(gx8boot.DEFAULT_NAND), os.path.relpath(fp.STOCK, ROOT))
    with open(os.path.join(gx8smp.DEC, 'program.bin'), 'rb') as fh:
        bad = pi.check_slot_table(fh.read())
    check('slot table = the loader\'s table at 0x63d3f8', not bad, '; '.join(bad))
    for f in (TEST_IMG, WRONG_IMG, REFUSED_IMG):
        if os.path.exists(f):
            os.remove(f)                      # this test's own earlier files only
    a, old, new = fp.PATCHES[0]
    tampered = [(a, '%02x' % (int(old[:2], 16) ^ 1) + old[2:], new)] + fp.PATCHES[1:]
    ok, why = refuses(lambda: fp.build(out=REFUSED_IMG, table=tampered), 'OLD BYTES')
    check('refuses wrong old bytes', ok and not os.path.exists(REFUSED_IMG), why)
    ok, why = refuses(lambda: pi.Patch('window:0xC00000', '00', '01'), 'outside the plug-in slots')
    check('refuses the settings area (window 0xC00000)', ok, why)
    ok, why = refuses(lambda: pi.Patch('ram:0x7523cc', '00', '01'), 'not inside a plug-in slot')
    check('refuses an address in program', ok, why)
    ok, why = refuses(lambda: pi.check_patches([pi.Patch('postboot5+0x1000', '00', '01')]), 'postboot5 slot')
    check('refuses the postboot5 slot', ok, why)
    ok, why = refuses(lambda: pi.check_patches([pi.Patch('postboot1+0x10', '00', '01')]), 'LOAD header')
    check('refuses a LOAD header', ok, why)
    ok, why = refuses(lambda: fp.build(out=fp.STOCK), 'never')
    check('refuses to write over the input', ok, why)
    ok, why = refuses(lambda: fp.build(out=os.path.join(gx8smp.DEC, 'x.bin')), 'reference data')
    check('refuses an output in decrypted/', ok and not os.path.exists(os.path.join(gx8smp.DEC, 'x.bin')), why)

    if wrong == 'stock':
        image = fp.STOCK
        print('     --wrong stock: the unpatched image stands in for the patched one')
    else:
        table = [(0x00AC3854, 'f7e4613f', '00000000')] if wrong == 'addr' else None
        rep = fp.build(out=TEST_IMG, table=table)
        image = TEST_IMG
        check('image built', os.path.getsize(TEST_IMG) == stock_stat[0],
              '%d data bytes in %d chunks: %s' % (rep['data_bytes_changed'], len(rep['chunks']), ', '.join(
                  'block %d page %d chunk %d' % (c['block'], c['page_in_block'], c['chunk']) for c in rep['chunks'])))
        if wrong == 'ecc':
            with open(TEST_IMG, 'rb') as fh:
                raw = bytearray(fh.read())
            off = rep['chunks'][0]['ecc_file'] + 5
            raw[off] ^= 0xFF
            with open(WRONG_IMG, 'xb') as fh:
                fh.write(raw)
            image = WRONG_IMG
            print('     --wrong ecc: ECC byte at file %#x inverted (page %d chunk %d)' % (
                off, rep['chunks'][0]['page'], rep['chunks'][0]['chunk']))
    with open(fp.STOCK, 'rb') as fh:
        stock = fh.read()
    with open(image, 'rb') as fh:
        new = fh.read()
    ok, rep = pi.verify(stock, new, fp.patches(), full_ecc=True)
    check('verify: exactly the intended bytes changed', ok,
          '%d bytes differ (data %d, ECC %d, tag %d, pad %d) in %d chunks%s' % (
              rep.get('bytes_differ', -1), rep['by_field']['data'], rep['by_field']['ecc'],
              rep['by_field']['tag'], rep['by_field']['pad'], len(rep['chunks']),
              ('; ' + rep['problems'][0][:90]) if rep['problems'] else ''))
    fe = rep.get('full_ecc', {})
    check('whole new image passes gx8ecc.check',
          bool(fe) and not (fe['single_bit'] or fe['multi_bit'] or fe['uncorrectable']),
          '%s chunks: %s clean, %s erased, %s single-bit, %s multi-bit, %s uncorrectable' % tuple(
              fe.get(k) for k in ('chunks', 'clean', 'erased', 'single_bit', 'multi_bit', 'uncorrectable')))
    lay = pi.Layout(stock)
    check('stock image untouched (size, time)',
          (os.path.getsize(fp.STOCK), os.path.getmtime(fp.STOCK)) == stock_stat)
    return image, lay


# ---------------------------------------------------------------- one boot
def strict_ecc(chip):
    """Check every chunk the firmware reads with gx8ecc before it is handed over."""
    store, code = chip.nand, tm.CODE
    st = {'chunks': 0, 'erased_chunks': 0, 'corrected': [], 'bad': []}
    seen = {}

    def chunk(page, c, erased_is_error):
        raw = store.pages.get(page)
        if raw is None:
            return b'\xff' * 520, erased_is_error
        r = seen.get((page, c))
        if r is None:
            o, kind = tm.STARTS[c], 0 if c == 0 else 1
            ml, eo = gx8ecc.KINDS[kind]
            msg, ecc, err = bytearray(raw[o:o + ml]), raw[o + eo:o + eo + 13], False
            st['chunks'] += 1
            if gx8ecc.erased(msg, ecc):
                st['erased_chunks'] += 1          # as gx8boot does: as stored, no error
            else:
                syn = code.ecc(kind, bytes(msg)) ^ int.from_bytes(ecc, 'little')
                hit = code.single(kind, syn) if syn else None
                if syn and hit is None:
                    err = True
                    st['bad'].append((page, c))
                elif syn:
                    st['corrected'].append((page, c))
                    if hit[0] == 'msg':
                        msg[hit[1]] ^= 1 << hit[2]
            r = seen[(page, c)] = (bytes(msg) if c == 0 else bytes(msg) + b'\xff' * 8, err)
        return r
    store.chunk = chunk
    return st


def boot(image):
    """Boot `image` with the bench rig to the first finished frame. -> dict of what was seen."""
    orig = gx8smp.Machine.__init__
    gx8smp.Machine.__init__ = lambda self, *a, **k: orig(self, *a, **dict(k, nand=image))
    try:
        rig = bench.Rig()
    finally:
        gx8smp.Machine.__init__ = orig
    m = rig.m
    ecc = strict_ecc(m.nand)
    seen = {}

    def all_loaded(uc, addr, size, _):
        if 'r0' in seen:
            return
        seen['r0'], seen['turn'] = uc.reg_read(UC_ARM_REG_R0), m.turn
        seen['pages'] = len(m.nand.page_reads)
        seen['xip'] = {fn: bytes(m.ram[base:base + len(xip_part(open(os.path.join(gx8smp.DEC, fn), 'rb').read(), base))])
                       for fn, base in PLUGINS}
    for c in m.cores:
        c.uc.hook_add(UC_HOOK_CODE, all_loaded, begin=ALL_LOADED, end=ALL_LOADED)
    stop = m.run(LIMIT, until=lambda mm: rig.until(mm) or mm.vd_from is not None)
    ctl = m.nand.ctl
    out = {
        'stop': stop, 'turn': m.turn, 'frame_at': m.vd_from, 'loaded': seen, 'ecc': ecc,
        'erases': list(ctl.erases), 'unexpected': list(ctl.unexpected), 'underflow': ctl.underflow,
        'page_reads': len(m.nand.page_reads),
        'l2p': struct.unpack('<917H', bytes(m.ram[tm.L2P:tm.L2P + 2 * 917])),
        'mounted': bool(m.ram[tm.STATE][0] & 0x40), 'settings': m.ram[0x1C7BB74] == b'\x01',
        'magic': [bytes(m.ram[b:b + 4]) == b'LOAD' for _, b in PLUGINS],
        'ram': [bytes(m.ram[a:a + len(old) // 2]) for a, old, _ in fp.PATCHES],
        'dead': [(c.n, c.state, c.why) for c in m.cores if c.state in ('dead', 'parked')],
        'calls': [r for r in rig.vg.calls if r['frame'] == 0],
    }
    del rig, m
    gc.collect()
    return out


# ---------------------------------------------------------------- T2
def t2_one(label, b, lay, patched):
    check('%s: first frame reached' % label, b['frame_at'] is not None, '%s' % b['stop'])
    check('%s: no erase, no unknown command, no underflow' % label,
          not b['erases'] and not b['unexpected'] and not b['underflow'],
          'erases %s unknown %s underflow %d' % (b['erases'][:4], b['unexpected'][:4], b['underflow']))
    e = b['ecc']
    check('%s: no ECC error in any chunk read' % label, not e['bad'] and not e['corrected'],
          '%d chunks checked, %d bad %s, %d corrected, %d erased inside written pages' % (
              e['chunks'], len(e['bad']), e['bad'][:3], len(e['corrected']), e['erased_chunks']))
    want = tuple(lay.l2p.get(lb, 0xFFFF) for lb in range(917))
    n = sum(1 for x, y in zip(b['l2p'], want) if x != y)
    check('%s: storage mounted, block map = patch_image\'s' % label, b['mounted'] and b['settings'] and n == 0,
          'mounted %s, settings loaded %s, %d of 917 entries differ' % (b['mounted'], b['settings'], n))
    ld = b['loaded']
    check('%s: flag 0x42 completed, five plug-ins loaded' % label, ld.get('r0') == 0 and all(b['magic']),
          'set_flg result %s at turn %s, LOAD magic %s' % (ld.get('r0'), ld.get('turn'), b['magic']))
    exp_diff = {}
    if patched:
        for a, old, new in fp.PATCHES:
            for i, (x, y) in enumerate(zip(bytes.fromhex(old), bytes.fromhex(new))):
                if x != y:
                    exp_diff[a + i] = y
    got_diff, others = {}, []
    for fn, base in PLUGINS:
        ref = xip_part(open(os.path.join(gx8smp.DEC, fn), 'rb').read(), base)
        ram = ld.get('xip', {}).get(fn)
        if ram is None:
            others.append('%s not seen' % fn)
            continue
        d = np.nonzero(np.frombuffer(ram, np.uint8) != np.frombuffer(ref, np.uint8))[0]
        for o in d.tolist():
            got_diff[base + o] = ram[o]
    check('%s: plug-ins in RAM = decrypted/%s' % (label, ' + exactly the patch' if patched else ''),
          got_diff == exp_diff and not others,
          '%d bytes differ from decrypted/ (expected %d) %s' % (len(got_diff), len(exp_diff), ' '.join(others)))
    check('%s: no core stopped' % label, not b['dead'], str(b['dead']))


def t2(stock, new, lay):
    print('T2  boot through the firmware\'s own mount and loader')
    t2_one('stock  ', stock, lay, False)
    t2_one('patched', new, lay, True)
    olds = [bytes.fromhex(o) for _, o, _ in fp.PATCHES]
    news = [bytes.fromhex(n) for _, _, n in fp.PATCHES]
    check('stock  : RAM at the %d patch addresses = old bytes' % len(olds), stock['ram'] == olds,
          '%d of %d' % (sum(x == y for x, y in zip(stock['ram'], olds)), len(olds)))
    check('patched: RAM at the %d patch addresses = new bytes' % len(news), new['ram'] == news,
          '%d of %d (first: %#x holds %s)' % (sum(x == y for x, y in zip(new['ram'], news)), len(news),
                                              fp.PATCHES[0][0], new['ram'][0].hex()))
    check('same NAND pages read in both boots', stock['page_reads'] == new['page_reads'],
          '%d / %d distinct pages' % (stock['page_reads'], new['page_reads']))


# ---------------------------------------------------------------- T3
def same(x, y):
    if isinstance(x, float) and isinstance(y, float):
        return x == y or (x != x and y != y)
    if isinstance(x, (list, tuple)) and isinstance(y, (list, tuple)):
        return len(x) == len(y) and all(same(p, q) for p, q in zip(x, y))
    if isinstance(x, dict) and isinstance(y, dict):
        return x.keys() == y.keys() and all(same(x[k], y[k]) for k in x)
    return x == y


def t3(stock, new, wrong):
    print('T3  the first painted frame')
    a, b = stock['calls'], new['calls']
    shapes = sum(1 for r in a if r['name'] == 'vgDrawPath')
    check('stock frame is the shooting screen', shapes >= 30 and a and a[-1]['name'] == 'eglSwapBuffers',
          '%d calls, %d shapes' % (len(a), shapes))
    check('same number of drawing calls', len(a) == len(b), '%d / %d' % (len(a), len(b)))
    differ, turns = [], 0
    for x, y in zip(a, b):
        turns += x['turn'] != y['turn']
        keys = sorted((set(x) | set(y)) - {'turn'})
        d = [k for k in keys if not same(x.get(k), y.get(k))]
        if d:
            differ.append((x['i'], x['name'], d))
    with open(os.path.join(gx8smp.DEC, 'postboot1.bin'), 'rb') as fh:
        pb1 = fh.read()
    table = list(struct.unpack_from('<%df' % (5 * fp.STOPS), pb1, fp.TABLE - 0x920000))
    want = list(table)
    for k in range(fp.STOPS):
        want[5 * k + 3] = 0.0
    site = [r for r in a if r['name'] == 'vgSetParameterfv' and r['args'][1] == STOPS_PARAM
            and r['args'][3] == fp.TABLE]
    ok = len(site) == 1 and same(site[0]['values'], table)
    check('stock: one call hands the table to OpenVG', ok,
          '%d call(s) with (param 0x1A03, pointer %#x)%s' % (len(site), fp.TABLE, (
              ', record %d, caller %#x, %d floats' % (site[0]['i'], site[0]['lr'], len(site[0]['values']))) if site else ''))
    i = site[0]['i'] if site else -1
    check('logs differ in exactly that one record', [(d[0], d[2]) for d in differ] == [(i, ['values'])],
          'records that differ: %s' % ([(d[0], d[1], d[2]) for d in differ[:5]] or 'none'))
    got = b[i]['values'] if 0 <= i < len(b) and isinstance(b[i].get('values'), list) else []
    changed = [k for k in range(min(len(got), len(table))) if got[k] != table[k]]
    check('patched: 27 blue values are 0.0, the other 108 as stock', same(got, want),
          'changed float indices: %s' % (changed[:6] + ['...'] if len(changed) > 6 else changed))
    print('     turn numbers of the %d records: %s' % (len(a), 'equal' if not turns else '%d differ' % turns))
    # pictures
    ra, rb = vgrender.render(a), vgrender.render(b)
    os.makedirs(OUT_DIR, exist_ok=True)
    names = ('frame_stock.png', 'frame_wrong_%s.png' % wrong if wrong else 'frame_patched.png')
    ra.save(os.path.join(OUT_DIR, names[0]), crop=(0, 0, 720, 480), bg=(48, 48, 48))
    rb.save(os.path.join(OUT_DIR, names[1]), crop=(0, 0, 720, 480), bg=(48, 48, 48))
    ia, ib = ra.img.astype(np.float64), rb.img.astype(np.float64)
    diff = np.any(ia != ib, axis=2)
    n = int(diff.sum())
    rg_same = bool(np.all(ia[:, :, :2] == ib[:, :, :2])) and bool(np.all(ia[:, :, 3] == ib[:, :, 3]))
    blue_down = bool(np.all(ib[:, :, 2][diff] < ia[:, :, 2][diff])) if n else False
    ys, xs = np.nonzero(diff)
    box = '(x %d-%d, y %d-%d)' % (xs.min(), xs.max(), ys.min(), ys.max()) if n else ''
    check('pictures differ, and only by less blue', n >= 500 and rg_same and blue_down,
          '%d of %d pixels differ %s; red/green/alpha equal everywhere: %s; blue lower in all of them: %s' % (
              n, diff.size, box, rg_same, blue_down))
    check('painter skipped the same things', ra.skipped == rb.skipped and ra.painted == rb.painted,
          'painted %d / %d, skipped %d / %d' % (sum(ra.painted.values()), sum(rb.painted.values()),
                                                sum(ra.skipped.values()), sum(rb.skipped.values())))
    print('     pictures: %s' % ', '.join(os.path.join(OUT_DIR, f) for f in names))


def main():
    wrong = sys.argv[sys.argv.index('--wrong') + 1] if '--wrong' in sys.argv else None
    if wrong not in (None, 'stock', 'ecc', 'addr'):
        print('--wrong takes stock, ecc or addr')
        return 2
    if not os.path.exists(gx8boot.DEFAULT_NAND):
        print('SKIP: no NAND image at %s' % gx8boot.DEFAULT_NAND)
        return 2
    image, lay = t1(wrong)
    stock = boot(fp.STOCK)
    new = boot(image)
    t2(stock, new, lay)
    t3(stock, new, wrong)
    for f in (TEST_IMG, WRONG_IMG):           # 138 MB each; the kept build is build.py's own
        if os.path.exists(f):
            os.remove(f)
    print('RESULT: %s' % ('PASS' if not BAD else 'FAIL (%d): %s' % (len(BAD), '; '.join(BAD))))
    if wrong:
        print('(this was a --wrong %s run: FAIL is the expected result)' % wrong)
    return 1 if BAD else 0


if __name__ == '__main__':
    sys.exit(main())
