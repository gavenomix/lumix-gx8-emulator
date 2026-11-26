"""GX8 firmware emulator — Stage 2: run `program` from its reset vector.

Starts the real decrypted firmware at 0x20000 (ARM state, supervisor mode, IRQs masked) the way
loader3 hands over, and lets it run. Nothing is stubbed up front. Every access to memory that we
have not placed there is caught:

  * RAM-like addresses (below 0x40000000) are mapped on demand and counted;
  * everything else is treated as a hardware register: reads return a value from `MMIO_READS`
    (default 0), writes are swallowed, and both are logged per (address, pc).

The log is the to-do list of hardware we have to fake to get further.

Offline only. Nothing here talks to a camera.
Run:  C:\\Python314\\python -P tools/emu/gx8boot.py [--insns N] [--trace] [--json OUT]
"""
import argparse
import collections
import json
import os
import struct
import sys

from unicorn import (Uc, UcError, UC_ARCH_ARM, UC_MODE_ARM, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE,
                     UC_HOOK_MEM_UNMAPPED, UC_HOOK_BLOCK, UC_HOOK_CODE, UC_HOOK_INTR, UC_MEM_WRITE_UNMAPPED,
                     UC_MEM_READ_UNMAPPED, UC_MEM_FETCH_UNMAPPED, UC_PROT_ALL)
from unicorn.arm_const import (UC_ARM_REG_PC, UC_ARM_REG_CPSR, UC_ARM_REG_SP, UC_ARM_REG_LR,
                               UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3)

sys.path.insert(0, os.path.dirname(__file__))
from gx8emu import DEC, IMAGE, ROOT  # noqa: E402

DEFAULT_NAND = os.path.join(ROOT, 'body_backup', 'nand_v22', 'imageA_ecc.bin')
RESET = 0x00020004          # loader3 jumps here (literal at loader3+0x3D8); the word at 0x20000 is the IRQ jump
IDLE_WFI = 0x000A3B62
PAGE = 0x1000
RAM_LIMIT = 0x40000000          # below this: plain RAM, mapped on demand
RAM_ALIAS = 0x80000000          # the firmware also uses RAM at +0x80000000 (same memory)
RAM_SIZE = 0x20000000           # 512 MB backing store, visible at 0 and at RAM_ALIAS

# Hardware register reads that must not be 0 for the boot to go on. Filled in from the access
# log, one at a time, each with the reason. addr -> value or fn(boot, addr, size) -> value
MMIO_READS = {}


def _two_buffers():
    return [bytearray(), bytearray()]


def _no_reply(port, sent):
    return 0


class SerialPorts:
    """The seven serial (SPI-style) ports at 0x7f040000 + n*0x1000 (table at program 0x3bcac).

    Read from the driver FUN_0002b372: +4 bit 1 = start, +8 = data (write sends a byte, read takes
    a received byte), +0xC status: bit 0 ready, bit 1 room to send, bit 3 send blocked, bit 2 =
    a received byte is waiting. Every byte sent clocks one byte back. `reply(port, sent_so_far)`
    supplies that byte (default 0); transfers are kept in `log` as (port, sent, received).
    """
    BASE, END = 0x7F040000, 0x7F047000

    def __init__(self, reply=None):
        self.rx = collections.defaultdict(collections.deque)
        self.cur = collections.defaultdict(_two_buffers)
        self.log = []
        self.reply = reply or _no_reply

    def read(self, addr, size):
        port, off = (addr - self.BASE) >> 12, addr & 0xFFF
        if off == 0xC:
            return 3 | (4 if self.rx[port] else 0)
        if off == 8:
            return self.rx[port].popleft() if self.rx[port] else 0
        return None

    def write(self, addr, size, value):
        port, off = (addr - self.BASE) >> 12, addr & 0xFFF
        if off == 4 and value & 2:                     # start of a transfer
            if self.cur[port][0]:
                self.log.append((port, bytes(self.cur[port][0]), bytes(self.cur[port][1])))
            self.cur[port] = [bytearray(), bytearray()]
            self.rx[port].clear()
        elif off == 8:
            sent, got = self.cur[port]
            sent.append(value & 0xFF)
            b = self.reply(port, bytes(sent)) & 0xFF
            got.append(b)
            self.rx[port].append(b)

    def flush(self):
        for port, (sent, got) in self.cur.items():
            if sent:
                self.log.append((port, bytes(sent), bytes(got)))
        self.cur.clear()


class NandChip:
    """The NAND flash behind the controller at 0x60001000.

    Uses the controller model from test_mount_dupes.py (written from the driver's own register
    use; H1 = an erased page reads as "error", flag4 = 'data'). The chip contents come from a
    raw dump made by gx8_cbw.py (0x840 bytes per page). The image is trusted to be ECC-clean
    (use imageA_ecc.bin), so chunks are handed over as stored and never flagged bad.
    Erases and writes stay inside this model; the image file is opened read-only.
    """
    BASE, END = 0x60001000, 0x60001100

    def __init__(self, image_path):
        import test_mount_dupes as tm
        self.tm = tm
        self.image_path = image_path

        class Fast(tm.Nand):
            def chunk(self, page, c, erased_is_error):
                raw = self.pages.get(page)
                if raw is None:
                    return b'\xff' * 520, erased_is_error
                o = tm.STARTS[c]
                return (raw[o:o + 520] if c == 0 else raw[o:o + 512] + b'\xff' * 8), False

        self.nand = Fast()
        blank = b'\xff' * tm.PAGE
        with open(image_path, 'rb') as f:
            n = 0
            while True:
                raw = f.read(tm.PAGE)
                if len(raw) < tm.PAGE:
                    break
                if raw != blank:
                    self.nand.pages[n] = raw
                n += 1
        self.pages_total = n
        self.ctl = tm.Controller(self.nand, 'H1', 'data')
        self.page_reads = collections.Counter()
        q = self.ctl.queue

        def queue(page, c):
            if c == 0:
                self.page_reads[page] += 1
            q(page, c)
        self.ctl.queue = queue

    def read(self, addr, size):
        off = addr - self.BASE
        v = self.ctl.read(off)
        if off == 6:
            # bit 0 must be set or the early driver FUN_0002ba50 gives up with error 0x17
            # (0x2ba72-0x2ba8e). [INF] "controller ready". The FTL driver only tests bit 4.
            v |= 1
        return v

    def write(self, addr, size, value):
        self.ctl.write(addr - self.BASE, value)


class Boot:
    def __init__(self, trace=False, single_core=True, nand=None, preload_all=False):
        import ctypes
        self.uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
        try:
            from unicorn.arm_const import UC_CPU_ARM_CORTEX_A15
            self.uc.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_A15)
        except Exception:
            pass
        # The loaders leave VFP/NEON switched on (program's first FPU use at 0x3b1d4 has no
        # enable before it): CPACR cp10/cp11 full access, FPEXC.EN.
        from unicorn.arm_const import UC_ARM_REG_C1_C0_2, UC_ARM_REG_FPEXC
        self.uc.reg_write(UC_ARM_REG_C1_C0_2, self.uc.reg_read(UC_ARM_REG_C1_C0_2) | (0xF << 20))
        self.uc.reg_write(UC_ARM_REG_FPEXC, 0x40000000)
        # One block of host memory, seen at 0 and again at 0x80000000.
        self._ram = ctypes.create_string_buffer(RAM_SIZE)
        self.uc.mem_map_ptr(0, RAM_SIZE, UC_PROT_ALL, self._ram)
        self.uc.mem_map_ptr(RAM_ALIAS, RAM_SIZE, UC_PROT_ALL, self._ram)
        # Only `program` is placed in RAM (loader3's job). The plug-ins and the settings must
        # come out of the NAND model through the firmware's own code.
        for fn, base in (IMAGE if preload_all or not nand else IMAGE[:1]):
            self.uc.mem_write(base, open(os.path.join(DEC, fn), 'rb').read())
        self.trace = trace
        self.serial = SerialPorts()
        self.devices = [(SerialPorts.BASE, SerialPorts.END, self.serial)]
        self.nand = None
        if nand:
            self.nand = NandChip(nand)
            self.devices.append((NandChip.BASE, NandChip.END, self.nand))
        self.code_hooks = {}                    # addr -> fn(boot): small named boot helpers
        self.mmio = collections.OrderedDict()   # (addr, kind) -> {'n':count, 'pcs':set, 'vals':[]}
        self.mmio_pages = set()
        self.blocks = collections.Counter()
        self.last_blocks = collections.deque(maxlen=40)
        self.intrs = []
        self._same = 0
        self.stop_reason = None
        self.uc.hook_add(UC_HOOK_MEM_UNMAPPED, self._on_unmapped)
        self.uc.hook_add(UC_HOOK_BLOCK, self._on_block)
        self.uc.hook_add(UC_HOOK_INTR, self._on_intr)
        if single_core:
            self.hook(0x2C112, self._other_cores_ready)
        self.idle = False
        self.hook(IDLE_WFI, self._reached_idle)

    def _reached_idle(self, _=None):
        """The idle loop's `wfi` (0xA3B62): every task is waiting, the CPU sleeps until an
        interrupt. We have no interrupt source yet, so this is where Stage 2 ends."""
        self.idle = True
        self.stop_reason = 'reached the idle loop (wfi at %#x): kernel is up, all tasks waiting' % IDLE_WFI
        self.uc.emu_stop()

    def hook(self, addr, fn):
        """Call fn(self) each time the instruction at addr is about to run."""
        self.code_hooks[addr] = fn
        self.uc.hook_add(UC_HOOK_CODE, lambda uc, a, sz, _: fn(self), begin=addr, end=addr)

    def _other_cores_ready(self, _=None):
        """Stand-in for CPU cores 1-3 (we run core 0 only).

        Core 0 sets the release flag 0x1C00374 and then waits at 0x2C100-0x2C114 until the
        per-core state words 0x3D009C4/C8/CC are 0. On the camera each secondary core clears
        its own word (0x2C3A0-0x2C3AC) and then enters the scheduler. Here we clear them."""
        self.uc.mem_write(0x3D009C4, bytes(12))

    # ---- hooks -------------------------------------------------------
    def _pc(self):
        return self.uc.reg_read(UC_ARM_REG_PC)

    def _on_unmapped(self, uc, access, addr, size, value, _):
        if access == UC_MEM_FETCH_UNMAPPED:
            self.stop_reason = 'jumped to unmapped address %#x' % addr
            return False
        page = addr & ~(PAGE - 1)
        if page not in self.mmio_pages:
            self.mmio_pages.add(page)
            uc.mem_map(page, PAGE)
            uc.hook_add(UC_HOOK_MEM_READ, self._on_mmio_read, begin=page, end=page + PAGE - 1)
            uc.hook_add(UC_HOOK_MEM_WRITE, self._on_mmio_write, begin=page, end=page + PAGE - 1)
        # the hook for the new page does not fire for this first access: log it here
        if access == UC_MEM_WRITE_UNMAPPED:
            self._on_mmio_write(uc, access, addr, size, value, None)
        else:
            self._on_mmio_read(uc, access, addr, size, value, None)
        return True

    def _note(self, addr, kind, value):
        e = self.mmio.setdefault((addr, kind), {'n': 0, 'pcs': set(), 'vals': []})
        e['n'] += 1
        if len(e['pcs']) < 8:
            e['pcs'].add(self._pc())
        if value is not None and len(e['vals']) < 8 and value not in e['vals']:
            e['vals'].append(value)

    def _device(self, addr):
        for lo, hi, dev in self.devices:
            if lo <= addr < hi:
                return dev
        return None

    def _on_mmio_read(self, uc, access, addr, size, value, _):
        dev = self._device(addr)
        v = dev.read(addr, size) if dev else None
        if v is None:
            v = MMIO_READS.get(addr)
        if v is None:      # plain register: reads give back what was last written
            v = int.from_bytes(uc.mem_read(addr, size), 'little')
        if callable(v):
            v = v(self, addr, size)
        uc.mem_write(addr, (v & ((1 << (8 * size)) - 1)).to_bytes(size, 'little'))
        self._note(addr, 'R', v)

    def _on_mmio_write(self, uc, access, addr, size, value, _):
        dev = self._device(addr)
        if dev:
            dev.write(addr, size, value & ((1 << (8 * size)) - 1))
        self._note(addr, 'W', value & ((1 << (8 * size)) - 1))

    def _on_block(self, uc, addr, size, _):
        self.blocks[addr] += 1
        if self.last_blocks and self.last_blocks[-1] == addr and size <= 4:
            self._same += 1
            if self._same > 1000:          # "b ." = the firmware's own dead stop
                self.stop_reason = 'firmware parked itself in an endless loop at %#x' % addr
                uc.emu_stop()
        else:
            self._same = 0
        self.last_blocks.append(addr)
        if self.trace and self.blocks[addr] == 1:
            print('  new block %#010x' % addr)

    def _on_intr(self, uc, intno, _):
        self.intrs.append((self._pc(), intno))
        self.stop_reason = 'CPU exception %d at pc=%#x' % (intno, self._pc())
        uc.emu_stop()

    # ---- run ---------------------------------------------------------
    def run(self, insns):
        # loader3 hand-over state: ARM, SVC mode, IRQ+FIQ masked
        self.uc.reg_write(UC_ARM_REG_CPSR, 0xD3)
        try:
            self.uc.emu_start(RESET, 0xFFFFFFFC, count=insns)
            if self.stop_reason is None:
                self.stop_reason = 'instruction budget used up (%d)' % insns
        except UcError as e:
            if self.stop_reason is None:
                self.stop_reason = 'emulator error: %s' % e
        return self.stop_reason

    def report(self, top=60):
        uc = self.uc
        out = []
        out.append('STOP: %s' % self.stop_reason)
        out.append('pc=%#x lr=%#x sp=%#x cpsr=%#x r0-3=%s' % (
            self._pc(), uc.reg_read(UC_ARM_REG_LR), uc.reg_read(UC_ARM_REG_SP),
            uc.reg_read(UC_ARM_REG_CPSR),
            ' '.join('%#x' % uc.reg_read(r) for r in (UC_ARM_REG_R0, UC_ARM_REG_R1,
                                                       UC_ARM_REG_R2, UC_ARM_REG_R3))))
        out.append('distinct code blocks run: %d' % len(self.blocks))
        hot = self.blocks.most_common(6)
        out.append('hottest blocks: ' + ', '.join('%#x x%d' % h for h in hot))
        out.append('last blocks: ' + ' '.join('%#x' % b for b in list(self.last_blocks)[-12:]))
        out.append('hardware pages touched: %d' % len(self.mmio_pages))
        out.append('hardware accesses (addr kind count values pcs), first %d:' % top)
        for (addr, kind), e in list(self.mmio.items())[:top]:
            out.append('  %#010x %s x%-6d vals=%s pcs=%s' % (
                addr, kind, e['n'], ','.join('%#x' % v for v in e['vals']),
                ','.join('%#x' % p for p in sorted(e['pcs']))))
        if self.nand:
            c = self.nand.ctl
            out.append('NAND: %d page reads (%d distinct), erases=%s, unknown commands=%s, '
                       'fifo underflow=%d' % (sum(self.nand.page_reads.values()),
                                              len(self.nand.page_reads), c.erases[:10],
                                              c.unexpected[:10], c.underflow))
        self.serial.flush()
        out.append('serial transfers (port sent received): %d' % len(self.serial.log))
        for port, sent, got in self.serial.log[:40]:
            out.append('  port %d  %s -> %s' % (port, sent.hex(), got.hex()))
        return '\n'.join(out)

    def to_json(self):
        return {
            'stop': self.stop_reason, 'pc': self._pc(), 'blocks': len(self.blocks),
            'mmio': [{'addr': a, 'kind': k, 'n': e['n'], 'vals': e['vals'],
                      'pcs': sorted(e['pcs'])} for (a, k), e in self.mmio.items()],
        }


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--insns', type=lambda s: int(s, 0), default=20_000_000)
    ap.add_argument('--trace', action='store_true', help='print each new code block')
    ap.add_argument('--top', type=int, default=60)
    ap.add_argument('--nand', default=DEFAULT_NAND,
                    help='raw NAND dump, 0x840 B/page (default: body_backup imageA_ecc.bin)')
    ap.add_argument('--json')
    a = ap.parse_args()
    b = Boot(trace=a.trace, nand=a.nand if a.nand and os.path.exists(a.nand) else None)
    print('NAND image: %s' % (a.nand if b.nand else 'none (controller reads as 0)'))
    b.run(a.insns)
    print(b.report(a.top))
    if a.json:
        json.dump(b.to_json(), open(a.json, 'w'), indent=1)


if __name__ == '__main__':
    main()
