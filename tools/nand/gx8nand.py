"""gx8nand - raw NAND image parser for the GX8 (IC6003). Gate A of the recovery net.

Analysis tool only. It reads a RAW chip-off dump (every page incl. spare, programmer ECC off,
no bad-block skipping) and rebuilds the firmware sections. It can also build a synthetic raw
image from decrypted/*.bin for testing, and majority-vote three dumps.
Nothing here talks to a camera or to a programmer.

Run with:  C:\\Python314\\python -P tools/nand/gx8nand.py <command> ...
  parse DUMP.bin --out DIR        rebuild sections, compare with decrypted/, write report.json
  synth OUT.bin [--layout A|B] [--relocate] [--seed N]
  majority D1.bin D2.bin D3.bin --out OUT.bin

PRIVACY: a parse of the owner's real dump writes eep_ow/eep_adjfix, which contain the body
serial. Keep --out in a private location (like body_backup/). Never upload or share it.

Format facts (source -> confidence). Full write-up: notes/nand_image_parser_spec.md.
- Page = 0x840 bytes (2048 + 64 spare), 64 pages/block, 1024 blocks (1 Gbit).
  FUN_0011fe0c, strap nibble 1, device ID F1/D1/A1. [high]
- A page holds 4 chunks of 0x208 bytes = 512 data + 8 "info" bytes. The firmware RAM page
  buffer uses 0x208 stride; per-sector info byte 7 is checked == 0xFF (FUN_0011f1c6). [high]
  Where each chunk sits in the 0x840 page (ECC placement) is ambiguous in the code: two
  candidate column tables from FUN_0011fe0c (LAYOUTS). The parser therefore CALIBRATES from
  known plaintext (loader1) and falls back to an empirical search. [medium for the tables]
- Boot block (block 0): pages tagged info[0] = 0xC9. loader1 x4 in pages 0-7, then
  loader2 + loader3 back to back from page 8 (FUN_0030ebd8 writer; loader1 reader
  FUN_000002e2 starts at page 8). [high]
- Last 0xC9 page of the boot block = descriptor: u16le @info+2 = first storage block (0x53),
  info+5 / info+6 = bad-block-table blocks A / B (FUN_0011fc84). If that last page is <= 7,
  the rest is relocated: loader1 page info+2..+4 = 24-bit page address (FUN_0011fc84 and
  loader1 fallback). [high]
- Bad-block table: page 0 of block A/B, info[0] = 0xBB, info+2 u16le = other copy (bit15 =
  other bad), info+4 & 0x3F = sequence. Data = up to 512 u16le entries (sector 0 then 1),
  0xFFFF ends the list, block = entry & 0x7FFF (FUN_0011f476/4b4/52a). [high]
- Block-level FTL: page 0 info+2..+3 = logical block, BIG-endian (FUN_0011fbe0 swaps). [high]
  Program area: blocks (B+1) .. first_storage-1, logical 0 .. first_storage-5 (79).
  Storage area: blocks first_storage .. 1023, logical 0 .. 999-first_storage (917);
  logical 0 = storage window 0x40000000 = flash 0xA60000. (FUN_00120136 modes 0/1) [high]
  Duplicate logical block: the later-scanned block wins only if its last page reads OK and
  the earlier one's does not; the loser is ERASED at mount. Out-of-range ones are erased too.
  ECC is not known, so "reads OK" is approximated here as "last page not erased". [medium]
"""
import hashlib
import json
import os
import random
import sys

PAGE = 0x840                       # 2048+64 (strap 1). Kept as the synthetic default.
PAGE_SIZES = (0x840, 0x880)        # 0x880 = 2048+128 (strap 2) - THE OWNER'S BODY, live read
PPB = 64                           # 2026-11-17 (driver state +0x28 = 0x880).
BLOCKS = 1024
SECTOR = 0x200
INFO = 8
CHUNK = SECTOR + INFO
PAGE_DATA = 4 * SECTOR
BLOCK_DATA = PPB * PAGE_DATA
IMAGE_SIZE = BLOCKS * PPB * PAGE


def image_size(ps):
    return BLOCKS * PPB * ps


def page_size_for(n):
    for ps in PAGE_SIZES:
        if n == image_size(ps):
            return ps
    raise ParseError(f"image is {n} bytes; expected {image_size(0x840)} (0x840 pages) or "
                     f"{image_size(0x880)} (0x880 pages). Was ECC/spare stripped?")

MARK_BOOT = 0xC9
MARK_MGMT = 0xBB
LOGICAL_PER_CHIP = 1000            # FUN_0011fe0c: 1 Gbit IDs -> 1000 logical blocks

LAYOUTS = {                        # chunk start columns, FUN_0011fe0c
    "A": (0x000, 0x210, 0x418, 0x620),   # controller bit0 = 1 (sector-0 pitch 0x210)
    "B": (0x000, 0x216, 0x424, 0x632),   # controller bit0 = 0 (sector-0 pitch 0x216)
}

BOOT_PARTS = [("loader1", 0x1000), ("loader2", 0x8000), ("loader3", 0xA000)]

# Storage window offsets = flash offset - 0xA60000 (update_path.md section 1).
STORAGE_SECTIONS = [
    ("postboot1", 0x0000000), ("postboot2", 0x03A0000), ("postboot3", 0x0A00000),
    ("postboot4", 0x0A20000), ("postboot5", 0x0A40000), ("dram_sleep", 0x0BE0000),
    ("eep_ow_a", 0x0C00000), ("eep_ow_b", 0x0C20000), ("eep_adjfix", 0x0C40000),
    ("music", 0x0CA0000), ("osdover", 0x1000000), ("osddata", 0x1700000),
    ("koutei_kao", 0x1F80000), ("focus_selec", 0x2040000),
]
PRIVATE_SECTIONS = {"eep_ow_a", "eep_ow_b", "eep_adjfix"}   # per-body, contain the serial


class ParseError(Exception):
    pass


def _close(a, b, tol):
    """True if a and b (same length) differ in at most tol bytes."""
    if a == b:
        return True
    if len(a) != len(b):
        return False
    bad = 0
    for x, y in zip(a, b):
        if x != y:
            bad += 1
            if bad > tol:
                return False
    return True


class Nand:
    def __init__(self, raw, starts, ps=None):
        self.ps = ps or page_size_for(len(raw))
        if len(raw) != image_size(self.ps):
            raise ParseError(f"image is {len(raw)} bytes, expected {image_size(self.ps)}")
        self.raw = memoryview(raw)
        self.starts = starts
        self._erased = b"\xff" * self.ps

    def page(self, n):
        return self.raw[n * self.ps:(n + 1) * self.ps]

    def sector(self, n, k):
        p = n * self.ps + self.starts[k]
        return self.raw[p:p + SECTOR]

    def info(self, n, k=0):
        p = n * self.ps + self.starts[k] + SECTOR
        return bytes(self.raw[p:p + INFO])

    def page_data(self, n):
        return b"".join(bytes(self.sector(n, k)) for k in range(4))

    def erased(self, n):
        return self.page(n) == self._erased

    def block_data(self, b):
        return b"".join(self.page_data(b * PPB + p) for p in range(PPB))


def calibrate(raw, loader1, ps, tol=8, hint=None):
    """Find the chunk layout. Order: (1) known loader1 plaintext at a LAYOUTS table,
    (2) empirical search for loader1 in page 0, (3) structural - no plaintext needed:
    a LAYOUTS table whose sector-0 info bytes carry the 0xC9 tag on boot pages 0-7 and
    0xFF in info byte 7 of every chunk (works even if the body's loader1 differs from
    decrypted/, i.e. a different firmware version)."""
    mv = memoryview(raw)
    want = [loader1[k * SECTOR:(k + 1) * SECTOR] for k in range(8)] if loader1 else None

    def fits(starts):
        for p in range(8):                      # 4 copies x 2 pages
            for k in range(4):
                s = p * ps + starts[k]
                if not _close(bytes(mv[s:s + SECTOR]), want[(p % 2) * 4 + k], tol):
                    return False
        return True

    def structural(starts):
        # Real chip (live page 0, 2026-11-17): only chunk 0 carries the 8 tag bytes
        # (c9 ff <page24> <mgmtA> <mgmtB> ff); chunks 1-3 are 512 data + 14 ECC, no tag bytes.
        for p in range(8):
            if mv[p * ps + starts[0] + SECTOR] != MARK_BOOT:
                return False
            if mv[p * ps + starts[0] + SECTOR + 7] != 0xFF:
                return False
        return True

    if want:
        for name, starts in LAYOUTS.items():
            if fits(starts):
                return name, starts
        page0 = bytes(mv[0:ps])
        starts = []
        for k in range(4):
            i = page0.find(want[k])
            if i < 0 or page0.find(want[k], i + 1) >= 0:
                break
            starts.append(i)
        if len(starts) == 4:
            starts = tuple(starts)
            if (all(starts[k + 1] - starts[k] >= CHUNK for k in range(3))
                    and starts[3] + CHUNK <= ps and fits(starts)):
                return "empirical", starts
    hits = [(n, s) for n, s in LAYOUTS.items() if structural(s)]
    if hint in dict(hits):
        hits = [(hint, LAYOUTS[hint])]     # tags cannot tell A from B; the live driver can (+0x30)
    if len(hits) == 1:
        return hits[0][0] + " (structural: loader1 differs from reference)", hits[0][1]
    if len(hits) > 1:
        raise ParseError("calibration ambiguous: tags fit layouts %s; pass the layout from the "
                         "live driver state (+0x30: 0x210=A, 0x216=B)." % [n for n, _ in hits])
    raise ParseError("calibration failed: no layout fits loader1 or the 0xC9 tag structure. "
                     "Check: raw dump (ECC off), no byte swap, page size %#x." % ps)


def _last_boot_page(nand, blk):
    for p in range(PPB - 1, -1, -1):
        if nand.info(blk * PPB + p)[0] == MARK_BOOT:
            return p
    return -1


def parse_boot(nand, report):
    last = _last_boot_page(nand, 0)
    if last < 0:
        raise ParseError("no 0xC9 boot page in block 0")
    boot_blk = 0
    if last <= 7:                                   # rest relocated (FUN_0011fc84)
        i = nand.info(last)
        page24 = i[2] | i[3] << 8 | i[4] << 16
        boot_blk = page24 >> 6
        last = _last_boot_page(nand, boot_blk)
        report["boot_relocated_to_block"] = boot_blk
        if last <= 7:
            raise ParseError(f"relocated boot block {boot_blk} has no descriptor page")
    pages = [(0, p) for p in range(8)] + [(boot_blk, p) for p in range(8, last + 1)]
    untagged = [f"{b}:{p}" for b, p in pages if nand.info(b * PPB + p)[0] != MARK_BOOT]
    if untagged:
        report.setdefault("warnings", []).append(f"boot pages without 0xC9 tag: {untagged}")
    stream = b"".join(nand.page_data(b * PPB + p) for b, p in pages)
    d = nand.info(boot_blk * PPB + last)
    desc = {"first_storage_block": d[2] | d[3] << 8, "mgmt_a": d[5], "mgmt_b": d[6],
            "boot_block": boot_blk, "last_boot_page": last}
    report["descriptor"] = desc
    out = {}
    for c in range(4):
        out[f"loader1_copy{c}"] = stream[c * 0x1000:(c + 1) * 0x1000]
    pos = 0x4000
    for name, size in BOOT_PARTS[1:]:
        out[name] = stream[pos:pos + size]
        pos += size
    return desc, out


def parse_mgmt(nand, desc, report):
    tables = {}
    for tag in ("mgmt_a", "mgmt_b"):
        blk = desc[tag]
        n = blk * PPB
        i = nand.info(n)
        if i[0] != MARK_MGMT:
            tables[tag] = {"block": blk, "valid": False}
            continue
        data = bytes(nand.sector(n, 0)) + bytes(nand.sector(n, 1))
        entries = []
        for j in range(0, len(data), 2):
            e = data[j] | data[j + 1] << 8
            if e == 0xFFFF:
                break
            entries.append(e & 0x7FFF)
        other = i[2] | i[3] << 8
        tables[tag] = {"block": blk, "valid": True, "seq": i[4] & 0x3F,
                       "other_block": other & 0x7FFF, "other_marked_bad": bool(other & 0x8000),
                       "bad_blocks": entries}
    valid = [t for t in tables.values() if t["valid"]]
    if not valid:
        raise ParseError("neither bad-block table copy carries the 0xBB tag")
    bad = set()
    for t in valid:
        bad.update(t["bad_blocks"])
    if len(valid) == 2 and valid[0]["bad_blocks"] != valid[1]["bad_blocks"]:
        report.setdefault("warnings", []).append(
            "bad-block table copies differ; using the union (firmware would repair one at mount)")
    report["bad_block_tables"] = tables
    report["bad_blocks"] = sorted(bad)
    return bad


def parse_ftl(nand, first, end, n_logical, bad, label, report):
    l2p, free, erase, dups = {}, [], [], []
    for b in range(first, end):
        if b in bad:
            continue
        p0 = b * PPB
        if nand.erased(p0):
            free.append(b)
            continue
        i = nand.info(p0)
        lb = i[2] << 8 | i[3]                       # big-endian (FUN_0011fbe0)
        if lb >= n_logical:
            erase.append({"block": b, "why": f"logical {lb} out of range"})
            continue
        if lb not in l2p:
            l2p[lb] = b
            continue
        old = l2p[lb]
        new_ok = not nand.erased(b * PPB + PPB - 1)
        old_ok = not nand.erased(old * PPB + PPB - 1)
        if new_ok and not old_ok:
            l2p[lb], loser = b, old
        else:
            loser = b
        dups.append({"logical": lb, "blocks": [old, b], "kept": l2p[lb]})
        erase.append({"block": loser, "why": f"duplicate of logical {lb}"})
    img = bytearray(b"\xff") * (n_logical * BLOCK_DATA)
    for lb, b in l2p.items():
        img[lb * BLOCK_DATA:(lb + 1) * BLOCK_DATA] = nand.block_data(b)
    report[label] = {"physical_blocks": [first, end - 1], "logical_blocks": n_logical,
                     "mapped": len(l2p), "free": len(free), "duplicates": dups,
                     "firmware_would_erase_at_mount": erase}
    return bytes(img)


def sha(b):
    return hashlib.sha256(b).hexdigest()


def load_ref(ref_dir):
    ref = {}
    for f in os.listdir(ref_dir):
        if f.endswith(".bin"):
            with open(os.path.join(ref_dir, f), "rb") as fh:
                ref[f[:-4]] = fh.read()
    return ref


def parse(raw, ref_dir, layout_hint=None):
    """Rebuild everything from a raw image. Returns (sections dict, report dict).
    ref_dir = decrypted sections of THE SAME firmware version as the body (or a dict of them).
    The owner's body runs V2.2 = decrypted/ since 2026-11-17; its layout is B (live driver)."""
    ref = ref_dir if isinstance(ref_dir, dict) else load_ref(ref_dir)
    report = {}
    ps = page_size_for(len(raw))
    lname, starts = calibrate(raw, ref.get("loader1"), ps, hint=layout_hint)
    report["layout"] = {"name": lname, "page_size": hex(ps),
                        "chunk_starts": [hex(s) for s in starts]}
    nand = Nand(raw, starts, ps)
    desc, sections = parse_boot(nand, report)
    bad = parse_mgmt(nand, desc, report)
    first = desc["first_storage_block"]
    prog = parse_ftl(nand, desc["mgmt_b"] + 1, first, first - 4, bad, "program_ftl", report)
    stor = parse_ftl(nand, first, BLOCKS, LOGICAL_PER_CHIP - first, bad, "storage_ftl", report)
    sections["program_area"] = prog
    sections["storage_window"] = stor
    sections["program"] = prog[:len(ref["program"])]
    for name, off in STORAGE_SECTIONS:
        sections[name] = stor[off:off + len(ref[name])]
    cmp = {}
    for name, data in sections.items():
        base = "loader1" if name.startswith("loader1_copy") else name
        if base in ref:
            r = ref[base]
            same = data == r
            diff = None if same else sum(1 for x, y in zip(data, r) if x != y)
            cmp[name] = {"match": same, "bytes_differ": diff,
                         "private": base in PRIVATE_SECTIONS}
    report["compare_with_decrypted"] = cmp
    report["note"] = ("eep_ow_a/b and eep_adjfix are per-body: on a real dump they are NOT "
                      "expected to match decrypted/ (compare with body_backup/ instead). "
                      "If loaders/program/postboots ALL differ, the reference is the wrong "
                      "firmware version - decrypt the body's own version and re-run.")
    return sections, report


# ---------------------------------------------------------------- synthetic image builder

def build_synthetic(ref_dir, layout="A", relocate=False, seed=1, skip=(), ps=PAGE):
    """Build a raw image in the format above from decrypted/*.bin.
    Injects bad blocks and duplicate (half-copied) blocks. Returns (bytes, truth dict)."""
    rnd = random.Random(seed)
    starts = LAYOUTS[layout] if isinstance(layout, str) else tuple(layout)
    ref = load_ref(ref_dir)
    raw = bytearray(b"\xff") * image_size(ps)
    ff8 = b"\xff" * INFO

    def put(pn, data, info0):
        assert len(data) == PAGE_DATA and len(info0) == INFO
        base = pn * ps
        raw[base:base + ps] = rnd.randbytes(ps)              # junk where ECC would be
        for k in range(4):
            s = base + starts[k]
            raw[s:s + SECTOR] = data[k * SECTOR:(k + 1) * SECTOR]
            if k == 0:              # real chip: only chunk 0 has tag bytes; 1-3 = data + ECC
                raw[s + SECTOR:s + CHUNK] = info0

    first, mgmt_a, mgmt_b = 0x53, 2, 3
    boot_blk = 1 if relocate else 0
    # loader1 x4, pages 0-7 of block 0; tag carries the 24-bit page of the boot block
    reloc = (boot_blk * PPB).to_bytes(3, "little")
    for p in range(8):
        part = ref["loader1"][(p % 2) * PAGE_DATA:(p % 2 + 1) * PAGE_DATA]
        put(p, part, bytes([MARK_BOOT, 0xFF]) + reloc + b"\xff\xff\xff")
    rest = ref["loader2"] + ref["loader3"]
    npages = len(rest) // PAGE_DATA
    for j in range(npages):
        p = 8 + j
        if j == npages - 1:
            info0 = bytes([MARK_BOOT, 0xFF, first & 0xFF, first >> 8, 0xFF, mgmt_a, mgmt_b, 0xFF])
        else:
            info0 = bytes([MARK_BOOT]) + b"\xff" * 7
        put(boot_blk * PPB + p, rest[j * PAGE_DATA:(j + 1) * PAGE_DATA], info0)

    # bad blocks: 2 in program area, 5 in storage area
    prog_range = list(range(mgmt_b + 1, first))
    stor_range = list(range(first, BLOCKS))
    bad = sorted(rnd.sample(prog_range, 2) + rnd.sample(stor_range, 5))
    for b in bad:                                            # garbage content
        raw[b * PPB * ps:(b + 1) * PPB * ps] = rnd.randbytes(PPB * ps)
    table = b"".join(b.to_bytes(2, "little") for b in bad) + b"\xff\xff" * (512 - len(bad))
    for blk, other, seq in ((mgmt_a, mgmt_b, 7), (mgmt_b, mgmt_a, 7)):
        put(blk * PPB, table.ljust(PAGE_DATA, b"\xff"),
            bytes([MARK_MGMT, 0xFF, other & 0xFF, other >> 8, seq, 0xFF, 0xFF, 0xFF]))

    def write_block(b, lb, data, complete=True):
        info0 = bytes([0xFF, 0xFF, lb >> 8, lb & 0xFF]) + b"\xff" * 4
        for p in range(PPB):
            if p == PPB - 1 and not complete:
                break                                       # half-copied: last page erased
            put(b * PPB + p, data[p * PAGE_DATA:(p + 1) * PAGE_DATA], info0)

    truth = {"bad": bad, "erase": set()}

    def place(phys_range, logical_data, n_logical):
        good = [b for b in phys_range if b not in bad]
        rnd.shuffle(good)
        lbs = sorted(logical_data)
        assert len(good) >= len(lbs) + 2
        for lb, b in zip(lbs, good):
            write_block(b, lb, logical_data[lb])
        spare = good[len(lbs):]
        # duplicate 1: stale half-copy BEFORE the real block -> real (later, complete) wins
        # duplicate 2: stale half-copy AFTER the real block  -> real (earlier) is kept
        for lb in rnd.sample(lbs, 2):
            real = good[lbs.index(lb)]
            cand = [s for s in spare if (s < real) == (len(truth["erase"]) % 2 == 0)]
            if not cand:
                cand = spare
            s = cand[0]
            spare.remove(s)
            stale = bytes(rnd.randbytes(BLOCK_DATA))
            write_block(s, lb, stale, complete=False)
            truth["erase"].add(s)
        # one out-of-range block
        if spare:
            s = spare.pop()
            write_block(s, n_logical + 3, rnd.randbytes(BLOCK_DATA))
            truth["erase"].add(s)

    prog = ref["program"]
    pl = {lb: (prog[lb * BLOCK_DATA:(lb + 1) * BLOCK_DATA]).ljust(BLOCK_DATA, b"\xff")
          for lb in range((len(prog) + BLOCK_DATA - 1) // BLOCK_DATA)}
    place(prog_range, pl, first - 4)

    window = bytearray(b"\xff") * ((LOGICAL_PER_CHIP - first) * BLOCK_DATA)
    used = set()
    for name, off in STORAGE_SECTIONS:
        if name in skip:
            continue
        d = ref[name]
        window[off:off + len(d)] = d
        used.update(range(off // BLOCK_DATA, (off + len(d) - 1) // BLOCK_DATA + 1))
    sl = {lb: bytes(window[lb * BLOCK_DATA:(lb + 1) * BLOCK_DATA]) for lb in used}
    place(stor_range, sl, LOGICAL_PER_CHIP - first)
    return bytes(raw), truth


# ---------------------------------------------------------------- majority vote of 3 dumps

def majority3(a, b, c, chunk=1 << 20):
    """Bitwise majority of three equal-size dumps. Returns (merged, pages_with_any_difference)."""
    if not (len(a) == len(b) == len(c)):
        raise ParseError("dumps differ in size")
    ps = page_size_for(len(a))
    out = bytearray(len(a))
    diff_pages = set()
    for o in range(0, len(a), chunk):
        x = int.from_bytes(a[o:o + chunk], "little")
        y = int.from_bytes(b[o:o + chunk], "little")
        z = int.from_bytes(c[o:o + chunk], "little")
        n = min(chunk, len(a) - o)
        out[o:o + n] = ((x & y) | (x & z) | (y & z)).to_bytes(n, "little")
        if x != y or x != z:
            for po in range(o - o % ps, o + n, ps):
                if not (a[po:po + ps] == b[po:po + ps] == c[po:po + ps]):
                    diff_pages.add(po // ps)
    return bytes(out), sorted(diff_pages)


# ---------------------------------------------------------------- CLI

def _main(argv):
    here = os.path.dirname(os.path.abspath(__file__))
    ref_dir = os.path.normpath(os.path.join(here, "..", "..", "decrypted"))
    if len(argv) < 2:
        print(__doc__)
        return 2
    cmd = argv[1]
    if cmd == "parse":
        dump = argv[2]
        out = argv[argv.index("--out") + 1]
        os.makedirs(out, exist_ok=True)
        with open(dump, "rb") as fh:
            raw = fh.read()
        sections, report = parse(raw, ref_dir)
        for name, data in sections.items():
            with open(os.path.join(out, name + ".bin"), "wb") as fh:
                fh.write(data)
        report["dump_sha256"] = sha(raw)
        with open(os.path.join(out, "report.json"), "w") as fh:
            json.dump(report, fh, indent=1, default=list)
        ok = all(v["match"] for k, v in report["compare_with_decrypted"].items() if not v["private"])
        print("all public sections match decrypted/:", ok)
        print("PRIVATE output (contains serial):", out)
        return 0 if ok else 1
    if cmd == "synth":
        out = argv[2]
        layout = argv[argv.index("--layout") + 1] if "--layout" in argv else "A"
        seed = int(argv[argv.index("--seed") + 1]) if "--seed" in argv else 1
        raw, truth = build_synthetic(ref_dir, layout, "--relocate" in argv, seed)
        with open(out, "wb") as fh:
            fh.write(raw)
        print("wrote", out, "bad blocks:", truth["bad"])
        return 0
    if cmd == "majority":
        reads = []
        for p in argv[2:5]:
            with open(p, "rb") as fh:
                reads.append(fh.read())
        merged, diffs = majority3(*reads)
        with open(argv[argv.index("--out") + 1], "wb") as fh:
            fh.write(merged)
        print("pages that differed between reads:", len(diffs))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(_main(sys.argv))
