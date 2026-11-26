"""Test 3: run the RESTORE consumer (program 0x3C5FF0, reply handler for the card read) in the
emulator, to see exactly what each menu restore item would change. Emulator only.

Message layout (from 0x3C5FF0 / 0x377768): msg+0xC -> reply R; R+0 status, R+4 U ptr,
R+8 U len, R+0xC F ptr, R+0x10 F len. Restore kind comes from bits 19-22 of [0x1E668E8+4]:
3 -> kind 1 "SDALL->DSC(ID CHECK)", 4 -> kind 2 "SDALL->DSC(FORCE)", 5 -> kind 3 "SDUSER->DSC(FORCE)".
`0x23D00A` (job post inside 0x200BCC) is stubbed and recorded.
"""
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(__file__))
from gx8emu import Emu, ROOT  # noqa: E402

BK = os.path.join(ROOT, 'body_backup')
BODY_U = open(os.path.join(BK, 'parsed', 'GX8U.bin'), 'rb').read()
BODY_F = open(os.path.join(BK, 'parsed', 'GX8F.bin'), 'rb').read()
TMPL_F = open(os.path.join(ROOT, 'decrypted', 'eep_adjfix.bin'), 'rb').read()
TMPL_U = open(os.path.join(ROOT, 'decrypted', 'eep_ow_a.bin'), 'rb').read()
M, R, UB, FB = 0x15E00000, 0x15E00100, 0x15229D00, 0x1521DD00
KIND_BITS = {1: 3, 2: 4, 3: 5}
NAMES = {1: 'SDALL->DSC(ID CHECK)', 2: 'SDALL->DSC(FORCE)', 3: 'SDUSER->DSC(FORCE)'}


RESULTS = []


def run(kind, card_u, card_f, label, expect):
    emu = Emu(eep_ow=BODY_U, eep_adjfix=BODY_F)
    jobs = []
    emu.stubs[0x23D00A] = lambda e: jobs.append(e.reg(0)) or 0
    emu.uc.mem_write(UB, card_u)
    emu.uc.mem_write(FB, card_f)
    emu.uc.mem_write(M + 0xC, struct.pack('<I', R))
    emu.uc.mem_write(R, struct.pack('<IIIII', 0, UB, len(card_u), FB, len(card_f)))
    w = emu.u32(0x1E668E8 + 4) & ~0x780000 | (KIND_BITS[kind] << 19)
    emu.uc.mem_write(0x1E668E8 + 4, struct.pack('<I', w))
    emu.allow = [(0x00000000, 0x02000000), (0x15000000, 0x16000000)]  # observe via diff below
    r0 = emu.call(0x3C5FF0, (M,))
    u_after, f_after = emu.read(0x40000, 0x4800), emu.read(0x49000, 0xC000)
    du = sum(a != b for a, b in zip(u_after, BODY_U))
    df = sum(a != b for a, b in zip(f_after, BODY_F))
    dub = sum(a != b for a, b in zip(emu.read(0x44800, 0x4800), BODY_U))   # second mirror
    got = (du, df, bool(jobs), dub)
    RESULTS.append(got == expect)
    print('%-22s | card=%-26s | settings bytes changed: %5d | calibration bytes changed: %5d '
          '| commit job posted: %s | r0=%#x | mirror B changed: %d | %s' % (
              NAMES[kind], label, du, df, 'YES' if jobs else 'no', r0, dub,
              'ok' if got == expect else 'UNEXPECTED, wanted %r' % (expect,)))


print('Restore consumer 0x3C5FF0, camera loaded with its OWN EEPROM (body backup):')
# expect = (settings bytes changed, calibration bytes changed, commit job posted, mirror B changed)
for k in (1, 2, 3):
    run(k, BODY_U, BODY_F, "camera's own backup", (0, 0, True, 0))
for k, exp in ((1, (0, 0, False, 0)), (2, (0, 3394, True, 0)), (3, (0, 0, True, 0))):
    run(k, BODY_U, TMPL_F, 'own U + template F (other)', exp)
for k in (1, 2, 3):
    run(k, TMPL_U, BODY_F, 'template U + own F', (0, 0, False, 0))

# Edited-settings scenario (emulator only): the camera's own U with ONE field changed —
# the hidden screenshot switch +0xC4E (see notes/settings_fieldmap.md) set to 0x0001.
edited = bytearray(BODY_U)
edited[0xC4E:0xC50] = b'\x01\x00'
run(3, bytes(edited), BODY_F, 'own U, +0xC4E edited', (1, 0, True, 0))
ok_all = all(RESULTS) and len(RESULTS) == 10
print('RESULT:', 'PASS' if ok_all else 'FAIL')
raise SystemExit(0 if ok_all else 1)
