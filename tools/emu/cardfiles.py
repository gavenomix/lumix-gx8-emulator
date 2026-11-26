"""Put files on a FAT32 card image (sdcard.SparseImage), and make a test card with pictures.

  add_file(img, '/DCIM/100_PANA/P1000001.JPG', data)   folders are made as needed; 8.3 names
  file_card([paths])                                   a formatted card holding copies of real
                                                       files, named P1000001.JPG ... in turn
  folder_card(root=CARD_FOLDER)                        a formatted card holding a copy of a
                                                       folder on the PC, names and folders
                                                       kept: the project's sdcard/ folder
  picture_card(n=6)                                    a formatted "8 GB" card (sdcard.make_fat32)
                                                       with n small JPEG pictures in
                                                       DCIM/100_PANA, named the way the camera
                                                       names its own (P1000001.JPG ...)
  bench.Rig(card=picture_card())                       puts it in the slot

The pictures are OURS: plain baseline JPEGs made with Pillow (colour bars, a number, a
gradient), 1920 x 1440, with a small Exif block (maker, model, time, orientation) so that
they look like camera files from the outside. They are NOT GX8 files: no maker notes, no
embedded thumbnail or screen-size preview of the camera's own kind. Whether the firmware
accepts them as playable is something to find out, not something this module promises.
What is written to the image counts as the card's starting contents (it is moved to
`preset`), so `img.written` stays "what the firmware wrote".

Offline. Run:  C:/Python314/python -P tools/emu/cardfiles.py        (builds a card, lists it)
"""
import io
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sdcard  # noqa: E402

SECTOR = sdcard.SECTOR
DATE, TIME = 0x4773, 0x6000                  # 2015-11-19 12:00:00, as make_fat32's folders
END = 0x0FFFFFFF


class Volume:
    """The first partition of a card image, for adding files. Not a general FAT driver:
    short upper-case 8.3 names only, files are written once, nothing is ever deleted."""

    def __init__(self, img):
        self.img = img
        mbr = img.read(0)
        self.p0 = struct.unpack_from('<I', mbr, 454)[0]
        bs = img.read(self.p0)
        self.spc, self.reserved, nfat = struct.unpack_from('<BHB', bs, 13)
        self.fatsz, = struct.unpack_from('<I', bs, 36)
        self.root, = struct.unpack_from('<I', bs, 44)
        self.nfat = nfat
        self.info_lba = self.p0 + struct.unpack_from('<H', bs, 48)[0]
        self.data = self.p0 + self.reserved + nfat * self.fatsz
        total, = struct.unpack_from('<I', bs, 32)
        self.clusters = (total - self.reserved - nfat * self.fatsz) // self.spc
        self.next = 2

    # ---- FAT
    def fat_get(self, c):
        sec = self.p0 + self.reserved + c * 4 // SECTOR
        return struct.unpack_from('<I', self.img.read(sec), c * 4 % SECTOR)[0] & 0x0FFFFFFF

    def fat_set(self, c, v):
        for copy in range(self.nfat):
            sec = self.p0 + self.reserved + copy * self.fatsz + c * 4 // SECTOR
            s = bytearray(self.img.read(sec))
            struct.pack_into('<I', s, c * 4 % SECTOR, v)
            self.img.write(sec, bytes(s))

    def alloc(self, n):
        """n free clusters, chained. -> list of cluster numbers."""
        out, c = [], self.next
        while len(out) < n:
            if c >= self.clusters + 2:
                raise ValueError('card full')
            if self.fat_get(c) == 0:
                out.append(c)
            c += 1
        self.next = c
        for a, b in zip(out, out[1:] + [END]):
            self.fat_set(a, b)
        return out

    def chain(self, c):
        out = []
        while 2 <= c < 0x0FFFFFF8:
            out.append(c)
            c = self.fat_get(c)
        return out

    def lba(self, c):
        return self.data + (c - 2) * self.spc

    # ---- directories
    @staticmethod
    def short(name):
        base, _, ext = name.upper().partition('.')
        if not base or len(base) > 8 or len(ext) > 3 or not all(ch.isalnum() or ch in '_-' for ch in base + ext):
            raise ValueError('not a plain 8.3 name: %r' % name)
        return base.ljust(8).encode('ascii') + ext.ljust(3).encode('ascii')

    def entries(self, dir_cluster):
        """-> [(cluster, offset, 32 bytes)] of every slot up to the end mark, and the first
        free slot (cluster, offset) or None."""
        out, free = [], None
        for c in self.chain(dir_cluster):
            d = self.img.read(self.lba(c), self.spc)
            for i in range(0, len(d), 32):
                e = d[i:i + 32]
                if e[0] in (0, 0xE5):
                    free = free or (c, i)
                    if e[0] == 0:
                        return out, free
                else:
                    out.append((c, i, e))
        return out, free

    def put_entry(self, dir_cluster, entry):
        _, free = self.entries(dir_cluster)
        if free is None:                              # the folder's last cluster is full
            new, = self.alloc(1)
            self.fat_set(self.chain(dir_cluster)[-1], new)
            self.img.write(self.lba(new), bytes(self.spc * SECTOR))
            free = (new, 0)
        c, i = free
        sec = self.lba(c) + i // SECTOR
        s = bytearray(self.img.read(sec))
        s[i % SECTOR:i % SECTOR + 32] = entry
        self.img.write(sec, bytes(s))

    @staticmethod
    def entry(name11, attr, cluster, size):
        e = bytearray(32)
        e[0:11] = name11
        e[11] = attr
        struct.pack_into('<HH', e, 14, TIME, DATE)
        struct.pack_into('<H', e, 18, DATE)
        struct.pack_into('<H', e, 20, cluster >> 16)
        struct.pack_into('<HHH', e, 22, TIME, DATE, cluster & 0xFFFF)
        struct.pack_into('<I', e, 28, size)
        return bytes(e)

    def find(self, dir_cluster, name11):
        for _, _, e in self.entries(dir_cluster)[0]:
            if e[0:11] == name11 and e[11] != 0x0F:
                return e[11], struct.unpack_from('<H', e, 20)[0] << 16 | struct.unpack_from('<H', e, 26)[0]
        return None

    def mkdir(self, parent, name):
        n11 = self.short(name)
        hit = self.find(parent, n11)
        if hit:
            if not hit[0] & 0x10:
                raise ValueError('%s is a file' % name)
            return hit[1]
        c, = self.alloc(1)
        first = self.entry(b'.          ', 0x10, c, 0) + self.entry(b'..         ', 0x10,
                                                                 0 if parent == self.root else parent, 0)
        self.img.write(self.lba(c), first.ljust(self.spc * SECTOR, b'\0'))
        self.put_entry(parent, self.entry(n11, 0x10, c, 0))
        return c

    def add_file(self, path, data):
        parts = [p for p in path.replace('\\', '/').split('/') if p]
        d = self.root
        for p in parts[:-1]:
            d = self.mkdir(d, p)
        n11 = self.short(parts[-1])
        if self.find(d, n11):
            raise ValueError('%s is there already' % path)
        size = self.spc * SECTOR
        clusters = self.alloc(-(-len(data) // size)) if data else []
        for k, c in enumerate(clusters):
            self.img.write(self.lba(c), bytes(data[k * size:(k + 1) * size]).ljust(size, b'\0'))
        self.put_entry(d, self.entry(n11, 0x20, clusters[0] if clusters else 0, len(data)))

    def finish(self):
        """Free-cluster count and next-free hint into FSInfo (and its copy); fold what was
        written into the image's starting contents."""
        used = sum(1 for c in range(2, self.next) if self.fat_get(c))
        for copy in (0, 6):
            s = bytearray(self.img.read(self.info_lba + copy))
            struct.pack_into('<II', s, 488, self.clusters - used, self.next)
            self.img.write(self.info_lba + copy, bytes(s))
        self.img.preset.update(self.img.written)
        self.img.written = {}


def add_file(img, path, data):
    v = Volume(img)
    v.add_file(path, data)
    v.finish()


def exif_block(when='2015:11:19 12:00:00', width=1920, height=1440):
    """A small big-endian Exif APP1 payload: Make, Model, Orientation, DateTime, and an Exif
    sub-directory with DateTimeOriginal and the pixel size."""
    def ascii_(s):
        return s.encode('ascii') + b'\0'
    ifd0 = [(0x010F, 2, ascii_('Panasonic')), (0x0110, 2, ascii_('DMC-GX8')), (0x0112, 3, struct.pack('>HH', 1, 0)),
            (0x0132, 2, ascii_(when)), (0x8769, 4, None)]
    sub = [(0x9003, 2, ascii_(when)), (0xA002, 4, struct.pack('>I', width)), (0xA003, 4, struct.pack('>I', height))]

    def build(tags, base, sub_at=None):
        table, extra = b'', b''
        data_at = base + 2 + 12 * len(tags) + 4
        for tag, kind, val in tags:
            if val is None:
                val = struct.pack('>I', sub_at)
            count = len(val) if kind == 2 else 1
            if len(val) <= 4:
                field = val.ljust(4, b'\0')
            else:
                field = struct.pack('>I', data_at + len(extra))
                extra += val + (b'\0' if len(val) & 1 else b'')
            table += struct.pack('>HHI', tag, kind, count) + field
        return struct.pack('>H', len(tags)) + table + b'\0\0\0\0' + extra
    first = build(ifd0, 8, 0)
    first = build(ifd0, 8, 8 + len(first))
    return b'Exif\0\0' + b'MM\0\x2a' + struct.pack('>I', 8) + first + build(sub, 8 + len(first))


def picture(n, size=(1920, 1440)):
    """JPEG number n: colour bars, a diagonal gradient and the number, with Exif."""
    from PIL import Image, ImageDraw
    w, h = size
    im = Image.new('RGB', size)
    d = ImageDraw.Draw(im)
    bars = [(255, 255, 255), (255, 255, 0), (0, 255, 255), (0, 255, 0), (255, 0, 255), (255, 0, 0), (0, 0, 255), (0, 0, 0)]
    for i, col in enumerate(bars):
        j = (i + n) % len(bars)
        d.rectangle([j * w // 8, 0, (j + 1) * w // 8, h * 2 // 3], fill=col)
    for x in range(0, w, 8):
        g = x * 255 // w
        d.rectangle([x, h * 2 // 3, x + 8, h], fill=(g, (g * (n + 1)) % 256, 255 - g))
    d.rectangle([w // 2 - 260, h // 3 - 150, w // 2 + 260, h // 3 + 150], fill=(32, 32, 32))
    d.text((w // 2 - 200, h // 3 - 110), '%d' % n, fill=(255, 255, 255), font_size=220)
    buf = io.BytesIO()
    im.save(buf, 'JPEG', quality=85, subsampling='4:2:2', exif=exif_block('2015:11:19 12:%02d:00' % (n % 60), w, h))
    return buf.getvalue()


def picture_card(n=6, folder='/DCIM/100_PANA', first=1):
    """A formatted card with n pictures. -> sdcard.SparseImage"""
    img = sdcard.make_fat32(dcim=True)
    v = Volume(img)
    for k in range(n):
        v.add_file('%s/P100%04d.JPG' % (folder, first + k), picture(first + k))
    v.finish()
    return img


def file_card(paths, folder='/DCIM/100_PANA', first=1):
    """A formatted card holding copies of the given files (real camera files, for instance),
    renamed the way the camera names its own: P1000001.JPG, P1000002.RW2 ... (the
    extension is kept). -> sdcard.SparseImage. The source files are only read."""
    img = sdcard.make_fat32(dcim=True)
    v = Volume(img)
    for k, path in enumerate(paths):
        ext = os.path.splitext(path)[1].upper() or '.JPG'
        with open(path, 'rb') as fh:
            v.add_file('%s/P100%04d%s' % (folder, first + k, ext), fh.read())
    v.finish()
    return img


CARD_FOLDER = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'sdcard'))
SKIP_NAMES = ('README.MD', 'DESKTOP.INI', 'THUMBS.DB', '.GITKEEP')


def folder_files(root=CARD_FOLDER):
    """What folder_card would put on the card: ([(card path, PC path)], [(PC path, why not)]).
    Only names the card can hold as they are (8 + 3 characters, as the camera's own)."""
    take, left = [], []
    for here, dirs, files in os.walk(root):
        dirs.sort()
        rel = os.path.relpath(here, root).replace(os.sep, '/')
        parts = [] if rel == '.' else rel.split('/')
        for name in sorted(files):
            pc = os.path.join(here, name)
            if name.upper() in SKIP_NAMES or name.startswith('.'):
                continue
            stem, ext = os.path.splitext(name)
            ok = (1 <= len(stem) <= 8 and len(ext) <= 4 and all(1 <= len(p) <= 8 and '.' not in p for p in parts)
                  and all(ch.isascii() and (ch.isalnum() or ch in '_-') for ch in stem + ext[1:] + ''.join(parts)))
            if not ok:
                left.append((pc, 'name or folder is not 8 + 3 characters (letters, digits, _ and - only)'))
                continue
            take.append(('/' + '/'.join(p.upper() for p in parts + [name]), pc))
    return take, left


def folder_card(root=CARD_FOLDER):
    """A formatted card holding a copy of everything under `root` (the project's sdcard/
    folder by default), with the same folders and names in capitals - so a camera file put
    in sdcard/DCIM/102_PANA/P1020315.JPG is 102-0315 to the firmware. The folder is only
    READ: what the firmware writes to the card stays in the emulator's memory and is gone
    when it stops. -> sdcard.SparseImage; `card.left_out` = [(PC path, why)]."""
    take, left = folder_files(root)
    img = sdcard.make_fat32(dcim=True)
    v = Volume(img)
    for here, dirs, _files in os.walk(root):         # empty folders too, as on the real card
        dirs.sort()
        rel = os.path.relpath(here, root).replace(os.sep, '/')
        parts = [] if rel == '.' else [p.upper() for p in rel.split('/')]
        if parts and all(1 <= len(p) <= 8 and '.' not in p and all(ch.isascii() and (ch.isalnum() or ch in '_-') for ch in p) for p in parts):
            d = v.root
            for p in parts:
                d = v.mkdir(d, p)
    for card_path, pc in take:
        with open(pc, 'rb') as fh:
            v.add_file(card_path, fh.read())
    v.finish()
    img.left_out = left
    return img


if __name__ == '__main__':
    if '--folder' in sys.argv:
        take, left = folder_files()
        print('card folder: %s' % CARD_FOLDER)
        for card_path, pc in take:
            print('  %-34s %9d bytes' % (card_path, os.path.getsize(pc)))
        for pc, why in left:
            print('  LEFT OUT %s: %s' % (pc, why))
        sys.exit(0)
    card = picture_card()
    info, tree = sdcard.fat32_tree(card)
    print('free clusters %d, next free %d' % (info['free'], info['next_free']))
    for path, attr, size, cluster in tree:
        print('  %-34s %s %9d bytes, cluster %d' % (path, 'dir ' if attr & 0x10 else 'file', size, cluster))
