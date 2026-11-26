"""Measure: what keeps a RAM store on Unicorn 2.1.4's slow path in virtual-TLB mode?

A loop of stores on a bare engine with the virtual TLB and a fill hook that gives read +
write to loads / stores and read + execute to fetches (the rule of gx8smp.tlb_fill), plus
one feature of our machine at a time: the four RAM views, 128 MB of RAM, 400 callback
regions, 96 plain pages, a hook for unmapped memory, an interrupt hook, 200 code hooks, a
block hook, VFP on, supervisor mode. Result 2026-11-21: 3.4 ns a store with every feature
but one; ANY hook for unmapped memory makes it 52 ns.          [EMU] bare engine

Run:  C:/Python314/python -P engine_store_hooks.py
"""
import ctypes
import struct
import time
import unicorn.unicorn_py3.unicorn as _u
from unicorn import *              # noqa: F401,F403
from unicorn.arm_const import *    # noqa: F401,F403
uclib = _u.uclib
N = 400_000
ST = struct.pack('<5I', 0xE5801000, 0xE5801004, 0xE2522001, 0x1AFFFFFB, 0xEAFFFFFE)
keep = []
MMIO_R = ctypes.CFUNCTYPE(ctypes.c_uint64, ctypes.c_void_p, ctypes.c_uint64, ctypes.c_uint, ctypes.c_void_p)(lambda *a: 0)
MMIO_W = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_uint64, ctypes.c_uint, ctypes.c_uint64, ctypes.c_void_p)(lambda *a: None)
def run(feat, data=0x200000):
    uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    uc.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_A15)
    if 'vfp' in feat:
        uc.reg_write(UC_ARM_REG_C1_C0_2, uc.reg_read(UC_ARM_REG_C1_C0_2) | (0xF << 20))
        uc.reg_write(UC_ARM_REG_FPEXC, 0x40000000)
    uc.ctl_set_tlb_mode(UC_TLB_VIRTUAL)
    size = 0x8000000 if 'bigram' in feat else 0x400000
    ram = ctypes.create_string_buffer(size); keep.append(ram)
    views = (0, 0x10000000, 0x80000000, 0x90000000) if 'views' in feat else (0,)
    for v in views:
        uc.mem_map_ptr(v, size, UC_PROT_ALL, ram)
    if 'mmio' in feat:
        for i in range(400):
            assert not uclib.uc_mmio_map(uc._uch, ctypes.c_uint64(0x7C000000 + 0x1000 * i), ctypes.c_size_t(0x1000), MMIO_R, None, MMIO_W, None)
    if 'plain' in feat:
        bufs = [ctypes.create_string_buffer(0x1000) for _ in range(96)]; keep.append(bufs)
        for i, b in enumerate(bufs):
            uc.mem_map_ptr(0xD0000000 + 0x1000 * i, 0x1000, UC_PROT_READ | UC_PROT_WRITE, b)
    uc.mem_write(0, ST)
    def fill(u, vaddr, access, entry, _):
        entry.paddr = vaddr
        entry.perms = 5 if access == UC_MEM_FETCH else 3
        return True
    uc.hook_add(UC_HOOK_TLB_FILL, fill)
    if 'unmapped' in feat: uc.hook_add(UC_HOOK_MEM_UNMAPPED, lambda *a: False)
    if 'intr' in feat: uc.hook_add(UC_HOOK_INTR, lambda *a: None)
    if 'code' in feat:
        for i in range(200): uc.hook_add(UC_HOOK_CODE, lambda *a: None, begin=0x300000 + 4 * i, end=0x300000 + 4 * i)
    if 'block' in feat: uc.hook_add(UC_HOOK_BLOCK, lambda *a: None, begin=0x300000, end=0x300010)
    if 'svc' in feat: uc.reg_write(UC_ARM_REG_CPSR, 0xD3)
    uc.reg_write(UC_ARM_REG_R0, data); uc.reg_write(UC_ARM_REG_R2, N)
    t = time.perf_counter()
    uc.emu_start(0, 0x10)
    return (time.perf_counter() - t) / N * 1e9 / 2
for feat in ('', 'views', 'bigram', 'mmio', 'plain', 'unmapped', 'intr', 'code', 'block', 'vfp', 'svc', 'views bigram mmio plain unmapped intr code vfp svc'):
    print('%-52s %6.1f ns a store' % (feat or '(bare, write-or-execute fill hook)', run(feat.split())))
print('%-52s %6.1f ns a store' % ('all features, data through view 0x80000000', run('views bigram mmio plain unmapped intr code vfp svc'.split(), 0x80200000)))
print('%-52s %6.1f ns a store' % ('all features, data at 0x1C00000 (firmware data)', run('views bigram mmio plain unmapped intr code vfp svc'.split(), 0x1C00000)))
