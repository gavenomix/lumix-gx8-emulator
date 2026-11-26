"""Measure: does Unicorn 2.1.4 notice a store over code it has already translated?

A routine at 0x1000 (mov r0,#1; bx lr) is called, then the caller stores "mov r0,#2" over
its first instruction and calls it again. A correct engine ends with r0 = 2.
Tried in the normal TLB mode and in the virtual one (with and without a fill hook), and
with the write-or-execute scheme the machine could use in virtual mode: a page is given
either write or execute rights, never both; the fill hook is asked again when the other
kind of access comes, and throws the page's translated code away when it turns writable.
Result 2026-11-21: r0 = 2 in every mode, also with --no-remove (the hook only hands out
write-or-execute rights and throws nothing away itself): the engine notices the store.
The 200-times loop of this kind is check 3 of test_tlb_mode.py.
                                                       [EMU] bare engine
Run:  C:/Python314/python -P engine_virtual_smc.py [--no-remove]
"""
import ctypes
import struct
import sys

from unicorn import (Uc, UC_ARCH_ARM, UC_MODE_ARM, UC_PROT_ALL, UC_PROT_READ, UC_PROT_WRITE, UC_PROT_EXEC,
                     UC_HOOK_TLB_FILL, UC_TLB_VIRTUAL, UC_MEM_WRITE, UC_MEM_FETCH)
from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_SP, UC_ARM_REG_CPSR, UC_CPU_ARM_CORTEX_A15

ROUTINE = struct.pack('<2I', 0xE3A00001, 0xE12FFF1E)            # mov r0,#1 ; bx lr
# r1 = 0x1000, r2 = the new instruction. bl routine ; str r2,[r1] ; bl routine ; b .
CALLER = struct.pack('<4I', 0xEBFFFBFE, 0xE5812000, 0xEBFFFBFC, 0xEAFFFFFE)
# the same, but first a store of data into the routine's page (str r2,[r1,#0x100]) before it is ever run
CALLER2 = struct.pack('<5I', 0xE5812100, 0xEBFFFBFD, 0xE5812000, 0xEBFFFBFB, 0xEAFFFFFE)
keep = []
REMOVE = '--no-remove' not in sys.argv       # the hook throws translated code away itself


def run(mode, caller=CALLER):
    uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    uc.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_A15)
    log = []
    if mode != 'normal':
        uc.ctl_set_tlb_mode(UC_TLB_VIRTUAL)
    ram = ctypes.create_string_buffer(0x100000)
    keep.append(ram)
    uc.mem_map_ptr(0, 0x100000, UC_PROT_ALL, ram)
    uc.mem_write(0x1000, ROUTINE)
    uc.mem_write(0x2000, caller)
    state = {}                                      # page -> 'w' or 'x'

    def fill_all(u, vaddr, access, entry, _):
        c = u.reg_read(UC_ARM_REG_CPSR)
        if access != UC_MEM_FETCH and c & 0x0600FC00:
            u.reg_write(UC_ARM_REG_CPSR, c & ~0x0600FC00)
        entry.paddr, entry.perms = vaddr, UC_PROT_ALL
        return True

    def fill_wx(u, vaddr, access, entry, _):
        page = vaddr & ~0xFFF
        log.append((page, access))
        if access == UC_MEM_FETCH:
            state[page] = 'x'
            entry.perms = UC_PROT_READ | UC_PROT_EXEC
        elif access == UC_MEM_WRITE:
            if state.get(page) == 'x' and REMOVE:
                u.ctl_remove_cache(page, page + 0x1000)
            state[page] = 'w'
            entry.perms = UC_PROT_READ | UC_PROT_WRITE
        else:
            entry.perms = UC_PROT_READ | (UC_PROT_EXEC if state.get(page) == 'x' else UC_PROT_WRITE)
        entry.paddr = vaddr
        return True
    if mode == 'virtual + hook, all rights':
        uc.hook_add(UC_HOOK_TLB_FILL, fill_all)
    if mode == 'virtual + write-or-execute':
        uc.hook_add(UC_HOOK_TLB_FILL, fill_wx)
    uc.reg_write(UC_ARM_REG_R1, 0x1000)
    uc.reg_write(UC_ARM_REG_R2, 0xE3A00002)
    uc.reg_write(UC_ARM_REG_SP, 0x80000)
    try:
        uc.emu_start(0x2000, 0x2000 + len(caller) - 4)
        r = uc.reg_read(UC_ARM_REG_R0)
    except Exception as e:                          # noqa: BLE001
        r = str(e)
    return r, log


for mode in ('normal', 'virtual, no hook', 'virtual + hook, all rights', 'virtual + write-or-execute'):
    for what, caller in (('code first', CALLER), ('data store first', CALLER2)):
        r, log = run(mode, caller)
        print('%-28s %-18s r0 = %s   %s' % (mode, what, r, 'RIGHT' if r == 2 else 'WRONG (stale code ran)' if r == 1 else ''))
        if log:
            print('      fills: ' + ' '.join('%#x:%d' % x for x in log))
