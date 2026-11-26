"""Test: run the stock storage-FTL mount FUN_00120136(1) on a synthetic NAND and record what it
does with duplicate logical blocks (the "patched copy in a free block" idea).

The firmware code runs unmodified (mount, FUN_0011fe0c chip ID, FUN_0011fc84 boot descriptor and
bad-block tables, FUN_0011fbe0 duplicate rule, FUN_0011f058/0011efea page status, FUN_0011f814
erase, FUN_0011f476). Only the two timer helpers are stubbed. Behind the registers at 0x60001000
sits a small NAND-controller model written from the driver's own register use
(notes/REVIEW_RESULT_mod_routes_mythos.md). The model is OUR reading of the hardware:

  bit8  = what status +0x42 bit 8 says for an ERASED chunk:  H1 -> set (error), H2 -> clear (OK)
  flag4 = what register +6 bit 4 says after a page read is issued:
          'data' -> 1 if the page holds any programmed byte, 'zero' -> always 0, 'one' -> always 1

Programmed chunks get real ECC from tools/nand/gx8ecc.py; a chunk is "bad" when its syndrome is
neither zero nor a single-bit error (random garbage is always bad).

Offline only: reads decrypted/*.bin and tools/nand/ecc_model.json. Nothing talks to a camera.
Run:  C:\\Python314\\python -P tools/emu/test_mount_dupes.py [--json OUT]
"""
import json
import os
import random
import struct
import sys

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'nand'))
from gx8emu import Emu  # noqa: E402
import gx8ecc  # noqa: E402

MOUNT = 0x120136
STATE = 0x1C79280            # FTL state block
L2P = 0x1E69724              # u16[8000], 0xFFFF = unmapped (0x1e6d5a4 - 16000)
FREEMAP = 0x1E6D5A4          # u16[0x200], bit set = free
NFC = 0x60001000
PPB = 64
PAGE = 0x840
STARTS = (0, 0x216, 0x424, 0x632)
FIRST_STORAGE, BBT_A, BBT_B = 0x53, 2, 3

CODE = gx8ecc.Code(json.load(open(gx8ecc.MODEL)))


# ---------------------------------------------------------------- synthetic NAND
class Nand:
    def __init__(self):
        self.pages = {}                       # page number -> bytes(0x840); missing = erased

    def program(self, page, data, tag):
        """A good page: 4 chunks with real ECC. data = 2048 bytes, tag = 8 bytes (chunk 0)."""
        raw = bytearray(b'\xff' * PAGE)
        for c in range(4):
            d = data[c * 512:(c + 1) * 512]
            o = STARTS[c]
            if c == 0:
                msg = d + tag
                raw[o:o + 520] = msg
                raw[o + 520:o + 533] = CODE.ecc(0, msg).to_bytes(13, 'little')
                raw[o + 533] = 0
            else:
                raw[o:o + 512] = d
                raw[o + 513:o + 526] = CODE.ecc(1, d).to_bytes(13, 'little')
        self.pages[page] = bytes(raw)

    def garbage(self, page, rnd, chunks=(0, 1, 2, 3)):
        """Overwrite the given chunks of a page with random bytes (data, tag and ECC)."""
        raw = bytearray(self.pages.get(page, b'\xff' * PAGE))
        for c in chunks:
            n = 0x216 if c == 0 else 0x20E
            raw[STARTS[c]:STARTS[c] + n] = bytes(rnd.randrange(256) for _ in range(n))
        self.pages[page] = bytes(raw)

    def erase(self, block):
        for p in range(block * PPB, (block + 1) * PPB):
            self.pages.pop(p, None)

    def blank(self, page):
        return page not in self.pages

    def chunk(self, page, c, erased_is_error):
        """-> (520 bytes as the controller hands them over, error flag)."""
        raw = self.pages.get(page)
        if raw is None:
            return b'\xff' * 520, erased_is_error
        o = STARTS[c]
        kind = 0 if c == 0 else 1
        ml, eo = gx8ecc.KINDS[kind]
        msg, ecc = bytearray(raw[o:o + ml]), raw[o + eo:o + eo + 13]
        if gx8ecc.erased(msg, ecc):
            return b'\xff' * 520, erased_is_error
        syn = CODE.ecc(kind, bytes(msg)) ^ int.from_bytes(ecc, 'little')
        err = False
        if syn:
            hit = CODE.single(kind, syn)
            if hit is None:
                err = True
            elif hit[0] == 'msg':
                msg[hit[1]] ^= 1 << hit[2]
        out = bytes(msg) if c == 0 else bytes(msg) + b'\xff' * 8
        return out, err


# ---------------------------------------------------------------- controller model
class Controller:
    """Register model for 0x60001000, 16-bit registers. Only what the mount path uses."""

    def __init__(self, nand, bit8, flag4):
        self.nand, self.erased_is_error, self.flag4 = nand, bit8 == 'H1', flag4
        self.r = {}
        self.fifo = []            # queued chunks: [halfwords list, pos, error]
        self.last_err = False     # status of the last chunk read to its end
        self.last_page = None     # last page a read was issued for
        self.cur = None           # (page, chunk) of the last queued chunk
        self.data8 = 0xE0
        self.erases = []
        self.unexpected = []
        self.underflow = 0

    def ce(self):
        v = self.r.get(0x0E, 0xFF00)
        for n in range(8):
            if not v & (0x100 << n):
                return n
        return None

    def row(self):
        return self.r.get(0x14, 0) | (self.r.get(0x16, 0) & 0xFF) << 16

    def queue(self, page, c):
        data, err = self.nand.chunk(page, c, self.erased_is_error)
        self.fifo.append([list(struct.unpack('<260H', data)), 0, err])
        self.cur = (page, c)

    def read(self, off):
        if off == 0x04:
            return 0                               # sequencer always finished
        if off == 0x06:
            if self.flag4 == 'one':
                return 0x10
            if self.flag4 == 'data' and self.last_page is not None:
                return 0 if self.nand.blank(self.last_page) else 0x10
            return 0
        if off == 0x08:
            return self.data8
        if off == 0x1C:
            if not self.fifo:
                self.underflow += 1
                return 0xFFFF
            e = self.fifo[0]
            v = e[0][e[1]]
            e[1] += 1
            if e[1] == 260:
                self.last_err = e[2]
                self.fifo.pop(0)
            return v
        if off == 0x22:
            return 0x000F                          # every "ready" bit set
        if off in (0x30, 0x40):
            return 0                               # never busy; control bits self-clear
        if off == 0x42:
            return 0x100 if self.last_err else 0
        if off == 0x6C:
            return 0x0002                          # page 0x880, sequencer base 0x30
        if off == 0x00:
            return self.r.get(0, 0) & ~1           # bit 0 clear = layout B
        return self.r.get(off, 0)

    def write(self, off, val):
        self.r[off] = val
        if off == 0x40 and val & 0x10:
            self.fifo = []                         # read FIFO reset
        if off != 0x04:
            return
        op = val & ~0x70
        if op in (0x001, 0x100, 0x102):            # controller init / idle / NAND reset
            return
        if op == 0x78E:                            # 00h + address + 30h, first chunk
            page = self.row()
            self.last_page = page
            # ADDED 2026-11-20: the column register (+0x12) says where in the page the read
            # starts. The mount path always starts at 0, but a read that begins in the middle
            # of a page does not: FUN_0030ee86 reading the language table from sector 2 of a
            # page writes +0x12 = 0x424 (= STARTS[2]) and +0x02 = 0x200 [EMU trace]. Handing
            # out chunk 0 there gave the firmware the wrong 512 bytes: text ids 0-0xBF came
            # out as rows of squares on the menu screens.
            col = self.r.get(0x12, 0)
            if col in STARTS:
                self.queue(page, STARTS.index(col))
            else:
                self.unexpected.append(('column', col))
                self.queue(page, 0)
        elif op == 0x700:                          # next chunk of the same page
            page, c = self.cur
            self.queue(page, c + 1)
        elif op == 0x182:                          # command pair with address
            if self.r.get(0x10) == 0x60 and self.r.get(0x18) == 0xD0:
                blk = self.row() // PPB
                self.erases.append(blk)
                self.nand.erase(blk)
            else:
                self.unexpected.append(('pair', self.r.get(0x10), self.r.get(0x18)))
        elif op == 0x8002:                         # status read: ready, not failed
            self.data8 = 0xE0
        elif op == 0x8006:                         # read ID
            self.data8 = 0xA198 if self.ce() == 0 else 0x0000
        else:
            self.unexpected.append(('op', val))


# ---------------------------------------------------------------- image builder
STOCK = {lb: 100 + lb for lb in range(6)}    # logical 0..5 at blocks 100..105
TARGET = 3                                   # logical block that gets a second copy
ORIG = STOCK[TARGET]                         # 103
LOWER, HIGHER = 90, 200                      # where the patched copy goes


def tag_for(logical):
    # byte 0 marker unknown (0xFF used), bytes 2-3 logical big-endian, byte 7 = 0xFF "good".
    # Assumption: every page of a block carries the same tag (mount reads page 0, and the
    # last page only on the "page 0 bad but flag4 set" path).
    return bytes([0xFF, 0xFF, logical >> 8, logical & 0xFF, 0xFF, 0xFF, 0xFF, 0xFF])


def write_block(nand, block, logical, fill, pages=range(PPB)):
    for i in pages:
        data = bytes([(fill + i + c) & 0xFF for c in range(4) for _ in range(512)])
        nand.program(block * PPB + i, data, tag_for(logical))


def base_image():
    nand = Nand()
    ff = b'\xff' * 2048
    # boot descriptor: last page of block 0, tag C9, first storage block, table blocks
    nand.program(PPB - 1, ff, bytes([0xC9, 0xFF, FIRST_STORAGE, 0, 0, BBT_A, BBT_B, 0xFF]))
    # bad-block tables: empty list, same sequence number, each names the other copy
    nand.program(BBT_A * PPB, ff, bytes([0xBB, 0xFF, BBT_B, 0, 1, 0xFF, 0xFF, 0xFF]))
    nand.program(BBT_B * PPB, ff, bytes([0xBB, 0xFF, BBT_A, 0, 1, 0xFF, 0xFF, 0xFF]))
    for lb, blk in STOCK.items():
        write_block(nand, blk, lb, 0x10 * lb)
    return nand


def scenario(name, where):
    """-> (nand, patched block or None, True if the patched copy is fully good)."""
    nand = base_image()
    if name == 'stock':
        return nand, None, False
    p = LOWER if where == 'lower' else HIGHER
    rnd = random.Random(7)
    first, last = p * PPB, p * PPB + PPB - 1
    good = False
    if name == 'complete':
        write_block(nand, p, TARGET, 0xA0)
        good = True
    elif name == 'page0_blank':            # pages 1..63 written, page 0 never written
        write_block(nand, p, TARGET, 0xA0, range(1, PPB))
    elif name == 'last_blank':             # pages 0..31 written, rest blank
        write_block(nand, p, TARGET, 0xA0, range(0, 32))
    elif name == 'last_c123_bad':          # last page: chunk 0 good, chunks 1-3 garbage
        write_block(nand, p, TARGET, 0xA0)
        nand.garbage(last, rnd, (1, 2, 3))
    elif name == 'middle_bad':             # page 30 garbage, first and last page good
        write_block(nand, p, TARGET, 0xA0)
        nand.garbage(first + 30, rnd)
    elif name == 'last_c0_bad':            # extra: last page torn in chunk 0
        write_block(nand, p, TARGET, 0xA0)
        nand.garbage(last, rnd, (0,))
    elif name == 'last_c0_blank':          # extra: last page has chunks 1-3, chunk 0 unwritten
        write_block(nand, p, TARGET, 0xA0)
        raw = bytearray(nand.pages[last])
        raw[0:0x216] = b'\xff' * 0x216
        nand.pages[last] = bytes(raw)
    elif name == 'page0_bad':              # extra: page 0 garbage, rest good
        write_block(nand, p, TARGET, 0xA0)
        nand.garbage(first, rnd)
    else:
        raise ValueError(name)
    return nand, p, good


# ---------------------------------------------------------------- one run
def run(name, where, bit8, flag4):
    nand, p, patched_good = scenario(name, where)
    ctl = Controller(nand, bit8, flag4)
    emu = Emu()
    emu.uc.mmio_map(NFC, 0x1000,
                    lambda uc, off, size, ud: ctl.read(off), None,
                    lambda uc, off, size, val, ud: ctl.write(off, val), None)
    emu.stubs[0x2459DC] = lambda e: 0          # timer start
    emu.stubs[0x2459E4] = lambda e: 0          # timer expired? never
    emu.allow = [(0x1C79000, 0x1C79400), (0x1E68000, 0x1E6E000), (NFC, NFC + 0x1000)]
    emu.call(MOUNT, (1,))
    st = emu.read(STATE, 0x80)
    entry = struct.unpack('<H', emu.read(L2P + 2 * TARGET, 2))[0]

    def free_bit(blk):
        w = struct.unpack('<H', emu.read(FREEMAP + 2 * (blk >> 4), 2))[0]
        return (w >> (blk & 15)) & 1

    others_ok = all(struct.unpack('<H', emu.read(L2P + 2 * lb, 2))[0] == blk
                    for lb, blk in STOCK.items() if lb != TARGET)
    if entry == ORIG:
        live = 'original'
    elif p is not None and entry == p:
        live = 'patched (good)' if patched_good else 'patched (BROKEN)'
    else:
        live = 'nothing' if entry == 0xFFFF else 'block %d' % entry
    return {
        'scenario': name, 'where': where, 'bit8': bit8, 'flag4': flag4,
        'l2p_target': entry, 'live': live, 'patched_block': p,
        'free_orig': free_bit(ORIG), 'free_patched': None if p is None else free_bit(p),
        'erased': ctl.erases, 'mounted': bool(st[0] & 0x40), 'err_code': st[0x0A],
        'others_ok': others_ok,
        'chip': {'blocks': struct.unpack_from('<H', st, 0x20)[0],
                 'first_storage': struct.unpack_from('<H', st, 0x26)[0],
                 'logical_blocks': struct.unpack_from('<H', st, 0x22)[0]},
        'stray_writes': len(emu.writes), 'unexpected_ops': ctl.unexpected,
        'fifo_underflow': ctl.underflow,
    }


def short_erases(e, p):
    if not e:
        return 'none'
    names = {ORIG: 'ORIG', p: 'PATCHED'}
    if len(e) <= 6:
        return ', '.join(names.get(b, str(b)) for b in e)
    hit = [names[b] for b in (ORIG, p) if b in e]
    return '%d blocks%s' % (len(e), (' incl. ' + '+'.join(hit)) if hit else '')


SCEN = ['complete', 'page0_blank', 'last_blank', 'last_c123_bad', 'middle_bad',
        'last_c0_bad', 'last_c0_blank', 'page0_bad']
MODELS = [(b, f) for b in ('H1', 'H2') for f in ('data', 'zero', 'one')]


def main(argv):
    results = []
    print('%-14s %-6s %-4s %-5s  %-17s %-5s %-5s  %s' % (
        'scenario', 'copy', 'bit8', 'flag4', 'live copy', 'fO', 'fP', 'erased at mount'))
    for bit8, flag4 in MODELS:
        cases = [('stock', '-')] + [(s, w) for w in ('lower', 'higher') for s in SCEN]
        for name, where in cases:
            r = run(name, where, bit8, flag4)
            results.append(r)
            print('%-14s %-6s %-4s %-5s  %-17s %-5s %-5s  %s%s' % (
                name, where, bit8, flag4, r['live'], r['free_orig'],
                '-' if r['free_patched'] is None else r['free_patched'],
                short_erases(r['erased'], r['patched_block']),
                '' if r['mounted'] else '   [NOT MOUNTED err=%#x]' % r['err_code']))
        print()
    if '--json' in argv:
        with open(argv[argv.index('--json') + 1], 'w') as fh:
            json.dump(results, fh, indent=1)

    # harness sanity: the reference model must mount the stock image cleanly
    ref = next(r for r in results if (r['scenario'], r['bit8'], r['flag4']) == ('stock', 'H1', 'data'))
    ok = (ref['mounted'] and not ref['erased'] and ref['l2p_target'] == ORIG and ref['others_ok']
          and ref['chip'] == {'blocks': 1024, 'first_storage': 0x53, 'logical_blocks': 917})
    ok &= all(not r['stray_writes'] and not r['unexpected_ops'] and not r['fifo_underflow']
              for r in results)
    print('RESULT:', 'PASS' if ok else 'FAIL', '(harness sanity: stock image mounts clean under '
          'H1/data with real geometry; no stray writes, unknown commands or FIFO underflow)')
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv))
