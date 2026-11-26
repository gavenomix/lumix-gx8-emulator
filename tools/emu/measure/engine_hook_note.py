"""What are bytes 3064-3067 of Unicorn's saved CPU context (the four bytes test_hw_mmio.py
leaves out)? One load or store on a page, with and without a memory hook: with a hook the
word describes the instruction (register number, width), without it stays 0.
Measured 2026-11-21, unicorn 2.1.4.   Run: C:/Python314/python -P tools/emu/measure/engine_hook_note.py
"""
import ctypes, struct
from unicorn import Uc, UC_ARCH_ARM, UC_MODE_ARM, UC_PROT_ALL, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE
from unicorn.arm_const import UC_ARM_REG_R0, UC_CPU_ARM_CORTEX_A15
HW = 0x7C100000
def run(word, hook):
    uc = Uc(UC_ARCH_ARM, UC_MODE_ARM); uc.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_A15)
    uc.mem_map(0, 0x10000); uc.mem_map(HW, 0x1000)
    if hook:
        uc.hook_add(UC_HOOK_MEM_READ, lambda *a: None, begin=HW, end=HW + 0xFFF)
        uc.hook_add(UC_HOOK_MEM_WRITE, lambda *a: None, begin=HW, end=HW + 0xFFF)
    uc.mem_write(0, struct.pack('<2I', word, 0xEAFFFFFE)); uc.reg_write(UC_ARM_REG_R0, HW)
    uc.emu_start(0, 4)
    return struct.unpack_from('<I', bytes(uc.context_save()), 3064)[0]
for name, word in (('ldr r1,[r0]', 0xE5901000), ('ldr r7,[r0]', 0xE5907000), ('ldrh r3,[r0,#2]', 0xE1D030B2), ('ldrb r1,[r0,#1]', 0xE5D01001), ('str r5,[r0,#4]', 0xE5805004)):
    print('%-16s context word at 3064: with hooks %#010x, without %#010x' % (name, run(word, True), run(word, False)))
