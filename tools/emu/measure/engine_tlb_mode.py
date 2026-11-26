"""Scratch: why is a RAM store 40 ns on this Unicorn? Try page size / TLB mode / code nearby."""
import ctypes
import struct
import sys
import time

from unicorn import Uc, UC_ARCH_ARM, UC_MODE_ARM, UC_PROT_ALL, UC_TLB_VIRTUAL, UC_TLB_CPU
from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_R2, UC_CPU_ARM_CORTEX_A15

LD = struct.pack('<5I', 0xE5901000, 0xE5901004, 0xE2522001, 0x1AFFFFFB, 0xEAFFFFFE)
ST = struct.pack('<5I', 0xE5801000, 0xE5801004, 0xE2522001, 0x1AFFFFFB, 0xEAFFFFFE)
N = 3_000_000
keep = []


def run(code, data_at, tlb=None, separate=False):
    uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    uc.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_A15)
    if tlb is not None:
        uc.ctl_set_tlb_mode(tlb)
    ram = ctypes.create_string_buffer(0x400000)
    keep.append(ram)
    if separate:
        uc.mem_map(0, 0x100000)
        uc.mem_map(0x100000, 0x300000)
    else:
        uc.mem_map_ptr(0, 0x400000, UC_PROT_ALL, ram)
    uc.mem_write(0, code)
    uc.reg_write(UC_ARM_REG_R0, data_at)
    uc.reg_write(UC_ARM_REG_R2, N)
    t = time.perf_counter()
    uc.emu_start(0, 0x10)
    return (time.perf_counter() - t) / N * 1e9 / 2   # per access


for label, kw in (('default', {}), ('tlb virtual', {'tlb': UC_TLB_VIRTUAL}), ('tlb cpu', {'tlb': UC_TLB_CPU}),
                  ('mem_map, not ptr', {'separate': True})):
    for data_at, where in ((0x200000, 'data far from code'), (0x100, 'data on the code page')):
        print('%-18s %-22s load %5.1f ns  store %5.1f ns' % (label, where, run(LD, data_at, **kw), run(ST, data_at, **kw)))
