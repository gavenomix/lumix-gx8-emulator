"""The camera's own start-up chain in the emulator: loader1 -> loader2 -> loader3 -> `program`,
every stage read FROM THE CHIP MODEL by the stage before it (all [EMU]; test_boot_chain.py).

Until now the emulator began at `program`'s entry with `program` copied to RAM by us. Here one
CPU core starts where the chip maker's built-in start-up code (not in the firmware files, not
modelled) hands over: loader1's 4 KB at address 0, taken from the chip's first two pages, the
program counter at 0. From there the loaders' own code reads the chip through the same
controller model the main emulator uses. The run ends when the program counter reaches
`program`'s entry (0x20004) - loader3 has then read the first 128 KB of `program` to 0x20000
(the rest is read by `program` itself, see from_chip) - or when a loader stops (its own
endless loop, an exception, a jump into nothing).

What the chain does [OBS in the loaders' code + EMU]:
  loader1 (4 KB at 0)  works in a small memory inside the main chip (0x60008000 ..): reads
           6 KB from chip page 8 there, waits for the three other cores to check in, sets
           bits 11:8 of 0x7C15024C to 0xA - that memory is then seen at address 0 - jumps to 0.
  loader2, first 6 KB  pins, the power chip on serial port 2, a timer; reads the rest of
           loader2 to a second internal memory (0x7C180000).
  loader2, the rest    clocks and the memory chips' interface (waits for "locked" / "done"
           bits), reads loader3 into RAM (0x80000000), sets the field to 0xC - RAM at 0.
  loader3 (at 0)       more set-up, then one block of `program` to 0x20000 through the DMA
           controller (pl330.py), and the jump to 0x20004. A flag byte at 0x60009CF4 = 1
           (set by loader2 from the power chip's state) would skip the load: the wake-from-
           sleep path, RAM kept [OBS, not run here].

What is ours here: the hardware. Registers the loaders poll (clock / memory-controller
"ready" bits) answer from READS below, each entry with the reason it was added; all other
registers read back what was written. RAM is one block seen at 0 and at 0x80000000 from the
start (on the body the memory chips only work after loader3 has set them up).

Run:  C:/Python314/python -P tools/emu/gx8loader.py CHIP_IMAGE [--insns N (code blocks)] [--trace] [--log]
exit 0 = reached 0x20004 with the chip's first `program` block in RAM
"""
import collections
import ctypes
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, '..', '..'))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, '..', 'nand'))
from unicorn import (Uc, UcError, UC_ARCH_ARM, UC_MODE_ARM, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE,  # noqa: E402
                     UC_HOOK_MEM_UNMAPPED, UC_HOOK_BLOCK, UC_HOOK_INTR, UC_HOOK_CODE, UC_MEM_WRITE_UNMAPPED,
                     UC_MEM_FETCH_UNMAPPED, UC_PROT_ALL)
from unicorn.arm_const import (UC_ARM_REG_PC, UC_ARM_REG_CPSR, UC_ARM_REG_LR, UC_ARM_REG_SP,  # noqa: E402
                               UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3)
import gx8boot  # noqa: E402
import gx8smp  # noqa: E402
import nandwrite  # noqa: E402
import gx8nand  # noqa: E402
import pl330  # noqa: E402
from pl330 import Pl330  # noqa: E402,F401

PAGE = 0x1000
RAM_SIZE, RAM_ALIAS = 0x20000000, 0x80000000
PROGRAM_ENTRY = 0x20004
SRAM = (0x60008000, 0x60010000)
REMAP_REG, LOW_SIZE = 0x7C15024C, 0x8000
SCRATCH, RESET_REG = 0x7C015088, 0x7C015084     # four words that outlive a restart; the restart itself
SRAM2 = (0x7C180000, 0x7C1A0000)
CORE0_TURN, OTHER_TURN = 20000, 300      # code blocks per turn
# register reads that must give something for a loader to go on: addr -> value or fn(machine, addr)
READS = {
    # loader2 (its part at 0x7C180000, 0x7C180528-0x7C18054A): sets bit 5 of 0x7C01500C, then
    # reads 0x7C0150A8 up to 0x2000000 times until bit 5 is set, else returns -16 [OBS].
    # [INF: "the clock has locked".] Answer: bit 5 set.
    0x7C0150A8: 0x20,
    # loader2 0x7C180374-0x7C1803B2: writes (n << 8) | 2 to +0x44 of the two blocks 0x7C3C0000
    # and 0x7C3D0000, then waits (0x2000000 tries, else -64) for bit 16 of each one's +0x40
    # [OBS]. [INF: the two memory-chip interface blocks, "command done".] Answer: bit 16 set.
    # ... and loader2 0x7C18031A-0x7C18034A waits the same way for bit 2 of the same two
    # registers [OBS]. Answer: bits 16 and 2 set.
    # NOT modelled (review 2026-11-25): a third reader, loader2 0x7C180C16-0x7C180C2A, takes
    # bits 13:4 of the same registers as a NUMBER (28 times a run) and works out from it what
    # it writes to +0x18 / +0x1C [OBS; INF: a measured delay value]. It gets 0 here: that part
    # of loader2 runs blind, the flow is not affected.
    0x7C3C0040: 0x10004,
    0x7C3D0040: 0x10004,
    # loader3 0x22EA-0x230E: writes 0x114 to 0x7C03C802 and 0xA004 to 0x7C03C82E, then reads
    # the 16-bit register 0x7C03C836 until it is >= 0x1F70 [OBS]. [INF: a counter that runs
    # up, used as a delay.] Answer: a value that grows by 0x40 with every read.
    0x7C03C836: lambda m, addr: m.count_up(addr, 0x40) & 0xFFFF,
}


class Timers:
    """The timer blocks 0x7F020000 + k * 0x1000, two channels each (+0x00, +0x20): +4 is the
    present count, counting DOWN [OBS in `program`'s driver, gx8smp.Timers]. The loaders start
    channel 1 of block 0 without a load value (control 6, then | 0x80) and wait by reading its
    count again and again (loader2 0x6DC-0x6E4) [OBS + EMU]. Here: a free-running 32-bit down
    counter per channel that drops by STEP for every read. How long a wait takes is therefore
    ours; only that it ends is modelled."""
    BASE, END, STEP = 0x7F020000, 0x7F02D000, 2000

    def __init__(self):
        self.count = collections.defaultdict(int)
        self.reads = 0

    def read(self, addr, size):
        if addr & 0x1F == 4:
            ch = addr & ~0x1F
            self.count[ch] = (self.count[ch] - self.STEP) & 0xFFFFFFFF
            self.reads += 1
            return self.count[ch]
        return None

    def write(self, addr, size, value):
        if addr & 0x1F == 0:                    # a load value
            self.count[addr & ~0x1F] = value


class Loaders:
    def __init__(self, image, trace=False, strict=True, scratch=None):
        """scratch: the four words at 0x7C015088 - 0x7C015094 as a restart left them. The firmware
        writes {1, 0, 0, 0} there and then 0, 1 to 0x7C015084 when it restarts itself after
        an update (FUN_0016b2d4 -> 0x2E0046 / 0x2E0036) [OBS + EMU]; loader2 reads 0x7C015088
        when it decides between a cold start and a wake from sleep, and loader3 sets it to 0
        before it loads `program` [OBS]. None = all zero (a power-on)."""
        from unicorn.arm_const import UC_CPU_ARM_CORTEX_A15
        self.uc = uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
        try:
            uc.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_A15)
        except Exception:                                        # noqa: BLE001
            pass
        self._ram = ctypes.create_string_buffer(RAM_SIZE)
        uc.mem_map_ptr(0, RAM_SIZE, UC_PROT_ALL, self._ram)
        uc.mem_map_ptr(RAM_ALIAS, RAM_SIZE, UC_PROT_ALL, self._ram)
        # A small memory inside the main chip: loader1 puts its stack (0x6000A3F0), a routine
        # it copies (0x60009D00) and the pages it reads (0x60008000) there, before the memory
        # chips work [OBS loader1 + EMU]. Its true size is not known; 0x60008000 - 0x6000FFFF here.
        self._sram = ctypes.create_string_buffer(SRAM[1] - SRAM[0])
        uc.mem_map_ptr(SRAM[0], SRAM[1] - SRAM[0], UC_PROT_ALL, self._sram)
        # A second internal memory: the first part of loader2 loads the rest of the loaders'
        # code to 0x7C180000 and puts its stack at 0x7C19FF88 [EMU]; loader3 later builds the
        # page table there (notes/BODY_READ_liveview.md). Size taken: 0x7C180000 - 0x7C19FFFF.
        self._sram2 = ctypes.create_string_buffer(SRAM2[1] - SRAM2[0])
        uc.mem_map_ptr(SRAM2[0], SRAM2[1] - SRAM2[0], UC_PROT_ALL, self._sram2)
        self.chip = nandwrite.WritableChip(image, strict=strict)
        self.devices = [(self.chip.BASE, self.chip.END, self.chip)]
        # The serial ports and the chip on port 2 (power / clock chip), as the main emulator has
        # them (gx8boot.SerialPorts, gx8smp.PowerChip with the body's own readings): the first
        # part of loader2 talks to that chip before anything else [EMU: it waits at 0x48E for
        # the port's "ready" bit].
        self.dma = Pl330(lambda a, n: bytes(uc.mem_read(a, n)), lambda a, d: uc.mem_write(a, d), self._device)
        self.devices.append((Pl330.BASE, Pl330.END, self.dma))
        self.timers = Timers()
        self.devices.append((Timers.BASE, Timers.END, self.timers))
        self.power_chip = gx8smp.PowerChip()
        self.serial = gx8boot.SerialPorts(reply=self.power_chip.reply)
        self.devices.append((gx8boot.SerialPorts.BASE, gx8boot.SerialPorts.END, self.serial))
        self.devices.append((gx8smp.PowerChip.BASE, gx8smp.PowerChip.END, self.power_chip))
        # what the built-in start-up code leaves: loader1 (the first two pages' data) at 0
        first = nandwrite.page_data(self.chip.page(0)) + nandwrite.page_data(self.chip.page(1))
        uc.mem_write(0, first)
        self.loader1 = first
        self.trace = trace
        self.mmio = collections.OrderedDict()
        self.hw = {}                     # register page -> its bytes, one store for all cores
        self.low, self.remaps = 'ram', []          # what is seen at address 0 (see _remap)
        self.remap_field, self.remap_wanted = None, None
        self.counters = {}
        for k, word in enumerate(scratch or ()):
            off = (SCRATCH + 4 * k) & (PAGE - 1)
            self._store(SCRATCH)[off:off + 4] = word.to_bytes(4, 'little')
        self.mmio_pages = set()
        self.blocks = collections.Counter()
        self.last = collections.deque(maxlen=60)
        self.stages = []                 # (first block of a new code region, instructions so far)
        self._same = 0
        self.stop = None
        self.n_blocks = 0
        self.slice = 0                   # blocks core 0 has run in its present turn
        # The three other CPU cores. loader1's core 0 waits until each has written its byte
        # into a mailbox (0x60009CF0 = 0x01010100) [OBS + EMU], so they have to run. Each is a
        # CPU of its own on the same memory; it runs in short turns between core 0's.
        # Unicorn's core number is fixed at 0, so after every `mrc p15,0,rX,c0,c0,5` (read the
        # core number) a secondary gets its own number put into rX.
        self.others = []
        for n in (1, 2, 3):
            u = Uc(UC_ARCH_ARM, UC_MODE_ARM)
            try:
                u.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_A15)
            except Exception:                                    # noqa: BLE001
                pass
            u.mem_map_ptr(0, RAM_SIZE, UC_PROT_ALL, self._ram)
            u.mem_map_ptr(RAM_ALIAS, RAM_SIZE, UC_PROT_ALL, self._ram)
            u.mem_map_ptr(SRAM[0], SRAM[1] - SRAM[0], UC_PROT_ALL, self._sram)
            u.mem_map_ptr(SRAM2[0], SRAM2[1] - SRAM2[0], UC_PROT_ALL, self._sram2)
            st = {'n': n, 'uc': u, 'pc': 0, 'blocks': 0, 'turn': 0, 'where': collections.Counter(), 'dead': None}
            u.hook_add(UC_HOOK_MEM_UNMAPPED, self._unmapped_other, st)
            u.hook_add(UC_HOOK_CODE, self._code_other, st)
            u.hook_add(UC_HOOK_BLOCK, self._block_other, st)
            u.hook_add(UC_HOOK_INTR, self._intr_other, st)
            u.reg_write(UC_ARM_REG_CPSR, 0xD3)
            self.others.append(st)
        uc.hook_add(UC_HOOK_MEM_UNMAPPED, self._unmapped)
        uc.hook_add(UC_HOOK_BLOCK, self._block)
        uc.hook_add(UC_HOOK_INTR, self._intr)
        uc.hook_add(UC_HOOK_CODE, self._arrived, begin=PROGRAM_ENTRY, end=PROGRAM_ENTRY)

    def pc(self):
        return self.uc.reg_read(UC_ARM_REG_PC)

    def ram(self, addr, n):
        return bytes(self._ram[addr & (RAM_SIZE - 1):(addr & (RAM_SIZE - 1)) + n])

    # ---- hardware -----------------------------------------------------
    def _unmapped(self, uc, access, addr, size, value, _):
        if access == UC_MEM_FETCH_UNMAPPED:
            self.stop = 'jumped to an address with nothing there: %#x' % addr
            return False
        page = addr & ~(PAGE - 1)
        if page not in self.mmio_pages:
            self.mmio_pages.add(page)
            uc.mem_map(page, PAGE)
            uc.hook_add(UC_HOOK_MEM_READ, self._read, begin=page, end=page + PAGE - 1)
            uc.hook_add(UC_HOOK_MEM_WRITE, self._write, begin=page, end=page + PAGE - 1)
        if access == UC_MEM_WRITE_UNMAPPED:
            self._write(uc, access, addr, size, value, None)
        else:
            self._read(uc, access, addr, size, value, None)
        return True

    def _note(self, addr, kind, value):
        e = self.mmio.setdefault((addr, kind), {'n': 0, 'pcs': set(), 'vals': []})
        e['n'] += 1
        if len(e['pcs']) < 6:
            e['pcs'].add(self.pc())
        if len(e['vals']) < 6 and value not in e['vals']:
            e['vals'].append(value)

    def _device(self, addr):
        for lo, hi, dev in self.devices:
            if lo <= addr < hi:
                return dev
        return None

    def count_up(self, addr, step):
        self.counters[addr] = self.counters.get(addr, 0) + step
        return self.counters[addr]

    def _store(self, addr):
        return self.hw.setdefault(addr & ~(PAGE - 1), bytearray(PAGE))

    def _read(self, uc, access, addr, size, value, _):
        dev = self._device(addr)
        v = dev.read(addr, size) if dev else None
        if v is None:
            v = READS.get(addr)
        if callable(v):
            v = v(self, addr)
        if v is None:                   # a plain register: what was last written, by any core
            off = addr & (PAGE - 1)
            v = int.from_bytes(self._store(addr)[off:off + size], 'little')
        uc.mem_write(addr, (v & ((1 << (8 * size)) - 1)).to_bytes(size, 'little'))
        if uc is self.uc:
            self._note(addr, 'R', v)

    def _write(self, uc, access, addr, size, value, _):
        value &= (1 << (8 * size)) - 1
        dev = self._device(addr)
        if dev:
            dev.write(addr, size, value)
        off = addr & (PAGE - 1)
        self._store(addr)[off:off + size] = value.to_bytes(size, 'little')
        if addr == REMAP_REG and (value >> 8) & 0xF != self.remap_field:
            self.remap_field = self.remap_wanted = (value >> 8) & 0xF
            uc.emu_stop()                       # the switch itself is made between two runs (run())
        if uc is self.uc:
            self._note(addr, 'W', value)
        else:
            e = self.mmio.setdefault((addr, 'W by another core'), {'n': 0, 'pcs': set(), 'vals': []})
            e['n'] += 1
            if len(e['vals']) < 6 and value not in e['vals']:
                e['vals'].append(value)

    # ---- flow ---------------------------------------------------------
    def _block(self, uc, addr, size, _):
        self.n_blocks += 1
        self.slice += 1
        if self.slice > CORE0_TURN:
            self.resume = addr                              # (the PC read back after a stop asked
            uc.emu_stop()                                   # for here was 0 once: keep it ourselves)
        if self.n_blocks > self.limit:
            self.stop = 'block budget used up (%d) at %#x' % (self.limit, addr)
            self.resume = addr
            uc.emu_stop()
        first = self.blocks[addr] == 0
        self.blocks[addr] += 1
        if self.last and self.last[-1] == addr and size <= 4:
            self._same += 1
            if self._same > 2000:
                self.stop = 'the code parked itself in an endless loop at %#x' % addr
                uc.emu_stop()
        else:
            self._same = 0
        if first:
            region = addr >> 16
            if not self.stages or self.stages[-1][0] >> 16 != region:
                self.stages.append((addr, self.n_blocks))
            if self.trace:
                print('  new block %#010x' % addr)
        self.last.append(addr)

    def _remap(self, field):
        """What is seen at address 0. loader1 sets bits 11:8 of 0x7C15024C to 0xA, waits until
        it reads back, and jumps to 0 - where the 6 KB it has just read into the internal
        memory at 0x60008000 must then be [OBS loader1 0x60009D5C-0x60009E70; INF that the
        field does it: nothing else is done between the read and the jump]. So: field 0xA =
        the internal memory's first part at 0; anything else = normal memory at 0. The
        length shown at 0 is OURS (LOW_SIZE); each change is kept in self.remaps."""
        want = 'sram' if field == 0xA else 'ram'
        self.remaps.append((self.n_blocks, field, want))
        if want == self.low:
            return
        self.low = want
        for u in [self.uc] + [st['uc'] for st in self.others]:
            u.mem_unmap(0, LOW_SIZE)
            if want == 'sram':
                u.mem_map_ptr(0, LOW_SIZE, UC_PROT_ALL, self._sram)
            else:
                u.mem_map_ptr(0, LOW_SIZE, UC_PROT_ALL, self._ram)

    # ---- the other cores ----------------------------------------------
    def _unmapped_other(self, uc, access, addr, size, value, st):
        if access == UC_MEM_FETCH_UNMAPPED:
            st['dead'] = 'jumped to %#x' % addr
            return False
        page = addr & ~(PAGE - 1)
        uc.mem_map(page, PAGE)                              # registers are shared: same handlers
        uc.hook_add(UC_HOOK_MEM_READ, self._read, begin=page, end=page + PAGE - 1)
        uc.hook_add(UC_HOOK_MEM_WRITE, self._write, begin=page, end=page + PAGE - 1)
        if access == UC_MEM_WRITE_UNMAPPED:
            self._write(uc, access, addr, size, value, None)
        else:
            self._read(uc, access, addr, size, value, None)
        return True

    def _code_other(self, uc, addr, size, st):
        prev = st.get('prev')
        if prev is not None:                                # the instruction before read the core number
            uc.reg_write(UC_ARM_REG_R0 + prev, (uc.reg_read(UC_ARM_REG_R0 + prev) & ~0xFF) | st['n'])
            st['prev'] = None
        if size == 4:
            w = int.from_bytes(uc.mem_read(addr, 4), 'little')
            if w & 0xFFFF0FFF == 0xEE100FB0:                # mrc p15, 0, rX, c0, c0, 5
                st['prev'] = (w >> 12) & 15

    def _block_other(self, uc, addr, size, st):
        st['blocks'] += 1
        st['turn'] += 1
        st['where'][addr] += 1
        if st['turn'] > OTHER_TURN:
            st['resume'] = addr
            uc.emu_stop()

    def _intr_other(self, uc, intno, st):
        st['dead'] = 'CPU exception %d at %#x' % (intno, uc.reg_read(UC_ARM_REG_PC))
        uc.emu_stop()

    def _run_others(self):
        for st in self.others:
            if st['dead']:
                continue
            u = st['uc']
            st['turn'] = 0
            st.pop('resume', None)
            thumb = (u.reg_read(UC_ARM_REG_CPSR) >> 5) & 1
            try:
                u.emu_start(st['pc'] | thumb, 0xFFFFFFF0)
            except UcError as e:
                st['dead'] = st['dead'] or 'emulator error %s at %#x' % (e, u.reg_read(UC_ARM_REG_PC))
            st['pc'] = st.pop('resume', None) or u.reg_read(UC_ARM_REG_PC)

    def _intr(self, uc, intno, _):
        self.stop = 'CPU exception %d at %#x (lr %#x)' % (intno, self.pc(), uc.reg_read(UC_ARM_REG_LR))
        uc.emu_stop()

    def _arrived(self, uc, addr, size, _):
        self.stop = 'reached program'
        uc.emu_stop()

    def run(self, insns=60_000_000):
        self.uc.reg_write(UC_ARM_REG_CPSR, 0xD3)            # supervisor mode, interrupts masked
        self.limit = insns
        self.next_pc = 0
        return self.run_on()

    def run_on(self):
        """Go on from where core 0 stands (after run(), or after a stop that was only the
        block budget: set .stop = None and a new .limit first)."""
        if getattr(self, 'next_pc', None) is None:
            self.uc.reg_write(UC_ARM_REG_CPSR, 0xD3)
            self.next_pc = 0
        try:
            pc = self.next_pc
            while self.stop is None:
                self.slice = 0
                thumb = (self.uc.reg_read(UC_ARM_REG_CPSR) >> 5) & 1
                self.resume = None
                self.uc.emu_start(pc | thumb, 0xFFFFFFF0)   # no count=: that mode is very slow
                pc = self.resume if self.resume is not None else self.pc()
                self.next_pc = pc
                if self.remap_wanted is not None:
                    self._remap(self.remap_wanted)
                    self.remap_wanted = None
                    continue
                if self.stop is None:
                    self._run_others()
        except UcError as e:
            if self.stop is None:
                self.stop = 'emulator error %s at %#x' % (e, self.pc())
        return self.stop

    def report(self, log=False):
        out = ['stopped: %s' % self.stop,
               'code regions entered (first block, blocks run before it): %s' % ', '.join(
                   '%#x @%d' % s for s in self.stages[:40]),
               'last blocks: %s' % ' '.join('%#x' % b for b in list(self.last)[-12:]),
               'registers: r0 %#x r1 %#x r2 %#x r3 %#x sp %#x lr %#x' % tuple(
                   self.uc.reg_read(r) for r in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3,
                                                 UC_ARM_REG_SP, UC_ARM_REG_LR)),
               'address 0 switched (blocks run, field, shows): %s' % self.remaps,
               'chip: %d page reads (%d different pages), first pages read: %s' % (
                   sum(self.chip.page_reads.values()), len(self.chip.page_reads),
                   ' '.join(str(p) for p in list(self.chip.page_reads)[:24])),
               'chip: unknown commands %s, ECC bad %s, programs %d, erases %d' % (
                   self.chip.ctl.unexpected[:6], self.chip.ecc['bad'][:6], len(self.chip.ctl.programs),
                   len(self.chip.ctl.erases))]
        for st in self.others:
            out.append('core %d: %d blocks, now at %#x%s; most run: %s' % (
                st['n'], st['blocks'], st['pc'], ' DEAD: %s' % st['dead'] if st['dead'] else '',
                ' '.join('%#x:%d' % kv for kv in st['where'].most_common(3))))
        out.append('DMA controller: %d programs run, %d bytes stored, not modelled: %s' % (
            len(self.dma.starts), sum(x[2] for x in self.dma.starts), self.dma.unknown[:5]))
        self.serial.flush()
        out.append('serial transfers: %d; first: %s' % (len(self.serial.log), ' | '.join(
            'port %d %s -> %s' % (pt, a.hex(), b.hex()) for pt, a, b in self.serial.log[:10])))
        pages = collections.Counter()
        for (addr, kind), e in self.mmio.items():
            pages[addr & ~0xFFF] += e['n']
        out.append('hardware pages touched: %s' % ' '.join('%x:%d' % kv for kv in sorted(pages.items())))
        if log:
            for (addr, kind), e in self.mmio.items():
                out.append('  %#010x %s x%-7d vals=%s pcs=%s' % (
                    addr, kind, e['n'], ','.join('%#x' % v for v in e['vals']),
                    ','.join('%#x' % p for p in sorted(e['pcs']))))
        return '\n'.join(out)



def from_chip(m, log=None, wrong=None, scratch=None):
    """Start a gx8smp.Machine FROM ITS CHIP: run the loaders on the machine's chip image, give
    the machine the DMA controller (pl330.attach) and replace its RAM by what the loaders
    left - loader3 at 0 and the first 128 KB of `program` at 0x20000; the firmware reads the
    rest of `program` itself. Call it right after the machine is built, before it runs.
    The hand-over is ours: the machine keeps its own start state for the four cores and its
    own hardware models. Of the register state the loaders left, the four words at 0x7C015088
    are carried over: loader3 leaves "the last program block I loaded" (4) in the first, and
    `program`'s early driver goes on from the block after it - without the word it loads all
    72 blocks again, over its own running first block (found by the review of 2026-11-25:
    18,432 DMA programs instead of 18,176). The loaders' other register words made no
    difference in 1,500 turns when carried (the reviewer's runs) and are not carried.
    scratch: see Loaders (the words a restart leaves; None = a power-on).
    wrong (for the test): 'nodma' leaves the controller out; 'nocarry' the four words.
    -> the Loaders object (its .stop says how the chain ended). Raises when it did not reach
    `program`."""
    ld = Loaders(m.nand.image_path, scratch=scratch)
    ld.run()
    if log:
        log('loaders: %s; %d chip page reads' % (ld.stop, sum(ld.chip.page_reads.values())))
    if ld.stop != 'reached program':
        raise RuntimeError('the loaders did not reach program: %s' % ld.stop)
    first = b''.join(nandwrite.page_data(ld.chip.page(4 * nandwrite.PPB + p)) for p in range(nandwrite.PPB))
    if ld.ram(0x20000, len(first)) != first:
        raise RuntimeError('the loaders reached program, but RAM 0x20000 is not block 4 of the chip')
    if wrong != 'nodma':
        pl330.attach(m)
    n = min(len(m.ram), len(ld._ram))
    ctypes.memmove(ctypes.addressof(m.ram), ctypes.addressof(ld._ram), n)
    if wrong != 'nocarry':
        left, off = ld._store(SCRATCH), SCRATCH & (PAGE - 1)
        page = m.hw_page(SCRATCH & ~(PAGE - 1))
        for k in range(16):
            page[off + k] = bytes([left[off + k]])
    m.started_from_chip = True
    return ld


def main():
    image = os.path.abspath(sys.argv[1])
    insns = int(sys.argv[sys.argv.index('--insns') + 1]) if '--insns' in sys.argv else 60_000_000
    m = Loaders(image, trace='--trace' in sys.argv)
    m.run(insns)
    print(m.report(log='--log' in sys.argv))
    ok = False
    if m.stop == 'reached program':
        # loader3 loads ONE block: the first 128 KB of `program` (the block of the program
        # area whose page-0 tag is 'Y' and whose number is 0). Compared with the chip's pages.
        first = b''.join(nandwrite.page_data(m.chip.page(4 * nandwrite.PPB + p)) for p in range(nandwrite.PPB))
        got = m.ram(0x20000, len(first))
        diff = sum(1 for a, b in zip(got, first) if a != b)
        print('RAM 0x20000 - 0x3FFFF against block 4 of the chip: %d of %d bytes differ' % (diff, len(first)))
        ok = diff == 0
    print('RESULT: %s' % ('PASS' if ok else 'FAIL'))
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
