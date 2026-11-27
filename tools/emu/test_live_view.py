"""Test: the firmware's own live view in the emulator (bench.Rig(playback=True, live=True)).

With the normal frame message and a "valid" frame information (exp_frames, live), the image
processor's live starts answered (exp_isp.answer_armed) and a sensor picture for the viewers
(exp_sensor.py), against the body's reads of 2026-11-25 (notes/BODY_READ_liveview*.md [HW]):

Part A, lens '15mm', 2.5 pretend s on the shooting screen:
  1. the lens "busy" word 0x1C6F864 is 0 (the body's value; it starts as 1 and only the
     firmware's start-up exposure step clears it);
  2. the picture mute is lifted: the mute words 0x1C7B9B4 / B8 are 0 / 0 as on the body;
  3. the display's plane A is on (0x7C050E60 bit 0), points at a live buffer (0x90000000 +
     n x 0xE0000; the body was seen at n = 0 and 1, the emulator also goes to n = 2), row word
     0x000E000E, window 0x028001E0 / 0x48 / 0x000D000D - the body's values word for word;
  4. task 45's flags + 0 / + 4 / + 0x18 / + 0x38 are 2 / 2 / 0 / 0 as on the body;
  5. the image processor got live starts (the firmware writes its start in bursts of five) and
     they name a 1,732 x 782 source (the body's live-view job reads a 1,728 x 778 one).
     CHANGED 2026-11-26 with the timer rule as the default: the firmware's own frame sequencer
     posts the frame messages now, and a live start comes with each NORMAL frame (0x2D103);
     its exposure program asks for 7 frames an exposure here (word 0x1D19BF0; the body had 1
     [HW, ram/liveview]), so about 4 starts a second, not 30 - the check takes 2 to 35. With
     GX8_TIMER_RELOAD=0 (the old model, our forced message every frame) it is 25 to 35 as before;
  6. the viewers get the sensor picture for the plane, in the firmware's window (40, 0, 640,
     480); no firmware error, no core stopped;
  7. Playback still works from there: the Playback button gives screen 0x3001 and the plane no
     longer shows a live buffer; pressed again, screen 0x1001 and the live picture is back.
  8. the look (exp_look.py): in Standard the viewers' picture is the sensor picture itself;
     Vivid picked in Q.MENU by touch gives style byte 1, Vivid's curve in the block (first rise 14)
     and another picture, still in colour (8a);
     Monochrome picked in Q.MENU by touch gives the style byte 3, the firmware's word at settings
     block + 0x14D4 goes 0x80 -> 0x83 (the body's values), and the viewers' picture has no
     colour; Standard picked again gives the untouched picture back.
Part B, lens 'none', 3 pretend s: the focal-length question (screen 0x10CF) with plane A on a
  live buffer under it.

--wrong nolive    the rig without live=True: must fail (1 - 6 with the old timer model; with the
                  rule, the default, only 5 and 6 fail - review 2026-11-26: no variant shows
                  that checks 1 - 4 can fail in the default model; a silent-lens live rig would).
--wrong silentlens  ADDED 2026-11-26 (step 0 of notes/PLAN_card_door.md): the live rig with a lens
                  that never answers (lens=None, a state no body has). Must fail in the DEFAULT
                  timer model. Seen 2026-11-26: checks 2, 3, 5 and 6 fail; 1 and 4 still pass, so
                  NO variant shows yet that checks 1 and 4 can fail in the default model.
--wrong novalid   the normal frame message, but the three "valid" words left 0: must fail.
                  CHANGED 2026-11-26: this variant runs the OLD timer model (it sets
                  GX8_TIMER_RELOAD=0 for itself). With the timer rule, the default since that
                  day, the firmware's own frame sequencer sets the three words to 1 / 1 / 1
                  itself (the body's values [HW]) and our words are not needed [EMU], so the
                  variant could not fail there.
--wrong noarmed   live starts not answered: must fail (5).
--wrong nolook    the look switched off (Sensor.look = False): must fail (8).
Offline. Run:  C:\\Python314\\python -P tools/emu/test_live_view.py [--wrong nolive|silentlens|novalid|noarmed|nolook]
"""
import os
import struct
import sys

if '--wrong' in sys.argv and sys.argv[sys.argv.index('--wrong') + 1:][:1] == ['novalid']:
    os.environ['GX8_TIMER_RELOAD'] = '0'            # see the text above: an old-model variant
    os.environ.pop('GX8_FRAME_MSG', None)
sys.path.insert(0, os.path.dirname(__file__))
import bench  # noqa: E402
import cardfiles  # noqa: E402
import exp_frames  # noqa: E402
import exp_sensor  # noqa: E402
import picplane  # noqa: E402

SCREEN = bench.SCREEN_WORD
BUSY, MUTE, FLAGS = 0x1C6F864, 0x1C7B9B4, 0x1C7B9FC
LIVE_BUFFERS = (0x90000000, 0x900E0000, 0x901C0000)
bad = []


def check(name, ok, detail=''):
    print('%-4s %-58s %s' % ('ok' if ok else 'FAIL', name, detail))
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


def tap(rig, name, settle):
    rig.controls.tap(name)
    c = rig.controls
    while c.tapping or c.taps or c.held:
        if not run(rig, 0.05):
            return
    run(rig, settle)


def reg(m, a):
    page = a & ~0xFFF
    return int.from_bytes(bytes(m.hw_page(page)[a - page:a - page + 4]), 'little')


def screen(m):
    return struct.unpack_from('<H', m.ram, SCREEN)[0]


def part_a(wrong):
    print('-- A: 15 mm, shooting screen')
    if wrong == 'novalid':
        exp_frames.VALID = (0, 0, 0)
    rig = bench.Rig(card=cardfiles.picture_card(), playback=True, lens=None if wrong == 'silentlens' else '15mm',
                    live=wrong != 'nolive')
    m = rig.m
    if wrong == 'noarmed':
        m.isp.answer_armed = False
    alive = run(rig, 2.5)
    check('1 lens busy word is 0', m.u32(BUSY) == 0, '%d' % m.u32(BUSY))
    check('2 picture mute lifted', (m.u32(MUTE), m.u32(MUTE + 4)) == (0, 0), '%d / %d' % (m.u32(MUTE), m.u32(MUTE + 4)))
    addr, row, on = reg(m, 0x7C050E20), reg(m, 0x7C050E40), reg(m, 0x7C050E60)
    win = (reg(m, 0x7C050F44), reg(m, 0x7C050F48), reg(m, 0x7C050F4C))
    check('3 plane A on, at a live buffer, the body\'s row and window',
          on & 1 == 1 and addr in LIVE_BUFFERS and row == 0x000E000E and win == (0x028001E0, 0x48, 0x000D000D),
          'on-word %#x address %#x row %#x window %#x / %#x / %#x' % ((on, addr, row) + win))
    flags = [m.u32(FLAGS + o) for o in (0, 4, 0x18, 0x38)]
    check('4 task 45 flags 2 / 2 / 0 / 0', flags == [2, 2, 0, 0], str(flags))
    isp = getattr(m, 'isp', None)
    armed = [j for j in isp.jobs if j.get('armed')]
    per_s = isp.armed / max(0.1, m.timers.clock / 27e6 - 0.8)          # live view is up from about 0.8 s
    old_timer = not bench.gx8smp.RELOAD_RESTARTS
    lo, hi = (25, 35) if old_timer else (2, 35)
    check('5 live starts answered (%s), source 1,732 x 782' % ('once a frame' if old_timer else 'once a normal frame'),
          lo <= per_s <= hi and any(j['src_size'] == [1732, 782] for j in armed),
          '%d answered, %.1f a second; frames an exposure %d; sources %s' % (
              isp.armed, per_s, m.u32(0x1D19BF0), sorted({tuple(j['src_size']) for j in armed})))
    pic, key = picplane.Shown().look(m, screen(m))
    dead = [(c.n, c.why) for c in m.cores if c.state in ('dead', 'parked')]
    check('6 viewers get the sensor picture in the window; no error',
          alive and pic is not None and pic is getattr(getattr(m, 'sensor', None), 'image', None)
          and picplane.window(m) == (40, 0, 640, 480) and screen(m) == 0x1001 and rig.fw_error is None and not dead,
          'picture %s, window %s, screen %#06x, error %s, stopped %s' % (
              pic and pic.size, picplane.window(m), screen(m), rig.fw_error, dead))
    if wrong and wrong != 'nolook':
        return
    if wrong == 'nolook':
        m.sensor.look = False
    part_look(rig)
    if wrong:
        return
    tap(rig, 'play', 4.0)
    in_play = screen(m)
    live_in_play = exp_sensor.live(m)
    tap(rig, 'play', 4.0)
    check('7 Playback and back', in_play == 0x3001 and live_in_play is None and screen(m) == 0x1001
          and exp_sensor.live(m) is not None and rig.fw_error is None,
          'in Playback %#06x (live picture %s), back %#06x (live picture %s), error %s' % (
              in_play, live_in_play is not None, screen(m), exp_sensor.live(m) is not None, rig.fw_error))


def touch(rig, x, y, settle):
    rig.touch.press(x, y)
    run(rig, 0.08)
    rig.touch.release()
    run(rig, settle)


def part_look(rig):
    import numpy as np
    m = rig.m
    shown = picplane.Shown()
    std, key0 = shown.look(m, screen(m))
    word0 = struct.unpack_from('<H', m.ram, 0x3162D24 + 0x14D4)[0]
    got = {}
    for name, at in (('vivid', (260, 178)), ('mono', (452, 178)), ('standard', (164, 178))):     # Q.MENU's Photo Style row
        tap(rig, 'qmenu', 1.5)
        touch(rig, at[0], at[1], 1.5)
        tap(rig, 'qmenu', 2.5)
        pic, key = shown.look(m, screen(m))
        a = np.asarray(pic.convert('RGB')).astype(int) if pic is not None else None
        got[name] = (m.ram[0x1E59D38][0], struct.unpack_from('<H', m.ram, 0x3162D24 + 0x14D4)[0], key,
                     None if a is None else int(np.abs(a[:, :, 0] - a[:, :, 1]).max() + np.abs(a[:, :, 1] - a[:, :, 2]).max()), pic)
    mo, st, vi = got['mono'], got['standard'], got['vivid']
    # Vivid (ADDED after the review: the tone path, exp_look.lut, was never run by this test): the block
    # holds Vivid's first rise 14 where Standard has 19, the picture is another one and keeps its colour
    vivid_ok = (vi[0] == 1 and struct.unpack_from('<H', m.ram, 0x3162D24 + 0xA4)[0] == 19
                and vi[2] is not None and vi[2][-1] != ('std',) and vi[2][-1][0][0] == 14
                and vi[4] is not m.sensor.image and vi[3] > 0
                and np.abs(np.asarray(vi[4]).astype(int) - np.asarray(m.sensor.image).astype(int)).max() > 8)
    check('8a Vivid by touch: another curve in the block, another picture', vivid_ok,
          'style %d, key %s, colour spread %s' % (vi[0], vi[2] and str(vi[2][-1])[:40], vi[3]))
    check('8 Monochrome by touch: no colour; Standard again: untouched',
          std is m.sensor.image and key0 is not None and key0[-1] == ('std',) and word0 == 0x80
          and mo[0] == 3 and mo[1] == 0x83 and mo[3] == 0
          and st[0] == 0 and st[1] == 0x80 and st[4] is m.sensor.image,
          'Standard: word %#x key %s; Monochrome: style %d word %#x colour spread %s; Standard again: style %d word %#x untouched %s' % (
              word0, key0 and key0[-1], mo[0], mo[1], mo[3], st[0], st[1], st[4] is m.sensor.image))


def part_b():
    print('-- B: no lens')
    rig = bench.Rig(card=cardfiles.picture_card(), playback=True, lens='none', live=True)
    m = rig.m
    run(rig, 3.0)
    check('focal-length question over a live picture', screen(m) == 0x10CF and exp_sensor.live(m) is not None
          and exp_sensor.LIVE_LO <= reg(m, 0x7C050E20) < exp_sensor.LIVE_HI, 'screen %#06x, plane A %#x, live picture %s' % (
              screen(m), reg(m, 0x7C050E20), exp_sensor.live(m) is not None))


def main():
    wrong = sys.argv[sys.argv.index('--wrong') + 1] if '--wrong' in sys.argv else None
    if wrong not in (None, 'nolive', 'silentlens', 'novalid', 'noarmed', 'nolook'):
        raise SystemExit('--wrong nolive | silentlens | novalid | noarmed | nolook')
    part_a(wrong)
    if not wrong:
        part_b()
    if bad:
        print('FAILED: %s' % ', '.join(bad))
        sys.exit(1)
    print('all ok')


if __name__ == '__main__':
    main()
