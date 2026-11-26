"""Measure: what does one stop + restart of the engine cost on Unicorn 2.1.4?

A loop of small blocks on a bare engine; a native block hook stops the engine every N
blocks (as gx_hook_block does for an interrupt), and uc_emu_start is called again straight
from ctypes (no Python hook, no binding code in between). Both TLB modes.  [EMU] bare engine

Run:  C:/Python314/python -P engine_start_cost.py
"""
import ctypes
import struct
import time

import unicorn
from unicorn import Uc, UC_ARCH_ARM, UC_MODE_ARM, UC_PROT_ALL, UC_HOOK_BLOCK, UC_TLB_VIRTUAL
from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_R2, UC_ARM_REG_PC, UC_CPU_ARM_CORTEX_A15

uclib = unicorn.unicorn_py3.unicorn.uclib
ROUNDS = 400_000
# ldr r1,[r0] ; str r1,[r0,#4] ; subs r2,#1 ; bne top ; b .     (one block a round, one load, one store)
CODE = struct.pack('<5I', 0xE5901000, 0xE5801004, 0xE2522001, 0x1AFFFFFB, 0xEAFFFFFE)
k32 = ctypes.WinDLL('kernel32')
k32.VirtualAlloc.restype = ctypes.c_void_p
k32.VirtualAlloc.argtypes = (ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_uint32)
stub = k32.VirtualAlloc(None, 4096, 0x3000, 0x40)
# dec qword [r9] ; jnz ret ; mov rax,[r9+16] ; mov [r9],rax ; mov rax,[r9+8] ; jmp rax ; ret
ctypes.memmove(stub, bytes.fromhex('49ff09' '750d' '498b4110' '498901' '498b4108' 'ffe0' 'c3'), 19)
uclib.uc_emu_start.argtypes = (ctypes.c_void_p, ctypes.c_uint64, ctypes.c_uint64, ctypes.c_uint64, ctypes.c_size_t)
keep = []


def run(every, virt):
    uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    uc.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_A15)
    if virt:
        uc.ctl_set_tlb_mode(UC_TLB_VIRTUAL)
    ram = ctypes.create_string_buffer(0x400000)
    keep.append(ram)
    uc.mem_map_ptr(0, 0x400000, UC_PROT_ALL, ram)
    uc.mem_write(0, CODE)
    uc.reg_write(UC_ARM_REG_R0, 0x200000)
    uc.reg_write(UC_ARM_REG_R2, ROUNDS)
    budget = (ctypes.c_uint64 * 3)(every, ctypes.cast(uclib.uc_emu_stop, ctypes.c_void_p).value, every)
    keep.append(budget)
    h = ctypes.c_size_t()
    assert not uclib.uc_hook_add(uc._uch, ctypes.byref(h), UC_HOOK_BLOCK, ctypes.c_void_p(stub),
                                 ctypes.c_void_p(ctypes.addressof(budget)), ctypes.c_uint64(1), ctypes.c_uint64(0))
    pc = ctypes.c_uint32(0)
    starts = 0
    t = time.perf_counter()
    while True:
        starts += 1
        err = uclib.uc_emu_start(uc._uch, pc.value, 0x10, 0, 0)
        assert not err, err
        uclib.uc_reg_read(uc._uch, UC_ARM_REG_PC, ctypes.byref(pc))
        if pc.value == 0x10:
            break
    return time.perf_counter() - t, starts


for virt in (False, True):
    base, _ = run(1 << 40, virt)
    for every in (1000, 100, 20):
        dt, starts = run(every, virt)
        print('%-8s stop every %5d blocks: %6d starts, %.3f s (one long run %.3f s) -> %.2f microseconds a restart' % (
            'virtual' if virt else 'normal', every, starts, dt, base, (dt - base) / starts * 1e6))
