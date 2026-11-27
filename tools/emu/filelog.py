"""Log every name the emulated firmware hands to its file layer (notes/PLAN_card_door.md, pass A).

The firmware's file layer, as its callers see it, is a block of small routines in `program` at
0x2B7D00 - 0x2BA000 [OBS: each takes the volume's lock (FUN_00030e1c) and calls the file
system library under it; EMU, 2026-11-26: with a picture card, a start and one press of
Playback enter 30 of the 57 routines there and every path the card sees goes through them].
Which of them take a name, and in which register, as seen running [EMU]:
    0x2B7DAA  r2 = path (also called with other things: the volume look-up)
    0x2B85C8  r2 = path            (open a file)
    0x2B8756  r2 = "A:\\DCIM\\100_PANA" (a folder)
    0x2B92B8  r1 = path            (a folder, one level at a time)
    0x2B93B2  r1 = path
    0x2B9480  r1 = path            (attributes)
    0x2B9582  r1 -> {name, ...}    (find, wild cards allowed: "\\GX8__V??.BIN")
    0x2B8928  r1 = an 8-character name
    0x2B99DE  r1 / r3 = a piece of a name
We do NOT rely on that list: a hook sits on the ENTRY of every call target in the block
(tools/re/funcs.py: every address some bl / blx / b.w jumps to), and at each entry r0 - r3 are
looked at: text there, or a pointer to text there (one step), is logged. So a routine of the
block that takes a name in another way than the ones above is still seen - one that takes it
on the stack, or in a structure two steps away, is NOT.

WHAT THIS CANNOT SEE (the plan's "more than one front door"): code that reads card sectors
without this block. The card model's own command log (m.sd.log, rig.card.log) is the second
witness: `sectors(card, since)` lists the read commands, to be held against the calls.
No result of a call is logged (entry hooks only): what the firmware does with a name is
learned by putting a file of that name on the pretend card and running again.

Hooks are added BEFORE the machine runs (attach right after bench.Rig(...); a hook added late
may not fire on code already translated). 57 entries x 4 cores of code hooks: every hooked
core runs a little slower (about 2 ns a hook an instruction was measured for the engine).

Offline. Run (a look, not a test):
    C:\\Python314\\python -P tools/emu/filelog.py [seconds] [--play] [--lens none|15mm]
"""
import collections
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from unicorn import UC_HOOK_CODE  # noqa: E402
from unicorn.arm_const import UC_ARM_REG_CPSR, UC_ARM_REG_LR, UC_ARM_REG_R0  # noqa: E402

FS_LO, FS_HI = 0x2B7D00, 0x2BA000
RAM_LO, RAM_HI = 0x20000, 0x8000000


def entries(lo=FS_LO, hi=FS_HI):
    """Every call target in [lo, hi) of the firmware files (tools/re/funcs.py)."""
    re_dir = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 're'))
    if re_dir not in sys.path:
        sys.path.append(re_dir)             # append: tools/re/dis.py must not shadow Python's dis
    import funcs
    return sorted(t for t in funcs.build() if lo <= t < hi)


def _text(ram, p, depth=1):
    if not RAM_LO <= p < RAM_HI:
        return None
    b = bytes(ram[p:p + 96])
    z = b.split(b'\0')[0]
    if len(z) >= 3 and all(32 <= c < 127 for c in z):
        return z.decode()
    if b[1:2] == b'\0' and b[3:4] == b'\0' and 32 <= b[0] < 127 and 32 <= b[2] < 127:      # 16-bit text
        w = b[:len(b) & ~1].decode('utf-16-le', 'replace').split('\0')[0]
        if len(w) >= 3 and all(32 <= ord(c) < 127 for c in w):
            return w
    if depth:
        return _text(ram, int.from_bytes(b[:4], 'little'), depth - 1)
    return None


class FileLog:
    """calls: (pretend s, core, task name, entry, caller, (text of r0..r3 or None, ...)) for every
    entry that had text in an argument; entered: entry -> times entered at all."""

    def __init__(self, m, addrs):
        self.m = m
        self.addrs = list(addrs)
        self.calls = []
        self.entered = collections.Counter()

    def _task(self, c):
        if c.uc.reg_read(UC_ARM_REG_CPSR) & 0x1F == 0x12:
            return 'IRQ'
        m = self.m
        t = m.u32(0x3D00040 + 4 * c.n)
        np = m.u32(t + 0x28) if RAM_LO <= t < RAM_HI else 0
        return bytes(m.ram[np:np + 10]).split(b'\0')[0].decode('latin1')[-3:] if RAM_LO <= np < RAM_HI else '?'

    def _hook(self, c):
        def on(uc, addr, size, _):
            addr &= ~1
            self.entered[addr] += 1
            ram = self.m.ram
            t = tuple(_text(ram, uc.reg_read(UC_ARM_REG_R0 + i)) for i in range(4))
            if any(t):
                self.calls.append((self.m.timers.clock / 27e6, c.n, self._task(c), addr,
                                   uc.reg_read(UC_ARM_REG_LR) & ~1, t))
        for a in self.addrs:
            c.uc.hook_add(UC_HOOK_CODE, on, None, begin=a, end=a)

    def names(self, since=0.0, until=None):
        """-> {text: [first pretend s, times, {entries}, {callers}, {tasks}]}, in order of first use."""
        out = {}
        for s, core, task, addr, lr, texts in self.calls:
            if s < since or (until is not None and s >= until):
                continue
            for t in texts:
                if t:
                    e = out.setdefault(t, [s, 0, set(), set(), set()])
                    e[1] += 1
                    e[2].add(addr)
                    e[3].add(lr)
                    e[4].add(task)
        return out

    def show(self, since=0.0, until=None, file=None):
        for t, (s, n, ents, lrs, tasks) in self.names(since, until).items():
            print('%8.3f s  x%-4d %-52s task %-9s entry %s  from %s' % (
                s, n, t, ','.join(sorted(tasks)), ','.join('%#x' % a for a in sorted(ents)),
                ','.join('%#x' % a for a in sorted(lrs)[:4])), file=file)


def attach(m, lo=FS_LO, hi=FS_HI):
    """Add the hooks (before the machine runs). -> FileLog"""
    log = FileLog(m, entries(lo, hi))
    for c in m.cores:
        log._hook(c)
    return log


def sectors(card, since=0.0):
    """The card's own read / write commands since `since` pretend s: [(s, name, argument)].
    The second witness: every one should lie next to a logged call."""
    out = []
    for clock, name, arg, kind, answer, note in card.log:
        s = clock / 27e6
        if s >= since and name.split()[:1] in (['CMD17'], ['CMD18'], ['CMD24'], ['CMD25']):
            out.append((s, name.split()[0], arg))
    return out


def main():
    import bench
    import cardfiles
    a = sys.argv[1:]
    seconds = float(a[0]) if a and not a[0].startswith('--') else 6.0
    lens = a[a.index('--lens') + 1] if '--lens' in a else '15mm'
    rig = bench.Rig(card=cardfiles.picture_card(), playback=True, lens=lens, live=lens == '15mm')
    log = attach(rig.m)

    def run(sec):
        end = rig.m.timers.clock / 27e6 + sec
        while rig.m.timers.clock / 27e6 < end:
            rig.controls.pump()
            rig.touch.pump()
            if not rig.m.run(5, until=rig.until).startswith('turn budget'):
                return
    run(seconds)
    if '--play' in a:
        rig.controls.tap('play')
        run(5.0)
    print('%d entries hooked, %d entered, %d calls with text; screen %#06x' % (
        len(log.addrs), len(log.entered), len(log.calls), rig.m.u32(bench.SCREEN_WORD) & 0xFFFF))
    log.show()


if __name__ == '__main__':
    main()
