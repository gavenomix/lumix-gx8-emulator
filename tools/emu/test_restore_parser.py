"""Test 2: run the restore-side text parser (program 0xBF7BE) on the body's real backup text
and check it rebuilds the exact EEPROM bytes (compare with the backup's own source data).

0xBF7BE(const char *text, uint8_t *dst, int len): finds "H000", then 4 hex chars -> 16-bit
little-endian words. Emulator only — nothing is restored anywhere.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from gx8emu import Emu, ROOT  # noqa: E402

BK = os.path.join(ROOT, 'body_backup')
U = open(os.path.join(BK, 'parsed', 'GX8U.bin'), 'rb').read()
F = open(os.path.join(BK, 'parsed', 'GX8F.bin'), 'rb').read()
TXT, DST = 0x151D9D00, 0x1521DD00

ok_all = True
for name, want in (('GX8U.TXT', U), ('GX8F.TXT', F)):
    text = open(os.path.join(BK, name), 'rb').read()
    emu = Emu()
    emu.uc.mem_write(TXT, text)
    emu.allow = [(DST, DST + 0x20000)]
    emu.call(0xBF7BE, (TXT, DST, len(text)))
    got = emu.read(DST, len(want))
    same = got == want
    print('%s -> %d bytes, %s; stray writes: %d' % (
        name, len(want), 'MATCHES the backed-up EEPROM data' if same else 'MISMATCH', len(emu.writes)))
    ok_all &= same and not emu.writes
print('RESULT:', 'PASS' if ok_all else 'FAIL')
raise SystemExit(0 if ok_all else 1)
