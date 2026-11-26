"""Log every message the firmware's tasks send each other (hook on the kernel send FUN_00030434:
r0 = mailbox number, r1 = message; a message starts with {sender mailbox, kind, id, parameter}).

Prints the conversation in order, with task numbers, and collapses repeats. Offline.
Run:  python -P tools/emu/msglog.py <turns> [mailboxes to hide, hex comma list] [--raw file]
"""
import collections
import os
import pickle
import struct
import sys

sys.path.insert(0, os.path.dirname(__file__))
import gx8smp  # noqa: E402
from unicorn import UC_HOOK_CODE  # noqa: E402
from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_CPSR, UC_ARM_REG_LR  # noqa: E402

SEND, RECEIVERS = 0x30434, (0x2B7A3E, 0x2E988, 0x3030C)


def attach(m):
    log, owner = [], {}

    def tname(c):
        if c.uc.reg_read(UC_ARM_REG_CPSR) & 0x1F == 0x12:
            return 'IRQ'
        t = m.u32(0x3D00040 + 4 * c.n)
        np = m.u32(t + 0x28) if t else 0
        return bytes(m.ram[np:np + 10]).split(bytes([0]))[0].decode('latin1')[-3:] if np else '?'

    def mk(c):
        def on_send(uc, a, s, _):
            mb, p = uc.reg_read(UC_ARM_REG_R0), uc.reg_read(UC_ARM_REG_R0 + 1)
            w = struct.unpack('<5I', bytes(m.ram[p:p + 20])) if 0x20000 < p < 0xFFFFF00 else (p, 0, 0, 0, 0)
            log.append((m.turn, m.timers.clock, tname(c), mb, w, uc.reg_read(UC_ARM_REG_LR)))

        def on_recv(uc, a, s, _):
            owner.setdefault(uc.reg_read(UC_ARM_REG_R0), tname(c))
        c.uc.hook_add(UC_HOOK_CODE, on_send, begin=SEND, end=SEND)
        for a in RECEIVERS:
            c.uc.hook_add(UC_HOOK_CODE, on_recv, begin=a, end=a)
    for c in m.cores:
        mk(c)
    return log, owner


def show(log, owner, hide=()):
    prev, rep = None, 0
    for turn, clk, who, mb, w, lr in log:
        if mb in hide:
            continue
        key = (who, mb, w[:4])
        if key == prev:
            rep += 1
            continue
        if rep:
            print('        (same again x%d)' % rep)
        prev, rep = key, 0
        print('%6d %7.3fs  task %-3s -> %-3s (mbx %#04x)  from=%#x kind=%#x id=%#x p=%#x  [lr %#x]' % (
            turn, clk / 27e6, who, owner.get(mb, '?'), mb, w[0], w[1], w[2], w[3], lr))
    if rep:
        print('        (same again x%d)' % rep)


def main():
    turns = int(sys.argv[1])
    hide = {int(x, 16) for x in sys.argv[2].split(',')} if len(sys.argv) > 2 and not sys.argv[2].startswith('--') else set()
    m = gx8smp.Machine()
    log, owner = attach(m)
    m.run(turns)
    if '--raw' in sys.argv:
        pickle.dump((log, owner), open(sys.argv[sys.argv.index('--raw') + 1], 'wb'))
    c = collections.Counter(mb for _, _, _, mb, _, _ in log)
    print('%d messages; busiest mailboxes: %s' % (len(log), ', '.join(
        '%#x(task %s) x%d' % (mb, owner.get(mb, '?'), n) for mb, n in c.most_common(12))))
    show(log, owner, hide)


if __name__ == '__main__':
    main()
