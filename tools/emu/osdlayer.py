"""The camera's second screen layer: the one-byte-per-dot overlay at 0xD0000000.

What it is (notes/BODY_READ_d0_block.md): the firmware draws the focus-area brackets, the
histogram box, the level gauge and the microphone level squares dot by dot into two buffers
of 512 x 384 bytes at 0xD0000000 and 0xD0030000 - plain memory, read on the body 2026-11-21
[HW], where the owner recognised the picture. The emulator's firmware draws them too [EMU];
this module turns the buffer on show into a picture the bench can lay over the painted one.

What is read from the machine, all in register page 0x7C050000 [EMU: seen written by the
firmware; what the registers mean is INF]:
  * 0x7C050C00  which buffer is on show: 0x80000000 / 0x80030000, written right after each
                buffer is drawn, in turn [INF high: the low 28 bits are the offset in the
                block at 0xD0000000];
  * 0x7C050000  256 words, the colour table (written once at 0.034 pretend s from program
                0x1300EA; a second copy goes to 0x7C052000). One word [INF]:
                bits 31-24 how solid (0x40 = solid, 0x20 = half, 0 = nothing; entry 0 is 0),
                bits 23-16 brightness, bits 15-8 and 7-0 two signed colour values.
                Entry 1 = 0x40010000 black, 2 = 0x40FF0000 white, 4 = 0x40A00000 grey fit
                that reading. WHICH of the two colour values is red and which blue is a
                guess [INF medium]: taken as (red, blue), which makes entry 3 red, 5 yellow,
                7 green, 8 light blue - an order a colour table usually has; the other way
                3 is blue and 5 is cyan. Not checked against the body's screen.
Where it sits on the screen [INF high]: the cross the firmware draws in the middle of the
focus area is at dot (180, 120) on the body and in the emulator, and the middle of the
720 x 480 screen is (360, 240): one dot = 2 x 2 screen dots, the visible part is 360 x 240.
Whether this layer lies over or under the painted one is not known; it is laid over.

Offline. Nothing here talks to a camera.
"""
import zlib

BLOCK = 0xD0000000
REG_PAGE = 0x7C050000
REG_SHOWN = 0xC00               # offset in REG_PAGE
WIDTH = 512                     # bytes per row of a buffer
VIS_W, VIS_H = 360, 240         # the part that is on the 720 x 480 screen
SCALE = 2
SOLID = 0x40
PAGE = 0x1000


def snapshot(m):
    """What is on show now: (key, base address, the visible rows as bytes, the colour table as
    bytes), or None while the firmware has not put a buffer on show. key changes when the
    picture or the table changes."""
    regs = m._hw.get(REG_PAGE)
    if regs is None:
        return None
    raw = bytes(regs)
    shown = int.from_bytes(raw[REG_SHOWN:REG_SHOWN + 4], 'little')
    if not shown:
        return None
    base = BLOCK + (shown & 0x0FFFFFFF)
    n = VIS_H * WIDTH
    blank = bytes(PAGE)
    rows = b''.join(bytes(m._hw[p]) if p in m._hw else blank
                    for p in range(base & ~(PAGE - 1), base + n + PAGE, PAGE))
    off = base & (PAGE - 1)
    rows, table = rows[off:off + n], raw[:1024]
    return zlib.crc32(table, zlib.crc32(rows, shown)), base, rows, table


def colours(table):
    """The 256 entries as float RGBA rows (0..1), by the reading in the text above."""
    import numpy as np
    w = np.frombuffer(table, dtype='<u4').astype(np.int64)
    solid = np.minimum((w >> 24) & 0xFF, SOLID) / float(SOLID)
    y = ((w >> 16) & 0xFF).astype(np.float64)
    cr = ((w >> 8) & 0xFF).astype(np.int8).astype(np.float64)
    cb = (w & 0xFF).astype(np.int8).astype(np.float64)
    rgb = np.stack([y + 1.402 * cr, y - 0.344136 * cb - 0.714136 * cr, y + 1.772 * cb], axis=1)
    out = np.empty((256, 4), dtype=np.float32)
    out[:, :3] = np.clip(rgb, 0, 255) / 255.0
    out[:, 3] = solid
    return out


def to_rgba(rows, table):
    """The visible rows -> float RGBA picture, (VIS_H * SCALE) x (VIS_W * SCALE) x 4."""
    import numpy as np
    idx = np.frombuffer(rows, dtype=np.uint8).reshape(VIS_H, WIDTH)[:, :VIS_W]
    pic = colours(table)[idx]
    return pic.repeat(SCALE, axis=0).repeat(SCALE, axis=1)


def blend(rgb, layer):
    """Lay the layer (float RGBA, same height and width) over an 8-bit RGB picture."""
    import numpy as np
    a = layer[:, :, 3:4]
    out = rgb.astype(np.float32) * (1 - a) + layer[:, :, :3] * 255.0 * a
    return (np.clip(out, 0, 255) + 0.5).astype(np.uint8)


def solid_places(layer):
    """Where the layer covers anything: (rows, columns) of its pixels whose alpha is not 0.
    Worked out once per layer, for blend_at()."""
    import numpy as np
    return np.nonzero(layer[:, :, 3] != 0)


def blend_at(rgb, layer, places):
    """blend(), computed only where the layer covers something (places = solid_places(layer)).
    SPEED 2026-11-21 (night): blend() makes several passes over the whole 720 x 480 picture,
    about 15 ms, for every picture the painter stores; the layer is a few thousand pixels of
    brackets and gauges. Where its alpha is 0 blend() gives the picture's own byte back
    (b * 1 + colour * 255 * 0 = b for a finite colour), so those are copied; the others go
    through the same sum. test_osdlayer.py holds the two against each other."""
    import numpy as np
    ys, xs = places
    out = np.array(rgb, dtype=np.uint8)
    if len(ys):
        a = layer[ys, xs, 3:4]
        part = rgb[ys, xs].astype(np.float32) * (1 - a) + layer[ys, xs, :3] * 255.0 * a
        out[ys, xs] = (np.clip(part, 0, 255) + 0.5).astype(np.uint8)
    return out
