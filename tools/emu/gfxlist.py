"""Read one drawing list the firmware hands to its graphics engine, and sketch it.

List format, as far as it is understood (2026-11-20) [OBS on lists captured by exp_gfx.py]:
  0x40ccrrrr, value        write `value` to engine register rrrr (cc = a count / mask, 0x0F mostly)
  0x28000000, x, y         start a new outline at (x, y)        x, y are 32-bit floats
  0x29000000, x, y         line to (x, y)
  0x30...                  one word, ends a group of outlines [INF: "fill / draw what was built"]
Anything else is reported as unknown. Registers seen before the outlines: 0x80 = a RAM address
(the surface drawn into) [INF], 0x82 / 0x83 / 0x84 = size-like values.

`sketch` draws only the outlines, in white on black, scaled to fit. It is NOT what the camera
shows: no fill, no colours, no text, and the surface may be an off-screen work area.

Offline. Run:  python -I tools/emu/gfxlist.py <list.bin> [out.png]
"""
import collections
import struct
import sys
import zlib


def parse(data):
    w = struct.unpack('<%dI' % (len(data) // 4), data[:len(data) // 4 * 4])
    fl = lambda v: struct.unpack('<f', struct.pack('<I', v))[0]
    out, i = [], 0
    while i < len(w):
        op = w[i] >> 24
        if op == 0x40 and i + 1 < len(w):
            out.append(('reg', w[i] & 0xFFFF, (w[i] >> 16) & 0xFF, w[i + 1]))
            i += 2
        elif op in (0x28, 0x29) and i + 2 < len(w):
            out.append(('move' if op == 0x28 else 'line', fl(w[i + 1]), fl(w[i + 2])))
            i += 3
        elif op == 0x30:
            out.append(('end', w[i]))
            i += 1
        else:
            out.append(('unknown', w[i]))
            i += 1
    return out


def outlines(items):
    paths, cur = [], None
    for it in items:
        if it[0] == 'move':
            cur = [(it[1], it[2])]
            paths.append(cur)
        elif it[0] == 'line' and cur is not None:
            cur.append((it[1], it[2]))
    return [p for p in paths if len(p) > 1]


def png(path, width, height, rows):
    def chunk(tag, body):
        return struct.pack('>I', len(body)) + tag + body + struct.pack('>I', zlib.crc32(tag + body))
    raw = b''.join(b'\x00' + bytes(r) for r in rows)
    with open(path, 'wb') as f:
        f.write(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 0, 0, 0, 0))
                + chunk(b'IDAT', zlib.compress(raw, 6)) + chunk(b'IEND', b''))


def sketch(paths, out, max_w=1400, max_h=900):
    xs = [x for p in paths for x, _ in p]
    ys = [y for p in paths for _, y in p]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    s = min(max_w / max(x1 - x0, 1), max_h / max(y1 - y0, 1), 4.0)
    wd, ht = int((x1 - x0) * s) + 3, int((y1 - y0) * s) + 3
    img = [bytearray(wd) for _ in range(ht)]
    for p in paths:
        for (ax, ay), (bx, by) in zip(p, p[1:]):
            ax, ay, bx, by = [(v - o) * s + 1 for v, o in ((ax, x0), (ay, y0), (bx, x0), (by, y0))]
            n = int(max(abs(bx - ax), abs(by - ay))) + 1
            for k in range(n + 1):
                x, y = int(ax + (bx - ax) * k / n), int(ay + (by - ay) * k / n)
                if 0 <= x < wd and 0 <= y < ht:
                    img[y][x] = 255
    png(out, wd, ht, img)
    return wd, ht, (x0, y0, x1, y1), s


def main():
    items = parse(open(sys.argv[1], 'rb').read())
    kinds = collections.Counter(it[0] for it in items)
    print('%s: %s' % (sys.argv[1], dict(kinds)))
    regs = collections.OrderedDict()
    for it in items:
        if it[0] == 'reg':
            regs.setdefault(it[1], []).append(it[3])
    print('registers written (first values): ' + ', '.join(
        '%#x=%s' % (r, '/'.join('%x' % v for v in vs[:3]) + ('..x%d' % len(vs) if len(vs) > 3 else ''))
        for r, vs in list(regs.items())[:40]))
    unk = collections.Counter(it[1] >> 24 for it in items if it[0] == 'unknown')
    if unk:
        print('unknown words by top byte: %s' % {('%#x' % k): v for k, v in unk.most_common(10)})
    paths = outlines(items)
    print('%d outlines, %d points' % (len(paths), sum(len(p) for p in paths)))
    if paths and len(sys.argv) > 2:
        wd, ht, box, s = sketch(paths, sys.argv[2])
        print('sketch %s: %dx%d, covers x %.0f..%.0f y %.0f..%.0f, scale %.2f' % (
            (sys.argv[2], wd, ht) + box + (s,)))


if __name__ == '__main__':
    main()
