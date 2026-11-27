"""NAND model that accepts WRITES, a way to make the booted firmware do a storage write, and
power cuts. Everything here is [EMU]: the page-program behaviour is OUR model, written from
the driver's own register use. Nothing here talks to a camera; nothing is written to one.

WHAT THE DRIVER DOES TO PROGRAM A PAGE  [OBS, program.bin, controller at 0x60001000]

  FTL path (FUN_0011ee18, called by the page writers FUN_001212d8 / FUN_00121172 and the page
  copy FUN_0011fab2). Before it: +0x10 = 0x80 (first NAND command), address in +0x14 / +0x16
  (FUN_0011ed90), +0x1A = 0x10 (second NAND command).  Then:
     +0x58 = 0, +0x0E |= 2, +0x30 |= 0x10 (write FIFO reset)
     push chunk 0 (0x104 halfwords = 512 data + 8 tag bytes) to +0x1C ; +0x30 |= 1
     push chunk 1                                                     ; +0x30 |= 1
     +0x02 = 0x208 ; +0x04 = 0x100 ; +0x04 = 0x180E | state[+0x32]   <- sequencer: chunk 0
     push chunk 2 ; +0x30 |= 1
     +0x02 = 0x200 ; +0x04 = 0x100 ; +0x04 = 0x1800                   <- chunk 1
     push chunk 3 ; +0x30 |= 1
     +0x04 = 0x100 ; +0x04 = 0x1800                                   <- chunk 2
     +0x30 |= 0x1000 ; +0x04 = 0x100 ; +0x04 = 0x7800                 <- chunk 3 + 10h
  between the steps it waits for +0x04 == 0, +0x30 bit 8 == 0 and bits 0-3 of +0x22.
  The driver never pushes ECC bytes on this path and the RAM page buffer has none (4 x 0x208
  bytes) => the controller makes the ECC itself [INF, strong]. Afterwards the caller sends
  NAND command 0x70 through sequencer command 0x8002 and tests +0x08 bit 0 (program failed).

  Raw path (FUN_001207ae, "dev 0" write 0x30ea62): +0x58 = 1, +0x02 = page size, one
  sequencer command 0x680E | state[+0x32], then the whole page is pushed in pieces of 0x216
  bytes (FUN_0011edce: wait for +0x22 bit 2 / bit 3 to be CLEAR, push, +0x30 |= 0x1000).
  The bytes go out as given: the caller supplies the ECC.

THE MODEL  (class WriteController, on top of test_mount_dupes.Controller)
  * 0x180E / 0x1800 / 0x1800 / 0x7800 each take one chunk (0x104 halfwords) from the write
    FIFO into a page register; 0x7800 programs the page. Stored format = the image format
    (0x840 bytes, layout B): chunk 0 = 512 data + 8 tag + 13 ECC + pad 0x00, chunks 1-3 =
    512 data + marker 0xFF + 13 ECC; ECC from tools/nand/gx8ecc.py. The pad and marker values
    are what every FTL-written page of the body's dump holds [HW for the values]. The 8 extra
    bytes the driver pushes with chunks 1-3 are dropped (length register 0x200) [INF].
  * a program can only clear bits: stored = old AND new (a page that was not blank ends up
    as the AND of both).
  * 0x680E (raw): the next `+0x02` bytes pushed are the page as given; the first 0x840 are
    kept (the image has no room for the 0x40-byte tail of the body's 0x880 page).
  * a program or erase never fails (status 0xE0), takes no time, is never torn - unless a
    tear is asked for (see below).
  * reads: every chunk is checked with gx8ecc (up to 8 wrong bits are corrected, as a BCH-8
    controller would); worse = the error bit (+0x42 bit 8), as for an erased chunk (H1).

POWER CUTS
  ctl.arm() starts numbering the sequencer commands (every write to +0x04). ctl.cut_after = n
  switches the "power" off right after command n: from then on the chip ignores everything.
  ctl.tear = (k, mode) tears the k-th page program after arm() and cuts the power there:
     'c0good' chunk 0 as it should be, chunks 1-3 random bytes   'allbad' all four random
     'blank'  nothing reached the page.
  The page register is lost in a cut: a page is in the chip only once 0x7800 was taken.
  ctl.journal lists every command with the change it made, so any cut point can be rebuilt
  from one run (prefix_pages).

MAKING THE FIRMWARE WRITE  (class Jobs)
  A task of the firmware's own kernel runs a list of calls (function, three arguments) and
  keeps the results. The task (free id 210) is created with the firmware's cre_tsk; cre_tsk
  must be called from a task, so the call is injected into a core's idle task while it sits
  in `wfi` (program counter moved to a 44-byte routine in unused RAM that calls cre_tsk and
  jumps back). This is a debugger-style injection, not something the camera does.

Run the self-check:  C:\\Python314\\python -P tools/emu/nandwrite.py    (encodings, model on
synthetic pages; no boot)
"""
import collections
import hashlib
import os
import random
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, '..', '..'))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, 'tools', 'nand'))
import gx8boot  # noqa: E402
import gx8smp  # noqa: E402
import test_mount_dupes as tm  # noqa: E402
import gx8ecc  # noqa: E402
from unicorn import UC_HOOK_CODE  # noqa: E402
from unicorn.arm_const import UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_SP  # noqa: E402

PAGE, PPB, STARTS = tm.PAGE, tm.PPB, tm.STARTS
BLOCKS = 1024
CHUNK_LEN = (0x216, 0x20E, 0x20E, 0x20E)
BLANK = b'\xff' * PAGE
REFERENCE_DIRS = ('body_backup', 'decrypted', 'firmware', 'key')      # never written to

# firmware addresses (program.bin, base 0x20000)
FTL_STATE = tm.STATE            # 0x1C79280
L2P = tm.L2P                    # u16[917]
FREEMAP = tm.FREEMAP
CRE_TSK, STA_TSK = 0x0002D7B8, 0x0002CB36
WAI_SEM, SIG_SEM, NAND_SEM = 0x00030E1C, 0x0002F69E, 0x8F
WRITE_SECTORS = 0x0030E914      # (first 512-byte sector, count, buffer) -> 0 / -1
READ_SECTORS = 0x0030E84E       # same arguments
READ_WINDOW = 0x0030EE86        # the plug-in loader's reader (0x40000000 + offset, dst, bytes)
RAW_WRITE = 0x0030EA62          # "dev 0" page write (page, count, buffer of 0x840 per page)
ALL_LOADED = 0x00151C00         # task 146 just behind its last set_flg(0x42): r0 = result
IDLE_AFTER_WFI = 0x000A3B64     # the idle tasks' `cpsie i` behind `wfi`
WINDOW = 0x40000000

# our own bytes in RAM the firmware does not use (checked to be zero before use)
# 0x0F000000 is far above everything the firmware touches in a boot (highest byte used after
# the plug-ins are up: below 0x05ED0000; the heaps around 0x01F80000 do grow). Whether the
# body has RAM there does not matter: this is emulator scaffolding.
CODE, CTSK, STATUS, JOBS, RESULTS = 0x0F000000, 0x0F000100, 0x0F000140, 0x0F000400, 0x0F002000
STACK, STACK_SIZE = 0x0F010000, 0x8000
BUF_W, BUF_R = 0x0F020000, 0x0F040000          # write data / read-back data (0x20000 each)
TASK_ID, TASK_PRIO = 210, 150
MAX_JOBS = 400

_CODE = None
_BCH = None


def code():
    global _CODE
    if _CODE is None:
        _CODE = tm.CODE
    return _CODE


def bch():
    global _BCH
    if _BCH is None:
        _BCH = gx8ecc.BCH8(code())
    return _BCH


# ---------------------------------------------------------------- page format
def build_page(chunks, wrong=None):
    """Four 520-byte chunks as the driver pushes them -> the 0x840 bytes the chip stores."""
    raw = bytearray(BLANK)
    for c, d in enumerate(chunks):
        if d is None or (wrong == 'dropchunk' and c == 2):
            continue
        o = STARTS[c]
        if c == 0:
            msg = bytes(d[:520])
            raw[o:o + 520] = msg
            raw[o + 520:o + 533] = code().ecc(0, msg).to_bytes(13, 'little')
            raw[o + 533] = 0
        else:
            msg = bytes(d[:512])
            raw[o:o + 512] = msg
            raw[o + 512] = 0xFF
            raw[o + 513:o + 526] = code().ecc(1, msg).to_bytes(13, 'little')
        if wrong == 'badecc' and c == 1:
            raw[o + 515] ^= 0xFF
            raw[o + 517] ^= 0xFF
    return bytes(raw)


def and_bytes(a, b):
    return (int.from_bytes(a, 'little') & int.from_bytes(b, 'little')).to_bytes(len(a), 'little')


def check_chunk(raw, c):
    """One stored chunk -> (520 bytes for the firmware, state, bits corrected).
    state: 'erased' | 'ok' | 'fixed' | 'bad'."""
    o, kind = STARTS[c], 0 if c == 0 else 1
    ml, eo = gx8ecc.KINDS[kind]
    msg, ecc = bytearray(raw[o:o + ml]), raw[o + eo:o + eo + 13]
    if gx8ecc.erased(msg, ecc):
        return b'\xff' * 520, 'erased', 0
    syn = code().ecc(kind, bytes(msg)) ^ int.from_bytes(ecc, 'little')
    state, n = 'ok', 0
    if syn:
        hit = code().single(kind, syn)
        fixes = [hit] if hit else bch().decode(kind, syn)
        if not fixes:
            state = 'bad'
        else:
            state, n = 'fixed', len(fixes)
            for where, byte, bit in fixes:
                if where == 'msg':
                    msg[byte] ^= 1 << bit
    return (bytes(msg) if c == 0 else bytes(msg) + b'\xff' * 8), state, n


def page_data(raw):
    """Stored page -> its 2048 data bytes as stored (no correction)."""
    return b''.join(raw[STARTS[c]:STARTS[c] + 512] for c in range(4))


def page_tag(raw):
    return bytes(raw[512:520])


# ---------------------------------------------------------------- controller
class WriteController(tm.Controller):
    """test_mount_dupes.Controller + page program (FTL and raw path), journal, power cut."""

    def __init__(self, nand, bit8='H1', flag4='data', wrong=None):
        super().__init__(nand, bit8, flag4)
        self.wrong = wrong
        self.wfifo = []             # halfwords written to +0x1C
        self.reg = None             # page register of a program in progress: [row, chunks]
        self.raw = None             # raw program in progress: [row, halfwords wanted]
        self.programs = []          # pages programmed (in order)
        self.power = True
        self.armed = False
        self.n = 0                  # sequencer commands since arm()
        self.n_prog = 0             # page programs since arm()
        self.cut_after = None
        self.tear = None            # (k, mode[, seed])
        self.journal = []           # dict(n, op, what, kind, page | block, data)
        self.cut_at = None          # journal entry at which the power went
        self.on_change = None       # fn(kind, page or block): cache invalidation of the chip

    # ---- power ----
    def arm(self):
        self.armed, self.n, self.n_prog, self.journal = True, 0, 0, []

    def _off(self, entry):
        self.power = False
        self.cut_at = entry

    # ---- registers ----
    def read(self, off):
        if off == 0x22 and self.raw is not None:
            return 0x0003                           # raw push: transfer buffers never full
        return super().read(off)

    def write(self, off, val):
        if not self.power:
            return
        if off == 0x1C:
            self.wfifo.append(val & 0xFFFF)
            if self.raw is not None and len(self.wfifo) >= self.raw[1]:
                self._raw_done()
            return
        if off == 0x30:
            self.r[off] = val
            if val & 0x10:
                self.wfifo = []                     # write FIFO reset
            return
        if off != 0x04:
            super().write(off, val)
            return
        op = val & ~0x70
        entry = {'n': self.n, 'op': val, 'what': '', 'kind': None}
        before_erases = len(self.erases)
        if op == 0x180E:
            self.r[off] = val
            self.reg = [self.row(), [None] * 4, 0]
            self._take(entry)
        elif op == 0x1800:
            self.r[off] = val
            self._take(entry)
        elif op == 0x7800:
            self.r[off] = val
            self._take(entry)
            self._commit(entry)
        elif op == 0x680E:
            self.r[off] = val
            if self.r.get(0x10) == 0x80 and self.r.get(0x1A) == 0x10 and self.r.get(0x58) == 1:
                self.raw = [self.row(), (self.r.get(0x02, 0) + 1) // 2]
                entry['what'] = 'raw program start, page %d' % self.raw[0]
                if len(self.wfifo) >= self.raw[1]:
                    self._raw_done(entry)
            else:
                self.unexpected.append(('raw?', self.r.get(0x10), self.r.get(0x1A), self.r.get(0x58)))
        else:
            super().write(off, val)
            entry['what'] = {0x100: 'idle', 0x78E: 'read page %d' % self.row(), 0x700: 'read next chunk',
                             0x8002: 'status', 0x8006: 'id', 0x001: 'init', 0x102: 'reset'}.get(op, '?')
            if len(self.erases) > before_erases:
                blk = self.erases[-1]
                entry.update(kind='erase', block=blk, what='erase block %d' % blk)
                if self.on_change:
                    self.on_change('erase', blk)
        if self.armed:
            self.journal.append(entry)
            if self.cut_after is not None and self.n == self.cut_after and self.power:
                self._off(entry)
            self.n += 1

    # ---- program ----
    def _take(self, entry):
        """One sequencer step of the FTL program: the next chunk leaves the write FIFO."""
        if self.reg is None:
            self.unexpected.append(('program step without start', entry['op']))
            return
        row, chunks, k = self.reg
        if len(self.wfifo) < 260 or k > 3:
            self.unexpected.append(('write FIFO short', len(self.wfifo), k))
            return
        hw, self.wfifo = self.wfifo[:260], self.wfifo[260:]
        chunks[k] = struct.pack('<260H', *hw)
        self.reg[2] = k + 1
        entry['what'] = 'program page %d: chunk %d to the page register' % (row, k)

    def _commit(self, entry):
        row, chunks, k = self.reg
        self.reg = None
        if k != 4 or self.r.get(0x10) != 0x80 or self.r.get(0x1A) != 0x10 or self.r.get(0x58, 0) != 0:
            self.unexpected.append(('program commit?', k, self.r.get(0x10), self.r.get(0x1A), self.r.get(0x58)))
            return
        new = build_page(chunks, self.wrong)
        self._store(row, new, entry, 'program page %d (block %d page %d)' % (row, row // PPB, row % PPB))

    def _raw_done(self, entry=None):
        row, want = self.raw
        self.raw = None
        hw, self.wfifo = self.wfifo[:want], self.wfifo[want:]
        data = struct.pack('<%dH' % want, *hw)[:PAGE].ljust(PAGE, b'\xff')
        if entry is None:                           # data arrived after the command (usual)
            entry = self.journal[-1] if self.armed and self.journal else {'n': -1, 'op': 0x680E}
        self._store(row, data, entry, 'raw program page %d' % row)

    def _store(self, row, new, entry, what):
        tear = None
        if self.armed and self.tear is not None and self.tear[0] == self.n_prog:
            tear = self.tear[1]
            rnd = random.Random(self.tear[2] if len(self.tear) > 2 else 1)
            new = torn(new, tear, rnd)
            what += ' TORN (%s)' % tear
        if self.armed:
            self.n_prog += 1
        if new is not None:
            old = self.nand.pages.get(row)
            stored = new if old is None else and_bytes(old, new)
            if stored == BLANK:
                self.nand.pages.pop(row, None)
            else:
                self.nand.pages[row] = stored
            if old is not None:
                what += ' OVER A PROGRAMMED PAGE'
                self.unexpected.append(('program over programmed page', row))
            entry.update(kind='program', page=row, data=self.nand.pages.get(row, BLANK))
        else:
            entry.update(kind='program', page=row, data=self.nand.pages.get(row, BLANK))
        entry['what'] = what
        self.programs.append(row)
        if self.on_change:
            self.on_change('program', row)
        if tear:
            self._off(entry)


def torn(page, mode, rnd):
    """A page program that was interrupted (our three stand-ins; a real chip can differ)."""
    if mode == 'blank':
        return None
    raw = bytearray(page)
    for c in ((1, 2, 3) if mode == 'c0good' else (0, 1, 2, 3)):
        n = CHUNK_LEN[c]
        raw[STARTS[c]:STARTS[c] + n] = bytes(rnd.randrange(256) for _ in range(n))
    return bytes(raw)


# ---------------------------------------------------------------- chip
class WritableChip(gx8boot.NandChip):
    """gx8boot.NandChip with the write model. Reads are ECC-checked (strict=True)."""
    wrong = None                    # class default, so that machine() can hand it over

    def __init__(self, image_path, strict=True, wrong=None, bit8='H1', flag4='data'):
        super().__init__(image_path)
        self.image_path = image_path
        wrong = wrong or type(self).wrong
        self.ctl = WriteController(self.nand, bit8, flag4, wrong)
        self.ctl.on_change = self._changed
        q = self.ctl.queue

        def queue(page, c):
            if c == 0:
                self.page_reads[page] += 1
            q(page, c)
        self.ctl.queue = queue
        self.ecc = {'chunks': 0, 'erased': 0, 'fixed': [], 'bad': []}
        self._seen = {}
        if strict:
            self.nand.chunk = self._chunk

    def _changed(self, kind, n):
        pages = range(n * PPB, (n + 1) * PPB) if kind == 'erase' else (n,)
        for p in pages:
            for c in range(4):
                self._seen.pop((p, c), None)

    def _chunk(self, page, c, erased_is_error):
        raw = self.nand.pages.get(page)
        if raw is None:
            return b'\xff' * 520, erased_is_error
        r = self._seen.get((page, c))
        if r is None:
            out, state, n = check_chunk(raw, c)
            self.ecc['chunks'] += 1
            if state == 'erased':
                self.ecc['erased'] += 1
            elif state == 'fixed':
                self.ecc['fixed'].append((page, c, n))
            elif state == 'bad':
                self.ecc['bad'].append((page, c))
            r = self._seen[(page, c)] = (out, state)
        if r[1] == 'erased':
            return r[0], erased_is_error
        return r[0], r[1] == 'bad'

    # ---- looking at the chip from outside (not through the firmware) ----
    def page(self, n):
        return self.nand.pages.get(n, BLANK)

    def block_state(self, blk):
        """-> dict: pages programmed, tag of page 0, chunks that fail the ECC."""
        used = [p for p in range(PPB) if blk * PPB + p in self.nand.pages]
        bad = []
        for p in used:
            for c in range(4):
                if check_chunk(self.page(blk * PPB + p), c)[1] == 'bad':
                    bad.append((p, c))
        return {'block': blk, 'programmed': len(used), 'first': used[0] if used else None,
                'last': used[-1] if used else None,
                'tag0': page_tag(self.page(blk * PPB)).hex() if used and used[0] == 0 else None,
                'bad_chunks': bad}

    def block_data(self, blk):
        return b''.join(page_data(self.page(blk * PPB + p)) for p in range(PPB))

    def digest(self):
        h = hashlib.sha256()
        for p in sorted(self.nand.pages):
            h.update(struct.pack('<I', p))
            h.update(self.nand.pages[p])
        return h.hexdigest()

    def save_image(self, path, overwrite=False):
        save_pages(self.nand.pages, path, overwrite)


def refuse_path(path):
    p = os.path.normcase(os.path.abspath(path))
    for d in REFERENCE_DIRS:
        ref = os.path.normcase(os.path.join(ROOT, d)) + os.sep
        if p.startswith(ref):
            raise ValueError('refusing to write under %s/ (reference data)' % d)


def save_pages(pages, path, overwrite=False):
    """Write a chip (dict page -> 0x840 bytes) as an image file gx8boot.NandChip can boot."""
    refuse_path(path)
    with open(path, 'wb' if overwrite else 'xb') as f:
        for start in range(0, BLOCKS * PPB, 4096):
            f.write(b''.join(pages.get(p, BLANK) for p in range(start, start + 4096)))


def load_pages(path):
    pages = {}
    with open(path, 'rb') as f:
        n = 0
        while True:
            raw = f.read(PAGE)
            if len(raw) < PAGE:
                break
            if raw != BLANK:
                pages[n] = raw
            n += 1
    return pages


def prefix_pages(base, journal, upto):
    """The chip after the journal entries with n <= upto (base = dict of pages; not changed)."""
    pages = dict(base)
    for e in journal:
        if e['n'] > upto:
            break
        if e['kind'] == 'program':
            if e['data'] == BLANK:
                pages.pop(e['page'], None)
            else:
                pages[e['page']] = e['data']
        elif e['kind'] == 'erase':
            for p in range(e['block'] * PPB, (e['block'] + 1) * PPB):
                pages.pop(p, None)
    return pages


def pages_digest(pages):
    h = hashlib.sha256()
    for p in sorted(pages):
        h.update(struct.pack('<I', p))
        h.update(pages[p])
    return h.hexdigest()


# ---------------------------------------------------------------- machine
def machine(image=None, wrong=None, **kw):
    """A Stage-3 machine whose chip is a WritableChip. gx8smp is not changed on disk: its
    name NandChip is pointed at our class while the machine is built."""
    image = image or gx8boot.DEFAULT_NAND
    orig = gx8smp.NandChip
    cls = type('Chip', (WritableChip,), {'wrong': wrong})
    gx8smp.NandChip = cls
    try:
        m = gx8smp.Machine(nand=image, **kw)
    finally:
        gx8smp.NandChip = orig
    m.loaded = {}

    def all_loaded(uc, addr, size, _):
        if 'r0' not in m.loaded:
            m.loaded['r0'], m.loaded['turn'] = uc.reg_read(UC_ARM_REG_R0), m.turn
    for c in m.cores:
        c.uc.hook_add(UC_HOOK_CODE, all_loaded, begin=ALL_LOADED, end=ALL_LOADED)
    return m


def boot(m, limit=900, settle=40):
    """Run until task 146 has completed event flag 0x42 (all five plug-ins loaded), then
    `settle` more turns. -> True when that happened inside `limit` turns."""
    m.run(limit, until=lambda mm: 'r0' in mm.loaded or dead(mm))
    if 'r0' not in m.loaded or dead(m):
        return False
    m.run(settle)
    return m.loaded['r0'] == 0 and not dead(m)


def dead(m):
    return [(c.n, c.state, c.why) for c in m.cores if c.state in ('dead', 'parked')]


def l2p(m):
    return struct.unpack('<917H', bytes(m.ram[L2P:L2P + 2 * 917]))


def free_bit(m, blk):
    w = int.from_bytes(m.ram[FREEMAP + 2 * (blk >> 4):FREEMAP + 2 * (blk >> 4) + 2], 'little')
    return (w >> (blk & 15)) & 1


def poke(m, addr, data):
    import ctypes
    ctypes.memmove(ctypes.addressof(m.ram) + addr, bytes(data), len(data))


def peek(m, addr, n):
    return bytes(m.ram[addr:addr + n])


# ---------------------------------------------------------------- jobs in a firmware task
# Thumb code, hand-assembled (checked with capstone in selfcheck()).
#   task:  push {r4,r5,r6,lr}; r4 = JOBS; r5 = RESULTS
#   loop:  r3 = [r4]; if 0 -> done; r0,r1,r2 = [r4+4..12]; blx r3; [r5++] = r0; r4 += 16; b loop
#   done:  [STATUS+4] = 1; pop {r4,r5,r6,pc}          (back into the kernel's task shell)
TASK_CODE = (bytes.fromhex('70b5' '074c' '074d' '2368' '33b1' '6068' 'a168' 'e268' '9847'
                           '01c5' '1034' 'f6e7' '0349' '0120' '4860' '70bd')
             + struct.pack('<III', JOBS, RESULTS, STATUS))
#   inject (entered in place of the idle task's `cpsie i` at 0xA3B64):
#          cpsie i; push {r0-r3,r12,lr}; r0 = id; r1 = [lit0]; r3 = [lit1]; blx r3;
#          [STATUS] = r0; pop {r0-r3,r12,lr}; pc = 0xA3B67
INJECT = 0x40


def inject_code(fn, arg):
    return (bytes.fromhex('62b6' '2de90f50') + bytes([TASK_ID, 0x20])
            + bytes.fromhex('0449' '054b' '9847' '0549' '0860' 'bde80f50' 'dff810f0' '0000')
            + struct.pack('<IIII', arg, fn | 1, STATUS, (IDLE_AFTER_WFI + 2) | 1))


class Jobs:
    """Run calls of firmware functions in a task of the firmware's own kernel."""

    def __init__(self, m):
        self.m = m
        self.created = False
        self.runs = 0
        for a, n in ((CODE, 0x3000), (STACK, STACK_SIZE), (BUF_W, 0x20000), (BUF_R, 0x20000)):
            if peek(m, a, n) != bytes(n):
                raise RuntimeError('RAM %#x..+%#x is not unused (not all zero)' % (a, n))

    def run(self, jobs, turns=3000, until=None):
        """jobs: list of (function address, a0, a1, a2). -> list of results (32-bit), or None
        when the task did not finish inside `turns` turns (or until(m) became true)."""
        m = self.m
        if len(jobs) > MAX_JOBS:
            raise ValueError('too many jobs')
        table = b''.join(struct.pack('<IIII', fn | 1, a0 & 0xFFFFFFFF, a1 & 0xFFFFFFFF, a2 & 0xFFFFFFFF)
                         for fn, a0, a1, a2 in jobs) + bytes(16)
        poke(m, JOBS, table)
        poke(m, RESULTS, bytes(4 * MAX_JOBS))
        poke(m, STATUS, struct.pack('<II', 0xEEEEEEEE, 0))
        poke(m, CODE, TASK_CODE)
        if not self.created:
            poke(m, CTSK, struct.pack('<IIIIII', 2, 0, CODE | 1, TASK_PRIO, STACK_SIZE, STACK))
            poke(m, CODE + INJECT, inject_code(CRE_TSK, CTSK))
        else:
            poke(m, CODE + INJECT, inject_code(STA_TSK, 0))
        state = {'injected': None}

        def cond(mm):
            if state['injected'] is None:
                for c in mm.cores:
                    if c.state == 'sleep' and c.pc() == IDLE_AFTER_WFI:
                        c.uc.reg_write(UC_ARM_REG_PC, (CODE + INJECT) | 1)    # | 1: stay in Thumb (an even PC write switches Unicorn to ARM; found 2026-11-27)
                        c.state, c.why = 'run', None
                        state['injected'] = (mm.turn, c.n, c.uc.reg_read(UC_ARM_REG_SP))
                        break
                return False
            if until and until(mm):
                return True
            return mm.u32(STATUS + 4) == 1 or bool(dead(mm))
        m.run(turns, until=cond)
        self.injected = state['injected']
        self.kernel_result = m.u32(STATUS)
        if self.kernel_result == 0:
            self.created = True
        self.runs += 1
        if m.u32(STATUS + 4) != 1:
            return None
        return list(struct.unpack('<%dI' % len(jobs), peek(m, RESULTS, 4 * len(jobs))))

    # ---- the calls used by the tests ----
    def write_sectors(self, sector, data, turns=3000, until=None):
        """FUN_0030e914(sector, count, buffer) between wai_sem(0x8F) and sig_sem(0x8F), as
        the firmware's own "dev 1" write FUN_0030e9bc does. -> result of FUN_0030e914
        (0 = done, 0xFFFFFFFF = error) or None (did not finish)."""
        assert len(data) % 512 == 0 and len(data) <= 0x20000
        poke(self.m, BUF_W, data)
        r = self.run([(WAI_SEM, NAND_SEM, 0, 0), (WRITE_SECTORS, sector, len(data) // 512, BUF_W),
                      (SIG_SEM, NAND_SEM, 0, 0)], turns, until)
        return None if r is None else r[1]

    def read_window(self, woff, n, per=None, turns=3000):
        """The plug-in loader's reader FUN_0030ee86(0x40000000 + woff, buffer, n) - it takes
        the NAND semaphore itself. per = bytes per call (default: one call). -> (list of
        results, data) or (None, data so far)."""
        assert n <= 0x20000
        per = per or n
        poke(self.m, BUF_R, b'\xEE' * n)
        jobs = [(READ_WINDOW, WINDOW + woff + o, BUF_R + o, min(per, n - o)) for o in range(0, n, per)]
        r = self.run(jobs, turns)
        return r, peek(self.m, BUF_R, n)


# ---------------------------------------------------------------- self-check (no boot)
def selfcheck(wrong=None):
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
    bad = []

    def chk(name, ok, detail=''):
        print('%-4s %-56s %s' % ('ok' if ok else 'FAIL', name, detail))
        if not ok:
            bad.append(name)
    want_task = ['push {r4, r5, r6, lr}', 'ldr r4, [pc, #0x1c]', 'ldr r5, [pc, #0x1c]', 'ldr r3, [r4]',
                 'cbz r3, #0xf000018', 'ldr r0, [r4, #4]', 'ldr r1, [r4, #8]', 'ldr r2, [r4, #0xc]',
                 'blx r3', 'stm r5!, {r0}', 'adds r4, #0x10', 'b #0xf000006', 'ldr r1, [pc, #0xc]',
                 'movs r0, #1', 'str r0, [r1, #4]', 'pop {r4, r5, r6, pc}']
    got = ['%s %s' % (i.mnemonic, i.op_str) for i in md.disasm(TASK_CODE[:0x20], CODE)]
    chk('task routine decodes as written', got == want_task, '' if got == want_task else str(got))
    want_inj = ['cpsie i', 'push.w {r0, r1, r2, r3, ip, lr}', 'movs r0, #0xd2', 'ldr r1, [pc, #0x10]',
                'ldr r3, [pc, #0x14]', 'blx r3', 'ldr r1, [pc, #0x14]', 'str r0, [r1]',
                'pop.w {r0, r1, r2, r3, ip, lr}', 'ldr.w pc, [pc, #0x10]']
    ic = inject_code(CRE_TSK, CTSK)
    got = ['%s %s' % (i.mnemonic, i.op_str) for i in md.disasm(ic[:0x1A], CODE + INJECT)]
    chk('inject routine decodes as written', got == want_inj, '' if got == want_inj else str(got))
    lits = struct.unpack('<IIII', ic[0x1C:0x2C])
    chk('inject literals where the code loads them', len(ic) == 0x2C and lits == (
        CTSK, CRE_TSK | 1, STATUS, 0xA3B67), '%s' % (['%#x' % x for x in lits],))

    # the model, driven the way FUN_0011ee18 drives it
    nand = tm.Nand()
    ctl = WriteController(nand, wrong=wrong)
    rnd = random.Random(5)
    data = bytes(rnd.randrange(256) for _ in range(2048))
    tag = bytes([0xDD, 0xFF, 0x00, 0x1C, 0xFF, 0xFF, 0xFF, 0xFF])
    chunks = [data[0:512] + tag] + [data[c * 512:(c + 1) * 512] + b'\xff' * 8 for c in (1, 2, 3)]

    def program(page, cut=None):
        w = ctl.write
        w(0x10, 0x80), w(0x14, page & 0xFFFF), w(0x16, page >> 16), w(0x1A, 0x10)
        w(0x58, 0), w(0x30, 0x10)
        for c in (0, 1):
            for h in struct.unpack('<260H', chunks[c]):
                w(0x1C, h)
            w(0x30, 1)
        w(0x02, 0x208), w(0x04, 0x100), w(0x04, 0x180E | 0x30)
        for h in struct.unpack('<260H', chunks[2]):
            w(0x1C, h)
        w(0x30, 1), w(0x02, 0x200), w(0x04, 0x100), w(0x04, 0x1800)
        for h in struct.unpack('<260H', chunks[3]):
            w(0x1C, h)
        w(0x30, 1), w(0x04, 0x100), w(0x04, 0x1800), w(0x30, 0x1000), w(0x04, 0x100), w(0x04, 0x7800)
        w(0x10, 0x70), w(0x04, 0x100), w(0x04, 0x8002)
    ctl.arm()
    program(5000)
    ref = tm.Nand()
    ref.program(5000, data, tag)                     # test_mount_dupes' own page builder
    chk('programmed page = the image format', nand.pages.get(5000) == ref.pages[5000])
    states = [check_chunk(nand.pages.get(5000, BLANK), c)[1] for c in range(4)]
    chk('all four chunks pass the ECC check', states == ['ok'] * 4, str(states))
    chk('no unknown command', not ctl.unexpected, str(ctl.unexpected))
    kinds = [(e['op'] & ~0x70, e['kind']) for e in ctl.journal]
    chk('journal: 10 commands, one program', len(kinds) == 10 and [k for _, k in kinds].count('program') == 1,
        ' '.join('%#x' % o for o, _ in kinds))
    # 8 wrong bits in one chunk are corrected, 9 are not
    raw = bytearray(nand.pages.get(5000, BLANK))
    for i in range(8):
        raw[STARTS[1] + 3 * i] ^= 1 << (i % 8)
    out, st, n = check_chunk(bytes(raw), 1)
    chk('8 wrong bits: corrected', st == 'fixed' and n == 8 and out[:512] == data[512:1024], '%s %d' % (st, n))
    raw[STARTS[1] + 100] ^= 0x10
    chk('9 wrong bits: reported bad', check_chunk(bytes(raw), 1)[1] == 'bad')
    # power cut before the last step: page stays blank
    ctl2 = WriteController(tm.Nand())
    ctl, save = ctl2, ctl
    ctl.arm()
    ctl.cut_after = 5                                # command 5 = the second 0x1800
    program(6000)
    chk('cut before 0x7800: page blank, power off', 6000 not in ctl.nand.pages and not ctl.power,
        'cut at command %s' % (ctl.cut_at and '%#x' % ctl.cut_at['op']))
    for mode, want in (('c0good', ['ok', 'bad', 'bad', 'bad']), ('allbad', ['bad'] * 4),
                       ('blank', ['erased'] * 4)):
        ctl = WriteController(tm.Nand())
        ctl.arm()
        ctl.tear = (0, mode)
        program(7000)
        st = [check_chunk(ctl.nand.pages.get(7000, BLANK), c)[1] for c in range(4)]
        chk('tear %-6s -> chunks %s' % (mode, want), st == want and not ctl.power, str(st))
    # program over a programmed page = AND
    ctl = save
    ctl.arm()
    chunks[1] = bytes(512) + b'\xff' * 8
    program(5000)
    chk('second program of a page is the AND of both', nand.pages[5000] != ref.pages[5000]
        and check_chunk(nand.pages[5000], 1)[1] == 'bad' and ('program over programmed page', 5000) in ctl.unexpected)
    # image round trip
    import tempfile
    path = os.path.join(tempfile.gettempdir(), 'nandwrite_selfcheck_%d.bin' % os.getpid())
    try:
        save_pages(nand.pages, path, overwrite=True)
        chk('image file round trip', load_pages(path) == nand.pages and os.path.getsize(path) == BLOCKS * PPB * PAGE)
    finally:
        if os.path.exists(path):
            os.remove(path)
    try:
        refuse_path(os.path.join(ROOT, 'body_backup', 'x.bin'))
        chk('refuses to write under body_backup/', False)
    except ValueError:
        chk('refuses to write under body_backup/', True)
    print('RESULT: %s' % ('PASS' if not bad else 'FAIL: ' + '; '.join(bad)))
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(selfcheck(sys.argv[sys.argv.index('--wrong') + 1] if '--wrong' in sys.argv else None))
