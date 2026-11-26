"""Test 1: run the ROM BACKUP text builder (program 0xBF510) in the emulator and compare with
the body's real GX8U.TXT / GX8F.TXT (body_backup/, private — only match/mismatch is printed).

0xBF510(char **buf_out, int *len_out, int mode): mode 0 -> eep_ow area, mode 1 -> eep_adjfix.
Proves (a) the harness runs real firmware correctly and (b) the builder writes only its own
output buffer (no store into the EEPROM mirrors or anywhere else).
"""
import hashlib
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(__file__))
from gx8emu import Emu, ROOT  # noqa: E402

BK = os.path.join(ROOT, 'body_backup')
U = open(os.path.join(BK, 'parsed', 'GX8U.bin'), 'rb').read()
F = open(os.path.join(BK, 'parsed', 'GX8F.bin'), 'rb').read()
OUTBUF = 0x151D9D00
ARGS = 0x15F00000  # scratch for the two out-params

ok_all = True
for mode, name in ((0, 'GX8U.TXT'), (1, 'GX8F.TXT')):
    emu = Emu(eep_ow=U, eep_adjfix=F)
    before = (emu.read(0x40000, 0x4800), emu.read(0x49000, 0xC000))
    emu.allow = [(OUTBUF, OUTBUF + 0x40000), (ARGS, ARGS + 8)]
    emu.uc.mem_write(ARGS, b'\0' * 8)
    r0 = emu.call(0xBF510, (ARGS, ARGS + 4, mode))
    ptr, ln = struct.unpack('<II', emu.read(ARGS, 8))
    got = emu.read(ptr, ln) if ln else b''
    want = open(os.path.join(BK, name), 'rb').read()
    same = got == want
    mirrors_same = before == (emu.read(0x40000, 0x4800), emu.read(0x49000, 0xC000))
    print('%s: r0=%#x buf=%#x len=%d (real file %d) -> %s' % (
        name, r0, ptr, ln, len(want), 'BYTE-EXACT MATCH' if same else 'MISMATCH'))
    if not same and got:
        i = next((k for k in range(min(len(got), len(want))) if got[k] != want[k]), None)
        print('   first difference at byte', i)
    print('   sha256 emu=%s' % hashlib.sha256(got).hexdigest()[:16])
    print('   EEPROM mirrors unchanged:', mirrors_same)
    print('   writes outside output buffer/stack:', len(emu.writes),
          [(hex(p), hex(a)) for p, a, _, _ in emu.writes[:5]])
    ok_all &= same and mirrors_same and not emu.writes
print('RESULT:', 'PASS' if ok_all else 'FAIL')
raise SystemExit(0 if ok_all else 1)
