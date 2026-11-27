"""GX8 firmware emulator — a memory card in the slot (SDHC card + the host controller's side).

gx8smp.SdHost is "no card answers". This module is the other case: class SdCard has the same
interface (RANGES, read, write) and stands in for both halves of the card slot:

  * the host controller at 0x7C310000, as far as the firmware's driver uses it (driver
    0x144500-0x145E00, SD layer 0x15B000-0x15E000, DMA helpers 0x132478-0x132636 and
    0x15D982-0x15DFE8). Every register below is tagged with how we know it;
  * an SDHC card behind it: identification, CID / CSD (version 2) / SCR / SD status / switch
    function, block reads and writes, over a sparse image (only written sectors cost memory);
  * make_fat32(): a freshly formatted FAT32 volume laid out by the SD file-system rules
    (MBR + one partition at sector 8192, 32 KiB clusters).

Use:   card = sdcard.attach(machine)            # before machine.run(); a new FAT32 card
       card = sdcard.attach(machine, image)     # image: SparseImage, bytes, or a file path
       card.log / card.io / card.describe()     # what the firmware asked the card

All of this is OURS. The controller model is written from the firmware's own register use;
the card's contents (maker, name, sizes, speed class) are made up. What runs with it is
[EMU], never proof of what the body's controller or a real card does. Offline only.

Host controller registers (offset from 0x7C310000; each is 8 bytes apart, the driver writes
the upper word separately and we ignore it). The layout is the Renesas "SDHI" / TMIO card
interface with its offsets times 4, plus Renesas' internal DMA block at +0x800 [INF, strong:
every offset and bit the driver uses fits]. [OBS] = read in the driver's code.
  +0x000 command      [OBS FUN_00145bc0]  bits 5:0 index, bit 6 = application command (the
                      SD layer sends CMD55 itself first, FUN_0015b50c / FUN_0015b4ee),
                      bits 15:8 = response / data hints (0x1c06 = CMD6 with data, 0x506, ...).
                      We decode by index and bit 6 only, as a card would.
  +0x010 / +0x018     argument, low and high 16 bits [OBS FUN_00145a36]
  +0x020 stop         bit 0 = stop the transfer (FUN_00145c36: set while the driver waits for
                      the end of a PIO transfer, FUN_0014403e), bit 8 = "count blocks"
                      (FUN_00145bec sets it with +0x028, FUN_00145642 clears it) [OBS]
  +0x028 block count  [OBS FUN_00145bec]       +0x098 block size [OBS FUN_00145bd4]
  +0x030.. response   32-bit read at +0x30 = R1/R3/R6/R7 (FUN_0014522e); a long response is
                      read 16 bits at a time from +0x30, +0x38 .. +0x68 = bits 8..127 of the
                      CID / CSD, lowest first (FUN_00145884 / FUN_0014588e, 15 bytes) [OBS]
  +0x070 status 1     bit 0 response end, bit 2 access end (handler FUN_0015d61c), bit 3 card
                      removed (FUN_00145218), bit 5 card present: FUN_00145d96 polls it up
                      to 40 x 10 ms before the first command [OBS]. Write 0 = clear.
  +0x078 status 2     bits 0-6 and 15 errors (handler: & 0x807f; bit 6 = no response),
                      bit 8 / 9 data ready to read / room to write (PIO), bit 14 command busy
                      (FUN_00145202), bit 7 data line 0 level (FUN_001452ca) [OBS];
                      bit 13 clock ready [INF, from SdHost]. Write 0 = clear.
  +0x080 / +0x088     interrupt masks for the two status words, 1 = masked [OBS FUN_00145898:
                      handler uses status & ~mask]
  +0x0C0 data         PIO, one 32-bit word per access, first byte lowest [OBS FUN_00145382 /
                      FUN_001453f0]
  +0x360 bit 1        "data goes by DMA" [OBS FUN_00132478 sets, FUN_0015dfb4 clears]
  +0x380 soft reset   written 0 then 7 [OBS FUN_00145ce2]
  +0x3E0 / +0x3F0     a third status / mask pair the handler reads; never set here [OBS]
  +0x820 DMA mode     0x31 for a write, 0x10031 for a read [OBS FUN_0015dcfa; value EMU]
  +0x828 DMA control  bit 0 = start [OBS FUN_0015d982]
  +0x840 / +0x848     DMA status / mask: any of bits 16-19 = "DMA end" (FUN_001324ac);
                      the driver unmasks bit 16 for a write, bit 17 for a read (FUN_0015db04)
  +0x850 / +0x858     DMA error status / mask (any bit = error 0x32) [OBS FUN_001324ac]
  +0x880 DMA address  RAM address of the data [OBS FUN_0015dcfa]
Interrupt 89: its handler (0x15d850) calls the DMA part FUN_001324ac(0) and then the card
part FUN_0015d61c(0) [OBS]. We raise it whenever an unmasked status bit is set (when the
bit appears, when a mask opens, and again when a clear leaves others standing).
Other registers (clock +0x90, option +0xA0, +0x3C8 ...) read back the last write.
The second block 0x7C300000 stays what SdHost made it: status words that only clear,
commands get no answer.

What is guessed, not read from the firmware [INF]:
  * all timing (ANSWER_COUNTS, BLOCK_COUNTS: order of events only);
  * command busy (bit 14) lasts from the command write to its answer;
  * a transfer with "count blocks" set ends by itself after the count (auto stop). It fits:
    the firmware sends CMD18 / CMD25 with a count and never a CMD12 after them [EMU];
  * reset values of the masks (all masked);
  * status-1 bits 7 and 10 (write enable, data line 3) read 1: the firmware does not test them.

What a boot with a new card has exercised (test_sdcard.py) [EMU]: set-up, PIO reads (SCR,
switch status, SD status, ACMD22), DMA reads and writes of 1..256 blocks, CMD13 after each
transfer, ACMD22 after each write. NOT exercised, so untested guesses: PIO writes (bit 9),
stopping a transfer (stop bit 0 with data still to come, CMD12), erase (CMD32 / 33 / 38),
any error answer, card removal. Not modelled at all: the 1.8 V switch (CMD11) and the faster
modes with tuning (CMD19) that the body's own card runs in - this card says it cannot
(no S18A in ACMD41), so the firmware stays in high-speed mode - and write protection.
"""
import collections
import functools
import os
import struct

RAM_MASK = 0x0FFFFFFF          # gx8smp.RAM_VIEWS: the same 256 MB at +0x10000000 / +0x80000000
SECTOR = 512


# --------------------------------------------------------------------------- image
class SparseImage:
    """A card's contents: `sectors` 512-byte sectors. A read takes, in this order: a sector
    written since the image was made (`written`), zeros if the sector was erased, the
    image's starting contents (`preset` sectors, or `base` bytes, or a file opened
    read-only), zeros. Writes only ever go to `written`: a base file is never changed, and
    `written` is exactly what the card's user (the firmware) wrote."""

    def __init__(self, sectors, base=None, path=None):
        self.sectors = sectors
        self.base = base
        self.path = path
        self._file = None                       # opened on first use; not part of a saved state
        self.preset = {}                        # lba -> bytes(512): contents to start with
        self.written = {}                       # lba -> bytes(512): written afterwards
        self.erased = []                        # (first, last) sector ranges erased afterwards

    def read(self, lba, count=1):
        out = bytearray()
        for n in range(lba, lba + count):
            s = self.written.get(n)
            if s is None and any(a <= n <= b for a, b in self.erased):
                s = b''
            if s is None:
                s = self.preset.get(n)
            if s is None:
                if self.path:
                    if self._file is None:
                        self._file = open(self.path, 'rb')
                    self._file.seek(n * SECTOR)
                    s = self._file.read(SECTOR)
                elif self.base is not None:
                    s = self.base[n * SECTOR:(n + 1) * SECTOR]
                else:
                    s = b''
            out += bytes(s).ljust(SECTOR, b'\0')
        return bytes(out)

    def __getstate__(self):                     # snapshot.py pickles device models
        state = dict(self.__dict__)
        state['_file'] = None
        return state

    def write(self, lba, data):
        assert len(data) % SECTOR == 0
        for i in range(len(data) // SECTOR):
            self.written[lba + i] = bytes(data[i * SECTOR:(i + 1) * SECTOR])

    def erase(self, first, last):
        """Erased sectors read 0 (the SCR says DATA_STAT_AFTER_ERASE = 0)."""
        for n in [n for n in self.written if first <= n <= last]:
            del self.written[n]
        self.erased.append((first, last))


def _chs(lba, heads=255, spt=63):
    c, h, s = lba // (heads * spt), (lba // spt) % heads, lba % spt + 1
    if c > 1023:
        c, h, s = 1023, heads - 1, spt
    return bytes([h, (s & 0x3F) | ((c >> 2) & 0xC0), c & 0xFF])


def fat32_layout(total_sectors, spc=64, unit=8192):
    """Sizes of a FAT32 volume by the SD file-system rules for SDHC: the partition starts one
    boundary unit (4 MiB = 8192 sectors) into the card, and the reserved area is stretched
    so that the first cluster starts on a boundary unit too. Returns a dict.
    CHANGED 2026-11-26: the table is the SMALLEST that holds the clusters (grown from 1). Until
    then it was sized from the whole card and came out one sector too big (1895, reserved 4402,
    for the 8 GB card); the firmware's own Format, run in the emulator, writes 1894 / 4404
    [EMU, the 8 GB card only; other sizes were not compared with the firmware], and with the bigger table the firmware puts up "This card was formatted by an
    external device and is not suitable for recording" (message 0x85) [EMU]."""
    start = unit
    fat = 1
    while True:
        reserved = unit - (2 * fat) % unit
        if reserved < 9:
            reserved += unit
        data_start = reserved + 2 * fat                 # from the partition's first sector
        clusters = (total_sectors - start - data_start) // spc
        need = -(-(clusters + 2) * 32 // (SECTOR * 8))
        if need <= fat:
            break
        fat = need
    # CHANGED 2026-11-26 (review): growing from 1 can stop one or more sectors above the smallest
    # table on big cards (from about 16 GB), because the reserved area jumps with the table's
    # size; step down while a smaller table still holds its clusters.
    while fat > 1:
        f = fat - 1
        r = unit - (2 * f) % unit
        if r < 9:
            r += unit
        c = (total_sectors - start - (r + 2 * f)) // spc
        if -(-(c + 2) * 32 // (SECTOR * 8)) > f:
            break
        fat, reserved, data_start, clusters = f, r, r + 2 * f, c
    return {'start': start, 'size': total_sectors - start, 'spc': spc, 'reserved': reserved,
            'fat': fat, 'data_start': data_start, 'clusters': clusters}


def make_fat32(total_sectors=15_523_840, label='NO NAME', volume_id=0x20151119, dcim=False,
               oem=b'        '):
    """A newly formatted card: MBR with one FAT32 partition, boot sector + FSInfo (and their
    copies at +6), two FATs, an empty root directory in cluster 2. dcim=True adds an empty
    DCIM folder (cluster 3). 15,523,840 sectors = a "8 GB" card (7.4 GiB). The format is by
    the book (SD file-system layout, FAT32 specification). Compared 2026-11-26 with what the GX8's
    own Format writes in the emulator [EMU]: the same MBR, boot sector and FSInfo but for the
    volume id and the label (the firmware writes "LUMIX"); the table size was fixed that day."""
    lay = fat32_layout(total_sectors)
    img = SparseImage(total_sectors)
    p0, size = lay['start'], lay['size']

    mbr = bytearray(SECTOR)
    kind = 0x0B if total_sectors <= 16_450_560 else 0x0C     # 0x0B while CHS can reach the end
    mbr[446:462] = (b'\x00' + _chs(p0) + bytes([kind]) + _chs(p0 + size - 1)
                    + struct.pack('<II', p0, size))
    mbr[510:512] = b'\x55\xAA'
    img.write(0, mbr)

    bs = bytearray(SECTOR)
    bs[0:3] = b'\xEB\x00\x90'
    bs[3:11] = oem.ljust(8)[:8]
    struct.pack_into('<HBHBHHBHHHII', bs, 11, SECTOR, lay['spc'], lay['reserved'], 2, 0, 0,
                     0xF8, 0, 63, 255, p0, size)
    struct.pack_into('<IHHIHH', bs, 36, lay['fat'], 0, 0, 2, 1, 6)
    bs[64], bs[66] = 0x80, 0x29
    struct.pack_into('<I', bs, 67, volume_id)
    bs[71:82] = label.encode('ascii').ljust(11)[:11]
    bs[82:90] = b'FAT32   '
    bs[510:512] = b'\x55\xAA'
    used = 2 if dcim else 1
    info = bytearray(SECTOR)
    struct.pack_into('<I', info, 0, 0x41615252)
    struct.pack_into('<III', info, 484, 0x61417272, lay['clusters'] - used, 2 + used)
    info[510:512] = b'\x55\xAA'
    last = bytearray(SECTOR)
    last[510:512] = b'\x55\xAA'
    for copy in (0, 6):
        img.write(p0 + copy, bs)
        img.write(p0 + copy + 1, info)
        img.write(p0 + copy + 2, last)

    fat = bytearray(SECTOR)
    struct.pack_into('<III', fat, 0, 0x0FFFFFF8, 0x0FFFFFFF, 0x0FFFFFFF)
    if dcim:
        struct.pack_into('<I', fat, 12, 0x0FFFFFFF)
    for copy in range(2):
        img.write(p0 + lay['reserved'] + copy * lay['fat'], fat)

    if dcim:
        def entry(name, cluster):
            e = bytearray(32)
            e[0:11] = name.ljust(11)
            e[11] = 0x10
            struct.pack_into('<HH', e, 14, 0x0000, 0x4773)        # 00:00, 2015-11-19
            struct.pack_into('<H', e, 18, 0x4773)
            struct.pack_into('<H', e, 20, cluster >> 16)
            struct.pack_into('<HHH', e, 22, 0x0000, 0x4773, cluster & 0xFFFF)
            return bytes(e)
        root = p0 + lay['data_start']
        img.write(root, entry(b'DCIM', 3).ljust(SECTOR, b'\0'))
        img.write(root + lay['spc'], (entry(b'.', 3) + entry(b'..', 0)).ljust(SECTOR, b'\0'))
    img.preset, img.written = img.written, {}       # the format is where the card starts from
    img.layout = lay
    return img


def fat32_tree(img, limit=2000):
    """Read a FAT32 volume back (first partition of the MBR): returns (info, entries) with
    info = boot-sector numbers and entries = [(path, attribute, size, first cluster)], short
    names only (long-name entries are skipped). For tests and reports."""
    mbr = img.read(0)
    p0 = struct.unpack_from('<I', mbr, 454)[0]
    bs = img.read(p0)
    bps, spc, reserved, nfat = struct.unpack_from('<HBHB', bs, 11)
    fatsz, = struct.unpack_from('<I', bs, 36)
    root, = struct.unpack_from('<I', bs, 44)
    fsinfo = img.read(p0 + struct.unpack_from('<H', bs, 48)[0])
    info = {'start': p0, 'spc': spc, 'reserved': reserved, 'fat': fatsz, 'root': root,
            'label': bs[71:82], 'oem': bs[3:11], 'signature': bs[510:512] == bytes([0x55, 0xAA]),
            'free': struct.unpack_from('<I', fsinfo, 488)[0],
            'next_free': struct.unpack_from('<I', fsinfo, 492)[0]}
    data = p0 + reserved + nfat * fatsz

    def chain(c):
        seen = 0
        while 2 <= c < 0x0FFFFFF8 and seen < 4096:
            yield c
            seen += 1
            sec = p0 + reserved + c * 4 // SECTOR
            c = struct.unpack_from('<I', img.read(sec), c * 4 % SECTOR)[0] & 0x0FFFFFFF

    out = []

    def walk(cluster, path):
        for c in chain(cluster):
            d = img.read(data + (c - 2) * spc, spc)
            for i in range(0, len(d), 32):
                e = d[i:i + 32]
                if e[0] == 0:
                    return
                if e[0] == 0xE5 or e[11] == 0x0F or e[0] == 0x2E:
                    continue
                name = e[0:8].rstrip().decode('latin1')
                ext = e[8:11].rstrip().decode('latin1')
                first = struct.unpack_from('<H', e, 20)[0] << 16 | struct.unpack_from('<H', e, 26)[0]
                full = path + name + ('.' + ext if ext else '')
                out.append((full, e[11], struct.unpack_from('<I', e, 28)[0], first))
                if e[11] & 0x10 and len(out) < limit:
                    walk(first, full + '/')
    walk(root, '/')
    return info, out


# --------------------------------------------------------------------------- card registers
def _crc7(data):
    crc = 0
    for b in data:
        for i in range(7, -1, -1):
            crc <<= 1
            if ((b >> i) & 1) ^ ((crc >> 7) & 1):
                crc ^= 0x09
            crc &= 0x7F
    return crc


def _with_crc(value120):
    """value120 = bits 127..8 of a CID / CSD; returns the 128-bit register (CRC7 + end bit)."""
    return (value120 << 8) | (_crc7(value120.to_bytes(15, 'big')) << 1) | 1


def make_cid(mid=0x01, oid=b'PA', name=b'EMU08', rev=0x10, serial=0x00C0FFEE, year=2015, month=11):
    """Card identification. Made up: maker 0x01 / "PA" as on a Panasonic card. The firmware
    has one special case, at the end of FUN_0015c78a: maker 0x03 with an old date or a low
    byte at CID bits 63:56 gets a 2 ms pause before block transfers. This card is not that."""
    v = mid << 112 | int.from_bytes(oid, 'big') << 96 | int.from_bytes(name[:5].ljust(5), 'big') << 56
    v |= rev << 48 | serial << 16 | ((year - 2000) << 4 | month)
    return _with_crc(v)


def make_csd(sectors, tran_speed=0x32, version=1):
    """CSD version 2.0 (SDHC): capacity = (C_SIZE + 1) * 1024 sectors."""
    c_size = sectors // 1024 - 1
    v = 0

    def put(hi, lo, val):                       # CSD bit numbers 127..8 -> our 120-bit value
        nonlocal v
        v |= (val & ((1 << (hi - lo + 1)) - 1)) << (lo - 8)
    put(127, 126, version)
    put(119, 112, 0x0E)                         # TAAC
    put(103, 96, tran_speed)                    # 0x32 = 25 MHz, 0x5A = 50 MHz (high speed on)
    put(95, 84, 0x5B5)                          # command classes 0, 2, 4, 5, 7, 8, 10
    put(83, 80, 9)                              # read block length 512
    put(69, 48, c_size)
    put(46, 46, 1)                              # erase single blocks
    put(45, 39, 0x7F)
    put(28, 26, 2)
    put(25, 22, 9)                              # write block length 512
    return _with_crc(v)


SCR = bytes.fromhex('0235800000000000')    # spec 3.0, erased = 0, SDHC security, 1 + 4 bit bus,
#                                            no CMD20 / CMD23 (the firmware tests both bits,
#                                            0x15ccc2..: with them it would use those commands)


def make_sd_status(wide):
    s = bytearray(64)
    s[0] = 0x80 if wide else 0                  # bus width now
    s[4:8] = (0x03000000).to_bytes(4, 'big')    # size of protected area
    s[8] = 4                                    # speed class 10
    s[10] = 0x90                                # allocation unit 4 MiB
    s[11:13] = (8).to_bytes(2, 'big')           # erase size, in allocation units
    s[13] = (1 << 2) | 1                        # erase timeout 1 s, offset 1
    return bytes(s)


# status bits of the card (R1)
ST_READY_FOR_DATA, ST_APP_CMD = 0x100, 0x20
ST_OUT_OF_RANGE, ST_ILLEGAL = 0x80000000, 0x00400000
IDLE, READY, IDENT, STBY, TRAN, DATA, RCV, PRG = range(8)


class SdCard:
    """Card slot: controller 0x7C310000 with an SDHC card in it (see the module text)."""
    RANGES = ((0x7C300000, 0x7C301000), (0x7C310000, 0x7C311000))
    BASE = 0x7C310000
    IRQ = 89
    ANSWER_COUNTS = 2700            # command -> answer: 0.1 ms of pretend time [ours]
    BLOCK_COUNTS = 1350             # per 512-byte block moved by DMA: 0.05 ms [ours]
    # status 1
    RESP_END, ACCESS_END, REMOVED, PRESENT = 0x001, 0x004, 0x008, 0x020
    LEVEL1 = 0x020 | 0x080 | 0x400
    IRQ1 = 0x031D
    # status 2
    NO_RESPONSE, READ_READY, WRITE_READY, BUSY = 0x0040, 0x0100, 0x0200, 0x4000
    LEVEL2 = 0x2000 | 0x0080
    IRQ2 = 0x8B7F
    RCA = 0xB368

    def __init__(self, machine, image=None, wrong=None):
        """wrong: None, or a fault for tests — 'acmd41' (the card never reports ready),
        'csd' (CSD says version 1.0 although the card said high capacity), 'mute' (the
        card answers nothing: same as no card, but with "present" set)."""
        self.m = machine
        if image is None:
            image = make_fat32()
        elif isinstance(image, (bytes, bytearray)):
            image = SparseImage(len(image) // SECTOR, base=bytes(image))
        elif isinstance(image, (str, os.PathLike)):
            image = SparseImage(os.path.getsize(image) // SECTOR, path=image)
        self.image = image
        self.wrong = wrong
        # ---- controller ----
        self.info1 = self.LEVEL1
        self.info2 = self.LEVEL2
        self.mask1, self.mask2 = self.IRQ1, self.IRQ2
        self.info3 = 0
        self.dma_info1 = self.dma_info2 = 0
        self.dma_mask1 = self.dma_mask2 = 0xFFFFFFFF
        self.arg_lo = self.arg_hi = 0
        self.stop = 0
        self.count = 0
        self.size = SECTOR
        self.ext_mode = 0
        self.dma_mode = self.dma_ctrl = self.dma_addr = 0
        self.rsp = [0] * 9                      # eight 16-bit words (+1 so that k+1 exists)
        self.fifo = bytearray()
        self.xfer = None                        # data phase in progress
        self.busy_until_answer = False
        # second block 0x7C300000: as SdHost
        self.other1, self.other2 = 0x0000, 0x2000
        # ---- card ----
        self.cid = make_cid()
        self.csd = make_csd(image.sectors, version=0 if wrong == 'csd' else 1)
        self.state = IDLE
        self.rca = 0
        self.saw_cmd8 = False
        self.high_capacity = False
        self.app = False
        self.wide = False
        self.high_speed = False
        self.blocklen = SECTOR
        self.acmd41 = 0
        self.erase = [0, 0]
        self.last_written = 0                   # ACMD22: the firmware asks after every write and
        #                                         wants the count it sent (FUN_00184138, 0x1842e0)
        # ---- records ----
        self.commands = []                      # raw values written to the command register
        self.log = []                           # (clock, name, argument, answer kind, answer, note)
        self.io = []                            # (clock, 'R' | 'W' | 'E', first sector, sectors)
        self.unknown = collections.Counter()    # commands the card does not know
        self.odd = collections.Counter()        # register accesses we did not expect
        self.writes = collections.Counter()     # offset -> writes (as SdHost)
        self.irqs = 0

    # ------------------------------------------------------------------ interrupt line
    def _update(self):
        if ((self.info1 & ~self.mask1 & self.IRQ1) or (self.info2 & ~self.mask2 & self.IRQ2)
                or (self.dma_info1 & ~self.dma_mask1) or (self.dma_info2 & ~self.dma_mask2)):
            self.irqs += 1
            self.m.gic.raise_irq(self.IRQ, 0)

    def _clock(self):
        return self.m.timers.clock

    # ------------------------------------------------------------------ the card
    def _status(self, app=False):
        return self.state << 9 | ST_READY_FOR_DATA | (ST_APP_CMD if app else 0)

    def _card_command(self, idx, app, arg):
        """One command to the card. Returns (kind, value, data, note): kind None = the card
        does not answer; data = bytes the card sends, or ('W', first sector) for a write."""
        st = self._status()
        rca_ok = (arg >> 16) == self.rca
        if self.wrong == 'mute':
            return None, 0, None, 'mute card'
        if app and not self.app:
            return None, 0, None, 'application command without CMD55'
        self.app = False
        if not app:
            if idx == 0:
                self.state, self.rca, self.wide, self.high_speed = IDLE, 0, False, False
                self.saw_cmd8 = self.high_capacity = False
                self.acmd41 = 0
                return 'none', 0, None, ''
            if idx == 8:
                if self.state != IDLE or (arg >> 8) & 0xF != 1:
                    return None, 0, None, 'CMD8 refused'
                self.saw_cmd8 = True
                return 'r7', arg & 0xFFF, None, ''
            if idx == 55:
                if not rca_ok:
                    return None, 0, None, 'wrong RCA'
                self.app = True
                return 'r1', st | ST_APP_CMD, None, ''
            if idx == 2 and self.state == READY:
                self.state = IDENT
                return 'r2', self.cid, None, ''
            if idx == 3 and self.state in (IDENT, STBY):
                self.rca = self.RCA
                self.state = STBY
                return 'r6', self.rca << 16 | (st & 0x1FFF), None, ''
            if idx == 7:
                if rca_ok and self.rca and self.state in (STBY, TRAN):
                    self.state = TRAN
                    return 'r1b', st, None, ''
                if self.state in (TRAN, STBY):
                    self.state = STBY
                return None, 0, None, 'deselect'
            if idx in (9, 10) and self.state == STBY and rca_ok:
                if idx == 10:
                    return 'r2', self.cid, None, ''
                return 'r2', self.csd, None, ''
            if idx == 13 and rca_ok:
                return 'r1', st, None, ''
            if idx == 12:
                self.state = TRAN if self.state in (DATA, RCV, PRG, TRAN) else self.state
                return 'r1b', st, None, ''
            if self.state != TRAN:
                self.unknown[(app, idx, self.state)] += 1
                return None, 0, None, 'not accepted in state %d' % self.state
            if idx == 16:
                self.blocklen = arg
                return 'r1', st, None, ''
            if idx == 6:
                return 'r1', st, self._switch(arg), ''
            if idx in (17, 18):
                if arg >= self.image.sectors:
                    return 'r1', st | ST_OUT_OF_RANGE, None, 'read past the end'
                return 'r1', st, ('R', arg), ''
            if idx in (24, 25):
                if arg >= self.image.sectors:
                    return 'r1', st | ST_OUT_OF_RANGE, None, 'write past the end'
                return 'r1', st, ('W', arg), ''
            if idx in (32, 33):
                self.erase[idx - 32] = arg
                return 'r1', st, None, ''
            if idx == 38:
                first, last = self.erase
                if first <= last < self.image.sectors:
                    self.image.erase(first, last)
                    self.io.append((self._clock(), 'E', first, last - first + 1))
                return 'r1b', st, None, ''
            if idx in (20, 23):
                return 'r1b' if idx == 20 else 'r1', st, None, ''
        else:
            st |= ST_APP_CMD
            if idx == 41 and self.state in (IDLE, READY):
                self.acmd41 += 1
                ocr = 0x00FF8000
                if arg & 0x00FF8000 == 0:               # inquiry
                    return 'r3', ocr, None, 'inquiry'
                if self.wrong == 'acmd41' or self.acmd41 < 2:
                    return 'r3', ocr, None, 'busy'      # first answer: still powering up
                self.high_capacity = bool(arg & 0x40000000) and self.saw_cmd8
                self.state = READY
                return 'r3', ocr | 0x80000000 | (0x40000000 if self.high_capacity else 0), None, ''
            if self.state != TRAN:
                self.unknown[(app, idx, self.state)] += 1
                return None, 0, None, 'not accepted in state %d' % self.state
            if idx == 6:
                self.wide = (arg & 3) == 2
                return 'r1', st, None, ''
            if idx == 13:
                return 'r1', st, make_sd_status(self.wide), ''
            if idx == 22:                               # blocks of the last write that got through
                return 'r1', st, self.last_written.to_bytes(4, 'big'), ''
            if idx in (23, 42):
                return 'r1', st, None, ''
            if idx == 51:
                return 'r1', st, SCR, ''
        self.unknown[(app, idx, self.state)] += 1
        return None, 0, None, 'unknown command'

    def _switch(self, arg):
        """CMD6: 64 bytes of switch-function status. Group 1 offers function 1 (high speed);
        every other group only function 0."""
        support = [0x0003, 0x0001, 0x0001, 0x0001, 0x0001, 0x0001]     # groups 1..6
        current = [1 if self.high_speed else 0, 0, 0, 0, 0, 0]
        result = []
        for g in range(6):
            want = (arg >> (4 * g)) & 0xF
            if want == 0xF:
                result.append(current[g])
            elif support[g] >> want & 1:
                result.append(want)
            else:
                result.append(0xF)
        if arg & 0x80000000 and 0xF not in result:
            self.high_speed = result[0] == 1
            self.csd = make_csd(self.image.sectors, 0x5A if self.high_speed else 0x32,
                                version=0 if self.wrong == 'csd' else 1)
        s = bytearray(64)
        s[0:2] = (200).to_bytes(2, 'big')                # maximum current, mA
        for g in range(6):                               # support bits: group 6 first
            s[2 + 2 * g:4 + 2 * g] = support[5 - g].to_bytes(2, 'big')
        s[14] = result[5] << 4 | result[4]
        s[15] = result[3] << 4 | result[2]
        s[16] = result[1] << 4 | result[0]
        s[17] = 0                                        # status version 0: no busy words
        return bytes(s)

    # ------------------------------------------------------------------ controller: commands
    NAMES = {0: 'GO_IDLE', 2: 'ALL_SEND_CID', 3: 'SEND_RCA', 6: 'SWITCH', 7: 'SELECT', 8: 'SEND_IF_COND',
             9: 'SEND_CSD', 10: 'SEND_CID', 12: 'STOP', 13: 'STATUS', 16: 'SET_BLOCKLEN',
             17: 'READ', 18: 'READ_MULTI', 24: 'WRITE', 25: 'WRITE_MULTI', 55: 'APP_CMD',
             32: 'ERASE_START', 33: 'ERASE_END', 38: 'ERASE'}
    ANAMES = {6: 'SET_BUS_WIDTH', 13: 'SD_STATUS', 22: 'WR_BLOCKS', 23: 'PRE_ERASE',
              41: 'OP_COND', 42: 'CLR_DETECT', 51: 'SEND_SCR'}

    def _command(self, value):
        if len(self.commands) < 100000:
            self.commands.append(value)
        idx, app = value & 0x3F, (value >> 6) & 3 == 1
        arg = (self.arg_hi & 0xFFFF) << 16 | (self.arg_lo & 0xFFFF)
        kind, answer, data, note = self._card_command(idx, app, arg)
        name = '%s%d %s' % ('ACMD' if app else 'CMD', idx,
                            (self.ANAMES if app else self.NAMES).get(idx, ''))
        blocks = self.count if self.stop & 0x100 else 1
        if data is not None:
            note = (note + ' %d x %d bytes%s' % (blocks, self.size,
                                                 ' DMA' if self.ext_mode & 2 else '')).strip()
        if len(self.log) < 200000:
            self.log.append((self._clock(), name.strip(), arg, kind, answer, note))
        self.xfer = None
        self.fifo = bytearray()
        self.info2 |= self.BUSY
        # a partial of a bound method, not a lambda: snapshot.py can save it while it waits
        self.m.timers.after(self.ANSWER_COUNTS,
                            functools.partial(self._answer, kind, answer, data, blocks))

    def _answer(self, kind, answer, data, blocks):
        self.info2 &= ~self.BUSY
        if kind is None:
            self.info2 |= self.NO_RESPONSE
            self._update()
            return
        if kind == 'r2':
            v = answer >> 8
            self.rsp = [(v >> (16 * k)) & 0xFFFF for k in range(8)] + [0]
        elif kind != 'none':
            self.rsp = [answer & 0xFFFF, answer >> 16 & 0xFFFF] + [0] * 7
        self.info1 |= self.RESP_END
        if data is not None:
            total = blocks * self.size
            if isinstance(data, tuple):
                write, lba = data[0] == 'W', data[1]
                payload = None if write else self.image.read(lba, -(-total // SECTOR))[:total]
            else:
                write, lba = False, None
                payload = bytes(data[:total]).ljust(total, b'\0')
            self.xfer = {'write': write, 'lba': lba, 'data': payload, 'total': total,
                         'pos': 0, 'buf': bytearray(), 'dma': bool(self.ext_mode & 2),
                         'answered': True}
            self.state = RCV if write else DATA
            if self.xfer['dma']:
                if self.dma_ctrl & 1:                   # started before the answer came
                    self._dma_go()
            elif write:
                self.info2 |= self.WRITE_READY
            else:
                self._next_block()
        self._update()

    # ---- PIO ----
    def _next_block(self):
        x = self.xfer
        self.fifo = bytearray(x['data'][x['pos']:x['pos'] + self.size])
        x['pos'] += len(self.fifo)
        self.info2 |= self.READ_READY

    def _data_done(self):
        x, self.xfer = self.xfer, None
        if self.state in (DATA, RCV):
            self.state = TRAN
        if x['lba'] is not None:
            n = x['total'] // SECTOR
            if x['write']:
                self.image.write(x['lba'], bytes(x['buf'][:n * SECTOR]))
                self.last_written = n
            self.io.append((self._clock(), 'W' if x['write'] else 'R', x['lba'], n))
        self.info1 |= self.ACCESS_END

    def _fifo_read(self):
        if len(self.fifo) < 4:
            self.odd['data read with nothing to read'] += 1
            return 0
        v = int.from_bytes(self.fifo[:4], 'little')
        del self.fifo[:4]
        if not self.fifo and self.xfer and not self.xfer['write']:
            if self.xfer['pos'] < self.xfer['total']:
                self._next_block()
            else:
                self._data_done()
            self._update()
        return v

    def _fifo_write(self, value):
        x = self.xfer
        if not x or not x['write'] or x['dma']:
            self.odd['data write with no write going on'] += 1
            return
        x['buf'] += value.to_bytes(4, 'little')
        if len(x['buf']) % self.size == 0:
            if len(x['buf']) >= x['total']:
                self._data_done()
            else:
                self.info2 |= self.WRITE_READY
            self._update()

    # ---- DMA ----
    def _dma_go(self):
        x = self.xfer
        if not x or not x['dma'] or x.get('going'):
            return
        x['going'] = True
        self.m.timers.after(self.BLOCK_COUNTS * max(1, x['total'] // SECTOR), self._dma_end)

    def _dma_end(self):
        x = self.xfer
        if not x:
            return
        a = self.dma_addr & RAM_MASK
        if x['write']:
            x['buf'] = bytearray(self.m.ram[a:a + x['total']])
            self.dma_info1 |= 1 << 16
        else:
            self.m.ram[a:a + x['total']] = x['data']
            self.dma_info1 |= 1 << 17
        self.dma_ctrl &= ~1
        x['dma_addr'] = a
        self._data_done()
        self._update()

    # ------------------------------------------------------------------ register access
    def read(self, addr, size):
        off = addr & 0xFFF
        if addr < self.BASE:                            # the other controller: no card
            if off == 0x70:
                return self.other1
            if off == 0x78:
                return self.other2
            if off in (0x74, 0x7C):
                return 0
            return None
        if off & 4:
            return 0 if off < 0x100 or off in (0x844, 0x854) else None
        if size != 4:
            self.odd['read size %d at +%#x' % (size, off)] += 1
        if off == 0x70:
            return self.info1
        if off == 0x78:
            return self.info2
        if off == 0x80:
            return self.mask1
        if off == 0x88:
            return self.mask2
        if 0x30 <= off < 0x70:
            k = (off - 0x30) >> 3
            return self.rsp[k] | self.rsp[k + 1] << 16
        if off == 0xC0:
            return self._fifo_read()
        if off == 0x3E0:
            return self.info3
        if off == 0x840:
            return self.dma_info1
        if off == 0x850:
            return self.dma_info2
        if off == 0x848:
            return self.dma_mask1
        if off == 0x858:
            return self.dma_mask2
        if off == 0x828:
            return self.dma_ctrl
        return None                                     # plain register: last write

    def write(self, addr, size, value):
        off = addr & 0xFFF
        self.writes[off] += 1
        if addr < self.BASE:
            if off == 0x70:
                self.other1 &= value
            elif off == 0x78:
                self.other2 = (self.other2 & value) | 0x2000
            return
        if off & 4:
            return
        if off == 0x00:
            self._command(value)
        elif off == 0x10:
            self.arg_lo = value
        elif off == 0x18:
            self.arg_hi = value
        elif off == 0x20:
            self.stop = value
            if value & 1 and self.xfer:                 # stop the transfer now
                self.xfer = None
                self.state = TRAN
                self.info1 |= self.ACCESS_END
                self._update()
        elif off == 0x28:
            self.count = value
        elif off == 0x98:
            self.size = value & 0x3FF or SECTOR
        elif off == 0x70:
            self.info1 = (self.info1 & value) | self.LEVEL1
            self._update()
        elif off == 0x78:
            self.info2 = (self.info2 & (value | self.BUSY)) | self.LEVEL2
            self._update()
        elif off == 0x80:
            self.mask1 = value
            self._update()
        elif off == 0x88:
            self.mask2 = value
            self._update()
        elif off == 0xC0:
            self._fifo_write(value)
        elif off == 0x360:
            self.ext_mode = value
        elif off == 0x380:
            if not value & 1:                           # reset: events and any transfer go
                self.info1, self.info2 = self.LEVEL1, self.LEVEL2
                self.xfer, self.fifo = None, bytearray()
        elif off == 0x3E0:
            self.info3 &= value
        elif off == 0x820:
            self.dma_mode = value
        elif off == 0x828:
            start = value & 1 and not self.dma_ctrl & 1
            self.dma_ctrl = value
            if start:
                self._dma_go()
        elif off == 0x840:
            self.dma_info1 &= value
            self._update()
        elif off == 0x850:
            self.dma_info2 &= value
            self._update()
        elif off == 0x848:
            self.dma_mask1 = value
            self._update()
        elif off == 0x858:
            self.dma_mask2 = value
            self._update()
        elif off == 0x880:
            self.dma_addr = value

    # ------------------------------------------------------------------ reports
    def describe(self, last=None):
        """The command log as text, one line per command."""
        out = []
        for clock, name, arg, kind, answer, note in (self.log[-last:] if last else self.log):
            if kind is None:
                a = 'no answer'
            elif kind == 'r2':
                a = 'r2 %032x' % answer
            elif kind == 'none':
                a = '-'
            else:
                a = '%s %08x' % (kind, answer)
            out.append('%9.4f s  %-22s arg %08x  %-38s %s' % (clock / 27e6, name, arg, a, note))
        return '\n'.join(out)


CARD_DETECT = 0x7F088010       # bit 2, active low (gx8smp.PINS: 4 = slot empty, the default)


def attach(machine, image=None, wrong=None):
    # NOTE 2026-11-21 (review): "nothing else to do" below holds because the card reuses
    # SdHost's ranges, whose pages every core has mapped. A device on a NEW range must also
    # call Core.add_device_pages on every core (see gx8smp.HW_MODE, last point).
    """Put a card in the slot of a machine that was built without one: replaces the SdHost
    entries of machine.devices (the memory hooks look devices up on every access, nothing
    else to do). Call it before machine.run(). Returns the SdCard; machine.sd points to it."""
    card = SdCard(machine, image, wrong=wrong)
    old = machine.sd
    spans = {r: False for r in SdCard.RANGES}
    for i, (lo, hi, dev) in enumerate(machine.devices):
        if dev is old or (lo, hi) in spans:
            machine.devices[i] = (lo, hi, card)
            spans[(lo, hi)] = True
    for (lo, hi), found in spans.items():
        if not found:
            machine.devices.append((lo, hi, card))
    machine.sd = card
    machine.pins[CARD_DETECT] = 0x0000      # active low: the slot's switch says "card in"
    return card
