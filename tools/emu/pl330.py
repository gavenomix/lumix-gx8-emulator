"""The DMA controller at 0x7F000000: an ARM PL330 (model; added 2026-11-25).  [OBS + EMU]

Found when the camera's own loaders were first run in the emulator (gx8loader.py): loader3
reads the first block of `program` from the chip THROUGH this controller, and `program`'s
first part reads the other 9 MB the same way (18,432 controller programs of 512 bytes). The
main emulator had none: it always started with `program` already copied into RAM by us, so
the pages were read and thrown away and nobody saw it.

attach(machine) adds it to a gx8smp.Machine. With it, and with `program` in RAM as before,
the firmware's early load now really overwrites `program` in RAM with what the CHIP holds -
so a `program` patched in RAM only (not on the chip image) is undone at start, as on a body.
That is why it is not attached by default: gx8loader.from_chip() / bench.Rig(chain=True) do.

Offline. Nothing here talks to a camera.
"""
import ctypes


class Pl330:
    """The DMA controller at 0x7F000000: an ARM PL330 (CoreLink DMA-330).

    Why that is what it is [OBS, loader3 FUN_000049cc]: the driver writes a small program for
    the controller into memory - bytes BC 01 <32 bits>, BC 00 <32 bits>, BC 02 <32 bits> (the
    PL330's DMAMOV to CCR / SAR / DAR), loops, loads and stores - and starts it through the
    debug registers (+0xD00 status, +0xD04 command, +0xD08 / +0xD0C instruction: DMAKILL for a
    busy channel, then DMAGO with the program's address); the control word it builds has the
    PL330's CCR fields (source increment bit 0, size 3:1, length 7:4, destination increment
    bit 14, size 17:15, length 21:18). The instruction set below is the public PL330 one.

    Model: a started channel runs its whole program AT ONCE (no time, no faults). A load reads
    from the source address - a hardware register (the chip controller's data register
    0x6000101C) is read through its device model, one beat per read; a store writes to memory.
    DMASEV sets the event's bit in the interrupt status (+0x24 / +0x28, cleared through +0x2C).
    Request lines from a peripheral (DMAWFP, the "P" forms) are not waited for.
    """
    BASE, END = 0x7F000000, 0x7F001000
    LIMIT = 4_000_000                       # instructions per start: a runaway program stops

    def __init__(self, read_mem, write_mem, find_device):
        """read_mem(addr, n) -> bytes, write_mem(addr, bytes), find_device(addr) -> a device
        model with read(addr, size) or None: so the same model serves the loaders' machine and
        the main one."""
        self._mem, self._put, self._device = read_mem, write_mem, find_device
        self.r = {}
        self.events = 0
        self.starts = []                    # (channel, program address, bytes stored)
        self.unknown = []                   # (address, opcode) of instructions not modelled

    # ---- registers ----
    def read(self, addr, size):
        off = addr - self.BASE
        if off in (0x24, 0x28):
            return self.events
        if off == 0xD00 or 0x100 <= off < 0x140 or off in (0x0, 0x30, 0x34, 0x38):
            return 0                        # debug idle, channels stopped, no faults
        return self.r.get(off, 0)

    def write(self, addr, size, value):
        off = addr - self.BASE
        self.r[off] = value
        if off == 0x2C:
            self.events &= ~value
        elif off == 0xD04 and value & 3 == 0:              # execute the debug instruction
            i0, i1 = self.r.get(0xD08, 0), self.r.get(0xD0C, 0)
            op, b1 = (i0 >> 16) & 0xFF, (i0 >> 24) & 0xFF
            if op & 0xFD == 0xA0:                           # DMAGO channel b1 at i1
                self.run(b1 & 7, i1)

    # ---- the channel program ----
    def _load(self, addr, size, beats, inc):
        dev = self._device(addr)
        out = bytearray()
        for k in range(beats):
            a = addr + (k * size if inc else 0)
            if dev is not None:
                out += (dev.read(a, size) & ((1 << (8 * size)) - 1)).to_bytes(size, 'little')
            else:
                out += self._mem(a, size)
        return out

    def run(self, ch, pc):
        sar = dar = ccr = 0
        lc = [0, 0]
        fifo = bytearray()
        stored = 0
        start = pc
        for _ in range(self.LIMIT):
            op = self._mem(pc, 1)[0]
            if op in (0x00, 0x01):                           # DMAEND / DMAKILL
                break
            ssz, sbeats, sinc = 1 << ((ccr >> 1) & 7), ((ccr >> 4) & 15) + 1, ccr & 1
            dsz, dbeats, dinc = 1 << ((ccr >> 15) & 7), ((ccr >> 18) & 15) + 1, (ccr >> 14) & 1
            if op == 0xBC:                                   # DMAMOV
                rd, imm = self._mem(pc + 1, 1)[0] & 7, int.from_bytes(self._mem(pc + 2, 4), 'little')
                if rd == 0:
                    sar = imm
                elif rd == 1:
                    ccr = imm
                elif rd == 2:
                    dar = imm
                pc += 6
            elif op & 0xFD == 0x20:                          # DMALP
                lc[(op >> 1) & 1] = self._mem(pc + 1, 1)[0]
                pc += 2
            elif op in (0x29, 0x2B):                         # DMASTP
                data, fifo = fifo[:dsz * dbeats], fifo[dsz * dbeats:]
                self._put(dar, bytes(data.ljust(dsz * dbeats, b'\0')))
                stored += dsz * dbeats
                dar += dsz * dbeats if dinc else 0
                pc += 2
            elif op & 0xE8 == 0x28:                          # DMALPEND
                n, back = (op >> 2) & 1, self._mem(pc + 1, 1)[0]
                if not op & 0x10:                            # the "for ever" form
                    pc -= back
                elif lc[n]:
                    lc[n] -= 1
                    pc -= back
                else:
                    pc += 2
            elif op in (0x25, 0x27):                         # DMALDP
                fifo += self._load(sar, ssz, sbeats, sinc)
                sar += ssz * sbeats if sinc else 0
                pc += 2
            elif op & 0xFC == 0x04:                          # DMALD
                fifo += self._load(sar, ssz, sbeats, sinc)
                sar += ssz * sbeats if sinc else 0
                pc += 1
            elif op & 0xFC == 0x08:                          # DMAST
                data, fifo = fifo[:dsz * dbeats], fifo[dsz * dbeats:]
                self._put(dar, bytes(data.ljust(dsz * dbeats, b'\0')))
                stored += dsz * dbeats
                dar += dsz * dbeats if dinc else 0
                pc += 1
            elif op == 0x0C:                                 # DMASTZ
                self._put(dar, bytes(dsz * dbeats))
                dar += dsz * dbeats if dinc else 0
                pc += 1
            elif op & 0xFD == 0x54:                          # DMAADDH
                imm = int.from_bytes(self._mem(pc + 1, 2), 'little')
                if op & 2:
                    dar += imm
                else:
                    sar += imm
                pc += 3
            elif op in (0x18, 0x12, 0x13):                   # DMANOP / DMARMB / DMAWMB
                pc += 1
            elif op == 0x34:                                 # DMASEV
                self.events |= 1 << (self._mem(pc + 1, 1)[0] >> 3)
                pc += 2
            elif op in (0x30, 0x31, 0x32, 0x35, 0x36):       # DMAWFP / DMAFLUSHP / DMAWFE
                pc += 2
            else:
                self.unknown.append((pc, op))
                break
        self.starts.append((ch, start, stored))


def attach(m):
    """Add the controller to a gx8smp.Machine (its RAM, its register pages, its devices)."""
    mask = len(m.ram) - 1

    def is_ram(addr):
        return addr < len(m.ram) or 0x80000000 <= addr < 0x80000000 + len(m.ram)

    def read_mem(addr, n):
        if is_ram(addr):
            return bytes(m.ram[addr & mask:(addr & mask) + n])
        out = bytearray()                   # a register page kept as plain bytes: `program`
        for a in range(addr, addr + n):     # builds the controller's program at 0x60008000,
            out.append(m.hw_page(a & ~0xFFF)[a & 0xFFF][0])     # the chip's internal memory
        return bytes(out)

    def write_mem(addr, data):
        if is_ram(addr):
            ctypes.memmove(ctypes.addressof(m.ram) + (addr & mask), bytes(data), len(data))
        else:
            for k, b in enumerate(bytes(data)):
                m.hw_page((addr + k) & ~0xFFF)[(addr + k) & 0xFFF] = bytes([b])

    def find_device(addr):
        for lo, hi, dev in m.devices:
            if lo <= addr < hi and dev is not m.dma:
                return dev
        return None
    m.dma = Pl330(read_mem, write_mem, find_device)
    m.devices.append((Pl330.BASE, Pl330.END, m.dma))
    for c in m.cores:
        c.add_device_pages(Pl330.BASE, Pl330.END)
    return m.dma
