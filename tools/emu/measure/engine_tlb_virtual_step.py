"""Measure: WHERE do the two TLB modes of Unicorn 2.1.4 part ways in the start-up code?

Two bare engines (no hooks), the program image at 0x20000, each with RAM of its own.
Both run from reset with a block hook that notes the registers and flags at the start of
every block (no instruction counts); prints the first block where the two differ and the
code of the block before it.
Result 2026-11-21: block 24, after `subs; itt hs; ldmhs; stmhs; bhi`: the virtual mode's
CPSR holds IT state (0x2400) that the normal mode's does not. Before a load / store fill
Unicorn writes the instruction's IT state into the CPSR and leaves it there.
  --fix        the virtual engine gets a fill hook that clears those bits (and maps every
               address onto itself): no difference in 200,000 blocks
  --fix --no-clear   the hook without the clearing: the difference is back
                                                       [EMU] bare engine
Run:  C:/Python314/python -P engine_tlb_virtual_step.py [--fix [--no-clear]]
"""
import ctypes
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import capstone  # noqa: E402
import gx8smp  # noqa: E402
from unicorn import Uc, UC_ARCH_ARM, UC_MODE_ARM, UC_PROT_ALL, UC_TLB_VIRTUAL  # noqa: E402
from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_CPSR, UC_ARM_REG_PC, UC_CPU_ARM_CORTEX_A15  # noqa: E402

prog = open(os.path.join(gx8smp.DEC, 'program.bin'), 'rb').read()
keep = []


def build(virt):
    ram = ctypes.create_string_buffer(gx8smp.RAM_SIZE)
    keep.append(ram)
    ctypes.memmove(ctypes.addressof(ram) + 0x20000, prog, len(prog))
    uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    uc.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_A15)
    if virt:
        uc.ctl_set_tlb_mode(UC_TLB_VIRTUAL)
    for v in gx8smp.RAM_VIEWS:
        uc.mem_map_ptr(v, gx8smp.RAM_SIZE, UC_PROT_ALL, ram)
    uc.reg_write(UC_ARM_REG_CPSR, 0xD3)
    uc.reg_write(UC_ARM_REG_PC, gx8smp.RESET)
    return uc, ram


def regs(uc):
    return [uc.reg_read(UC_ARM_REG_R0 + i) for i in range(13)] + [uc.reg_read(UC_ARM_REG_CPSR), uc.reg_read(UC_ARM_REG_PC)]


def trace(virt, limit, fix=False):
    """(registers at the start of every block) for the first `limit` blocks.
    fix: a TLB-fill hook that maps every address onto itself and clears the IT state."""
    from unicorn import UC_HOOK_BLOCK, UC_HOOK_TLB_FILL
    from unicorn.arm_const import UC_ARM_REG_ITSTATE
    uc, ram = build(virt)
    out = []
    fills = [0]

    def fill(u, vaddr, access, entry, _):
        fills[0] += 1
        c = u.reg_read(UC_ARM_REG_CPSR)
        if c & 0x0600FC00:              # the IT state bits of the status word
            fills.append(vaddr)
            if '--no-clear' not in sys.argv:
                u.reg_write(UC_ARM_REG_CPSR, c & ~0x0600FC00)
        entry.paddr = vaddr
        entry.perms = UC_PROT_ALL
        return True
    if fix:
        uc.hook_add(UC_HOOK_TLB_FILL, fill)
        keep.append(fills)

    def hook(u, addr, size, _):
        out.append((addr, size, tuple(regs(u)[:14])))
        if len(out) >= limit:
            u.emu_stop()
    uc.hook_add(UC_HOOK_BLOCK, hook)
    try:
        uc.emu_start(gx8smp.RESET, 0xFFFFFFF0)
    except Exception as e:              # noqa: BLE001
        out.append(('error', str(e), ()))
    return out, ram


N = 200000
ta, ra = trace(False, N)
tb, rb = trace(True, N, fix='--fix' in sys.argv)
if '--fix' in sys.argv:
    print('fills %d, of them with IT state set at the hook: %d' % (keep[-1][0], len(keep[-1]) - 1))
print('blocks: normal %d, virtual %d' % (len(ta), len(tb)))
for k, (x, y) in enumerate(zip(ta, tb)):
    if x != y:
        md_a = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_ARM)
        md_t = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB)
        print('first difference at block %d' % k)
        for name, t in (('normal ', ta), ('virtual', tb)):
            for j in (k - 1, k):
                addr, size, r = t[j]
                print('  %s block %d at %s size %s: %s' % (name, j, hex(addr) if isinstance(addr, int) else addr, size, ' '.join('%x' % v for v in r)))
        addr, size, r = ta[k - 1]
        thumb = r[13] >> 5 & 1
        print('  the block before it (thumb %d):' % thumb)
        for ins in (md_t if thumb else md_a).disasm(bytes(ra[addr:addr + size]), addr):
            print('     %#x  %s %s' % (ins.address, ins.mnemonic, ins.op_str))
        break
else:
    print('no difference in the common part')
