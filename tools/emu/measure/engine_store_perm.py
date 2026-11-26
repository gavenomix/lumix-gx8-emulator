"""Measure: is a RAM store slow on Unicorn 2.1.4 because the page is mapped executable?

engine_tlb_mode.py found store 50 ns / load 3.3 ns, but every variant there mapped the data
with UC_PROT_ALL. Here the data sits in a region of its own, once executable, once not.
Result 2026-11-21: 50 ns with all rights, 40 ns without execute: Unicorn's normal TLB keeps
stores slow whatever the rights (the virtual TLB does not: engine_store_hooks.py).
Restart cost: engine_start_cost.py.                               [EMU] bare engine.

Run:  C:/Python314/python -P engine_store_perm.py
"""
import ctypes
import struct
import time

from unicorn import (Uc, UC_ARCH_ARM, UC_MODE_ARM, UC_PROT_ALL, UC_PROT_READ, UC_PROT_WRITE)
from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_R2, UC_CPU_ARM_CORTEX_A15

LD = struct.pack('<5I', 0xE5901000, 0xE5901004, 0xE2522001, 0x1AFFFFFB, 0xEAFFFFFE)
ST = struct.pack('<5I', 0xE5801000, 0xE5801004, 0xE2522001, 0x1AFFFFFB, 0xEAFFFFFE)
N = 3_000_000
RW = UC_PROT_READ | UC_PROT_WRITE
keep = []


def machine(code, data_perm, same_buffer):
    uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    uc.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_A15)
    ram = ctypes.create_string_buffer(0x400000)
    keep.append(ram)
    base = ctypes.addressof(ram)
    if same_buffer:     # one host buffer, two guest regions with different rights
        uc.mem_map_ptr(0, 0x100000, UC_PROT_ALL, base)
        uc.mem_map_ptr(0x100000, 0x300000, data_perm, base + 0x100000)
    else:
        uc.mem_map_ptr(0, 0x400000, UC_PROT_ALL, base)
    uc.mem_write(0, code)
    uc.reg_write(UC_ARM_REG_R0, 0x200000)
    uc.reg_write(UC_ARM_REG_R2, N)
    return uc


def run(code, data_perm=UC_PROT_ALL, same_buffer=True):
    uc = machine(code, data_perm, same_buffer)
    t = time.perf_counter()
    uc.emu_start(0, 0x10)
    return (time.perf_counter() - t) / N * 1e9 / 2


for label, kw in (('one region, all rights', {'same_buffer': False}),
                  ('data region, all rights', {'data_perm': UC_PROT_ALL}),
                  ('data region, read+write', {'data_perm': RW})):
    print('%-26s load %5.1f ns   store %5.1f ns' % (label, run(LD, **kw), run(ST, **kw)))
