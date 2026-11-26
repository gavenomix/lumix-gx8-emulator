"""Lens answers for the stand-in exp_lens.py: the owner's LEICA DG SUMMILUX 15 / F1.7 on the GX8.

Taken from body RAM reads [HW] - see notes/LENS_2026-11-24.md sections 7 - 9:
  B0F2  the body's temp buffer 0x1EC4388 (ram/keys/idle_b.bin, 2026-11-19, V2.2, lens on)
  C0F6, C0F4, C1FE, 81E4  their destinations 0x59D00, 0x59D10, 0x5AA00, 0x5A900 (read L1, 2026-11-24)
  81E3  the status poll's reply at 0x1EC4724 (read S1, 2026-11-24, three equal samples)
  C3F0  the lens record at 0x59000 (ram/ram_0x80000000.bin = firmware 1.0 [HW, old])
These are the bytes the firmware KEEPS. For classes 0x8xxx / 0xCxxx (and 0xD3xx / 0xExxx) the
firmware drops the last byte of a reply (review 2026-11-24, F1: 0xE632E - 0xE635C), so the lens
sends one byte more; exp_lens.py adds that byte. 81E3: the body's own received length was 0x29
with 40 bytes kept, so 40 bytes here [HW].
The LENGTHS of C0F6, C0F4, C1FE, 81E4 and C3F0 are GUESSED from where the data ends [INF].
The lens's serial number is replaced by twelve ASCII zeros in B0F2 and C3F0 (private).
Generated once from the private reads; regenerate by hand if they change."""

ANSWERS = {
    0xB0F2: bytes.fromhex(
        '0200221000103030303030303030303030300010'
    ),
    0xC0F6: bytes.fromhex(
        '0a12c409'
    ),
    0xC0F4: bytes.fromhex(
        '40000200'
    ),
    0xC3F0: bytes.fromhex(
        '804102060200221000104c454943412044472053554d4d494c55582031352f46312e372000000000000001080c001900'
        '0f000f0030303030303030303030303000100f0088010008940109080900f307c800536d879db4c2d0d8e1e5eaeceef0'
        'f1f2f3f3f4f4f4f4f4f5f5f5f6f6f6f6f7f7f7f8f8f8f9f9fafafafafbfbfbfb'
    ),
    0xC1FE: bytes.fromhex(
        'f2f3f4f5f6f8f9fafcfdfefffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffefe'
        'fefefefefefefefefefefefdfdfdfdfdfffffffffffefefefefefefefefefdfdfdfdfdfdfcfcfcfcfcfbfbfbfafafaf9'
        'fffefefefefefefefefefefdfdfdfcfcfcfcfbfbfbfafafaf9f9f8f8f7f7f6f6fefefefefefefefdfdfdfdfdfcfcfbfb'
        'fbfafafaf9f9f8f8f7f6f5f5f4f3f3f2fefefefefefdfdfdfdfdfcfcfcfbfafaf9f9f8f8f7f7f6f5f5f4f3f2f1f0efee'
        'fefefefdfdfdfdfdfcfcfcfbfbfaf9f9f8f7f7f6f6f5f4f3f2f1f0efeeedeceafefefdfdfdfdfcfcfcfbfbfbfaf9f8f7'
        'f7f6f5f5f4f3f2f1f0efedecebe9e8e7fdfdfdfdfdfcfcfcfbfbfafaf9f8f7f6f5f4f4f3f2f1f0efeeecebe9e7e6e5e3'
        'fdfdfdfdfcfcfbfbfbfafaf9f8f7f6f5f4f3f2f1f0efeeedebeae8e6e4e3e1e0fdfdfdfcfcfbfbfbfafaf9f8f7f6f4f3'
        'f2f1f0efeeedecebe9e7e5e3e1e0dedcfdfdfcfcfcfbfbfafaf9f9f8f7f6f4f3f2f1f0efedecebeae8e6e4e2e0dedcda'
        'fafaf9f9f8f8f7f7f6f6f5f5f4f4f3f3f2f2f1f0f0efefeeeeededecebebeaeaf9f9f8f8f7f7f6f6f5f4f4f3f3f2f1f1'
        'f0efefeeeeedececebeaeae9e8e8e7e6f9f8f8f7f7f6f5f5f4f4f3f2f2f1f0f0efeeededecebebeae9e8e8e7e6e5e5e4'
    ),
    0x81E4: bytes.fromhex(
        'f52857000e006a00cb000701240133013d0145014e015a016b018f01ce01eb01fe010d02190223022c0235023d024402'
        '4c02520258025b025b025b025c025f02'
    ),
    0x81E3: bytes.fromhex(
        '20e000000000ffff94010000870100000c01e101c802c303d7040906f3070c010c010c010c010000'
    ),
}
