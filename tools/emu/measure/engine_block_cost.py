"""Measure: what does one block cost on Unicorn 2.1.4, with and without a block hook?

A loop of small blocks (each ends in a branch) on a bare engine:
  none      no hook at all
  native    a block hook that is 1 machine instruction (ret)
  range     the same hook, but its address range covers nothing that runs
  code1     no block hook; one code hook on an address that is never run
Also the two TLB modes, and blocks that end in a call + return (an indirect jump each).
                                                      [EMU] bare engine
Run:  C:/Python314/python -P engine_block_cost.py
"""
import ctypes
import struct
import time

import unicorn
from unicorn import Uc, UC_ARCH_ARM, UC_MODE_ARM, UC_PROT_ALL, UC_HOOK_BLOCK, UC_HOOK_CODE, UC_TLB_VIRTUAL
from unicorn.arm_const import UC_ARM_REG_R2, UC_ARM_REG_SP, UC_CPU_ARM_CORTEX_A15

uclib = unicorn.unicorn.uclib if hasattr(unicorn.unicorn, 'uclib') else unicorn.unicorn_py3.unicorn.uclib
N = 2_000_000
# 4 blocks a round:  b +0 ; b +0 ; b +0 ; subs r2,#1 ; bne top ; b .
JUMPS = struct.pack('<6I', 0xEAFFFFFF, 0xEAFFFFFF, 0xEAFFFFFF, 0xE2522001, 0x1AFFFFFA, 0xEAFFFFFE)
# 2 blocks a round with a call and a return:  bl f ; subs ; bne top ; b . ; f: bx lr
CALLS = struct.pack('<5I', 0xEB000002, 0xE2522001, 0x1AFFFFFC, 0xEAFFFFFE, 0xE12FFF1E)

k32 = ctypes.WinDLL('kernel32')
k32.VirtualAlloc.restype = ctypes.c_void_p
k32.VirtualAlloc.argtypes = (ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_uint32)
stub = k32.VirtualAlloc(None, 4096, 0x3000, 0x40)
ctypes.memmove(stub, b'\xC3', 1)
keep = []


def run(code, blocks_per_round, hook=None, virt=False):
    uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    uc.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_A15)
    if virt:
        uc.ctl_set_tlb_mode(UC_TLB_VIRTUAL)
    ram = ctypes.create_string_buffer(0x100000)
    keep.append(ram)
    uc.mem_map_ptr(0, 0x100000, UC_PROT_ALL, ram)
    uc.mem_write(0, code)
    uc.reg_write(UC_ARM_REG_R2, N)
    uc.reg_write(UC_ARM_REG_SP, 0x80000)
    if hook:
        htype, lo, hi = hook
        h = ctypes.c_size_t()
        err = uclib.uc_hook_add(uc._uch, ctypes.byref(h), htype, ctypes.c_void_p(stub), None,
                                ctypes.c_uint64(lo), ctypes.c_uint64(hi))
        assert not err, err
    stop = code.index(struct.pack('<I', 0xEAFFFFFE))
    t = time.perf_counter()
    uc.emu_start(0, stop)
    return (time.perf_counter() - t) / (N * blocks_per_round) * 1e9


for name, code, bpr in (('jumps (direct)', JUMPS, 4), ('call + return', CALLS, 3)):
    for label, hook in (('none', None), ('native block hook', (UC_HOOK_BLOCK, 1, 0)),
                        ('block hook, range elsewhere', (UC_HOOK_BLOCK, 0x80000, 0x80010)),
                        ('code hook elsewhere', (UC_HOOK_CODE, 0x80000, 0x80000))):
        print('%-16s %-28s %5.1f ns a block   (virtual TLB: %5.1f)' % (
            name, label, run(code, bpr, hook), run(code, bpr, hook, True)))
