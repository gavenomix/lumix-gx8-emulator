"""Test: the file-name log (filelog.py) sees what the firmware asks its card for.

Two things we KNOW the firmware does with a card (positive controls), on the bench's own rig
(picture card, 15 mm, live view), a start and one press of Playback:
  1. hooks are in: at least 50 entries of the file layer, and more than 20 of them entered;
  2. before Playback the firmware looks into the picture folder: a name under \\DCIM is logged;
  3. on entering Playback it opens the pictures: \\DCIM\\100_PANA\\P1000001.JPG is logged;
  4. it looks for an update file - the official update's own name: the search
     \\GX8__V??.BIN is logged. (Written first as "on entering Playback, not before": WRONG, and
     the test said so - the firmware searches the card's root for update files at EVERY
     start with a card, about 0.64 pretend s in, and not again on entering Playback [EMU].)
  5. the second witness: the card saw read commands, and the first logged path (a name with
     a backslash) does not come later than 0.5 pretend s after the card's first sector read.
The third control - the firmware's ROM BACKUP creating GX8U.TXT in service mode - needs a
service start and is run by dev/card_door/passes.py, not here (minutes).

--wrong nohook    no hooks added: must fail (1 - 5).
--wrong nocard    the slot empty: must fail (1 - 5).
Offline. Run:  C:\\Python314\\python -P tools/emu/test_filelog.py [--wrong nohook|nocard]
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import bench  # noqa: E402
import cardfiles  # noqa: E402
import filelog  # noqa: E402

bad = []


def check(name, ok, detail=''):
    print('%-4s %-62s %s' % ('ok' if ok else 'FAIL', name, detail))
    if not ok:
        bad.append(name)


def run(rig, seconds):
    m = rig.m
    end = m.timers.clock / 27e6 + seconds
    while m.timers.clock / 27e6 < end:
        rig.controls.pump()
        rig.touch.pump()
        if not m.run(5, until=rig.until).startswith('turn budget'):
            return False
    return True


def main():
    wrong = sys.argv[sys.argv.index('--wrong') + 1] if '--wrong' in sys.argv else None
    if wrong not in (None, 'nohook', 'nocard'):
        raise SystemExit('--wrong nohook | nocard')
    rig = bench.Rig(card=False if wrong == 'nocard' else cardfiles.picture_card(), playback=True, lens='15mm', live=True)
    m = rig.m
    log = filelog.attach(m) if wrong != 'nohook' else filelog.FileLog(m, [])
    run(rig, 4.0)
    pressed = m.timers.clock / 27e6
    rig.controls.tap('play')
    run(rig, 5.0)
    before, after = log.names(until=pressed), log.names(since=pressed)
    check('1 hooks in, the file layer entered', len(log.addrs) >= 50 and len(log.entered) > 20,
          '%d entries hooked, %d entered, %d calls with text' % (len(log.addrs), len(log.entered), len(log.calls)))
    check('2 before Playback: a name under \\DCIM', any(t.upper().lstrip('A:').startswith('\\DCIM') for t in before),
          '%d names before the press' % len(before))
    check('3 in Playback: the first picture is opened', '\\DCIM\\100_PANA\\P1000001.JPG' in after,
          '%d names after the press' % len(after))
    upd = '\\GX8__V??.BIN'
    check('4 the search for an update file (at the start)', upd in before,
          'before the press %s%s, after it %s' % (upd in before, ' (at %.3f s)' % before[upd][0] if upd in before else '',
                                                  upd in after))
    reads = filelog.sectors(rig.card) if rig.card is not None else []
    first_name = min((v[0] for t, v in log.names().items() if '\\' in t), default=None)
    check('5 the card saw sector reads; the first path is not late',
          bool(reads) and first_name is not None and first_name <= reads[0][0] + 0.5,
          '%d read / write commands, first at %s s; first name at %s s' % (
              len(reads), reads and '%.3f' % reads[0][0], first_name and '%.3f' % first_name))
    if bad:
        print('FAILED: %s' % ', '.join(bad))
        sys.exit(1)
    print('all ok')


if __name__ == '__main__':
    main()
