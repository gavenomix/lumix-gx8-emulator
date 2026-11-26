"""Odd-shaped accesses to a register page: do a callback region (uc_mmio_map) and a hooked
plain page give the firmware the same result, and are the callbacks called the same way?

Small engine test, no firmware: one instruction per case, run twice - on a page with memory
hooks (gx8smp.HW_MODE 'hooks') and on a callback region that reads and stores the same kind
of buffer (HW_MODE 'mmio'). Compared: r1-r3, d0, the page bytes, whether the engine failed,
and the list of accesses each way saw. Written 2026-11-21 for unicorn 2.1.4; not in
run_tests.py (it documents the engine, it does not test our code).

Result 2026-11-21: the firmware gets the same values in all 13 cases. The CALLS differ in 9:
a region gets an unaligned load as two aligned ones, an unaligned store byte by byte, and an
8-byte vldr / vstr as two words (ldrd, strd and ldm are words either way).

Run: C:/Python314/python -P tools/emu/measure/region_shapes.py
     exit 0 = same values in every case (the calls may differ: they are printed)
"""
import ctypes
import struct
import sys

from unicorn import Uc, UcError, UC_ARCH_ARM, UC_MODE_ARM, UC_PROT_ALL, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE
from unicorn.arm_const import (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_D0,
                               UC_ARM_REG_C1_C0_2, UC_ARM_REG_FPEXC, UC_CPU_ARM_CORTEX_A15)

HW = 0x7C100000
CASES = [   # name, ARM instruction word, r0
    ('ldr r1,[r0]', 0xE5901000, HW + 0x10),
    ('ldr r1,[r0,#1]  (word, not aligned)', 0xE5901001, HW + 0x10),
    ('ldr r1,[r0,#2]  (word, not aligned)', 0xE5901002, HW + 0x10),
    ('ldrh r1,[r0,#1] (halfword, not aligned)', 0xE1D010B1, HW + 0x10),
    ('str r1,[r0,#1]  (word, not aligned)', 0xE5801001, HW + 0x10),
    ('strh r1,[r0,#1] (halfword, not aligned)', 0xE1C010B1, HW + 0x10),
    ('ldr r1,[r0] across the page end', 0xE5901000, HW + 0xFFE),
    ('str r1,[r0] across the page end', 0xE5801000, HW + 0xFFE),
    ('ldrd r2,r3,[r0]', 0xE1C020D0, HW + 0x10),
    ('strd r2,r3,[r0,#16]', 0xE1C021F0, HW + 0x10),
    ('ldm r0,{r1,r2,r3}', 0xE890000E, HW + 0x10),
    ('vldr d0,[r0]', 0xED900B00, HW + 0x10),
    ('vstr d0,[r0,#8]', 0xED800B02, HW + 0x10),
]


def run(kind, word, r0):
    uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    uc.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_A15)
    uc.reg_write(UC_ARM_REG_C1_C0_2, uc.reg_read(UC_ARM_REG_C1_C0_2) | (0xF << 20))
    uc.reg_write(UC_ARM_REG_FPEXC, 0x40000000)
    uc.mem_map(0, 0x10000)
    bufs = [ctypes.create_string_buffer(bytes((i * 7 + 3 + 16 * p) & 0xFF for i in range(0x1000)), 0x1000) for p in range(2)]
    seen = []
    if kind == 'hooks':
        for p in range(2):
            uc.mem_map_ptr(HW + 0x1000 * p, 0x1000, UC_PROT_ALL, bufs[p])
        uc.hook_add(UC_HOOK_MEM_READ, lambda uc, acc, addr, size, value, _: seen.append(('r', addr - HW, size)),
                    begin=HW, end=HW + 0x1FFF)
        uc.hook_add(UC_HOOK_MEM_WRITE, lambda uc, acc, addr, size, value, _: seen.append(
            ('w', addr - HW, size, value & ((1 << (8 * size)) - 1))), begin=HW, end=HW + 0x1FFF)
    else:
        def rd(uc, off, size, p):
            seen.append(('r', off + 0x1000 * p, size))
            return int.from_bytes(bufs[p][off:off + size], 'little')

        def wr(uc, off, size, value, p):
            seen.append(('w', off + 0x1000 * p, size, value & ((1 << (8 * size)) - 1)))
            bufs[p][off:off + size] = (value & ((1 << (8 * size)) - 1)).to_bytes(size, 'little')
        for p in range(2):
            uc.mmio_map(HW + 0x1000 * p, 0x1000, rd, p, wr, p)
    uc.mem_write(0, struct.pack('<2I', word, 0xEAFFFFFE))
    uc.reg_write(UC_ARM_REG_R0, r0)
    uc.reg_write(UC_ARM_REG_R1, 0xA1B2C3D4)
    uc.reg_write(UC_ARM_REG_R2, 0x11223344)
    uc.reg_write(UC_ARM_REG_R3, 0x55667788)
    uc.reg_write(UC_ARM_REG_D0, 0x0102030405060708)
    err = None
    try:
        uc.emu_start(0, 4)
    except UcError as e:
        err = str(e)
    regs = [uc.reg_read(r) for r in (UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_D0)]
    return {'error': err, 'r1 r2 r3 d0': ['%#x' % v for v in regs],
            'page bytes': bytes(bufs[0]).hex() + bytes(bufs[1]).hex(), 'accesses': seen}


bad = bad_values = 0
for name, word, r0 in CASES:
    a, b = run('hooks', word, r0), run('mmio', word, r0)
    same_result = all(a[k] == b[k] for k in ('error', 'r1 r2 r3 d0', 'page bytes'))
    same_calls = a['accesses'] == b['accesses']
    if not (same_result and same_calls):
        bad += 1
    if not same_result:
        bad_values += 1
    print('%-4s %-42s result %s, calls %s' % ('ok' if same_result and same_calls else 'DIFF', name,
                                                'same' if same_result else 'DIFFERENT',
                                                'same' if same_calls else 'different'))
    if not same_result:
        for k in ('error', 'r1 r2 r3 d0'):
            if a[k] != b[k]:
                print('       %s: hooks %s | region %s' % (k, a[k], b[k]))
        if a['page bytes'] != b['page bytes']:
            i = next(i for i in range(0, len(a['page bytes']), 2) if a['page bytes'][i:i + 2] != b['page bytes'][i:i + 2]) // 2
            print('       page bytes from +%#x: hooks %s | region %s' % (i, a['page bytes'][2 * i:2 * i + 16], b['page bytes'][2 * i:2 * i + 16]))
    if not same_calls:
        print('       hooks saw  %s\n       region saw %s' % (a['accesses'], b['accesses']))
print('RESULT: %s' % ('all %d cases alike' % len(CASES) if not bad else '%d of %d cases differ; values differ in %d' % (
    bad, len(CASES), bad_values)))
sys.exit(1 if bad_values else 0)
