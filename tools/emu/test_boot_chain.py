"""Test: a start from the chip alone (gx8loader.py + pl330.py), all [EMU].

1. The camera's own loaders run from the chip image: loader1 (the first two pages, at address
   0) -> the first part of loader2 (read by loader1 into the chip's internal memory, shown at
   address 0 by the switch 0x7C15024C) -> the rest of loader2 (at 0x7C180000) -> loader3 (read
   into RAM, address 0 switched back) -> the jump to `program`'s entry 0x20004. Checked: it
   ends there, address 0 was switched twice (field 0xA, then 0xC), 103 chip pages were read,
   no chip command the model does not know, and RAM 0x20000 - 0x3FFFF equals the first block
   of the chip's `program` - which only the DMA controller model can have put there.
2. A gx8smp.Machine started from that RAM and from the four words the loaders left at
   0x7C015088 (gx8loader.from_chip): the firmware reads the OTHER 71 blocks of `program` from
   the chip through the DMA controller (18,176 controller programs, 9,306,112 bytes, 11,972
   chip page reads), mounts its storage and loads the five plug-ins; all four cores come to
   rest. Checked against a machine started the old way (all of `program` copied into RAM by
   us) after the same number of turns: `program`'s own region byte for byte, and RAM
   0x920000 - 0x23FFFFF but for at most 32 bytes (11 seen, in the firmware's variables).
   CHANGED 2026-11-25 after the review: until then the word was not carried, the firmware
   loaded all 72 blocks again over itself, and this test had pinned that (18,432).

--wrong nodma     the machine gets no DMA controller: the rest of `program` never arrives -> FAIL
--wrong nocarry   the loaders' word 0x7C015088 is not handed over: all 72 blocks are loaded -> FAIL
--wrong noswitch  the address-0 switch does nothing: loader1 runs itself again for ever -> FAIL
--wrong notready  the memory-chip interface never says "done": loader2 waits for ever -> FAIL

Run:  C:\\Python314\\python -P tools/emu/test_boot_chain.py [--wrong nodma|nocarry|noswitch|notready]
exit 0 = pass, 1 = fail, 2 = no chip image
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import unicorn  # noqa: E402,F401
import gx8smp  # noqa: E402
import gx8loader  # noqa: E402

TURNS = 1500
PLUGINS = [0x920000, 0xCC0000, 0x1320000, 0x1340000, 0x1360000]


def main():
    wrong = sys.argv[sys.argv.index('--wrong') + 1] if '--wrong' in sys.argv else None
    image = gx8smp.DEFAULT_NAND
    if not os.path.exists(image):
        print('SKIP: no NAND image at %s' % image)
        return 2
    if wrong == 'noswitch':
        gx8loader.Loaders._remap = lambda self, field: self.remaps.append((self.n_blocks, field, 'ignored'))
    if wrong == 'notready':
        gx8loader.READS[0x7C3C0040] = 0
    bad = []

    def chk(name, ok, detail=''):
        print('%-4s %-66s %s' % ('ok' if ok else 'FAIL', name, detail))
        if not ok:
            bad.append(name)

    # 1. the loaders alone
    ld = gx8loader.Loaders(image)
    ld.run(3_000_000)
    chk('the loaders end at program\'s entry', ld.stop == 'reached program', ld.stop)
    chk('address 0 switched twice: field 0xA, then 0xC', [f for _, f, _ in ld.remaps] == [0xA, 0xC],
        str(ld.remaps))
    chk('103 chip pages read', sum(ld.chip.page_reads.values()) == 103, str(sum(ld.chip.page_reads.values())))
    chk('no chip command the model does not know, no ECC failure',
        not ld.chip.ctl.unexpected and not ld.chip.ecc['bad'])
    chk('nothing written to the chip', not ld.chip.ctl.programs and not ld.chip.ctl.erases)
    chk('256 DMA programs, 131,072 bytes, all instructions known',
        len(ld.dma.starts) == 256 and sum(x[2] for x in ld.dma.starts) == 0x20000 and not ld.dma.unknown,
        '%d programs' % len(ld.dma.starts))
    prog = open(os.path.join(gx8smp.DEC, 'program.bin'), 'rb').read()
    first = b''.join(gx8loader.nandwrite.page_data(ld.chip.page(4 * 64 + p)) for p in range(64))
    chk('RAM 0x20000 - 0x3FFFF = the chip\'s block 4', ld.ram(0x20000, 0x20000) == first)
    chk('the chip\'s block 4 = the first 128 KB of program', first == prog[:0x20000])
    chk('the rest of program is not in RAM yet', not any(ld.ram(0x40000, 0x100000)))
    if bad:
        print('RESULT: FAIL: ' + '; '.join(bad))
        return 1

    # 2. the main machine from that memory, against the old start
    old = gx8smp.Machine(nand=image)
    old.run(TURNS)
    new = gx8smp.Machine(nand=image)
    gx8loader.from_chip(new, wrong=wrong)
    stop = new.run(TURNS)
    chk('all four cores at rest', all(c.state == 'sleep' for c in new.cores),
        '%s; %s' % (stop, [(c.state, str(c.why)[:30]) for c in new.cores]))
    chk('five plug-ins loaded', all(bytes(new.ram[b:b + 4]) == b'LOAD' for b in PLUGINS))
    dma = getattr(new, 'dma', None)
    chk('18,176 DMA programs stored 9,306,112 bytes (71 blocks)', dma is not None and len(dma.starts) == 18176
        and sum(x[2] for x in dma.starts) == len(prog) - 0x20000 and not dma.unknown,
        'no controller' if dma is None else '%d programs, %d bytes' % (len(dma.starts), sum(x[2] for x in dma.starts)))
    chk('11,972 chip page reads', sum(new.nand.page_reads.values()) == 11972, str(sum(new.nand.page_reads.values())))
    a, b = bytes(old.ram[0x20000:0x920000]), bytes(new.ram[0x20000:0x920000])
    d = sum(1 for x, y in zip(a, b) if x != y) if a != b else 0
    chk('the region of program as after the old start, byte for byte', d == 0, '%d bytes differ' % d)
    a, b = bytes(old.ram[0x920000:0x2400000]), bytes(new.ram[0x920000:0x2400000])
    d = sum(1 for x, y in zip(a, b) if x != y) if a != b else 0
    chk('RAM 0x920000 - 0x23FFFFF as after the old start (<= 32 bytes differ)', d <= 32, '%d bytes differ' % d)
    print('RESULT: %s' % ('PASS' if not bad else 'FAIL: ' + '; '.join(bad)))
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
