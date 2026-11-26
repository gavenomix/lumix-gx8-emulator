"""One line per button / dial read in a folder of body reads (see notes/BODY_READ_buttons.md).

usage: python -I tools/re/keytable.py ram/keys

Each read is two files: <label>_a.bin (RAM 0x1C76C00, 14 KB) and <label>_b.bin (RAM 0x1EC4000,
1 KB). Prints the input variables found on 2026-11-19 (notes/BODY_READ_buttons_results.md),
oldest read first, then the 16 converter samples at 0x1EC41D4. The last column ("latch") is
NOT the shutter input: two bytes that changed at the first half press and stayed changed.
Reads only; exits 1 when the folder holds no complete read.
"""
import glob
import os
import struct
import sys

A, B = 0x1C76C00, 0x1EC4000


def u16(buf, off):
    return struct.unpack_from("<H", buf, off)[0]


def main(folder):
    labels = sorted(
        (os.path.basename(p)[:-6] for p in glob.glob(os.path.join(folder, "*_a.bin"))
         if os.path.exists(p[:-6] + "_b.bin")),
        key=lambda l: os.path.getmtime(os.path.join(folder, l + "_a.bin")))
    if not labels:
        print("no complete reads in", folder)
        return 1
    print("%-22s %-11s %-14s %-8s %-4s %-3s %-5s %-4s %-3s %-9s %-4s %s" % (
        "label", "chip", "ch0/ch2/ch3", "mask", "mode", "ev", "front", "rear", "foc",
        "modeA/B", "focA", "latch"))
    arrays = []
    for l in labels:
        with open(os.path.join(folder, l + "_a.bin"), "rb") as f:
            a = f.read()
        with open(os.path.join(folder, l + "_b.bin"), "rb") as f:
            b = f.read()
        s = 0x1C7A2A8 - A                     # the scanner's block
        print("%-22s %-11s %04x/%04x/%04x %08x %02x   %02x  %-5d %-4d %02x  %04x/%04x %04x %02x/%02x" % (
            l, a[0x1C77AF0 - A:0x1C77AF4 - A].hex(" "),
            u16(b, 0x1EC), u16(b, 0x1F0), u16(b, 0x1F2),
            struct.unpack_from("<I", a, s + 0x28)[0],
            a[s + 0x06], a[s + 0x10],
            struct.unpack_from("<h", a, s + 0x0A)[0], struct.unpack_from("<h", a, s + 0x0C)[0],
            b[0x122], u16(b, 0xD8), u16(b, 0xDA), u16(b, 0xDC),
            a[0x1C79FBE - A], a[0x1C79FC8 - A]))
        arrays.append((l, " ".join("%04x" % u16(b, 0x1D4 + 2 * i) for i in range(16))))
    print()
    print("%-22s %s" % ("sample array 0x1EC41D4", " ".join("%4d" % i for i in range(16))))
    for l, row in arrays:
        print("%-22s %s" % (l, row))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "ram/keys"))
