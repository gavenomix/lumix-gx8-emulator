"""Boot read-set: which pages of the chip the firmware reads on the way to the shooting screen.

Boots the bench rig (gx8smp + the experiments, as test_bench_boot.py) on a chip image and
takes a copy of the NAND model's page-read counter (machine.nand.page_reads) at three marks:
  A  the plug-in loader FUN_0015e3d4 is entered for postboot1 (mount and settings are done);
  B  task 146 has completed event flag 0x42 (0x151C00: all five plug-ins loaded);
  C  the first finished frame (the shooting screen).
Physical pages are turned into storage logical blocks with patch_image.Layout (the same map
the firmware builds; test_patched_boot.py compares the two) and listed per section.

All [EMU]: a boot in P mode, no card, no lens, the body's saved settings. Another mode, a
menu, playback or a card will read more (fonts and graphics above all). "Never read" below
means "not read in this boot", nothing more.

Offline. Run:  C:\\Python314\\python -P tools/emu/boot_readset.py [IMAGE] [--json OUT]
"""
import collections
import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import bench  # noqa: E402
import gx8smp  # noqa: E402
from unicorn import UC_HOOK_CODE  # noqa: E402
from unicorn.arm_const import UC_ARM_REG_R0  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
sys.path.insert(0, os.path.join(ROOT, 'tools', 'nand'))
import gx8nand  # noqa: E402
import patch_image as pi  # noqa: E402

LOADER, ALL_LOADED = 0x15E3D4, 0x151C00
PPB = 64
# storage sections by first logical block (window offset / 0x20000); a section runs to the next
SECTIONS = [(name, off // 0x20000) for name, off in gx8nand.STORAGE_SECTIONS]


def section_ranges(n_logical):
    out = []
    for i, (name, first) in enumerate(SECTIONS):
        end = SECTIONS[i + 1][1] if i + 1 < len(SECTIONS) else n_logical
        size = os.path.getsize(os.path.join(gx8smp.DEC, name + '.bin'))
        used = min(end, first + (size + 0x1FFFF) // 0x20000)
        out.append((name, first, used))
        if used < end:
            out.append(('(gap after %s)' % name, used, end))
    return out


def main(argv):
    out_json = argv[argv.index('--json') + 1] if '--json' in argv else None
    args = [a for a in argv[1:] if not a.startswith('--') and a != out_json]
    image = args[0] if args else gx8smp.DEFAULT_NAND
    orig = gx8smp.Machine.__init__
    gx8smp.Machine.__init__ = lambda self, *a, **k: orig(self, *a, **dict(k, nand=image))
    try:
        rig = bench.Rig()
    finally:
        gx8smp.Machine.__init__ = orig
    m = rig.m
    marks, loads = {}, []

    def on_loader(uc, addr, size, _):
        idx = uc.reg_read(UC_ARM_REG_R0)
        loads.append((idx, m.turn, len(m.nand.page_reads)))
        if idx == 0 and 'A' not in marks:
            marks['A'] = (m.turn, dict(m.nand.page_reads))

    def on_done(uc, addr, size, _):
        if 'B' not in marks:
            marks['B'] = (m.turn, dict(m.nand.page_reads))
    for c in m.cores:
        c.uc.hook_add(UC_HOOK_CODE, on_loader, begin=LOADER, end=LOADER)
        c.uc.hook_add(UC_HOOK_CODE, on_done, begin=ALL_LOADED, end=ALL_LOADED)
    stop = m.run(4000, until=lambda mm: rig.until(mm) or mm.vd_from is not None)
    marks['C'] = (m.turn, dict(m.nand.page_reads))
    if 'A' not in marks or 'B' not in marks or m.vd_from is None:
        print('FAIL: the boot did not reach all three marks (%s; marks %s)' % (stop, sorted(marks)))
        return 1

    with open(image, 'rb') as fh:
        lay = pi.Layout(fh.read())
    p2l = {b: lb for lb, b in lay.l2p.items()}
    first = lay.first

    def area(page):
        b = page // PPB
        if b in p2l:
            return 'storage', p2l[b]
        if b >= first:
            return ('storage-free' if b in lay.free else 'storage-other'), b
        if b <= 1:
            return 'boot', b
        if b in (lay.desc['mgmt_a'], lay.desc['mgmt_b']):
            return 'bad-block table', b
        return 'program area', b

    print('image: %s' % os.path.relpath(image, ROOT))
    print('marks (turn, distinct pages read, page reads): ' + ', '.join(
        '%s = turn %d, %d, %d' % (k, marks[k][0], len(marks[k][1]), sum(marks[k][1].values())) for k in 'ABC'))
    print('loader entered (plug-in index, turn, distinct pages so far): %s' % loads)
    ctl = m.nand.ctl
    print('erases %s, unknown commands %s, FIFO underflow %d' % (ctl.erases, ctl.unexpected, ctl.underflow))

    # outside the mapped storage blocks
    by_area = {k: collections.Counter() for k in 'ABC'}
    for k in 'ABC':
        for page in marks[k][1]:
            a, _ = area(page)
            by_area[k][a if a != 'storage' else 'storage, mapped blocks'] += 1
    print('\ndistinct pages read, by area            until A   until B   until C')
    for a in ('boot', 'bad-block table', 'program area', 'storage-free', 'storage-other', 'storage, mapped blocks'):
        print('  %-36s %8d  %8d  %8d' % (a, by_area['A'][a], by_area['B'][a], by_area['C'][a]))
    free_pages = collections.Counter(p % PPB for p in marks['C'][1] if area(p)[0] == 'storage-free')
    print('  free storage blocks: page-in-block of the pages read: %s' % dict(free_pages))

    # mapped storage, per section
    rows, table = section_ranges(lay.n_logical), []
    print('\nstorage section        logical blocks   mapped   pages   read until A   until B   until C   '
          'blocks: all 64 pages / page 0 only / untouched (at C)')
    for name, lo, hi in rows:
        blocks = [lb for lb in range(lo, hi) if lb in lay.l2p]
        cnt = {}
        for k in 'ABC':
            cnt[k] = sum(1 for page in marks[k][1] if area(page) == ('storage', p2l.get(page // PPB))
                         and lo <= p2l[page // PPB] < hi)
        per = collections.Counter()
        pages_c = collections.defaultdict(set)
        for page in marks['C'][1]:
            a, lb = area(page)
            if a == 'storage' and lo <= lb < hi:
                pages_c[lb].add(page % PPB)
        for lb in blocks:
            s = pages_c.get(lb, set())
            per['all' if len(s) == PPB else 'page0' if s == {0} else 'none' if not s else 'part'] += 1
        table.append({'section': name, 'first': lo, 'end': hi - 1, 'mapped': len(blocks),
                      'pages': len(blocks) * PPB, 'A': cnt['A'], 'B': cnt['B'], 'C': cnt['C'],
                      'blocks_all': per['all'], 'blocks_page0_only': per['page0'],
                      'blocks_untouched': per['none'], 'blocks_part': per['part']})
        if hi > lo:
            print('  %-20s %4d - %-4d      %5d  %6d   %10d  %8d  %8d   %d / %d / %d%s' % (
                name, lo, hi - 1, len(blocks), len(blocks) * PPB, cnt['A'], cnt['B'], cnt['C'],
                per['all'], per['page0'], per['none'], ('  (+%d partly)' % per['part']) if per['part'] else ''))
    multi = sum(1 for n in marks['C'][1].values() if n > 1)
    print('\npages read more than once until C: %d (most: %s)' % (
        multi, [(p // PPB, p % PPB, n) for p, n in collections.Counter(marks['C'][1]).most_common(4)]))
    if out_json:
        with open(out_json, 'w') as fh:
            json.dump({'marks': {k: {'turn': marks[k][0], 'distinct': len(marks[k][1])} for k in 'ABC'},
                       'loads': loads, 'sections': table,
                       'areas': {k: dict(by_area[k]) for k in 'ABC'}}, fh, indent=1)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
