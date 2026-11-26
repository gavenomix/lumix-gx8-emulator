"""What one RAM load and one RAM store cost on this Unicorn (2.1.4), with and without the
memory hooks the emulator had until 2026-11-21, and on pages with and without execute
right. Measured 2026-11-21: load 2 ns (26 ns with a read hook), store 38-58 ns. The last
part (a hook that opens a page for code) crashes the engine: kept as found.
Run: C:/Python314/python -P tools/emu/measure/engine_ram_cost.py
"""
import ctypes
import struct
import time

from unicorn import (Uc, UC_ARCH_ARM, UC_MODE_ARM, UC_PROT_ALL, UC_PROT_READ, UC_PROT_WRITE,
                     UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE, UC_HOOK_MEM_FETCH_PROT, UC_HOOK_MEM_UNMAPPED)
from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_PC, UC_CPU_ARM_CORTEX_A15

LD_LD = struct.pack('<5I', 0xE5901000, 0xE5901004, 0xE2522001, 0x1AFFFFFB, 0xEAFFFFFE)
ST_ST = struct.pack('<5I', 0xE5801000, 0xE5801004, 0xE2522001, 0x1AFFFFFB, 0xEAFFFFFE)
EMPTY = struct.pack('<5I', 0xE1A01001, 0xE1A01001, 0xE2522001, 0x1AFFFFFB, 0xEAFFFFFE)
RW = UC_PROT_READ | UC_PROT_WRITE
N = 3_000_000
SIZE = 0x400000
HW_SPANS = ((0x20000000, 0x7FFFFFFF), (0xA0000000, 0xFFFFFFFF))
keep = []


def build(layout, hooks=False):
    """layout: list of (start, end, perms) pieces of ONE buffer, mapped piece by piece."""
    uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    uc.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_A15)
    ram = ctypes.create_string_buffer(SIZE)
    keep.append(ram)
    for lo, hi, perms in layout:
        piece = (ctypes.c_char * (hi - lo)).from_buffer(ram, lo)
        keep.append(piece)
        uc.mem_map_ptr(lo, hi - lo, perms, piece)
    if hooks:
        for lo, hi in HW_SPANS:
            uc.hook_add(UC_HOOK_MEM_READ, lambda *a: None, begin=lo, end=hi)
            uc.hook_add(UC_HOOK_MEM_WRITE, lambda *a: None, begin=lo, end=hi)
    return uc, ram


def t(uc, code, r0, n=N):
    uc.mem_write(0, code)
    uc.reg_write(UC_ARM_REG_R0, r0)
    uc.reg_write(UC_ARM_REG_R2, 1000)
    uc.emu_start(0, 16)
    best = 1e9
    for _ in range(3):
        uc.reg_write(UC_ARM_REG_R2, n)
        t0 = time.perf_counter()
        uc.emu_start(0, 16)
        best = min(best, time.perf_counter() - t0)
    return best


ONE = [(0, SIZE, UC_PROT_ALL)]
SPLIT = [(0, 0x100000, UC_PROT_ALL), (0x100000, SIZE, RW)]
for name, layout, r0, hooks in (
        ('one piece, all rights; data at 0x10000', ONE, 0x10000, False),
        ('one piece, all rights; data at 0x200000', ONE, 0x200000, False),
        ('two pieces; data in the read+write piece', SPLIT, 0x200000, False),
        ('two pieces; data in the code piece', SPLIT, 0x10000, False),
        ('one piece + today\'s hooks; data at 0x200000', ONE, 0x200000, True),
        ('two pieces + today\'s hooks; data in read+write', SPLIT, 0x200000, True)):
    e = t(build(layout, hooks)[0], EMPTY, r0)
    ld = (t(build(layout, hooks)[0], LD_LD, r0) - e) / (2 * N) * 1e9
    st = (t(build(layout, hooks)[0], ST_ST, r0) - e) / (2 * N) * 1e9
    print('%-48s load %.1f ns, store %.1f ns' % (name, ld, st), flush=True)

# the two pieces share one buffer: a store through one must be seen by the host buffer
uc, ram = build(SPLIT)
t(uc, ST_ST, 0x200000, n=10)
print('buffer sees the store:', struct.unpack_from('<I', ram, 0x200000)[0] == uc.reg_read(UC_ARM_REG_R1))

# running code from the read+write piece: is it refused, and can a hook open the page?
uc, ram = build(SPLIT)
opened = []


def on_fetch(uc, access, addr, size, value, _):
    page = addr & ~0xFFFFF
    opened.append(page)
    uc.mem_protect(page, 0x100000, UC_PROT_ALL)
    return True


uc.hook_add(UC_HOOK_MEM_FETCH_PROT, on_fetch)
ram[0x200000:0x200000 + len(ST_ST)] = ST_ST
uc.reg_write(UC_ARM_REG_R0, 0x300000)
uc.reg_write(UC_ARM_REG_R1, 0x1234)
uc.reg_write(UC_ARM_REG_R2, 5)
try:
    uc.emu_start(0x200000, 0x200010)
    print('code in the read+write piece ran after the hook opened %s; r2 = %d; buffer word = %#x; regions now: %s' % (
        [hex(p) for p in opened], uc.reg_read(UC_ARM_REG_R2), struct.unpack_from('<I', ram, 0x300000)[0],
        [(hex(a), hex(b), p) for a, b, p in uc.mem_regions()]))
except Exception as ex:
    print('code in the read+write piece: %r, opened %s' % (ex, [hex(p) for p in opened]))
