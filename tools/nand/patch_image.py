"""patch_image - build a patched COPY of a raw GX8 NAND image, for the emulator (Level 0).

Offline only. Reads a raw chip image (0x840 bytes per page, layout B, as made by gx8_cbw.py and
cleaned by gx8ecc.py), changes bytes inside the plug-in slots of the storage area and writes a
NEW image file. Nothing here talks to a camera, and no output of this tool is cleared for
being written to one (CLAUDE.md Level 2).

What it does for each patch (where, old bytes, new bytes):
  1. finds the storage-window offset (a plug-in file offset, a run-in-place RAM address or a
     window offset) and refuses anything outside the five plug-in slots, the pb5 slot unless
     allow_pb5, and a slot's first 0x1C bytes (the LOAD header) unless allow_header;
  2. reads the storage FTL the way the firmware's mount does (boot descriptor -> first storage
     block and bad-block tables -> page-0 tag of every block = logical block, big-endian) and
     turns the offset into physical block / page / chunk / byte. An image that holds duplicate
     or out-of-range logical blocks (blocks the mount would erase) is refused as a whole;
  3. CHECKS THE OLD BYTES, and that every chunk it will touch is programmed and carries the
     ECC that gx8ecc computes for its present content (so the write path is proven on that
     very chunk before anything is changed);
  4. writes the new data and the recomputed 13 ECC bytes of each touched chunk
     (chunk 0: ECC over 512 data + 8 tag bytes; chunks 1-3: ECC over 512 data bytes).
The output is opened with mode 'xb': it never overwrites a file, and never the input.

verify(stock, new, patches) then shows, from the two files alone, that exactly the intended
data bytes changed, which pages / chunks / ECC bytes changed with them, that the FTL map is
the same, and that every chunk of the touched pages passes gx8ecc's check (full_ecc=True: the
whole image through gx8ecc.check).

Patch spec on the command line:  <where>:<old hex>:<new hex>
  where = postboot1+0x1A3628  |  ram:0xAC3628  |  window:0x1A3628

Run:  C:\\Python314\\python -I tools/nand/patch_image.py build  IMAGE OUT  --patch SPEC [...]
                                                        [--patch-file JSON] [--allow-pb5] [--allow-header]
      C:\\Python314\\python -I tools/nand/patch_image.py verify STOCK NEW  --patch SPEC [...] [--full-ecc]
      C:\\Python314\\python -I tools/nand/patch_image.py where  IMAGE <where> [length]
exit 0 = done / verified, 1 = refused or not verified.

PRIVACY: an image built from the body's own dump holds the body's settings and serial. Keep
it in dev/<name>/out/ (git-ignored) or a scratch folder; never share it.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gx8ecc  # noqa: E402
import gx8nand  # noqa: E402

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..'))
REFERENCE_DIRS = ('body_backup', 'decrypted', 'firmware', 'key')    # never written to

PAGE = gx8ecc.PAGE                       # 0x840 bytes of each page are in the image
STARTS = gx8ecc.STARTS                   # layout B chunk columns
PPB = gx8nand.PPB
SECTOR = gx8nand.SECTOR
PAGE_DATA = gx8nand.PAGE_DATA            # 2048 data bytes per page
BLOCK_DATA = gx8nand.BLOCK_DATA          # 0x20000 data bytes per block
CHUNK_LEN = (0x216, 0x20E, 0x20E, 0x20E)
HEADER = 0x1C                            # 'LOAD' + six words

# Plug-in slots: name -> (storage-window offset, slot size, RAM base). Loader table at
# program 0x63d3f8 {nand_src - 0x40000000, ram_dst, slot_size} [OBS, notes/PACKET_mod_routes.md A].
SLOTS = {
    'postboot1': (0x0000000, 0x3A0000, 0x00920000),
    'postboot2': (0x03A0000, 0x660000, 0x00CC0000),
    'postboot3': (0x0A00000, 0x020000, 0x01320000),
    'postboot4': (0x0A20000, 0x020000, 0x01340000),
    'postboot5': (0x0A40000, 0x1A0000, 0x01360000),
}
SLOT_TABLE_ADDR = 0x63D3F8               # in program (base 0x20000); see check_slot_table()


class PatchError(Exception):
    """A patch (or an image) was refused. Nothing was written."""


# ---------------------------------------------------------------- patches
class Patch:
    def __init__(self, where, old, new):
        self.where = where
        self.old = bytes.fromhex(old) if isinstance(old, str) else bytes(old)
        self.new = bytes.fromhex(new) if isinstance(new, str) else bytes(new)
        self.slot, self.window = resolve(where)

    def __repr__(self):
        return 'Patch(%s: %s -> %s)' % (self.where, self.old.hex(), self.new.hex())

    @property
    def ram(self):
        base = SLOTS[self.slot]
        return base[2] + self.window - base[0]


def resolve(where):
    """'postboot1+0x1A3628' | 'ram:0xAC3628' | 'window:0x1A3628' | int (RAM address)
    -> (slot name, storage-window offset). Refuses an address outside the plug-in slots."""
    if isinstance(where, int):
        where = 'ram:%#x' % where
    try:
        if where.startswith('ram:'):
            addr = int(where[4:], 0)
            for name, (woff, size, base) in SLOTS.items():
                if base <= addr < base + size:
                    return name, woff + addr - base
            raise PatchError('%s is not inside a plug-in slot (RAM 0x920000 - 0x1500000)' % where)
        if where.startswith('window:'):
            w = int(where[7:], 0)
        else:
            name, off = where.split('+')
            if name not in SLOTS:
                raise PatchError('%s: no such plug-in (%s)' % (where, ', '.join(SLOTS)))
            off = int(off, 0)
            if not 0 <= off < SLOTS[name][1]:
                raise PatchError('%s: offset is outside the %#x-byte slot' % (where, SLOTS[name][1]))
            return name, SLOTS[name][0] + off
    except ValueError:
        raise PatchError('cannot read the place %r' % (where,))
    for name, (woff, size, base) in SLOTS.items():
        if woff <= w < woff + size:
            return name, w
    raise PatchError('%s is outside the plug-in slots of the storage window' % where)


def parse_spec(spec):
    parts = spec.rsplit(':', 2)
    if len(parts) != 3:
        raise PatchError('patch spec %r: want <where>:<old hex>:<new hex>' % spec)
    try:
        return Patch(*parts)
    except ValueError:
        raise PatchError('patch spec %r: old / new are not hex' % spec)


def load_patch_file(path):
    """JSON list of [where, old hex, new hex] (a 4th item, a comment, is ignored)."""
    with open(path) as fh:
        return [Patch(e[0], e[1], e[2]) for e in json.load(fh)]


def check_patches(patches, allow_pb5=False, allow_header=False):
    """The checks that need no image. Raises PatchError."""
    if not patches:
        raise PatchError('no patch given')
    spans = []
    for p in patches:
        if not p.old or len(p.old) != len(p.new):
            raise PatchError('%r: old and new must have the same length (> 0)' % p)
        if p.old == p.new:
            raise PatchError('%r: old and new are equal, nothing to change' % p)
        woff, size, _ = SLOTS[p.slot]
        if p.window + len(p.old) > woff + size:
            raise PatchError('%r runs past the end of the %s slot' % (p, p.slot))
        if p.slot == 'postboot5' and not allow_pb5:
            raise PatchError('%r is in the postboot5 slot (service-USB dispatcher); '
                             'refused unless allow_pb5 is given' % p)
        if p.window < woff + HEADER and not allow_header:
            raise PatchError("%r touches the slot's LOAD header (first %#x bytes); "
                             'refused unless allow_header is given' % (p, HEADER))
        spans.append((p.window, p.window + len(p.old), p))
    spans.sort(key=lambda s: s[:2])
    for a, b in zip(spans, spans[1:]):
        if b[0] < a[1]:
            raise PatchError('patches overlap: %r and %r' % (a[2], b[2]))


# ---------------------------------------------------------------- the image
class Layout:
    """What the firmware's mount would make of the image: descriptor, bad blocks, FTL map."""

    def __init__(self, raw):
        if len(raw) != gx8nand.image_size(PAGE):
            raise PatchError('image is %d bytes; this tool handles %d (0x840 per page, the '
                             'USB dump format) only' % (len(raw), gx8nand.image_size(PAGE)))
        for p in range(8):                      # layout B structure on the boot pages
            if raw[p * PAGE + STARTS[0] + SECTOR] != gx8nand.MARK_BOOT:
                raise PatchError('boot page %d has no 0xC9 tag at layout B: not a GX8 image?' % p)
        self.raw = raw
        self.nand = nand = gx8nand.Nand(raw, STARTS, PAGE)
        rep = {}
        try:
            self.desc, _ = gx8nand.parse_boot(nand, rep)
            self.bad = gx8nand.parse_mgmt(nand, self.desc, rep)
        except gx8nand.ParseError as e:
            raise PatchError('image not understood: %s' % e)
        self.warnings = rep.get('warnings', [])
        self.first = first = self.desc['first_storage_block']
        self.n_logical = gx8nand.LOGICAL_PER_CHIP - first
        # storage FTL scan, ascending physical block (as gx8nand.parse_ftl / FUN_00120136 mode 1)
        self.l2p, self.free, self.erase = {}, [], []
        for b in range(first, gx8nand.BLOCKS):
            if b in self.bad:
                continue
            if nand.erased(b * PPB):
                self.free.append(b)
                continue
            i = nand.info(b * PPB)
            lb = i[2] << 8 | i[3]
            if lb >= self.n_logical:
                self.erase.append((b, 'logical %d out of range' % lb))
            elif lb in self.l2p:
                self.erase.append((b, 'second copy of logical %d (first: block %d)' % (lb, self.l2p[lb])))
            else:
                self.l2p[lb] = b

    def locate(self, woff):
        """storage-window offset -> dict(logical, block, page, chunk, col, file)."""
        lb, r = divmod(woff, BLOCK_DATA)
        pib, r = divmod(r, PAGE_DATA)
        c, col = divmod(r, SECTOR)
        if lb not in self.l2p:
            raise PatchError('logical block %d (window %#x) is not mapped in this image' % (lb, woff))
        blk = self.l2p[lb]
        page = blk * PPB + pib
        return {'logical': lb, 'block': blk, 'page_in_block': pib, 'page': page, 'chunk': c,
                'col': col, 'file': page * PAGE + STARTS[c] + col}

    def read(self, woff, n):
        return bytes(self.raw[self.locate(woff + i)['file']] for i in range(n))


def chunk_parts(raw, page, c):
    """-> (file offset of the chunk, ECC message bytes, stored 13 ECC bytes, kind)."""
    o = page * PAGE + STARTS[c]
    kind = 0 if c == 0 else 1
    ml, eo = gx8ecc.KINDS[kind]
    return o, bytes(raw[o:o + ml]), bytes(raw[o + eo:o + eo + 13]), kind


_CODE = None


def code():
    global _CODE
    if _CODE is None:
        with open(gx8ecc.MODEL) as fh:
            _CODE = gx8ecc.Code(json.load(fh))
    return _CODE


def ecc_bytes(kind, msg):
    return code().ecc(kind, msg).to_bytes(13, 'little')


# ---------------------------------------------------------------- build
def apply_patches(raw, patches, allow_pb5=False, allow_header=False):
    """-> (new image as bytearray, report dict). `raw` is not changed. Raises PatchError
    before anything is changed if any check fails."""
    check_patches(patches, allow_pb5, allow_header)
    lay = Layout(raw)
    if lay.erase:
        raise PatchError('the image holds blocks the mount would erase (%d, first: block %d, %s); '
                         'refused' % (len(lay.erase), lay.erase[0][0], lay.erase[0][1]))
    edits, chunks, rep_patches = [], {}, []
    for p in patches:
        have = lay.read(p.window, len(p.old))
        if have != p.old:
            bad = next(i for i in range(len(have)) if have[i] != p.old[i])
            raise PatchError('%r: OLD BYTES DO NOT MATCH the image (first difference at +%d: '
                             'image has %02x, patch expects %02x). Nothing written.'
                             % (p, bad, have[bad], p.old[bad]))
        first = lay.locate(p.window)
        rep_patches.append({'where': p.where, 'slot': p.slot, 'window': p.window, 'ram': p.ram,
                            'old': p.old.hex(), 'new': p.new.hex(), 'logical_block': first['logical'],
                            'block': first['block'], 'page': first['page'],
                            'page_in_block': first['page_in_block'], 'chunk': first['chunk'],
                            'col': first['col'], 'file': first['file']})
        for i in range(len(p.old)):
            loc = lay.locate(p.window + i)
            chunks.setdefault((loc['page'], loc['chunk']), 0)
            if p.old[i] != p.new[i]:
                edits.append((loc['file'], p.new[i]))
                chunks[(loc['page'], loc['chunk'])] += 1
    chunks = {k: n for k, n in chunks.items() if n}
    for page, c in sorted(chunks):              # proof of the write path on these very chunks
        o, msg, ecc, kind = chunk_parts(raw, page, c)
        if gx8ecc.erased(msg, ecc):
            raise PatchError('page %d chunk %d is erased (never programmed); refused' % (page, c))
        if ecc_bytes(kind, msg) != ecc:
            raise PatchError('page %d chunk %d: stored ECC is not what gx8ecc computes for its '
                             'present content (image not ECC-clean there?); refused' % (page, c))
    new = bytearray(raw)
    for off, v in edits:
        new[off] = v
    rep_chunks = []
    for page, c in sorted(chunks):
        o, msg, old_ecc, kind = chunk_parts(new, page, c)
        ecc = ecc_bytes(kind, msg)
        eo = o + gx8ecc.KINDS[kind][1]
        new[eo:eo + 13] = ecc
        rep_chunks.append({'page': page, 'block': page // PPB, 'page_in_block': page % PPB,
                           'chunk': c, 'kind': kind, 'data_bytes_changed': chunks[(page, c)],
                           'ecc_file': eo, 'ecc_old': old_ecc.hex(), 'ecc_new': ecc.hex()})
    report = {'patches': rep_patches, 'chunks': rep_chunks, 'data_bytes_changed': len(edits),
              'first_storage_block': lay.first, 'bad_blocks': sorted(lay.bad),
              'mapped_logical_blocks': len(lay.l2p), 'free_blocks': len(lay.free),
              'warnings': lay.warnings}
    return new, report


def _refuse_path(out, image):
    out_abs = os.path.normcase(os.path.abspath(out))
    if image and out_abs == os.path.normcase(os.path.abspath(image)):
        raise PatchError('output is the input image: this tool never patches in place')
    for d in REFERENCE_DIRS:
        ref = os.path.normcase(os.path.join(ROOT, d)) + os.sep
        if out_abs.startswith(ref):
            raise PatchError('output would land in %s/ (reference data, never written to)' % d)
    if os.path.exists(out):
        raise PatchError('output %s exists already; this tool never overwrites a file' % out)


def build(image, out, patches, allow_pb5=False, allow_header=False):
    """Read `image`, write the patched copy to the NEW file `out`. Returns the report."""
    _refuse_path(out, image)
    check_patches(patches, allow_pb5, allow_header)      # cheap refusals before the big read
    with open(image, 'rb') as fh:
        raw = fh.read()
    new, report = apply_patches(raw, patches, allow_pb5, allow_header)
    with open(out, 'xb') as fh:
        fh.write(new)
    report['image'] = os.path.abspath(image)
    report['out'] = os.path.abspath(out)
    return report


# ---------------------------------------------------------------- verify
def field_of(col):
    """column in the 0x840 page -> (chunk, 'data' | 'tag' | 'ecc' | 'pad', index in the field)."""
    c = max(k for k in range(4) if col >= STARTS[k])
    k = col - STARTS[c]
    if k < SECTOR:
        return c, 'data', k
    if c == 0:
        return (c, 'tag', k - 512) if k < 520 else (c, 'ecc', k - 520) if k < 533 else (c, 'pad', 0)
    return (c, 'pad', 0) if k == 512 else (c, 'ecc', k - 513)


def diff_bytes(a, b):
    """Every file offset where the two images differ."""
    out = []
    ma, mb = memoryview(a), memoryview(b)
    for p in range(len(a) // PAGE):
        s = p * PAGE
        if ma[s:s + PAGE] != mb[s:s + PAGE]:
            out += [s + i for i in range(PAGE) if a[s + i] != b[s + i]]
    return out


def verify(stock, new, patches, full_ecc=False):
    """Compare two images (bytes) against the patch list. -> (ok, report dict).
    Independent of apply_patches: it parses both images again and looks at every byte."""
    problems = []
    rep = {'problems': problems}
    if len(stock) != len(new):
        return False, {'problems': ['images differ in size']}
    lay0, lay1 = Layout(stock), Layout(new)
    if (lay0.l2p, lay0.free, lay0.bad, lay0.desc) != (lay1.l2p, lay1.free, lay1.bad, lay1.desc):
        problems.append('the FTL map / bad-block list / boot descriptor changed')
    if lay1.erase:
        problems.append('the new image holds blocks the mount would erase: %s' % lay1.erase[:3])
    # what should have changed
    want = {}                                    # file offset -> new byte
    for p in patches:
        if lay0.read(p.window, len(p.old)) != p.old:
            problems.append('%r: the stock image does not hold the old bytes' % p)
        if lay1.read(p.window, len(p.new)) != p.new:
            problems.append('%r: the new image does not hold the new bytes' % p)
        for i in range(len(p.old)):
            if p.old[i] != p.new[i]:
                want[lay0.locate(p.window + i)['file']] = p.new[i]
    diffs = diff_bytes(stock, new)
    kinds, chunks, pages = {'data': 0, 'tag': 0, 'ecc': 0, 'pad': 0}, {}, set()
    for off in diffs:
        page, col = divmod(off, PAGE)
        c, what, k = field_of(col)
        kinds[what] += 1
        pages.add(page)
        e = chunks.setdefault((page, c), {'data': [], 'ecc': []})
        if what == 'data':
            e['data'].append(off)
            if off not in want:
                problems.append('data byte changed that no patch names: file %#x (page %d chunk %d +%#x)'
                                % (off, page, c, k))
            elif new[off] != want[off]:
                problems.append('file %#x holds %02x, patch wants %02x' % (off, new[off], want[off]))
        elif what == 'ecc':
            e['ecc'].append(k)
        else:
            problems.append('%s byte changed at file %#x (page %d chunk %d)' % (what, off, page, c))
    missing = sorted(set(want) - set(diffs))
    if missing:
        problems.append('%d intended byte(s) did not change, first at file %#x' % (len(missing), missing[0]))
    for (page, c), e in sorted(chunks.items()):
        if e['ecc'] and not e['data']:
            problems.append('page %d chunk %d: ECC bytes changed but no data byte did' % (page, c))
    # ECC of every chunk of every touched page, with gx8ecc's own arithmetic
    checked = 0
    for page in sorted(pages):
        for c in range(4):
            o, msg, ecc, kind = chunk_parts(new, page, c)
            if gx8ecc.erased(msg, ecc):
                continue
            checked += 1
            syn = code().ecc(kind, msg) ^ gx8ecc.ecc_int(ecc)
            if syn:
                problems.append('page %d chunk %d: ECC does not fit its data (syndrome weight %d)'
                                % (page, c, bin(syn).count('1')))
    rep.update({'bytes_differ': len(diffs), 'by_field': kinds, 'pages': sorted(pages),
                'chunks': [{'page': p, 'block': p // PPB, 'page_in_block': p % PPB, 'chunk': c,
                            'data_bytes': len(e['data']), 'ecc_bytes': len(e['ecc']),
                            'ecc_old': chunk_parts(stock, p, c)[2].hex(),
                            'ecc_new': chunk_parts(new, p, c)[2].hex()}
                           for (p, c), e in sorted(chunks.items())],
                'intended_bytes': len(want), 'chunks_ecc_checked': checked,
                'bits_0_to_1': sum(bin(~stock[o] & new[o] & 0xFF).count('1') for o in diffs),
                'bits_1_to_0': sum(bin(stock[o] & ~new[o] & 0xFF).count('1') for o in diffs)})
    if full_ecc:
        st = gx8ecc.check(bytes(new), code())
        rep['full_ecc'] = {'chunks': st['chunks'], 'erased': st['erased'], 'clean': st['clean'],
                           'single_bit': len(st['fixed_1bit']), 'multi_bit': len(st.get('fixed_multibit', [])),
                           'uncorrectable': len(st['uncorrectable'])}
        if st['fixed_1bit'] or st.get('fixed_multibit') or st['uncorrectable']:
            problems.append('whole-image ECC check: %s' % rep['full_ecc'])
    return not problems, rep


def check_slot_table(program):
    """Compare SLOTS with the loader's own table in program.bin (bytes). -> list of problems."""
    import struct
    bad = []
    for i, (name, (woff, size, base)) in enumerate(SLOTS.items()):
        src, dst, sz = struct.unpack_from('<3I', program, SLOT_TABLE_ADDR - 0x20000 + 12 * i)
        if (src, dst, sz) != (0x40000000 + woff, base, size):
            bad.append('%s: table says src %#x dst %#x size %#x' % (name, src, dst, sz))
    return bad


# ---------------------------------------------------------------- CLI
def print_build(report):
    print('patches: %d, data bytes changed: %d' % (len(report['patches']), report['data_bytes_changed']))
    for p in report['patches']:
        print('  %-22s window %#09x ram %#010x  logical block %d = block %d, page %d (page %d of the '
              'block), chunk %d +%#05x, file %#x:  %s -> %s' % (
                  p['where'], p['window'], p['ram'], p['logical_block'], p['block'], p['page'],
                  p['page_in_block'], p['chunk'], p['col'], p['file'], p['old'], p['new']))
    print('chunks rewritten (data + 13 ECC bytes): %d' % len(report['chunks']))
    for c in report['chunks']:
        print('  page %d (block %d page %d) chunk %d kind %d: %d data bytes; ECC at file %#x  %s -> %s' % (
            c['page'], c['block'], c['page_in_block'], c['chunk'], c['kind'], c['data_bytes_changed'],
            c['ecc_file'], c['ecc_old'], c['ecc_new']))


def print_verify(ok, rep):
    if 'bytes_differ' in rep:
        print('bytes that differ between the two images: %d  (data %d, ECC %d, tag %d, pad %d); '
              'intended data bytes: %d' % (rep['bytes_differ'], rep['by_field']['data'],
                                           rep['by_field']['ecc'], rep['by_field']['tag'],
                                           rep['by_field']['pad'], rep['intended_bytes']))
        for c in rep['chunks']:
            print('  page %d (block %d page %d) chunk %d: %d data bytes, %d ECC bytes   ECC %s -> %s' % (
                c['page'], c['block'], c['page_in_block'], c['chunk'], c['data_bytes'], c['ecc_bytes'],
                c['ecc_old'], c['ecc_new']))
        print('chunks of the touched pages checked with gx8ecc: %d;  bits 1->0: %d, bits 0->1: %d '
              '(0->1 needs a block erase on a real chip)' % (rep['chunks_ecc_checked'],
                                                             rep['bits_1_to_0'], rep['bits_0_to_1']))
        if 'full_ecc' in rep:
            print('whole image through gx8ecc.check: %s' % rep['full_ecc'])
    for p in rep['problems'][:40]:
        print('  PROBLEM: %s' % p)
    print('VERIFY: %s' % ('PASS (exactly the intended bytes changed)' if ok else 'FAIL'))


def _main(argv):
    if len(argv) < 3 or argv[1] not in ('build', 'verify', 'where'):
        print(__doc__)
        return 2
    args, patches, flags, i = [], [], set(), 2
    try:
        while i < len(argv):
            a = argv[i]
            if a == '--patch':
                patches.append(parse_spec(argv[i + 1]))
                i += 1
            elif a == '--patch-file':
                patches += load_patch_file(argv[i + 1])
                i += 1
            elif a.startswith('--'):
                flags.add(a)
            else:
                args.append(a)
            i += 1
        if argv[1] == 'where':
            slot, w = resolve(args[1])
            n = int(args[2], 0) if len(args) > 2 else 1
            with open(args[0], 'rb') as fh:
                lay = Layout(fh.read())
            for j in sorted({0, n - 1}):
                loc = lay.locate(w + j)
                print('%s  window %#x (+%d): logical block %d = block %d, page %d (page %d of the '
                      'block), chunk %d +%#x, file %#x' % (slot, w + j, j, loc['logical'], loc['block'], loc['page'],
                                                   loc['page_in_block'], loc['chunk'], loc['col'], loc['file']))
            return 0
        if argv[1] == 'build':
            report = build(args[0], args[1], patches, '--allow-pb5' in flags, '--allow-header' in flags)
            print_build(report)
            print('wrote %s  (PRIVATE if built from the body\'s image; not cleared for any camera)' % report['out'])
            return 0
        with open(args[0], 'rb') as fh:
            stock = fh.read()
        with open(args[1], 'rb') as fh:
            new = fh.read()
        ok, rep = verify(stock, new, patches, '--full-ecc' in flags)
        print_verify(ok, rep)
        return 0 if ok else 1
    except PatchError as e:
        print('REFUSED: %s' % e)
        return 1


if __name__ == '__main__':
    sys.exit(_main(sys.argv))
