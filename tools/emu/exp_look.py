"""Viewer stand-in: the sensor picture shown through the firmware's own style numbers.

With live view running (bench.Rig(live=True)) the emulated firmware fills the image processor's
settings block 0 (RAM 0x3162D24) itself, and its style places hold the body's values: the tone
curve (block + 0xA4) and the colour gains (+ 0x804) equal the body's for Standard and Vivid, the
three Monochrome words (+ 0x14D4 / E8 / EC) change as on the body [EMU = HW,
notes/BODY_READ_liveview3.md, dev/liveview/probe_blocks.py]. The image processor itself is not
modelled, so those numbers reach no picture.

THIS MODULE IS OUR GUESS AT WHAT THEY DO, for the viewers only [INF]:
  * tone: the sensor picture (exp_sensor.py) is taken as "what Standard gives". The 28-entry
    table is read as a curve (segment widths 2 ** field, a rise each: notes/TONE_CURVE_2026-11-25.md).
    Each of R, G, B goes back through Standard's curve (the record at program 0x580322, read
    from the emulated memory) and forward through the curve now in the block. So Standard
    changes nothing; Vivid and the Contrast setting bend the picture as their curves differ
    from Standard's. Whether the hardware applies the curve to R, G, B or to brightness: not known.
  * colour: one factor = the mean of the four gains / 138 (Standard's mean, see GAIN_MEAN), applied
    around each dot's brightness. What the four gains are one by one: not known.
  * Monochrome: when the word at + 0x14D4 has its two low bits set (0x80 -> 0x83), no colour.
NOT done: the second curve (+ 0xDC), Vivid's other places, sharpening, white balance, exposure.
A change of look on the bench shows that the FIRMWARE changed its numbers; how the picture then
looks on a real GX8 is not shown by this.

  apply(machine, image) -> (image, key)     the picture for the plane and a key that changes
                                            when the look does (('std',) = untouched)
Offline.
"""
import struct

import numpy as np

BLOCK0 = 0x3162D24
FIELDS, RISES, GAINS, MONO = 0x6C, 0xA4, 0x804, 0x14D4
STANDARD = 0x580322                     # program: 14 bytes of fields (nibbles), 28 bytes of rises
GAIN_MEAN = 138.0                       # Standard's four gains on the body: mean 138.75 with a fixed white
#   balance (75 8C A0 8A), 140.25 with auto white balance (77 8E 9D 8F) [HW]; the emulator: 139.5
#   (CORRECTED 2026-11-25, review: the first number was written 135.75, the last ratio 0.67)
SAME = 0.04                             # a factor this near 1 is Standard (Vivid: 1.11, Saturation -5: 0.69).
#   So "Standard shows the picture untouched" holds for the white balances read on the body and seen
#   here, not for every one: the gains move with white balance, and a preset far from these could pass 4 %.
_cache = {}


def _points(fields, rises):
    xs, ys = [0.0], [0.0]
    for f, r in zip(fields, rises):
        xs.append(xs[-1] + float(1 << f))
        ys.append(ys[-1] + float(r))
    return np.array(xs), np.array(ys)


def standard(m):
    b = bytes(m.ram[STANDARD:STANDARD + 42])
    fields = [n for x in b[:14] for n in (x & 15, x >> 4)]     # low nibble first: BA = 10, 11 as the block has them
    return _points(fields, list(b[14:]))


def numbers(m):
    """What the block says now: (fields, rises, gains, mono) or None while it is empty."""
    fields = struct.unpack_from('<28H', m.ram, BLOCK0 + FIELDS)
    rises = struct.unpack_from('<28H', m.ram, BLOCK0 + RISES)
    gains = struct.unpack_from('<4H', m.ram, BLOCK0 + GAINS)
    mono = struct.unpack_from('<H', m.ram, BLOCK0 + MONO)[0] & 3 == 3
    if not any(rises) or not any(gains) or max(fields) > 15:
        return None
    return fields, rises, gains, mono


def lut(m, fields, rises):
    """256 values: a level of the Standard picture -> the level under the curve in the block."""
    sx, sy = standard(m)
    cx, cy = _points(fields, rises)
    if sy[-1] <= 0 or cy[-1] <= 0 or np.any(np.diff(sy) <= 0):
        return None
    level = np.arange(256) / 255.0 * sy[-1]
    light = np.interp(level, sy, sx)                 # back through Standard's curve
    out = np.interp(light, cx, cy) / cy[-1] * 255.0
    return np.clip(out + 0.5, 0, 255).astype(np.uint8)


def apply(m, image):
    n = numbers(m)
    if n is None:
        return image, ('std',)
    fields, rises, gains, mono = n
    sx, sy = standard(m)
    same_curve = np.array_equal(_points(fields, rises)[1], sy) and np.array_equal(_points(fields, rises)[0], sx)
    factor = 0.0 if mono else (sum(gains) / 4.0) / GAIN_MEAN
    if abs(factor - 1.0) < SAME:                     # Standard's own small steps with white balance
        factor = 1.0
    if same_curve and factor == 1.0:
        return image, ('std',)
    key = (id(image), tuple(rises), tuple(fields), round(factor, 3))
    if key in _cache:
        return _cache[key], key[1:]
    a = np.asarray(image.convert('RGB'))
    if not same_curve:
        t = lut(m, fields, rises)
        if t is not None:
            a = t[a]
    if factor != 1.0:
        f = a.astype(np.float32)
        y = (0.299 * f[:, :, 0] + 0.587 * f[:, :, 1] + 0.114 * f[:, :, 2])[:, :, None]
        a = np.clip(y + (f - y) * factor + 0.5, 0, 255).astype(np.uint8)
    from PIL import Image
    out = Image.fromarray(a, 'RGB')
    _cache.clear()
    _cache[key] = out
    return out, key[1:]
