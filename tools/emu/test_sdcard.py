"""Test: with a card in the slot (sdcard.py) the firmware finds it, sets it up and mounts it [EMU].

Part 1, no emulator: the FAT32 builder's volume reads back (boot sector, cluster 2 starts
on a 4 MiB boundary, an optional DCIM folder is found), the sparse image keeps writes apart
from its base, and the CSD holds the size it was built from.

Part 2: the Stage 3 machine boots with sdcard.attach() and a newly formatted 8 GB card, and
runs 1.3 pretend seconds. Checked:
  * the firmware's set-up sequence reaches the card in the order of FUN_0015c78a: CMD0, CMD8,
    ACMD41 (ready, high capacity), CMD2, CMD3, CMD9, CMD7, CMD16, ACMD6, ACMD51, CMD6 (ask,
    then switch to high speed), ACMD13;
  * every command got an answer, except the one that must not get one (CMD7 with address 0,
    "deselect", sent without waiting: FUN_0015bc0a); no command the card does not know; no
    register access the model did not expect;
  * the firmware read the partition table (sector 0) and the boot sector (sector 8192) and
    the whole first FAT;
  * the firmware's driver took the card as SDHC with the right size: its context (0x1CA2F00,
    second entry of the table at 0x1CA32B0) holds type 0x0202 at +0xF8, the card's address at
    +0x2C and the sector count at +8 (FUN_0015d3fe, FUN_0015ba82, the size check);
  * the controller bytes at 0x1C77C10 reach 02 02 02 00 - what the body shows with a card
    mounted [HW, ram/vars_a_2026-11-19.bin; with no card answering they end 02 03 03 01];
  * the five key-gate words at 0x1E668E8 were raised and are all 0 again (keys accepted);
  * the firmware then wrote to the card and the volume still reads back: it made the folders
    DCIM, MISC and PRIVATE itself;
  * the firmware has the cluster size, and its free-cluster word lies between the free
    entries of the FAT that is on the card after its writes and those of a new card (it is
    not equal to the FAT at the end: the word is 9 clusters behind, see FREE_CLUSTERS), and
    it worked out a "pictures left" number;
  * no core dead or parked; no interrupt opened at a place the emulator does not watch
    (gx8smp, Machine.missed_unmask).
The times printed are pretend seconds (27,000,000 timer counts); only their order means
anything.

--wrong [acmd41|csd|mute]   put a faulty card in (never ready / CSD of the wrong version /
          answers nothing). The test must then FAIL: run it once to see that it can.

What this does NOT show: that the body's controller or a real card behave like sdcard.py
(the model is ours, written from the driver's register use), nor anything about the body's
own card, which is a 64 GB card in a faster mode than the one modelled here.

Offline. Run:  C:/Python314/python -P tools/emu/test_sdcard.py [--wrong [KIND]]   exit 0 = pass
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import gx8smp  # noqa: E402
import sdcard  # noqa: E402

CTL = 0x1C77C10                 # controller bytes (body with a card mounted: 02 02 02 00)
GATE = 0x1E668E8                # five words: any not 0 = keys are ignored (bench.KEY_GATE)
CONTEXT_TABLE = 0x1CA32B0       # DAT_0015d8f8: (context, slot number) pairs; slot 2 = 0x7C310000
FREE_CLUSTERS = 0x1C7C7F4       # DAT_003734e4 + 0x14, +0x1C = bytes per cluster: inputs of the
#                                 capacity sums in FUN_003733ee [OBS use]. Meaning [INF, from the
#                                 numbers in this run]: free clusters when it was last set. It
#                                 is 242,303 at mount (all but the root's cluster), 242,191 after
#                                 the LUMIX files, and is not set again for the 9 clusters of
#                                 the AVCHD folders made after that [EMU].
PICTURES_LEFT = 0x1E59D5C       # DAT_003734f0 + 0x2D4 = result of FUN_00373128 (picture size and
#                                 quality go in) [OBS]; "pictures left" is our reading [INF]
SECONDS = 1.3
ORDER = [('CMD0', None), ('CMD8', None), ('ACMD41', 'ready'), ('CMD2', None), ('CMD3', None),
         ('CMD9', None), ('CMD7', None), ('CMD16', None), ('ACMD6', None), ('ACMD51', None),
         ('CMD6', 0x00FFFFF1), ('CMD6', 0x80FFFFF1), ('ACMD13', None)]


def part1():
    img = sdcard.make_fat32(dcim=True)
    lay = img.layout
    info, tree = sdcard.fat32_tree(img)
    base = bytes(range(256)) * 4
    sp = sdcard.SparseImage(2, base=base)
    sp.write(1, b'\x5A' * 512)
    layers = sp.read(0) == base[:512] and sp.read(1) == b'\x5A' * 512 and base[512:516] == bytes(range(4))
    sp.erase(0, 1)
    erased = sp.read(0, 2) == bytes(1024) and not sp.written
    sp.write(0, b'\xA5' * 512)
    erased = erased and sp.read(0, 2) == b'\xA5' * 512 + bytes(512)
    csd = sdcard.make_csd(img.sectors)
    c_size = (csd >> 48) & 0x3FFFFF
    return [
        ('builder: nothing counted as written yet', not img.written and len(img.preset) > 8),
        ('sparse image: erase reads 0, a later write shows', erased),
        ('builder: boot sector signature', info['signature']),
        ('builder: partition at 8192, 64 sectors per cluster', info['start'] == 8192 and info['spc'] == 64),
        ('builder: cluster 2 on a 4 MiB boundary', (lay['start'] + lay['data_start']) % 8192 == 0),
        ('builder: FAT covers every cluster', lay['fat'] * 128 >= lay['clusters'] + 2),
        ('builder: DCIM folder reads back', [t[0] for t in tree] == ['/DCIM']),
        ('builder: empty card has an empty root', sdcard.fat32_tree(sdcard.make_fat32())[1] == []),
        ('sparse image: base, write, base unchanged', layers),
        ('CSD: version 2, size field = sectors', csd >> 126 == 1 and (c_size + 1) * 1024 == img.sectors),
    ]


def part2(wrong):
    m = gx8smp.Machine()
    card = sdcard.attach(m, wrong=wrong)
    seen = {'ctl': None, 'gate_up': None, 'gate_zero': None}

    def until(mm):
        clk = mm.timers.clock
        if seen['ctl'] is None and bytes(mm.ram[CTL:CTL + 4]) == b'\x02\x02\x02\x00':
            seen['ctl'] = clk
        gate = any(mm.u32(GATE + 4 * i) for i in range(5))
        if gate and seen['gate_up'] is None:
            seen['gate_up'] = clk
        if seen['gate_up'] is not None:
            if gate:
                seen['gate_zero'] = None
            elif seen['gate_zero'] is None:
                seen['gate_zero'] = clk
        return clk >= SECONDS * 27e6

    stop = m.run(200_000, until=until)

    def secs(clk):
        return 'never' if clk is None else '%.3f s' % (clk / 27e6)

    # the set-up sequence, in order
    pos, missing = 0, []
    for name, want in ORDER:
        for i in range(pos, len(card.log)):
            clock, cname, arg, kind, answer, note = card.log[i]
            if cname.split()[0] != name or kind is None:
                continue
            if want == 'ready' and not answer >> 30 == 3:
                continue
            if isinstance(want, int) and arg != want:
                continue
            pos = i + 1
            break
        else:
            missing.append(name)
    silent = [(e[1], e[2]) for e in card.log if e[3] is None]
    allowed = [s for s in silent if s[0].startswith('CMD7 ') and s[1] == 0]
    reads = set()
    for clock, kind, lba, n in card.io:
        if kind == 'R':
            reads.update(range(lba, lba + n))
    lay = card.image.layout
    fat0 = lay['start'] + lay['reserved']
    ctx = m.u32(CONTEXT_TABLE + 8)
    try:
        info, tree = sdcard.fat32_tree(card.image)
    except Exception as e:                     # a volume the firmware broke would land here
        info, tree = {'signature': False}, []
        print('volume does not read back: %r' % e)
    top = [t[0] for t in tree if t[0].count('/') == 1]
    writes = [e for e in card.io if e[1] == 'W']
    first_data = next((e[0] for e in card.io if e[1] == 'R'), None)
    fat = card.image.read(fat0, lay['fat'])
    free = sum(1 for c in range(2, lay['clusters'] + 2) if fat[4 * c:4 * c + 4] == b'\0\0\0\0')
    fw_free, fw_cluster, fw_left = m.u32(FREE_CLUSTERS), m.u32(FREE_CLUSTERS + 8), m.u32(PICTURES_LEFT)

    print('stop: %s; pretend %.3f s' % (stop, m.timers.clock / 27e6))
    print('commands: %d (%d without answer: %s)' % (len(card.log), len(silent), sorted(set(silent))[:6]))
    print('transfers: %d reads, %d writes, %d sectors written so far' % (
        len(card.io) - len(writes), len(writes), len(card.image.written)))
    print('first command %s, first sector read %s, last transfer %s' % (
        secs(card.log[0][0] if card.log else None), secs(first_data),
        secs(card.io[-1][0] if card.io else None)))
    print('controller bytes 0x1C77C10: %s (02 02 02 00 first seen at %s)' % (
        bytes(m.ram[CTL:CTL + 8]).hex(' '), secs(seen['ctl'])))
    print('key gate: raised at %s, all 0 from %s' % (secs(seen['gate_up']), secs(seen['gate_zero'])))
    print('driver context %#x: type %#06x, address %#06x, sectors %d' % (
        ctx, m.u32(ctx + 0xF8) & 0xFFFF, m.u32(ctx + 0x2C) & 0xFFFF, m.u32(ctx + 8)))
    print('card after the run: %s' % ', '.join(t[0] for t in tree))
    print('free clusters: the FAT on the card says %d; firmware word 0x1C7C7F4 = %d, cluster '
          'size word = %d bytes; "pictures left" word 0x1E59D5C = %d' % (free, fw_free, fw_cluster, fw_left))
    return [
        ('firmware has the cluster size (32768 bytes)', fw_cluster == 512 * lay['spc']),
        ('its free-cluster word: between FAT now and a new card', free <= fw_free <= lay['clusters'] - 1),
        ('firmware worked out a number of pictures left', 0 < fw_left < 100000),
        ('set-up sequence complete and in order', not missing),
        ('every command answered (but the deselect)', silent == allowed and len(allowed) <= 4),
        ('no unknown command, no unexpected access', not card.unknown and not card.odd),
        ('card selected, 4 data lines, high speed', card.state == sdcard.TRAN and card.wide and card.high_speed),
        ('partition table and boot sector read', 0 in reads and lay['start'] in reads),
        ('first FAT read completely', all(s in reads for s in range(fat0, fat0 + lay['fat']))),
        ('driver: SDHC (type 0x0202)', m.u32(ctx + 0xF8) & 0xFFFF == 0x0202),
        ('driver: card address and size', m.u32(ctx + 0x2C) & 0xFFFF == card.RCA
         and m.u32(ctx + 8) == card.image.sectors),
        ('controller bytes 02 02 02 00', bytes(m.ram[CTL:CTL + 4]) == b'\x02\x02\x02\x00'),
        ('key gate raised, then all 0 to the end', seen['gate_up'] is not None
         and seen['gate_zero'] is not None),
        ('firmware wrote to the card', len(writes) > 10),
        ('volume reads back, DCIM / MISC / PRIVATE made', info['signature']
         and {'/DCIM', '/MISC', '/PRIVATE'} <= set(top)),
        ('no core dead or parked', not [c.n for c in m.cores if c.state in ('dead', 'parked')]),
        ('no interrupt opened at an unwatched place', not m.missed_unmask),
    ]


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--wrong', nargs='?', const='acmd41', choices=('acmd41', 'csd', 'mute'),
                    help='faulty card: the test must FAIL')
    a = ap.parse_args()
    if not os.path.exists(gx8smp.DEFAULT_NAND):
        print('SKIP: no NAND image at %s' % gx8smp.DEFAULT_NAND)
        return 2
    if a.wrong:
        print('faulty card: %s' % a.wrong)
    checks = part1() + part2(a.wrong)
    ok = True
    for name, good in checks:
        print('  %-50s %s' % (name, 'ok' if good else 'FAIL'))
        ok &= bool(good)
    print('RESULT: %s' % ('PASS' if ok else 'FAIL'))
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
