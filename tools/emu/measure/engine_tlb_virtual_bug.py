"""Scratch: the start-up copy on a bare Unicorn (no hooks), both TLB modes: same result?"""
import ctypes
import hashlib
import sys

import os
sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')))
import gx8smp  # noqa: E402
from unicorn import Uc, UC_ARCH_ARM, UC_MODE_ARM, UC_PROT_ALL, UC_TLB_VIRTUAL, UC_HOOK_BLOCK  # noqa: E402
from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_CPSR, UC_ARM_REG_PC, UC_CPU_ARM_CORTEX_A15  # noqa: E402

import os  # noqa: E402

prog = open(os.path.join(gx8smp.DEC, 'program.bin'), 'rb').read()
for hook in (False, True):
    res = []
    for virt in (False, True):
        ram = ctypes.create_string_buffer(gx8smp.RAM_SIZE)
        ctypes.memmove(ctypes.addressof(ram) + 0x20000, prog, len(prog))
        uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
        uc.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_A15)
        if virt:
            uc.ctl_set_tlb_mode(UC_TLB_VIRTUAL)
        for v in gx8smp.RAM_VIEWS:
            uc.mem_map_ptr(v, gx8smp.RAM_SIZE, UC_PROT_ALL, ram)
        if hook:
            uc.hook_add(UC_HOOK_BLOCK, lambda *a: None)
        uc.reg_write(UC_ARM_REG_CPSR, 0xD3)
        try:
            uc.emu_start(gx8smp.RESET, 0xFFFFFFF0, count=400)
        except Exception as e:
            print('exc', e)
        res.append((hex(uc.reg_read(UC_ARM_REG_PC)), [hex(uc.reg_read(UC_ARM_REG_R0 + i)) for i in range(4)],
                    hex(uc.reg_read(UC_ARM_REG_CPSR) >> 28), hashlib.md5(ram.raw[:0x2000000]).hexdigest()[:10]))
    print('block hook %s: cpu %s\n                 virtual %s\n  same: %s' % (hook, res[0], res[1], res[0] == res[1]))
