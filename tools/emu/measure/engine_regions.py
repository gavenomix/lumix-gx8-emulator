"""mmio_map on this Unicorn (2.1.4): the facts gx8smp.HW_MODE 'mmio' rests on. Measured
2026-11-21. Check 1 FAILS and is meant to: it shows that a region's callback sees the PC
of the block's start (the known difference named in gx8smp.py). Exit 1 for that reason.
Run: C:/Python314/python -P tools/emu/measure/engine_regions.py
"""
import ctypes
import struct
import sys
import time

from unicorn import (Uc, UcError, UC_ARCH_ARM, UC_MODE_ARM, UC_PROT_ALL, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE,
                     UC_HOOK_MEM_UNMAPPED)
from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_PC, UC_CPU_ARM_CORTEX_A15

HW = 0x7C100000
keep = []
ok = True


def check(name, cond, detail=''):
    global ok
    ok &= bool(cond)
    print('%-4s %s %s' % ('ok' if cond else 'FAIL', name, detail), flush=True)


def build():
    uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    uc.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_A15)
    ram = ctypes.create_string_buffer(0x200000)
    keep.append(ram)
    uc.mem_map_ptr(0, 0x200000, UC_PROT_ALL, ram)
    return uc


def asm(*words):
    return struct.pack('<%dI' % len(words), *words)


NOP = 0xE1A00000
# 0: nop  4: nop  8: ldr r1,[r0]  c: str r1,[r0,#4]  10: nop  14: b .
PROG = asm(NOP, NOP, 0xE5901000, 0xE5801004, NOP, 0xEAFFFFFE)

# ---- 1. the PC a callback sees: memory hook against mmio callback ----
uc = build()
hw = ctypes.create_string_buffer(0x1000)
uc.mem_map_ptr(HW, 0x1000, UC_PROT_ALL, hw)
pcs = []
uc.hook_add(UC_HOOK_MEM_READ, lambda uc, acc, addr, size, value, _: pcs.append(('r', uc.reg_read(UC_ARM_REG_PC))), begin=HW, end=HW + 0xFFF)
uc.hook_add(UC_HOOK_MEM_WRITE, lambda uc, acc, addr, size, value, _: pcs.append(('w', uc.reg_read(UC_ARM_REG_PC))), begin=HW, end=HW + 0xFFF)
uc.mem_write(0, PROG)
uc.reg_write(UC_ARM_REG_R0, HW)
uc.emu_start(0, 0x14)
print('     memory hooks see pc:', [(k, hex(p)) for k, p in pcs])
hook_pcs = pcs

uc = build()
pcs = []
seen = []


def rd(uc, off, size, _):
    pcs.append(('r', uc.reg_read(UC_ARM_REG_PC)))
    seen.append(('r', off, size))
    return 0x11223344


def wr(uc, off, size, value, _):
    pcs.append(('w', uc.reg_read(UC_ARM_REG_PC)))
    seen.append(('w', off, size, value))


uc.mmio_map(HW, 0x1000, rd, None, wr, None)
uc.mem_write(0, PROG)
uc.reg_write(UC_ARM_REG_R0, HW)
uc.emu_start(0, 0x14)
print('     mmio callbacks see pc:', [(k, hex(p)) for k, p in pcs], 'accesses', seen)
check('1. mmio callbacks see the same pc as the memory hooks', pcs == hook_pcs)
check('1b. read value reaches the guest, write value reaches the callback',
      uc.reg_read(UC_ARM_REG_R1) == 0x11223344 and seen[-1] == ('w', 4, 4, 0x11223344))

# ---- 2. sizes and offsets: ldrb [r0,#1], ldrh [r0,#2], strb r1,[r0,#3], strh r1,[r0,#6] ----
uc = build()
seen = []
uc.mmio_map(HW, 0x1000, rd, None, wr, None)
uc.mem_write(0, asm(0xE5D01001, 0xE1D030B2, 0xE5C01003, 0xE1C010B6, 0xEAFFFFFE))
uc.reg_write(UC_ARM_REG_R0, HW)
uc.emu_start(0, 0x10)
print('     byte / halfword accesses:', seen, 'r1=%#x r3=%#x' % (uc.reg_read(UC_ARM_REG_R1), uc.reg_read(UC_ARM_REG_R3)))
check('2. sizes 1 and 2 arrive with their own offset and size',
      [s[:3] for s in seen] == [('r', 1, 1), ('r', 2, 2), ('w', 3, 1), ('w', 6, 2)])

# ---- 3. a region mapped inside the "unmapped" hook: does the access then go to the callback? ----
for kind, prog in (('read', asm(0xE5901000, 0xE5901000, 0xEAFFFFFE)), ('write', asm(0xE5801000, 0xE5801000, 0xEAFFFFFE))):
    uc = build()
    seen = []
    events = []

    def on_unmapped(uc, access, addr, size, value, _):
        events.append('unmapped')
        uc.mmio_map(addr & ~0xFFF, 0x1000, rd, None, wr, None)
        return True
    uc.hook_add(UC_HOOK_MEM_UNMAPPED, on_unmapped)
    uc.mem_write(0, prog)
    uc.reg_write(UC_ARM_REG_R0, HW)
    uc.reg_write(UC_ARM_REG_R1, 0x77)
    try:
        uc.emu_start(0, 8)
        print('     first touch (%s): unmapped hook %d time(s), then callbacks %s' % (kind, len(events), [s[0] for s in seen]))
        check('3. %s: both accesses reach the callback, the first one once' % kind, len(events) == 1 and len(seen) == 2)
    except UcError as e:
        check('3. %s: map inside the unmapped hook' % kind, False, repr(e))

# ---- 4. emu_stop inside a callback; Python-side mem_read / mem_write of the region ----
uc = build()
seen = []


def rd_stop(uc, off, size, _):
    uc.emu_stop()
    return 5


uc.mmio_map(HW, 0x1000, rd_stop, None, wr, None)
uc.mem_write(0, PROG)
uc.reg_write(UC_ARM_REG_R0, HW)
uc.emu_start(0, 0x14)
print('     after emu_stop in the read callback: pc=%#x r1=%#x writes seen %d' % (
    uc.reg_read(UC_ARM_REG_PC), uc.reg_read(UC_ARM_REG_R1), len(seen)))
try:
    v = bytes(uc.mem_read(HW, 4))
    print('     uc.mem_read of the region gives', v.hex())
except UcError as e:
    print('     uc.mem_read of the region:', repr(e))

# ---- 5. speed: 300 regions; C-level callback through ctypes (as the C core would install) ----
uc = build()
n_calls = [0]
for i in range(300):
    uc.mmio_map(HW + 0x1000 * i, 0x1000, rd, None, wr, None)
LOOP_HW = asm(0xE5901000, 0xE5801004, 0xE2522001, 0x1AFFFFFB, 0xEAFFFFFE)
LOOP_LD = asm(0xE5901000, 0xE5901004, 0xE2522001, 0x1AFFFFFB, 0xEAFFFFFE)
EMPTY = asm(0xE1A01001, 0xE1A01001, 0xE2522001, 0x1AFFFFFB, 0xEAFFFFFE)


def t(uc, code, r0, n):
    uc.mem_write(0, code)
    uc.reg_write(UC_ARM_REG_R0, r0)
    uc.reg_write(UC_ARM_REG_R2, 100)
    uc.emu_start(0, 16)
    uc.reg_write(UC_ARM_REG_R2, n)
    t0 = time.perf_counter()
    uc.emu_start(0, 16)
    return time.perf_counter() - t0


e = t(uc, EMPTY, 0x10000, 3_000_000) / 3_000_000
ld = t(uc, LOOP_LD, 0x10000, 3_000_000) / 3_000_000
print('     with 300 mmio regions: RAM load %.1f ns' % ((ld - e) / 2 * 1e9))
del seen[:], pcs[:]
k = 20000
th = t(uc, LOOP_HW, HW + 0x1000 * 150, k)
print('     Python callbacks, region 150 of 300: %.2f us per access' % (th / (2 * k) * 1e6))

# the same with callbacks that are plain C functions (no Python): cost of the mmio path itself
import unicorn.unicorn_py3.unicorn as ucmod  # noqa: E402
uclib = ucmod.uclib
RD = ctypes.CFUNCTYPE(ctypes.c_uint64, ctypes.c_void_p, ctypes.c_uint64, ctypes.c_uint, ctypes.c_void_p)
WR = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_uint64, ctypes.c_uint, ctypes.c_uint64, ctypes.c_void_p)
msvcrt = ctypes.CDLL('msvcrt')
uc = build()
# abs(int) and labs stand in for "a C function": they take the first argument and return at once
c_rd = ctypes.cast(msvcrt.abs, ctypes.c_void_p)
c_wr = ctypes.cast(msvcrt.abs, ctypes.c_void_p)
uclib.uc_mmio_map.restype = ctypes.c_int
err = uclib.uc_mmio_map(uc._uch, ctypes.c_uint64(HW), ctypes.c_size_t(0x1000), c_rd, None, c_wr, None)
check('5. uc_mmio_map with C function pointers', err == 0, 'err %d' % err)
k = 2_000_000
th = t(uc, LOOP_HW, HW, k)
e2 = t(uc, EMPTY, HW, k)
print('     C callbacks: %.1f ns per register access (hooked RAM page today: about 26 load / 50 store + the C hook)' % ((th - e2) / (2 * k) * 1e9))
sys.exit(0 if ok else 1)
