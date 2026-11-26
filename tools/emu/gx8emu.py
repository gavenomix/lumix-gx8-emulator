"""GX8 firmware emulator — Stage 1 harness (run single functions).

Loads the decrypted firmware as one contiguous image (program @0x20000 ... postboot5
@0x1360000), applies program's scatter-load copies (notes/load_addresses.md CORRECTION),
optionally loads EEPROM mirrors (eep_ow @0x40000 / 0x44800, eep_adjfix @0x49000), and calls
a function with a fake return address. Every memory write is checked against an allow-list
so a test can prove a code path is read-only.

Offline only. Nothing here talks to a camera. Run with: C:\\Python314\\python -P <script>
"""
import os
import struct

from unicorn import (Uc, UcError, UC_ARCH_ARM, UC_MODE_ARM, UC_HOOK_MEM_WRITE,
                     UC_HOOK_MEM_UNMAPPED, UC_HOOK_CODE, UC_MEM_WRITE_UNMAPPED,
                     UC_MEM_READ_UNMAPPED, UC_MEM_FETCH_UNMAPPED)
from unicorn.arm_const import (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3,
                               UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_CPSR)

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
DEC = os.path.join(ROOT, 'decrypted')

IMAGE = [  # (file, image base)
    ('program.bin', 0x00020000),
    ('postboot1.bin', 0x00920000),
    ('postboot2.bin', 0x00CC0000),
    ('postboot3.bin', 0x01320000),
    ('postboot4.bin', 0x01340000),
    ('postboot5.bin', 0x01360000),
]
SCATTER = [  # (load/image addr, exec addr, size) — program region table @0x3c2c0
    (0x0003C464, 0x01C00000, 0x414),       # fast code
    (0x007523CC, 0x01C20000, 0x6C388),     # program RW .data
    (0x00C44C3C, 0x03E00000, 0x6DC18),     # postboot1 tail
    (0x00FF9FC8, 0x04020000, 0x24FD00),    # postboot2 tail
    (0x014B11E4, 0x04864000, 0x2B5C0),     # postboot5 tail
]
REGIONS = [  # (base, size) mapped as RAM
    (0x00000000, 0x02000000),   # image + RW exec + system RAM 0x1Exxxxx
    (0x03C00000, 0x01000000),   # plug-in tails
    (0x0E000000, 0x00100000),   # emulator stack
    (0x0EF00000, 0x00001000),   # magic return page
    (0x15000000, 0x01000000),   # big work buffers (0x151D9D00 ...)
    (0x17800000, 0x00800000),   # koutei buffer area
]
STACK_TOP = 0x0E0FFF00
MAGIC_RET = 0x0EF00000


class Emu:
    def __init__(self, eep_ow=None, eep_adjfix=None):
        self.uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
        try:  # Cortex-A15 model: Thumb-2, UDIV, VFPv4/NEON like the GX8's Cortex-A7
            from unicorn.arm_const import UC_CPU_ARM_CORTEX_A15
            self.uc.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_A15)
        except Exception:
            pass
        # enable VFP/NEON: CPACR cp10/cp11 full access, FPEXC.EN
        from unicorn.arm_const import UC_ARM_REG_C1_C0_2, UC_ARM_REG_FPEXC
        self.uc.reg_write(UC_ARM_REG_C1_C0_2, self.uc.reg_read(UC_ARM_REG_C1_C0_2) | (0xF << 20))
        self.uc.reg_write(UC_ARM_REG_FPEXC, 0x40000000)
        for base, size in REGIONS:
            self.uc.mem_map(base, size)
        for fn, base in IMAGE:
            self.uc.mem_write(base, open(os.path.join(DEC, fn), 'rb').read())
        for load, exe, size in SCATTER:
            self.uc.mem_write(exe, bytes(self.uc.mem_read(load, size)))
        # 0x40000.. is RAM reused for the settings mirrors after scatter-load
        if eep_ow is not None:
            self.uc.mem_write(0x40000, eep_ow)
            self.uc.mem_write(0x44800, eep_ow)
        if eep_adjfix is not None:
            self.uc.mem_write(0x49000, eep_adjfix)
        self.uc.mem_write(MAGIC_RET, b'\xfe\xe7' * 8)  # thumb "b ." (never reached)
        self.writes = []          # (pc, addr, size, value) outside the allow-list
        self.allow = []           # (lo, hi) ranges where writes are expected
        self.stubs = {}           # Thumb addr -> python fn(emu) returning r0 (patched to bx lr)
        self._patched = set()
        self.unmapped = []
        self.uc.hook_add(UC_HOOK_MEM_WRITE, self._on_write)
        self.uc.hook_add(UC_HOOK_MEM_UNMAPPED, self._on_unmapped)
        self.uc.hook_add(UC_HOOK_CODE, self._on_code)

    # ---- hooks -------------------------------------------------------
    def _on_write(self, uc, access, addr, size, value, _):
        if STACK_TOP - 0x100000 <= addr < STACK_TOP + 0x100:
            return
        for lo, hi in self.allow:
            if lo <= addr < hi:
                return
        self.writes.append((uc.reg_read(UC_ARM_REG_PC), addr, size, value))

    def _on_unmapped(self, uc, access, addr, size, value, _):
        kind = {UC_MEM_WRITE_UNMAPPED: 'W', UC_MEM_READ_UNMAPPED: 'R',
                UC_MEM_FETCH_UNMAPPED: 'X'}.get(access, '?')
        self.unmapped.append((uc.reg_read(UC_ARM_REG_PC), kind, addr))
        return False  # stop

    def _on_code(self, uc, addr, size, _):
        if addr == MAGIC_RET:
            uc.emu_stop()
            return
        fn = self.stubs.get(addr)
        if fn is not None:
            if addr not in self._patched:  # first hit: patch a Thumb "bx lr" and rerun
                self._patched.add(addr)
                uc.mem_write(addr, b'\x70\x47')
            r0 = fn(self)
            uc.reg_write(UC_ARM_REG_R0, (r0 or 0) & 0xFFFFFFFF)

    # ---- helpers -----------------------------------------------------
    def _set_pc(self, addr):
        cpsr = self.uc.reg_read(UC_ARM_REG_CPSR)
        if addr & 1:
            self.uc.reg_write(UC_ARM_REG_CPSR, cpsr | 0x20)
        else:
            self.uc.reg_write(UC_ARM_REG_CPSR, cpsr & ~0x20)
        self.uc.reg_write(UC_ARM_REG_PC, addr & ~1)

    def reg(self, n):
        return self.uc.reg_read([UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3][n])

    def read(self, addr, n):
        return bytes(self.uc.mem_read(addr, n))

    def u32(self, addr):
        return struct.unpack('<I', self.read(addr, 4))[0]

    def call(self, addr, args=(), thumb=True, max_insns=50_000_000):
        """Call a firmware function. addr without the thumb bit; returns r0."""
        for a in self.stubs:  # patch stubs to Thumb "bx lr" before translation
            if a & 1:
                raise ValueError('stub address %#x has the Thumb bit set; use the even address' % a)
            if a not in self._patched:
                self._patched.add(a)
                self.uc.mem_write(a, b'\x70\x47')
        regs = [UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3]
        sp = STACK_TOP
        extra = list(args[4:])
        sp -= 4 * len(extra)
        for i, v in enumerate(extra):
            self.uc.mem_write(sp + 4 * i, struct.pack('<I', v & 0xFFFFFFFF))
        for r, v in zip(regs, args[:4]):
            self.uc.reg_write(r, v & 0xFFFFFFFF)
        self.uc.reg_write(UC_ARM_REG_SP, sp)
        self.uc.reg_write(UC_ARM_REG_LR, MAGIC_RET | 1)
        start = addr | (1 if thumb else 0)
        try:
            self.uc.emu_start(start, MAGIC_RET, count=max_insns)
        except UcError as e:
            raise RuntimeError('emulation error %s at pc=%#x; unmapped=%s' % (
                e, self.uc.reg_read(UC_ARM_REG_PC), self.unmapped[-3:])) from None
        pc = self.uc.reg_read(UC_ARM_REG_PC)
        if pc != MAGIC_RET:  # ran out of instructions: the function did NOT return
            raise RuntimeError('call %#x did not return within %d instructions (pc=%#x)' % (
                addr, max_insns, pc))
        return self.uc.reg_read(UC_ARM_REG_R0)
