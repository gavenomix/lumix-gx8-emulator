"""GX8 firmware emulator — Stage 3: four CPU cores + an interrupt controller.

Stage 2 (gx8boot.py) runs core 0 alone and stops at the first `wfi`. Here the real `program`
runs on four emulated cores that share one block of RAM, the way the camera's Cortex-A7 MPCore
does:

  * four Unicorn CPUs, each mapping the same host memory (RAM and hardware pages);
  * the cores take turns (round robin, a fixed number of instructions each), so a run is
    repeatable;
  * the core number (MPIDR) is patched in after each `mrc p15,0,rX,c0,c0,5`, because Unicorn's
    MPIDR is fixed;
  * `wfi` puts a core to sleep until an interrupt is pending for it;
  * interrupts are delivered by hand between two instructions (IRQ mode entry, vector =
    program's first word at 0x20000), from a small model of the interrupt controller (class
    Gic). A pending interrupt that is masked is taken at the first block boundary where the
    firmware opens interrupts, as on the CPU.

Hardware models are ours, written from the firmware's own register use. What runs here is
[EMU], never hardware proof.

Offline only. Nothing here talks to a camera.
Run:  C:\\Python314\\python -P tools/emu/gx8smp.py [--turns N] [--cores N] [--json OUT]
"""
import argparse
import collections
import ctypes
import functools
import json
import os
import re
import struct
import sys

from unicorn.unicorn_py3.unicorn import uclib
from unicorn import (Uc, UcError, UC_ARCH_ARM, UC_MODE_ARM, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE,
                     UC_HOOK_MEM_UNMAPPED, UC_HOOK_BLOCK, UC_HOOK_CODE, UC_HOOK_INTR,
                     UC_MEM_WRITE_UNMAPPED, UC_MEM_FETCH_UNMAPPED, UC_PROT_ALL, UC_PROT_READ, UC_PROT_WRITE,
                     UC_PROT_EXEC, UC_HOOK_TLB_FILL, UC_TLB_VIRTUAL, UC_MEM_FETCH)
from unicorn.arm_const import (UC_ARM_REG_PC, UC_ARM_REG_CPSR, UC_ARM_REG_SPSR, UC_ARM_REG_SP,
                               UC_ARM_REG_LR, UC_ARM_REG_R0, UC_ARM_REG_C1_C0_2, UC_ARM_REG_FPEXC,
                               UC_CPU_ARM_CORTEX_A15)

sys.path.insert(0, os.path.dirname(__file__))
from gx8emu import DEC, IMAGE  # noqa: E402
from gx8boot import SerialPorts, NandChip, DEFAULT_NAND, RESET, PAGE, MMIO_READS  # noqa: E402
import gx8ccore  # noqa: E402

# RAM: one 256 MB block seen at four addresses. The plug-in loader FUN_0015e3d4 adds 0x10000000
# to every load address outside 0x20000000-0x2FFFFFFF before it zeroes and copies (0x15e410-
# 0x15e45a), and the code then uses the data at the plain address: postboot1's data goes to
# 0x13E00000 and is read at 0x03E00000 [OBS]. So +0x10000000 is the same memory [INF: the
# loaders' MMU set-up, which we do not run]. +0x80000000 was already known (Stage 2).
RAM_SIZE = 0x10000000
RAM_VIEWS = (0x00000000, 0x10000000, 0x80000000, 0x90000000)

IRQ_VECTOR = 0x00020000     # program's first word: `ldr pc,=0x21f64` -> IRQ entry 0x2C29C
NCORES = 4
QUANTUM = 200_000           # instructions per turn
COUNTS_PER_TURN = 5400      # timer counts per turn (see class Timers: ours, not measured)
# How a waiting interrupt finds the moment the firmware opens interrupts (Core.turn):
#   'blocks' one block hook per core asks at every block start "is an interrupt deliverable
#            and the I bit clear?" (Core._on_block). Rests on a property of Unicorn [measured
#            2026-11-20, unicorn 2.1.4: test_irq_sites.py check 6 and a test of `cpsie`,
#            `cpsid`, `msr cpsr_c` in ARM and Thumb]: an instruction that writes CPSR ends its
#            translation block, so the instruction behind it starts one. No list of places.
#   'sites'  code hooks at the about 420 places a byte-pattern scan lists (unmask_sites).
#   'steps'  the first, exact way: single steps (about fifty times slower; the judge).
IRQ_MODE = os.environ.get('GX8_IRQ_MODE', 'blocks')
# Timers: does a write to the load register restart an ended mode-2 one-shot (see Timers.write)?
# ON BY DEFAULT since 2026-11-26 (GX8_TIMER_RELOAD=0 = the old model, kept as the reference the
# older results were made with). Why: a body read of that day [HW, notes/BODY_READ_frametask.md]
# - on the body the frame sequencer's start-up hold is released (13 of 15 words that tell the
# two models apart, all consequences of that one event), and of the two models only this one
# reaches that state [EMU]. NOT shown by the read: that every effect of the rule is right -
# it keeps THREE firmware timers going (2, 6 and 11: interrupts 38, 42, 47), and what the
# handlers of 2 and 11 do is not read (review, notes/REVIEW_RESULT_timer_rule.md). It is also
# the only model in which the camera powers itself off. What came out differently with it is
# OBSERVED AND WORKED AROUND, ITS CAUSE NOT ATTRIBUTED (notes/RESTORE_REHEARSAL_2026-11-25.md
# sections 9 - 13): the Playback test's rigs had a lens that never answers; the firmware posts
# 7 x 0x2D102 before each normal frame 0x2D103 (word 0x1D19BF0 = 7; the body: 1) - open.
# The default was chosen for STATE, not for rates: task rates are further from the body's
# than the old model's were. That a load write is HOW the hardware restarts the one-shot is
# [INF medium-high] until the timer block's manual is read.
# The hole the second opinion named (a one-shot the firmware stopped on purpose was restarted
# too) is CLOSED since 2026-11-26: a per-channel "ran out by itself" flag, cleared by any
# control write (Timers.write, with the manual's words; ccore/gx8core.c the same).
RELOAD_RESTARTS = os.environ.get('GX8_TIMER_RELOAD', '1') == '1'
# A core found in an endless loop (`b .`) is 'parked'. Until 2026-11-27 it was never run again.
# But the kernel's task-exit path ENDS in such a loop (0x32DCC) with interrupts open, and a real
# core leaves it at the next interrupt: on a chip that had gone through a full update, task 157
# returned there at 1.18 s on the bench rig, core 2 was parked for good and the menu never opened
# (review, notes/REVIEW_RESULT_card_door.md finding 2). Now a parked core whose interrupts are open
# is run again when an interrupt is deliverable to it (Core.turn; ccore gx_turn). A `b .` with
# interrupts masked stays parked: that one is a real stop. GX8_PARK_WAKE=0 = the old rule.
PARK_WAKES = os.environ.get('GX8_PARK_WAKE', '1') == '1'
# Which core a Machine gets when it is not told: 'py' = the classes in this file, the
# reference; 'c' = the same machine with its hot part in tools/emu/ccore/gx8core.c (see
# Machine.__init__ and gx8ccore.py). test_ccore.py holds the two against each other.
CORE = os.environ.get('GX8_CORE', 'c')
# How a core catches the firmware's accesses to hardware registers (Core._map_hw):
#   'mmio'   every register page is a Unicorn callback region (uc_mmio_map): a read or write
#            there calls us, and nothing watches the RAM. The callbacks do what the hooks
#            below do and then read from / store into the same page buffer.
#   'hooks'  the first way and the reference: register pages are plain memory, and one pair
#            of memory hooks per span of HW_SPANS runs before every access to them. With any
#            memory-read hook installed Unicorn takes its slow path for EVERY load, RAM
#            included: 26 ns in place of 2 ns per load [measured 2026-11-21, unicorn 2.1.4],
#            about 15 % of the bench's time in a menu. Stores cost 40-58 ns either way
#            (CORRECTED 2026-11-21, later: true for the normal TLB; with TLB_MODE 'virtual',
#            the default now, a RAM store costs about 3 ns in 'mmio' mode).
# test_hw_mmio.py holds the two against each other. Known differences (the first two found
# when it was built, the others by the review of 2026-11-21, notes/REVIEW_RESULT_emu_speed.md):
#   * inside a callback region Unicorn has not brought the PC up to date, so the "where was
#     this register touched from" addresses in machine.mmio are the start of the running
#     block, not the instruction. For exploring registers use hw='hooks'.
#   * a region gets an unaligned load as two aligned loads, an unaligned store byte by byte
#     and an 8-byte vldr / vstr as two words; the hook got one call. The firmware reads and
#     writes the same values either way, but a device model is called differently
#     [measured, tools/emu/measure/region_shapes.py].
#     CORRECTED 2026-11-21: this said "none of the 1.4 million register accesses of a boot
#     and a menu was of that kind". Wrong: the instruction at 0x34AD4 stores 8 bytes at a
#     time to 0xD0000000-0xD005FFFF from 0.32 pretend s on (49,152 stores by 0.6 s, 320,000
#     by 5.4 s) [measured twice]. Those pages have no device model, so the machine is the
#     same; the statistics in machine.mmio are not (two entries per store, where the Python
#     core counts them). No unaligned access, no 8-byte load and no odd-shaped access to a
#     page WITH a device model was seen in 4 million accesses of the bench with ten taps.
#   * the first touch of a page by such a split access: _on_unmapped takes the whole
#     access, then the region delivers the pieces, and only the first is let pass
#     (_skip_write). A device would see the rest twice; it cannot have a device (device
#     pages are mapped before they are touched, see the next point).
#   * a device put into machine.devices WITHOUT Core.add_device_pages gets its first write
#     twice with 'hooks' and once with 'mmio'. Every device here maps its pages
#     (exp_gfx, exp_jpeg) or reuses mapped ones (sdcard): keep it so.
HW_MODE = os.environ.get('GX8_HW_MODE', 'mmio')
# Which of Unicorn's two TLBs a core uses (Machine(tlb=...), self.tlb_mode):
#   'virtual' UC_TLB_VIRTUAL with our own fill rule (tlb_fill below; gx_hook_tlb in gx8core.c).
#             SPEED (2026-11-21): a store to RAM costs about 3 ns in place of 50, and the
#             touch-tab slide makes 3.3 million of them in 0.35 pretend s [EMU, measured:
#             tools/emu/measure/]. Three things had to be found for that, all on unicorn 2.1.4:
#             (1) Unicorn's fast store path is only used for a page whose TLB entry may not be
#                 executed. So the fill rule gives read + write to a load or store and read +
#                 execute to a fetch, never both; Unicorn then asks again when the other kind
#                 of access comes. A store over translated code is still noticed [measured:
#                 measure/engine_virtual_smc.py; test_tlb_mode.py check 3; it was noticed with
#                 all rights at once too, so the split is for speed. HOW Unicorn notices was
#                 not looked at: INF, medium, that the second question is where].
#             (2) ANY hook for unmapped memory (UC_HOOK_MEM_UNMAPPED) puts every store back
#                 on the slow path [measured in this mode, 3.4 -> 52 ns:
#                 measure/engine_store_hooks.py]. So in this
#                 mode there is no such hook: the fill rule sees the first access to every
#                 page and maps a new register page itself (Core._first_touch).
#             (3) Before it asks for a load / store fill Unicorn writes the instruction's IT
#                 state into the CPSR and leaves it there: the block after an `itt`-covered
#                 load ran as if inside an IT block (the "wrong flags" of
#                 notes/SPEED_touch_tabs_2026-11-21.md; found with
#                 measure/engine_tlb_virtual_step.py). The fill rule clears those bits: while
#                 a translated block runs they are 0 in the CPSR in the normal mode too.
#   'cpu'     Unicorn's default and the reference: stores 40-58 ns. irq_mode 'steps' (the
#             exact reference for interrupts, which single-steps) always runs on it.
# test_tlb_mode.py holds the two against each other. Known difference: the first READ of a
# register page nobody had mapped reached Core._on_hw_read twice with 'cpu' (once from the
# unmapped hook, once from the access itself) and reaches it once now. The value is the same
# (pins are plain numbers); machine.mmio counts one read less per such page and core.
TLB_MODE = os.environ.get('GX8_TLB_MODE', 'virtual')
# test_tlb_mode.py --wrong-it: the fill rule leaves the IT state in the CPSR
WRONG_TLB = os.environ.get('GX8_TLB_WRONG') == 'it'
IT_BITS = 0x0600FC00        # the IT state in the CPSR
RAM_TOPS = (0, 1, 8, 9)     # top four address bits of the RAM views
# test_hw_mmio.py --wrong: the callback regions "forget" to store what the firmware writes
WRONG_MMIO = os.environ.get('GX8_HW_WRONG') == 'store'
STEP_LIMIT = 64             # single steps tried before the block watch is switched on
SCHED_LOOP = 0x000318D4     # scheduler: spins here (interrupts open) until this core has a thread
SCHED_NEXT = 0x03D00050     # per-core "thread to run next" (word per core); ready flag = +0x98 bit 15
NAND_DATA = 0x6000101C      # NAND read FIFO: by far the busiest register
# The driver's FIFO read loop, FUN_00120c26(dst, halfwords) [OBS]:
#   0x120c28 r6 = dst + 2*halfwords ; r1 = 0x60001000
#   0x120c2e ldrh r3 / r2 / r5 / r4 <- [r1, #0x1c] ; strh the four to [r0] ; r0 += 8 ; loop while r0 < r6
# 6.5 of the 7 million FIFO reads of a boot happen here, each one a call into Python.
NAND_LOOP = 0x00120C2E
# The idle loop of every core (FUN_000a3ac4, 0xA3B3C-0xA3B66) [OBS]:
#   movw r4,#0x18c ; cpsid i ; bl 0x20c06 ; r0 = 0
#   0xA3B48: ten nops ; r0 += 1 ; loop while r0 < r4     <- 396 rounds = 5,148 instructions
#   wfi ; cpsie i ; back to cpsid
# The delay does nothing but pass time with interrupts shut, and every wake-up of every core
# runs it: with the 2 kHz timer (interrupt 61, which also sends a software interrupt to the
# other three cores) that was about 41 of the 62 million instructions of an idle pretend
# second [EMU, measured 2026-11-20].
IDLE_DELAY = 0x000A3B48
IDLE_CODE = (0x000A3B3C, bytes.fromhex('40f28c1472b67df760f8002000bf00bf00bf00bf00bf00bf00bf00bf'
                                       '00bf00bf401ca042f2db30bf62b6ebe7'))
# Everything that is not RAM (RAM_VIEWS cover 0-0x1FFFFFFF and 0x80000000-0x9FFFFFFF): the two
# address spans the memory hooks watch (first, last address).
HW_SPANS = ((0x20000000, 0x7FFFFFFF), (0xA0000000, 0xFFFFFFFF))
# Address ranges outside the RAM views that are PLAIN MEMORY on the body, not registers
# (first address, end). 0xD0000000-0xD005FFFF: the second screen layer's two buffers of
# 512 x 384 bytes [HW: body read 2026-11-21, notes/BODY_READ_d0_block.md]. Such pages are
# mapped as ordinary memory on every core from the start (Core._map_plain), onto the same
# page buffers as before (machine.hw_page: osdlayer.py and saved states read them there).
# SPEED (2026-11-21): before, they were register pages found on first touch, i.e. callback
# regions, and every access went through Unicorn's slow device path and our callback: the
# touch-tab slide makes about 330,000 stores there in 0.35 pretend s, about 0.5 microseconds
# each [EMU, measured: tools/emu/measure/slide.py --count-registers and --sample]. The
# callbacks did nothing for these pages but load and store (no device, no pin), so the
# machine is the same; machine.mmio no longer counts them. test_plain_pages.py holds the
# two ways against each other. A page that a device claims stays a register page.
PLAIN_SPANS = ((0xD0000000, 0xD0060000),)
# test_plain_pages.py --wrong: the plain pages get buffers of their own (the picture is lost)
WRONG_PLAIN = os.environ.get('GX8_PLAIN_WRONG') == 'buffer'
CPSR_I, CPSR_T = 0x80, 0x20
CPSR_ENTRY_CLEAR = 0x0600FC3F      # mode, T, IT bits: cleared on exception entry

# `mrc p15,0,rX,c0,c0,5` (read MPIDR) in program: (address, thumb?, register)
_MRC_ARM = re.compile(rb'\xb0([\x0f\x1f\x2f\x3f\x4f\x5f\x6f\x7f\x8f\x9f\xaf\xbf\xcf])\x10\xee')
_MRC_THUMB = re.compile(rb'\x10\xee\xb0([\x0f\x1f\x2f\x3f\x4f\x5f\x6f\x7f\x8f\x9f\xaf\xbf\xcf])')


class Budget(ctypes.Structure):
    """What the native block hook works on: code bytes left, and uc_emu_stop's address."""
    _fields_ = [('left', ctypes.c_int64), ('stop', ctypes.c_void_p)]


# SPEED (2026-11-20). emu_start(count=N) makes Unicorn call a counting hook before EVERY
# instruction, and that call walks the whole list of code hooks (we have about 2,000, the
# drawing-call logger adds 2,700): measured 0.2 million instructions a second instead of 60-80.
# So the turn length is no longer counted by Unicorn. A block hook counts the bytes of code
# run and stops the core when the budget is used up; to cost nothing it is not a Python
# function but these 20 bytes of x86-64 code (Windows calling convention):
#     cb(uc /*rcx*/, address /*rdx*/, size /*r8d*/, user /*r9*/):   user -> Budget
#         cmp qword [r9], 0 ; jle stop ; mov eax, r8d ; sub [r9], rax ; ret
#   stop: jmp [r9+8]                    ; = uc_emu_stop(uc), stops BEFORE this block runs
# A budget of 1 therefore runs exactly one block. Same input -> same stopping point, so runs
# stay repeatable. On anything but 64-bit Windows the old count= path is used (slow, correct).
_STUB = bytes.fromhex('49833900' '7e07' '4489c0' '492901' 'c3' '41ff6108')
BYTES_PER_INSN = 3          # budget = instructions x 3 (Thumb code: 2 and 4 byte instructions)


class MrcFix(ctypes.Structure):
    """What the two native MPIDR hooks of one place work on (see _MRC_STUBS)."""
    _fields_ = [('armed', ctypes.c_int32), ('regid', ctypes.c_int32), ('value', ctypes.c_uint32),
                ('pad', ctypes.c_uint32), ('reg_write', ctypes.c_void_p)]


# SPEED (2026-11-20). Unicorn's MPIDR is fixed, so the core number is patched in after each
# `mrc p15,0,rX,c0,c0,5`: a hook AT the instruction says "it ran", a hook BEHIND it writes
# rX. The kernel asks for its core number in every service call (about 120,000 times a
# pretend second), and as two Python hooks with register reads that cost 4-6 microseconds a
# time. The same two steps as native code (Windows x86-64; user -> MrcFix):
#   at:      mov dword [r9], 1 ; ret
#   behind:  cmp dword [r9], 0 ; je out ; mov dword [r9], 0 ; mov edx, [r9+4] ; lea r8, [r9+8]
#            jmp [r9+16]        ; = uc_reg_write(uc, regid, &value)
#      out:  ret
# Not kept from the Python version: its test that the CPU is in the mode (ARM / Thumb) the
# byte pattern was found in. The pattern is the full 4-byte instruction, so this only
# matters if other code of the other mode held exactly these bytes and ran.
_MRC_AT = bytes.fromhex('41c70101000000' 'c3')
_MRC_BEHIND = bytes.fromhex('41833900' '7413' '41c70100000000' '418b5104' '4d8d4108' '41ff6110' 'c3')


@functools.lru_cache(maxsize=None)
def native_stub():
    """Address of the native block hook, or None where it cannot be made."""
    import platform
    if os.name != 'nt' or platform.machine().lower() not in ('amd64', 'x86_64') \
            or ctypes.sizeof(ctypes.c_void_p) != 8 or os.environ.get('GX8_NO_NATIVE'):
        return None
    k32 = ctypes.windll.kernel32
    k32.VirtualAlloc.restype = ctypes.c_void_p
    k32.VirtualAlloc.argtypes = (ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_uint32)
    code = k32.VirtualAlloc(None, 4096, 0x3000, 0x40)      # commit + reserve, execute-read-write
    if not code:
        return None
    ctypes.memmove(code, _STUB, len(_STUB))
    ctypes.memmove(code + 0x40, _MRC_AT, len(_MRC_AT))
    ctypes.memmove(code + 0x80, _MRC_BEHIND, len(_MRC_BEHIND))
    return code


def wfi_sites():
    """Every even address that holds the Thumb `wfi` bytes (no ARM-mode wfi in the image). Some
    are data; a hook there never runs."""
    out = []
    for fn, base in IMAGE:
        b = open(os.path.join(DEC, fn), 'rb').read()
        out += [base + m.start() for m in re.finditer(rb'\x30\xbf', b) if m.start() % 2 == 0]
    return out


def log_sites():
    """Blanked-out debug prints. The shipped firmware still loads a message into r1 (and a
    level into r0) and then runs a Thumb `nop.w` where the print call used to be, e.g.
    0x323450: `movs r0,#2; adr r1,"avio_lcd_disp_on()"; push; nop.w` [OBS]. Returns the even
    addresses holding `nop.w` that have a load of r1 (`adr r1` or `ldr r1,[pc]`) in the 12 bytes
    before them; plain alignment nops sit in hot loops and would make the run crawl. The hook
    still decides at run time whether r1 really points at a message."""
    out = []
    for fn, base in IMAGE:
        b = open(os.path.join(DEC, fn), 'rb').read()
        for m in re.finditer(bytes([0xAF, 0xF3, 0x00, 0x80]), b):
            o = m.start()
            if o % 2 == 0 and any(b[p + 1] in (0xA1, 0x49) for p in range(max(0, o - 12), o, 2)):
                out.append(base + o)
    return out


@functools.lru_cache(maxsize=None)
def unmask_sites():
    """Where the firmware can open interrupts (CPSR I bit 1 -> 0). Returns (after, at):
      after = addresses just BEHIND an instruction that writes the I bit in place
              (`cpsie i`, `msr cpsr_c, ..`, ARM and Thumb forms);
      at    = addresses OF an exception return (`movs pc, lr`, `subs pc, lr, #n`,
              `ldm ..{..pc}^`, `rfe`), which loads CPSR and jumps somewhere else.
    Found by byte pattern, so some are data or the middle of another instruction: a hook
    there never runs, or runs on an unrelated instruction, where its test is still valid
    (see Core._on_open / _on_return). The two loose ARM patterns (`cpsie`, `ldm ..^`: 1,517
    hits, nearly all of them Thumb code read as ARM words) count only where at least 3 of the
    6 words around them look like ARM instructions too (condition "always"); that leaves
    about 420 places in all. Why shorten the list: every emu_start costs about 15 ns per code
    hook (measured). CORRECTED 2026-11-20: an earlier text here said the long list "was most
    of the running time"; the measurement did not bear that out (7.4x against 7.7x slower
    than the body, no gain), so the filter is tidiness, not a speed fix. A place dropped
    wrongly shows up in Machine.missed_unmask - for the two patterns that list can catch.
    Checked 2026-11-20 with the exact single-step delivery through card mount and a MENU
    press (1.5 pretend s): five places opened interrupts (0x20C5E, 0x2C1C0, 0x318D4,
    0x31C00, 0xA3B64), all in this list. Seen opening interrupts in a run to the shooting screen
    (2026-11-20, old single-step delivery, 1,700 turns): 0x2C1C0 movs pc,lr; 0x318D4 cpsie i;
    0x31C00 msr cpsr_c,r0; 0xA3B64 cpsie i (Thumb) - all four are in this list
    (test_irq_sites.py)."""
    import hashlib
    import tempfile
    # the scan takes 3 s: keep its result (addresses only) next to the other temp files,
    # under a name made from the images' sizes and dates and the patterns themselves
    key = hashlib.sha256(repr([2, _UNMASK_LOOSE] + [(fn, base, os.path.getsize(os.path.join(DEC, fn)),
                                os.path.getmtime(os.path.join(DEC, fn))) for fn, base in IMAGE]
                              + [(rx.pattern, a, b, c) for rx, a, b, c in _UNMASK_RX]).encode()).hexdigest()[:20]
    cache = os.path.join(tempfile.gettempdir(), 'gx8emu_unmask_%s.json' % key)
    try:
        after, at = json.load(open(cache))
        return after, at
    except (OSError, ValueError):
        pass
    after, at = set(), set()
    for fn, base in IMAGE:
        b = open(os.path.join(DEC, fn), 'rb').read()
        for i, (rx, step, where, out) in enumerate(_UNMASK_RX):
            out = after if out else at
            for mo in rx.finditer(b):
                o = mo.start()
                if o % step:
                    continue
                if i in _UNMASK_LOOSE and sum(
                        1 for d in (-12, -8, -4, 4, 8, 12)
                        if 0 <= o + d <= len(b) - 4 and b[o + d + 3] >> 4 == 0xE) < 3:
                    continue                    # not inside ARM code: Thumb code or data
                out.add(base + o + where)
    after, at = sorted(after), sorted(at)
    try:
        json.dump([after, at], open(cache, 'w'))
    except OSError:
        pass
    return after, at


def _cls(test):
    return b'[' + b''.join(re.escape(bytes([x])) for x in range(256) if test(x)) + b']'


def _rx(*parts):
    """One pattern, bytes in memory order; a lookahead, so that overlapping hits all count."""
    return re.compile(b'(?=' + b''.join(re.escape(p) if isinstance(p, bytes) else b'.' if p is None else _cls(p) for p in parts) + b')',
                      re.S)


_ANY = None
_UNMASK_LOOSE = (0, 5)      # indexes into _UNMASK_RX: patterns that need ARM code around them
_ODD2 = lambda x: x & 0xF1 == 0x21                   # noqa: E731  msr field mask with the c bit
# (pattern, alignment, offset of the hook from the hit, True = "after" list / False = "at" list)
_UNMASK_RX = (
    # ARM, words are little-endian: byte 0 first
    (_rx(lambda x: x & 0x80, _ANY, lambda x: x & 0xFD == 0x08, b'\xf1'), 4, 4, True),    # cpsie ..i..
    (_rx(lambda x: x < 0x10, b'\xf0', _ODD2, b'\xe1'), 4, 4, True),                      # msr cpsr_c, rX
    (_rx(_ANY, lambda x: x >= 0xF0, _ODD2, b'\xe3'), 4, 4, True),                        # msr cpsr_c, #imm
    (_rx(b'\x0e\xf0\xb0\xe1'), 4, 0, False),                                             # movs pc, lr
    (_rx(_ANY, b'\xf0\x5e\xe2'), 4, 0, False),                                           # subs pc, lr, #n
    (_rx(_ANY, lambda x: x & 0x80, lambda x: x & 0x5F == 0x5D, lambda x: x in (0xE8, 0xE9)), 4, 0, False),  # ldm sp, {..pc}^
    (_rx(b'\x00\x0a', lambda x: x & 0x50 == 0x10, lambda x: x in (0xF8, 0xF9)), 4, 0, False),   # rfe
    # Thumb, halfwords little-endian
    (_rx(lambda x: x in (0x62, 0x63, 0x66, 0x67), b'\xb6'), 2, 2, True),                 # cpsie i (16 bit)
    (_rx(b'\xaf\xf3', lambda x: x & 0x40, lambda x: x in (0x84, 0x85)), 2, 4, True),     # cpsie (32 bit)
    (_rx(lambda x: x & 0xF0 == 0x80, b'\xf3\x00', lambda x: x & 0xF1 == 0x81), 2, 4, True),     # msr cpsr_c, rX
    (_rx(b'\xde\xf3', _ANY, b'\x8f'), 2, 0, False),                                      # subs pc, lr, #n
    (_rx(lambda x: x & 0xD0 == 0x10, b'\xe8\x00\xc0'), 2, 0, False),                     # rfedb
    (_rx(lambda x: x & 0xD0 == 0x90, b'\xe9\x00\xc0'), 2, 0, False),                     # rfeia
)


def mpidr_sites():
    out = []
    for fn, base in IMAGE:
        b = open(os.path.join(DEC, fn), 'rb').read()
        out += [(base + m.start(), False, m.group(1)[0] >> 4)
                for m in _MRC_ARM.finditer(b) if m.start() % 4 == 0]
        out += [(base + m.start(), True, m.group(1)[0] >> 4)
                for m in _MRC_THUMB.finditer(b) if m.start() % 2 == 0]
    return out


class Gic:
    """Interrupt controller (ARM GIC, as the firmware uses it). [INF from register use]

    Each core sees its own copy 0x8000 apart: distributor 0x70001000 + 0x8000*core,
    CPU interface 0x70002000 + 0x8000*core (FUN_00038800 / 00038824 / 00038848).
      distributor: +0x100.. set-enable, +0x180.. clear-enable, +0x200.. set-pending,
                   +0x280.. clear-pending, +0xF00 software interrupt (SGI)
      CPU interface: +0x0 control, +0x4 priority mask, +0xC acknowledge, +0x10 end
    Kept simple: one priority level; a core gets no new interrupt until it ends the current
    one. SGIs (0-15) are per core and remember the sender; ids 16.. are shared lines.
    """
    BASE, END = 0x70000000, 0x70020000
    SPURIOUS = 0x3FF

    def __init__(self, machine):
        self.m = machine
        self.enabled = set()                                   # shared ids >= 32
        self.enabled_local = [set(range(16)) for _ in range(NCORES)]   # ids < 32, per core
        self.pending = [collections.OrderedDict() for _ in range(NCORES)]  # id -> source core
        self.active = [[] for _ in range(NCORES)]
        self.log = collections.deque(maxlen=20000)             # (turn, core, what, id)
        self.acks = collections.Counter()                      # (core, id) -> times taken
        self.raw = collections.OrderedDict()                   # (core, off) -> last value written

    # ---- raise / query ----
    def is_enabled(self, core, irq):
        return irq in (self.enabled_local[core] if irq < 32 else self.enabled)

    def raise_irq(self, irq, core=None, source=0):
        """Make `irq` pending on one core, or on every core when core is None."""
        for c in (range(NCORES) if core is None else (core,)):
            self.pending[c].setdefault(irq, source)

    def deliverable(self, core):
        if self.active[core]:
            return False
        return any(self.is_enabled(core, i) for i in self.pending[core])

    def wakes(self, core):
        return bool(self.pending[core])

    # ---- register access ----
    def _split(self, addr):
        rel = addr - self.BASE
        return (rel >> 15) & 3, rel & 0x7FFF

    def read(self, addr, size):
        core, off = self._split(addr)
        if off == 0x200C:                                      # acknowledge
            for irq in list(self.pending[core]):
                if self.is_enabled(core, irq):
                    src = self.pending[core].pop(irq)
                    self.active[core].append(irq)
                    self.log.append((self.m.turn, core, 'ack', irq))
                    self.acks[(core, irq)] += 1
                    return irq | (src << 10 if irq < 16 else 0)
            return self.SPURIOUS
        if 0x1100 <= off < 0x1200:                             # enable bits read back
            base = ((off & 0x7F) // 4) * 32
            return sum(1 << i for i in range(32) if self.is_enabled(core, base + i))
        return None

    def write(self, addr, size, value):
        core, off = self._split(addr)
        self.raw[(core, off)] = value
        if off == 0x2010:                                      # end of interrupt
            irq = value & 0x3FF
            if irq in self.active[core]:
                self.active[core].remove(irq)
            self.log.append((self.m.turn, core, 'end', irq))
        elif off == 0x1F00:                                    # software interrupt
            irq, targets, mode = value & 0xF, (value >> 16) & 0xFF, (value >> 24) & 3
            if mode == 1:
                cores = [c for c in range(NCORES) if c != core]
            elif mode == 2:
                cores = [core]
            else:
                cores = [c for c in range(NCORES) if targets >> c & 1]
            for c in cores:
                if c < self.m.ncores:
                    self.raise_irq(irq, c, source=core)
            self.log.append((self.m.turn, core, 'sgi->%s' % cores, irq))
        elif 0x1100 <= off < 0x1200 or 0x1180 <= off < 0x1200:
            pass
        if 0x1100 <= off < 0x1180 or 0x1180 <= off < 0x1200:   # set / clear enable
            base = ((off & 0x7F) // 4) * 32
            on = off < 0x1180
            for i in range(32):
                if value >> i & 1:
                    irq = base + i
                    s = self.enabled_local[core] if irq < 32 else self.enabled
                    (s.add if on else s.discard)(irq)
                    self.log.append((self.m.turn, core, 'enable' if on else 'disable', irq))
        elif 0x1200 <= off < 0x1280:                           # set pending
            base = ((off & 0x7F) // 4) * 32
            for i in range(32):
                if value >> i & 1:
                    self.raise_irq(base + i, core if base + i < 32 else None)
        elif 0x1280 <= off < 0x1300:                           # clear pending
            base = ((off & 0x7F) // 4) * 32
            for i in range(32):
                if value >> i & 1:
                    for c in ((core,) if base + i < 32 else range(NCORES)):
                        self.pending[c].pop(base + i, None)


class Timers:
    """Timer blocks 0x7F020000 + k*0x1000, two channels each (+0x00, +0x20); pointer table at
    program 0x69EA14, RAM copy 0x1C000E8. Channel registers, from the driver 0x21E34-0x21EE0
    [OBS]: +0 load, +4 current value (counts DOWN), +8 control (bit 7 run, bit 6 repeat,
    bit 5 interrupt on, bits 3:2 and 4 set-up), +0xC write = clear the interrupt.
    The interrupt number of timer index i (= 2*block + channel) is the 16-bit word at
    0x1C00150 + 4*i (driver 0x21E9E / 0x21EB6) [OBS]; we read it from RAM when a timer fires.

    Time is ours: the machine calls advance(counts) once per turn. COUNTS_PER_TURN assumes a
    27 MHz timer clock (load 0x6978 = 27,000 = 1 ms) and ~1,000 instructions per microsecond
    [INF, low confidence]. Only the order of events is meaningful, not durations.
    A channel that was never started (channel 1 of block 0, read by the busy-wait
    FUN_0015eb3c) is a free-running down counter; it also drops by one per read so that a
    wait ends even inside one turn.
    """
    BASE, END = 0x7F020000, 0x7F02D000      # 13 blocks x 2 channels = 26 timers (body RAM table)
    IRQ_TABLE = 0x01C00150

    def __init__(self, machine):
        self.m = machine
        self.ch = {}                            # channel address -> [load, value, control, ended]
        #                                         ended = 1: a one-shot that ran out BY ITSELF and has
        #                                         had no control write since (see write)
        self.restarts = collections.Counter()   # (channel, kind) -> load writes to a halted mode-2
        #                                         one-shot: 'ended' = it ran out by itself (restarted),
        #                                         'stopped' = the firmware's own control write left it
        #                                         off (NOT restarted since 2026-11-26, step 0 of
        #                                         notes/PLAN_card_door.md). Python core only.
        self.clock = 0
        self.reads = collections.Counter()      # channel address -> reads of +4
        self.writes = []                        # (addr, value), first 200
        self.fired = collections.Counter()      # irq -> times raised
        self.events = []                        # [counts left, fn]: one-shot device delays
        self.periodic = []                      # [irq, period in counts, counts left]: other
        #                                         regular interrupt sources (see add_periodic)

    def after(self, counts, fn):
        """Call fn() once, `counts` timer counts from now (device models use this for delays)."""
        self.events.append([counts, fn])

    def add_periodic(self, irq, period):
        """A device that raises `irq` every `period` timer counts (27,000 = one tick). Used for
        interrupt sources we cannot model yet but know to be regular on the body."""
        self.periodic.append([irq, period, period])

    def _ch(self, addr):
        return self.ch.setdefault(addr & ~0x1F, [0, 0, 0, 0])

    def read(self, addr, size):
        off = addr & 0x1F
        if addr & 0xFC0 or off not in (0, 4, 8):
            return None
        c = self._ch(addr)
        if off == 4:
            self.reads[addr & ~0x1F] += 1
            if c[0] or c[2]:                    # set up by the firmware: 0 once a one-shot ended
                return c[1] & 0xFFFFFFFF            # (0x10c81e waits for exactly that on timer 11)
            return (-(self.clock + self.reads[addr & ~0x1F])) & 0xFFFFFFFF
        return c[0] if off == 0 else c[2]

    def write(self, addr, size, value):
        if len(self.writes) < 200:
            self.writes.append((addr, value))
        off = addr & 0x1F
        if addr & 0xFC0 or off not in (0, 8):
            return
        c = self._ch(addr)
        if off == 0:
            c[0] = c[1] = value
            # ADDED 2026-11-25 (RELOAD_RESTARTS): a one-shot of the driver's mode 2 (control
            # bits 1:0 = 3) that has ended and still has its interrupt on is started again by
            # a write to its load register. [OBS] timer 6's handler FUN_0014302a re-arms its
            # 10 ms one-shot with FUN_00021efe(6, 0, counts) = this write alone, and counts
            # 11 expiries that way; [INF high] that the hardware restarts on it (not seen on
            # the body). Without it that countdown stopped at 1 and the firmware's frame
            # sequencer stayed on hold (notes/RESTORE_REHEARSAL_2026-11-25.md section 8).
            # NARROWED 2026-11-26 (the second opinion's condition 1): only a one-shot that RAN
            # OUT BY ITSELF (c[3], set in advance, cleared by any control write). The block is
            # ARM's SP804 dual timer by its register layout and the driver's control values
            # [INF high: +0 load, +4 value, +8 control, +0xC clear, +0x18 background load, second
            # channel at +0x20; modes 0 / 1 / 2 = control 0x02 / 0x42 / 0x03]. Its manual (ARM
            # DDI 0271D, 2.2.6 "One-shot mode") [OBS, the manual]: "when the count reaches zero
            # ... an interrupt is generated and the counter halts"; "One-shot mode can be
            # retriggered by writing a new value to the TimerXLoad Register"; a load write starts
            # the count "if enabled". So a channel the firmware switched off (TimerEn = 0) is NOT
            # started by a load write - which the test `control & 0xA3 == 0x23` alone could not
            # tell from an ended one, because advance() clears bit 7 at the end.
            # STILL NOT THE HARDWARE'S WAY, known: the manual has TimerEn as a plain read / write
            # bit, so on the chip it stays 1 after the end; ours reads back 0 (the firmware's
            # start / stop FUN_00021e66 reads control and writes it back with bit 7 changed).
            # And a re-enabled counter goes on "from the current value" there; ours reloads.
            if c[2] & 0xA3 == 0x23:
                self.restarts[addr & ~0x1F, 'ended' if c[3] else 'stopped'] += 1
                if RELOAD_RESTARTS and c[3]:
                    c[2] |= 0x80
                    c[3] = 0
        else:
            if value & 0x80 and not c[2] & 0x80:
                c[1] = c[0]
            c[2] = value
            c[3] = 0

    def _irq(self, chan):
        idx = ((chan - self.BASE) >> 12) * 2 + ((chan >> 5) & 1)
        return int.from_bytes(self.m.ram[self.IRQ_TABLE + 4 * idx:self.IRQ_TABLE + 4 * idx + 2],
                              'little')

    def next_expiry(self):
        v = [c[1] for c in self.ch.values() if c[2] & 0xA0 == 0xA0 and c[0]]
        v += [p[2] for p in self.periodic] + [e[0] for e in self.events]
        return min(v) if v else None

    def advance(self, counts):
        self.clock += counts
        if self.events:
            due = []
            for e in self.events:
                e[0] -= counts
                if e[0] <= 0:
                    due.append(e)
            self.events = [e for e in self.events if e[0] > 0]
            for e in due:
                e[1]()
        for p in self.periodic:
            p[2] -= counts
            while p[2] <= 0:
                p[2] += p[1]
                self.fired[p[0]] += 1
                self.m.gic.raise_irq(p[0], 0)
        for chan, c in self.ch.items():
            if not c[2] & 0x80 or not c[0]:
                continue
            c[1] -= counts
            while c[1] <= 0:
                if c[2] & 0x20:
                    irq = self._irq(chan)
                    self.fired[irq] += 1
                    self.m.gic.raise_irq(irq, 0)      # shared line -> core 0 [INF: no target set-up seen]
                if c[2] & 0x40:
                    c[1] += c[0]
                else:
                    c[2] &= ~0x80                       # one shot: stops
                    c[1] = 0
                    c[3] = 1                            # ... by itself (see write)
                    break


# Input pins that must not read 0, each with the code that tests it.
#   0x7F081080 bit 5: task 2 (FUN_0015af50, 0x15af54-0x15af9a) shuts the camera down at start-up
#   when this bit is 0 and FUN_0002189c() is 0 -> [OBS test, INF meaning: "power switch is on"].
# 0x7C080B18 = battery level, channel 0 of the converter block 0x7C080B00 [OBS: FUN_00182ec0(0)
# -> 0x11CC86 reads it into 0x1C76CDE; the battery state machine FUN_001d689a compares it with
# the limits at program 0x52510.. (0x253-0x2BE)]. The body held 0x033F there (RAM read
# 2026-11-19, vars_a) [HW]. With 0 the firmware decides "battery empty": controller state
# 0x1C77BFC goes 4 -> 6 and the shooting screen is never drawn; with 0x33F it is 1 as on the body.
# 0x7C080B0A / 0E / 10 = converter channels 0 / 2 / 3: resistor ladders for a lever and two
# groups of buttons [OBS: FUN_00182e80 -> 0x1EC41EC.., decoded by FUN_0011d84a / 7d0 / 80e with
# windows of +-0x38 around the levels at program 0x525CE = 0, 0xB8, 0x183, 0x25A]. A reading of 0
# sits inside the first window = "a button is held". 0x3FF is outside every window = nothing
# pressed [INF: top of a 10-bit range; the body's decoded results 0x1C7A2D0 / D4 were 0 = none].
# 0x7F084040 bit 4: an active-low input the scanner debounces (FUN_0011d8a4 at 0x11d978:
# `ldrh [0x7F084000 + 0x40]; bit 4; invert` -> FUN_0011d720) into bit 1 of its result word
# 0x1EC40BC, which the firmware turns into key word 0x1EC4100 = 0x300 [OBS]. With the pin
# reading 0 the emulator's firmware saw that input held from power-on (result word 0x2, key
# word 0x300, found 2026-11-19 by test_keys.py); on the body both words were 0 with nothing
# held [HW], so the pin must read 1 there. [INF medium: the shutter button, fully pressed -
# two key bits from one input fits "full press implies half press"; the body read of a half
# press showed neither bit.] The other bits of this word are not known and stay 0.
# Two more single-bit inputs of the scanner, set so that its status bytes equal the body's
# (0x1EC4120 = D3, 0x1EC4122 = 00 with the camera idle, card in, USB attached) [HW for the
# bytes, OBS for the code, what the pins are is not known]:
#   0x7F083010 bit 2, active low (0x11da70 -> scanner byte +0x10 -> bit 2 of 0x1EC4122). The
#   scanner also copies it to hardware register 0x7F084210 [INF: a plug detection].
#   0x7C342C9C bit 18 (0x11da8e: 1 - bit -> scanner byte +0x0A -> bit 6 of 0x1EC4120 cleared
#   when the byte is 1). 32-bit register, so the value here is 0x40000.
# CHANGED 2026-11-20: 0x7C342C9C now reads 0, and the card-detect pin is new. The body reads
# the two values above were matched to were taken with a card in the slot and the USB cable
# attached (service mode). The emulator has neither, and the mix "card in, but it never
# answers" + "bit 18 set" kept the menus shut:
#   0x7F088010 bit 2 = card detect, active low: 0 = card in, 1 = slot empty [OBS: scanner
#   FUN_0011d8a4 at 0x11da28 (-> byte 0x1EC40C5, bits 1-2 of status 0x1EC4120), SD driver
#   FUN_00122c2c, FUN_00150f58, 0x358644; EMU: with 4 the card task sends no command at all
#   and keys are accepted from 0.28 s]. Reading 0 it meant "card in": the card task sent 30
#   commands nobody answered and the firmware put up "Insert SD card again" (message 0x81),
#   which swallows every key (FUN_002e467e).
#   0x7C342C9C bit 18: with it set and the slot empty, FUN_00221664 (0x22175c) asks for system
#   mode 3 (0x1C781C0 = 3; body 1), which task 45 never answers here, and keys are dropped at
#   0x2220da. With 0 the status byte 0x1EC4120 is 0x91 (body, USB attached: 0xD3).
#   [INF low-medium: a cable detect; mode 3 = a connection mode.] With both values MENU/SET
#   opens the menu (test_menu.py). gx8smp.PINS_BODY_READ keeps the old pair for comparison.
#   THIS VALUE IS A WORKAROUND, THE CAUSE IS OPEN: on the body the status byte had bit 6 set
#   and a card was in, yet its mode word was 1 and its menu opened [HW, service mode, USB
#   attached]. The emulator with the same two inputs shows "Please wait ..." with an
#   hourglass for ever. So something else differs too (service mode itself, or whatever
#   lets task 45 answer the mode-3 request); 0 only keeps the firmware off that path.
PINS = {0x7F081080: 0x0020, 0x7C080B18: 0x033F,
        0x7C080B0A: 0x03FF, 0x7C080B0E: 0x03FF, 0x7C080B10: 0x03FF,
        0x7F084040: 0x0010, 0x7F083010: 0x0004, 0x7C342C9C: 0x00000000,
        0x7F088010: 0x0004}
PINS_BODY_READ = {**PINS, 0x7C342C9C: 0x00040000, 0x7F088010: 0x0000}

# Port-2 chip registers. 0x29: see power_chip_reply. The others are what the body's RAM held in
# the words the firmware fills from them (read 2026-11-19, vars_a, camera idle) [HW]:
#   0x49 / 4B / 4D / 4F -> the four bytes of 0x1C77AF0 = button and switch inputs, a 0 bit means
#   "pressed" (FUN_00163084; FUN_0011d7ac tests bits 0, 13, 14 ...). All 0 = every button held.
#   0x7B / 7F / 77 -> low bytes of the words 0x1C79254 / 56 / 58 (FUN_00163202; meaning not known).
#   Clock [OBS: FUN_00241008 / FUN_002411fe]: 0x02..0x0C = second, minute, hour, day, month,
#   year in BCD (read as reg|1); 0x0E bit 0 = [INF] "power was lost"; 0x10 = 0 makes the firmware
#   write 2015-01-01 and then 0x10 = 1 ("clock has been set"). With every reply 0 the camera
#   starts with an unset clock. Values here: the date the body's clock variable 0x1C77970 held
#   at the RAM read (2026-11-19 12:54:18) [HW for the variable, INF for the register meaning].
#   The firmware's own writes to 0x02..0x10 are kept (PowerChip.reply).
#   0x38 (one of 16 bytes 0x20..0x3E read through FUN_00240e92) bit 1: FUN_00240f2c tests it at
#   start-up; clear -> clock state 3 and the time is never fetched (date stays 2015-01-01),
#   set -> state 0 and the date variable gets the chip's time [OBS + EMU]. [INF: "the clock has
#   been set" mark kept in the chip's own memory.] The body's value was not read; 0x02 is the
#   smallest value that gives the body's date variable.
POWER_CHIP = {0x29: 0x01, 0x49: 0x1D, 0x4B: 0xA3, 0x4D: 0x0E, 0x4F: 0x7E,
              0x7B: 0xD8, 0x7F: 0xE6, 0x77: 0x2D,
              0x03: 0x18, 0x05: 0x54, 0x07: 0x12, 0x09: 0x19, 0x0B: 0x11, 0x0D: 0x26,
              0x0F: 0x00, 0x11: 0x01, 0x39: 0x02}


# The second converter's twelve readings with the camera idle: dial on P, exposure dial on 0,
# focus lever on AFS/AFF, nothing held (body RAM 0x1EC41D4.., read 2026-11-19) [HW].
# Slots that moved with a control on the body: 0 / 1 = mode dial ladders A / B, 3 and 6 =
# exposure dial, 11 = focus mode lever. Slots 5, 8, 9 moved with no control (5 and 9 drift
# slowly); 2, 4, 7, 10 read 0x3FF in every body read (notes/BODY_READ_buttons_results.md).
DIAL_ADC = [0x329, 0x3FF, 0x3FF, 0x32C, 0x3FF, 0x1F6, 0x3FF, 0x3FF, 0x309, 0x1FD, 0x3FF, 0x20A]


class DialAdc:
    """Second converter, 0x7F030000: twelve channels the scanner reads into the sample array
    0x1EC41D4 (slots 0-11) through FUN_000be11a(0, 12, array) [OBS].
    Registers, from that routine: +0x0 control (it writes 1 = start and polls up to 1,000 times
    for bit 0 to read 0; bit 1 already set = results are there), +0x4 written 0, +0x8 written
    count + 1, +0xC a mask of the wanted channels, results at +0x14 + 4 * channel (pointer
    table at RAM 0x1C7A184, same on the body's RAM [HW]).
    As a plain register the control word reads back 1 for ever: the routine gives up and the
    twelve slots stay 0 - which is why the emulator showed Creative Video (mode-dial ladder A
    = 0 is that position on the body) until 2026-11-19.
    Model: a conversion is finished at once; each channel returns `values[channel]`.
    The blocks 0x7F031000 / 0x7F032000 (7 and 4 more channels) are not modelled."""
    BASE, END = 0x7F030000, 0x7F030100

    def __init__(self, values=None):
        self.values = list(DIAL_ADC if values is None else values)
        self.r = {}
        self.starts = 0

    def read(self, addr, size):
        off = addr - self.BASE
        if off == 0:
            return self.r.get(0, 0) & ~1
        if 0x14 <= off < 0x14 + 4 * len(self.values) and not off & 3:
            return self.values[(off - 0x14) >> 2]
        return None

    def write(self, addr, size, value):
        off = addr - self.BASE
        self.r[off] = value
        if off == 0 and value & 1:
            self.starts += 1


class PowerChip:
    """Keeps the bytes of one conversation with the port-2 chip.

    The start-up check sends `04 <reg|1> ff` as ONE transfer (power_chip_reply). The button /
    switch reader FUN_00240c12 sends the same three bytes as three one-byte transfers
    (FUN_001d7266 starts and ends the port for every byte) while it holds chip-select
    0x7F085004 bit 0 high [OBS]. So the model collects one-byte transfers from the moment
    chip-select rises and answers on the third byte."""
    BASE, END = 0x7F085000, 0x7F085008          # the chip-select word lives here

    def __init__(self):
        self.hist = []
        self.cs = 0
        self.regs = dict(POWER_CHIP)

    def read(self, addr, size):
        return None                              # plain register

    def write(self, addr, size, value):
        if addr & 0xFFF == 4:
            if value & 1 and not self.cs & 1:
                self.hist = []
            self.cs = value

    def reply(self, port, sent):
        if port == 2 and len(sent) == 1:
            self.hist.append(sent[0])
            h = self.hist
            if len(h) == 3 and h[0] == 0x04:
                if h[1] & 1:
                    return self.regs.get(h[1], 0) if h[2] == 0xFF else 0
                if 0x02 <= h[1] <= 0x10:                 # clock registers remember a write
                    self.regs[h[1] | 1] = h[2]
            return 0
        return power_chip_reply(port, sent)


def power_chip_reply(port, sent):
    """The chip on serial port 2 (chip-select 0x7F085004 bit 0). Transfer `04 <reg|1> ff` reads
    a register. The start-up check FUN_00145e.. (0x145f1c-0x145f7a) reads 0x25/27/29/2B into
    four bytes b0..b3 and SWITCHES THE CAMERA OFF (routine copied to 0x60008000) when
    b0 & 0x18, or b1 bit 7, or b2 == 0 [OBS]. With every reply 0 the firmware powers down.
    We answer 1 for register 0x29 and 0 for the rest: the smallest reply that lets the boot
    go on. What the chip is, and what the bits mean, is not known [INF: power/clock chip]."""
    if port == 2 and len(sent) == 3 and sent[0] == 0x04:
        return POWER_CHIP.get(sent[1], 0)
    return 0


class I2c:
    """Five I2C bus controllers 0x7F058000 + bus*0x100 (pointer table at RAM 0x1C00000, then
    their interrupt numbers 282.. as 32-bit words at 0x1C00014) [OBS, same on the body's RAM].
    Driver 0x20240-0x20B60, state machine / interrupt routine 0x203B0. Registers [OBS]:
    +0 control (bit 5 interrupt on, bit 4 "byte done, waiting"), +4 status (write 0x10, then
    0xF0 = start; later writes end the transfer), +0xC data byte, +0x10 written 0 / 4.
    The interrupt routine tests ONE status bit: bit 3 set = failed (it then signals error flag
    2 to the worker task 15). The layout resembles the Samsung S3C I2C core [INF, weak];
    CORRECTED 2026-11-19: an earlier note said "bit 0 = no answer" — the firmware never reads
    bit 0 (self-check: a model that set bit 0 gave a byte-identical run).

    Model: every byte is "done" a little later (BYTE_COUNTS) and raises the bus interrupt; the
    firmware clears bit 4 to go on. EVERY CHIP ANSWERS (ack) and every byte read is 0. That is
    not true of the body: an absent chip would not answer, and real chips return real data.
    `log` keeps (bus, bytes written by the firmware) per transfer: the first byte is the chip
    address (bit 0 = read).

    Direction [OBS, bus 1 traced 2026-11-21]: the firmware writes the chip address (bit 0
    clear, also for a read) to +0xC, then +4 = 0xF0 (start, transmit) or 0xB0 (start, receive:
    bits 7-6 = 10); in receive it reads +0xC once per byte. `chips` (empty by default) hands
    the transfers of one chip to a stand-in: {(bus, address byte): obj} with
    obj.i2c_start(read), obj.i2c_write(byte) for each byte sent after the address, and
    obj.i2c_read() -> the byte for each read. Chips not in `chips` answer as above
    (touch.py is the first stand-in: the touch chip, bus 1, 0x90)."""
    BASE, END = 0x7F058000, 0x7F058500
    IRQ_TABLE = 0x01C00014
    BYTE_COUNTS = 2700                           # 0.1 ms on our clock

    def __init__(self, machine):
        self.m = machine
        self.con = [0] * 5
        self.stat = [0] * 5
        self.busy = [False] * 5
        self.pending = [False] * 5
        self.cur = [bytearray() for _ in range(5)]
        self.ack = True                          # False: no chip answers (for self-checks)
        self.read_value = 0                      # byte returned for every read
        self.last_data = [0] * 5
        self.log = []                            # approximate on a repeated start (byte order)
        self.count = collections.Counter()       # (bus, chip address byte) -> transfers
        self.chips = {}                          # (bus, address byte) -> stand-in, see above
        self.rx = [False] * 5                    # transfer on this bus is a receive
        self.target = [None] * 5                 # its stand-in, or None

    def _done(self, bus):
        if not self.busy[bus]:
            return
        self.pending[bus] = True
        if self.con[bus] & 0x20:
            irq = int.from_bytes(self.m.ram[self.IRQ_TABLE + 4 * bus:self.IRQ_TABLE + 4 * bus + 2],
                                 'little')
            self.m.gic.raise_irq(irq, 0)

    def _later(self, bus):
        self.m.timers.after(self.BYTE_COUNTS, functools.partial(self._done, bus))

    def _end(self, bus):
        if self.cur[bus]:
            data = bytes(self.cur[bus])
            self.count[(bus, data[0])] += 1
            if len(self.log) < 5000:
                self.log.append((bus, data))
        self.cur[bus] = bytearray()

    def read(self, addr, size):
        bus, off = (addr - self.BASE) >> 8, addr & 0xFF
        if off == 0:
            return (self.con[bus] & ~0x10) | (0x10 if self.pending[bus] else 0)
        if off == 4:
            return (self.stat[bus] & 0xD0) | (0x20 if self.busy[bus] else 0) | (0 if self.ack else 8)
        if off == 0xC:
            if self.target[bus] is not None and self.rx[bus] and self.busy[bus]:
                return self.target[bus].i2c_read() & 0xFF
            return self.read_value
        return None

    def write(self, addr, size, value):
        bus, off = (addr - self.BASE) >> 8, addr & 0xFF
        if off == 0:
            was = self.pending[bus]
            self.con[bus] = value
            if was and not value & 0x10:             # firmware took the byte: go on
                self.pending[bus] = False
                if self.busy[bus]:
                    self._later(bus)
        elif off == 4:
            self.stat[bus] = value
            if value & 0x20:                         # start (or repeated start)
                if self.busy[bus]:
                    self._end(bus)
                self.busy[bus] = True
                self.cur[bus] = bytearray([self.last_data[bus]])   # address is written before start
                self.rx[bus] = (value & 0xC0) == 0x80
                self.target[bus] = self.chips.get((bus, self.last_data[bus] & 0xFE))
                if self.target[bus] is not None:
                    self.target[bus].i2c_start(self.rx[bus])
                self._later(bus)
            else:                                    # stop
                self.busy[bus] = False
                self.target[bus] = None
                self._end(bus)
        elif off == 0xC:
            self.last_data[bus] = value & 0xFF
            if self.busy[bus]:
                self.cur[bus].append(value & 0xFF)
                if self.target[bus] is not None and not self.rx[bus]:
                    self.target[bus].i2c_write(value & 0xFF)


class SdHost:
    """Memory-card controllers at 0x7C310000 (and a second block at 0x7C300000). Driver
    0x144500-0x145E00, SD layer 0x15B000-0x15E000 (task 204).
    Register offsets are those of the TMIO / SDHI card controller times 4 [INF, strong: +0x70 and
    +0x78 are the two status words, +0x80 / +0x88 their masks, +0x90 clock, +0xA0 option,
    +0x380 soft reset]. The status words are "write 0 to clear": the driver writes e.g.
    0xFFFF7F80 to +0x78 and then polls bit 14 (command busy, FUN_00145202) until it is 0, and
    tests +0x70 bit 3 (card removed, FUN_00145218) [OBS]. A plain register that reads back
    the last write therefore looks busy for ever — that is what held task 204 (and with it
    the start-up) until 2026-11-19.

    Model: NO CARD. Status 1 reads 0 (no card detected, nothing pending); status 2 reads
    0x2000 (clock ready), never busy. Writes to the two status words only clear bits. A
    command written to +0x00 gets no answer: a little later status 2 bit 6 ("no response")
    is set and the controller's interrupt is raised (IRQ: 89, the handler at 0x2A647 is the
    one that reads this block [OBS]). Without that the firmware waits ~2 s per command and
    retries for ever [EMU]. Every other register reads back the last write."""
    RANGES = ((0x7C300000, 0x7C301000), (0x7C310000, 0x7C311000))
    INFO1, INFO2 = 0x70, 0x78
    IRQ = 89
    ANSWER_COUNTS = 2700

    def __init__(self, machine):
        self.m = machine
        self.info1 = 0x0000
        self.info2 = 0x2000
        self.commands = []                      # values written to the command register
        self.writes = collections.Counter()

    def _no_response(self):
        self.info2 |= 0x40
        self.m.gic.raise_irq(self.IRQ, 0)

    def read(self, addr, size):
        off = addr & 0xFFF
        if off == self.INFO1:
            return self.info1
        if off == self.INFO2:
            return self.info2
        if off in (self.INFO1 + 4, self.INFO2 + 4):
            return 0
        return None

    def write(self, addr, size, value):
        off = addr & 0xFFF
        self.writes[off] += 1
        if off == self.INFO1:
            self.info1 &= value
        elif off == self.INFO2:
            self.info2 = (self.info2 & value) | 0x2000
        elif off == 0 and addr >= 0x7C310000:
            if len(self.commands) < 500:
                self.commands.append(value)
            self.m.timers.after(self.ANSWER_COUNTS, self._no_response)


class Uarts:
    """Four serial ports 0x7F050000 + n*0x1000 (table at RAM 0x1C6FC34; interrupt numbers 0x55,
    0x56, 0x128, 0x129 follow it). Set-up FUN_00143336 writes +0x24 = 0x28, +0x28 = 0x20,
    +0x2C = 0x70, +0x30 control, then waits for +0x18 bit 3 = 0 and reads +0 until +0x18 bit 4
    = 1 [OBS]. That is the register layout of an ARM PL011 UART (+0x18 flags: bit 3 busy,
    bit 4 receive empty, bit 7 transmit empty) [INF]. Model: never busy, nothing to receive;
    bytes written to +0 are kept in `tx`. Other registers read back the last write."""
    BASE, END = 0x7F050000, 0x7F054000

    def __init__(self):
        self.tx = collections.defaultdict(bytearray)

    def read(self, addr, size):
        off = addr & 0xFFF
        if off == 0x18:
            return 0x90
        if off == 0:
            return 0
        return None

    def write(self, addr, size, value):
        if addr & 0xFFF == 0:
            self.tx[(addr - self.BASE) >> 12].append(value & 0xFF)


class Switches:
    """Block 0x7C160000: one word per on/off switch (offsets 0x74..0xAC seen). The firmware sets
    bit 0 and waits for bits 4 and 8 to come on, or clears bit 0 and waits for both to go off
    (FUN_0016.. 0x162870-0x162b90) [OBS]. Model: bits 4 and 8 follow bit 0 at once.
    [INF: power or clock switches for parts of the chip.]
    Words below 0x74 (table at program 0x445d64, e.g. +0x28) are "start and wait" units: the
    firmware sets bit 4 and polls until bit 16 is 1 (done), or bits 0 and 1 are both 1 (= failed)
    (0x162bc2-0x162be2, FUN_00162528) [OBS]. Model: bit 16 follows bit 4 at once, never fails."""
    BASE, END = 0x7C160000, 0x7C161000

    def __init__(self):
        self.r = {}

    def read(self, addr, size):
        v = self.r.get(addr & ~3, 0)
        if addr & 0xFFF < 0x74:
            return (v | 0x10000) if v & 0x10 else v
        return (v | 0x110) if v & 1 else (v & ~0x110)

    def write(self, addr, size, value):
        self.r[addr & ~3] = value


def tlb_fill(uc, vaddr, access, entry, core):
    """The virtual TLB's fill rule (see TLB_MODE); gx_hook_tlb in gx8core.c is the same in C.
    core: the Core that owns `uc`, or None for a bare engine (a test)."""
    if access != UC_MEM_FETCH and not WRONG_TLB:
        cpsr = uc.reg_read(UC_ARM_REG_CPSR)
        if cpsr & IT_BITS:
            uc.reg_write(UC_ARM_REG_CPSR, cpsr & ~IT_BITS)
    if (access != UC_MEM_FETCH and core is not None and vaddr >> 28 not in RAM_TOPS
            and vaddr & ~(PAGE - 1) not in core._pages):
        core._first_touch(vaddr)
    entry.paddr = vaddr
    entry.perms = UC_PROT_READ | (UC_PROT_EXEC if access == UC_MEM_FETCH else UC_PROT_WRITE)
    return True


class Core:
    """One CPU. Shares the machine's memory; has its own registers, hooks and sleep state."""

    def __init__(self, machine, n):
        self.m, self.n = machine, n
        self.uc = uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
        uc.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_A15)
        if machine.tlb_mode == 'virtual':           # see TLB_MODE; must follow the CPU model
            uc.ctl_set_tlb_mode(UC_TLB_VIRTUAL)
        # The loaders leave VFP/NEON on (see gx8boot.py).
        uc.reg_write(UC_ARM_REG_C1_C0_2, uc.reg_read(UC_ARM_REG_C1_C0_2) | (0xF << 20))
        uc.reg_write(UC_ARM_REG_FPEXC, 0x40000000)
        for view in RAM_VIEWS:
            uc.mem_map_ptr(view, RAM_SIZE, UC_PROT_ALL, machine.ram)
        uc.reg_write(UC_ARM_REG_CPSR, 0xD3)        # ARM, SVC, IRQ+FIQ masked (loader hand-over)
        uc.reg_write(UC_ARM_REG_PC, RESET)
        self.state = 'run'                          # run | sleep (wfi) | parked | dead
        self.why = None
        self.insns = 0                              # instructions asked for (upper bound)
        self.irqs_taken = 0
        self.last_blocks = collections.deque(maxlen=40)   # filled only while a block hook is on
        self.seen = set()
        self._watch = None                          # block hook handle while waiting for I=0
        self._stop_at = None
        self._pend = machine.gic.pending[n]         # this core's pending interrupts (same object)
        self._irq_at = self._ret_at = None          # where an unmask hook stopped the run
        self._pass = False                          # True while stepping over an exception return
        self._budget = None                         # native block budget (see native_stub)
        self._skip_write = None                     # see _on_unmapped (hw_mode 'mmio')
        stub = native_stub() if machine.irq_mode in ('sites', 'blocks') else None
        if stub or machine.irq_mode == 'blocks':
            self._budget = Budget(0, ctypes.cast(uclib.uc_emu_stop, ctypes.c_void_p).value)
        if machine._cc:                             # the C core works on the same budget
            machine._cc.core_setup(self, self._budget)
        if machine.tlb_mode == 'virtual':
            self._hook(UC_HOOK_TLB_FILL, self._on_tlb_fill, 1, 0)
        if machine.irq_mode == 'blocks':
            # the core's ONE block hook: the turn's budget and interrupt delivery (a list of
            # one entry is called directly by Unicorn, no list walk)
            self._hook(UC_HOOK_BLOCK, self._on_block, 1, 0)
        elif stub:
            handle = ctypes.c_size_t()
            err = uclib.uc_hook_add(uc._uch, ctypes.byref(handle), UC_HOOK_BLOCK,
                                    ctypes.c_void_p(stub), ctypes.c_void_p(ctypes.addressof(self._budget)),
                                    ctypes.c_uint64(1), ctypes.c_uint64(0))
            if err:
                raise RuntimeError('native block hook: unicorn error %d' % err)
        self._wfi = None
        self._mrc = None
        self._pages = set()
        self._dyn = set()                           # pages mapped on first touch (no device)
        # Device pages are mapped up front: a read with a side effect (interrupt acknowledge,
        # a FIFO) must reach the device exactly once, and the map-on-first-touch path below
        # was seen to deliver the first read twice.
        for lo, hi, _dev in machine.devices:
            self.add_device_pages(lo, hi)
        self._plain = []                            # private buffers, only with WRONG_PLAIN
        for lo, hi in PLAIN_SPANS:
            for page in range(lo, hi, PAGE):
                if page not in self._pages:
                    self._pages.add(page)
                    self._map_plain(page)
        # SPEED (2026-11-20): one pair of memory hooks per address span, not one pair per
        # device range and per touched page. Unicorn walks its whole hook list on EVERY memory
        # access, RAM included: with 300 pairs a RAM-heavy loop ran 13 times slower (measured).
        # The callbacks decide themselves whether the address is one the old hooks covered.
        # self._hook: the method named, or with the C core the C function that does the same
        # work, at the same place in the core's hook list (hooks of one address run in the
        # order they were added).
        # SPEED (2026-11-21): with hw_mode 'mmio' (the default) there are no memory hooks at
        # all: the register pages are callback regions (see HW_MODE and _map_hw).
        for lo, hi in (HW_SPANS if machine.hw_mode == 'hooks' else ()):
            self._hook(UC_HOOK_MEM_READ, self._on_hw_read, lo, hi)
            self._hook(UC_HOOK_MEM_WRITE, self._on_hw_write, lo, hi)
        if machine.tlb_mode != 'virtual':           # with the virtual TLB the fill rule does this job
            uc.hook_add(UC_HOOK_MEM_UNMAPPED, self._on_unmapped)
        uc.hook_add(UC_HOOK_INTR, self._on_intr)
        if machine.debug:
            uc.hook_add(UC_HOOK_BLOCK, self._on_block_debug)
        for addr in machine.wfi:
            self._hook(UC_HOOK_CODE, self._on_wfi, addr, addr)
        for addr in machine.log_sites:
            uc.hook_add(UC_HOOK_CODE, self._on_log, begin=addr, end=addr)
        self._hook(UC_HOOK_CODE, self._on_sched, SCHED_LOOP, SCHED_LOOP)
        if machine.nand and machine.nand_fast:
            uc.hook_add(UC_HOOK_CODE, self._on_nand_loop, begin=NAND_LOOP, end=NAND_LOOP)
        if machine.idle_fast:
            self._hook(UC_HOOK_CODE, self._on_idle_delay, IDLE_DELAY, IDLE_DELAY)
        if machine.irq_mode == 'sites':
            for addr in machine.unmask[0]:
                self._hook(UC_HOOK_CODE, self._on_open, addr, addr)
            for addr in machine.unmask[1]:
                self._hook(UC_HOOK_CODE, self._on_return, addr, addr)
        self._mrc_fix = []                           # keeps the native hooks' data alive
        for addr, thumb, reg in (machine.mpidr if n else ()):    # core 0 already reads 0
            if stub:
                from unicorn.arm_const import UC_ARM_REG_CP_REG
                mpidr = uc.reg_read(UC_ARM_REG_CP_REG, (15, 0, 0, 0, 0, 0, 5))
                fix = MrcFix(0, UC_ARM_REG_R0 + reg, (mpidr & ~0xFF) | n, 0,
                             ctypes.cast(uclib.uc_reg_write, ctypes.c_void_p).value)
                self._mrc_fix.append(fix)
                for code, at in ((stub + 0x40, addr), (stub + 0x80, addr + 4)):
                    handle = ctypes.c_size_t()
                    err = uclib.uc_hook_add(uc._uch, ctypes.byref(handle), UC_HOOK_CODE, ctypes.c_void_p(code),
                                            ctypes.c_void_p(ctypes.addressof(fix)),
                                            ctypes.c_uint64(at), ctypes.c_uint64(at))
                    if err:
                        raise RuntimeError('native MPIDR hook: unicorn error %d' % err)
                continue
            uc.hook_add(UC_HOOK_CODE, self._mk_mrc(addr, thumb, reg), begin=addr, end=addr)
            uc.hook_add(UC_HOOK_CODE, self._after_mrc, begin=addr + 4, end=addr + 4)

    def _hook(self, htype, fn, begin, end):
        cc = self.m._cc
        if cc and fn.__name__ in cc.HOOKS:
            cc.hook_add(self, htype, fn.__name__, begin, end)
        else:
            self.uc.hook_add(htype, fn, begin=begin, end=end)

    def add_device_pages(self, lo, hi):
        """Map the pages of a device range. The device must be in machine.devices; the memory
        hooks are global (see __init__), so nothing else is needed."""
        for page in range(lo & ~(PAGE - 1), hi, PAGE):
            if page not in self._pages:
                self._pages.add(page)
                self._map_hw(page)

    def _map_hw(self, page):
        """Put one register page into this core's address space (see HW_MODE). The page's
        buffer (machine.hw_page) holds the registers' values in both modes."""
        m = self.m
        buf = m.hw_page(page)
        if m._cc:
            m._cc.page_mapped(self, page)
        if m.hw_mode == 'hooks':
            self.uc.mem_map_ptr(page, PAGE, UC_PROT_ALL, buf)
        elif m._cc:
            m._cc.mmio_map(self, page, buf)         # gx_mmio_read / gx_mmio_write in gx8core.c
        else:
            self.uc.mmio_map(page, PAGE, self._mmio_read, page, self._mmio_write, page)

    def _map_plain(self, page):
        """One page of PLAIN_SPANS: ordinary memory (read and write, no callback, no hook
        does anything for it: it is in no device range and not in self._dyn)."""
        buf = self.m.hw_page(page)
        if WRONG_PLAIN:
            buf = ctypes.create_string_buffer(PAGE)
            self._plain.append(buf)
        if self.m._cc:
            self.m._cc.page_mapped(self, page)
        self.uc.mem_map_ptr(page, PAGE, UC_PROT_READ | UC_PROT_WRITE, buf)

    def _mmio_read(self, uc, off, size, page):
        """hw_mode 'mmio': what the read hook did, then the value from the page buffer (with
        the hook, Unicorn read the same buffer itself right after the hook)."""
        self._on_hw_read(uc, 0, page + off, size, 0, None)
        return int.from_bytes(self.m.hw_page(page)[off:off + size], 'little')

    def _mmio_write(self, uc, off, size, value, page):
        """hw_mode 'mmio': what the write hook did, then the store into the page buffer."""
        addr = page + off
        if self._skip_write == addr:
            self._skip_write = None                 # _on_unmapped has done this one
        else:
            self._on_hw_write(uc, 0, addr, size, value, None)
        if WRONG_MMIO:
            return
        self.m.hw_page(page)[off:off + size] = (value & ((1 << (8 * size)) - 1)).to_bytes(size, 'little')

    # ---- registers ----
    def pc(self):
        return self.uc.reg_read(UC_ARM_REG_PC)

    def cpsr(self):
        return self.uc.reg_read(UC_ARM_REG_CPSR)

    # ---- core number ----
    def _mk_mrc(self, addr, thumb, reg):
        def hook(uc, a, size, _):
            if bool(uc.reg_read(UC_ARM_REG_CPSR) & CPSR_T) == thumb:
                self._mrc = (addr + 4, reg)
        return hook

    def _after_mrc(self, uc, addr, size, _):
        if self._mrc and self._mrc[0] == addr:
            r = UC_ARM_REG_R0 + self._mrc[1]
            uc.reg_write(r, (uc.reg_read(r) & ~0xFF) | self.n)
        self._mrc = None

    # ---- memory ----
    def _on_tlb_fill(self, uc, vaddr, access, entry, _):
        return tlb_fill(uc, vaddr, access, entry, self)

    def _first_touch(self, vaddr):
        """tlb_mode 'virtual': the fill rule met a load or store to a page outside RAM that
        this core has not mapped: a register page nobody knew. It is mapped now; the access
        itself then goes the normal way (callback region or memory hook). What _on_unmapped
        does with the normal TLB. (A FETCH from such a page is not for us: Unicorn asks for
        the page of the address every run is told to end at, 0xFFFFFFFC, at each start, and
        reports a real jump into nowhere itself, as "emulator error ... FETCH_UNMAPPED".)"""
        page = vaddr & ~(PAGE - 1)
        self._pages.add(page)
        self._dyn.add(page)
        self._map_hw(page)

    def _on_unmapped(self, uc, access, addr, size, value, _):
        if access == UC_MEM_FETCH_UNMAPPED:
            self._die('jumped to unmapped address %#x' % addr)
            return False
        page = addr & ~(PAGE - 1)
        if page not in self._pages:
            self._pages.add(page)
            self._dyn.add(page)
            self._map_hw(page)
        # first access to a new page: handled here (a write came through _on_hw_write before
        # the page was known and was ignored there; a read is delivered again by the hook
        # after this returns, as it always was: the "first read twice" noted in __init__)
        # hw_mode 'mmio': Unicorn now hands this same access to the new region's callback
        # [measured: once]. For a read that is the "again" of above. A write must count
        # once, so the callback is told to let this one pass (it still stores the value).
        if access == UC_MEM_WRITE_UNMAPPED:
            self._on_hw_write(uc, access, addr, size, value, None)
            if self.m.hw_mode == 'mmio':
                if self.m._cc:
                    self.m._cc.skip_write(self, addr)       # read by gx_mmio_write
                else:
                    self._skip_write = addr                 # read by _mmio_write
        else:
            self._on_hw_read(uc, access, addr, size, value, None)
        return True

    def _on_hw_read(self, uc, access, addr, size, value, _):
        m = self.m
        if addr == NAND_DATA and m.nand:            # hot path: counted, not logged per access
            struct.pack_into('<H', m.hw_page(0x60001000), 0x1C, m.nand.ctl.read(0x1C))
            m.nand_words += 1
            return
        dev = m.device(addr)
        page = addr & ~(PAGE - 1)
        if dev is None and page not in self._dyn:
            return                  # a device page outside the device's range: plain memory
        v = dev.read(addr, size) if dev else None
        if v is None:
            v = m.pins.get(addr, MMIO_READS.get(addr))
        # SPEED: the register pages are our own buffers (mapped into every core), so the value
        # goes straight into the buffer; uc.mem_read / mem_write cost microseconds each.
        buf, off = m.hw_page(page), addr - page
        if v is None:              # plain register: reads give back what was last written
            v = int.from_bytes(buf[off:off + size], 'little')
        elif callable(v):
            v = v(m, addr, size)
        buf[off:off + size] = (v & ((1 << (8 * size)) - 1)).to_bytes(size, 'little')
        m.note(self, addr, 'R', v)

    def _on_hw_write(self, uc, access, addr, size, value, _):
        m = self.m
        value &= (1 << (8 * size)) - 1
        dev = m.device(addr)
        if dev:
            dev.write(addr, size, value)
        elif addr & ~(PAGE - 1) not in self._dyn:
            return                  # not (yet) a page of ours: see _on_unmapped
        m.note(self, addr, 'W', value)

    # ---- running ----
    def _die(self, why):
        self.state, self.why = 'dead', why
        self.uc.emu_stop()

    def _on_intr(self, uc, intno, _):
        self._die('CPU exception %d at pc=%#x' % (intno, self.pc()))

    def _sched_idle(self):
        t = self.m.u32(SCHED_NEXT + 4 * self.n)
        return t == 0 or (t < RAM_SIZE - 0x100 and not self.m.u32(t + 0x98) & 0x8000)

    def _on_sched(self, uc, addr, size, _):
        """The scheduler's wait loop has no side effects. Instead of spinning through it, the
        core rests until its "next thread" word changes or an interrupt is pending."""
        if self._sched_idle() and not self.m.gic.deliverable(self.n):
            self.state, self.why = 'spin', 'scheduler: no thread ready'
            uc.emu_stop()

    def _on_log(self, uc, addr, size, _):
        """A blanked-out debug print: keep the message the firmware would have printed."""
        m = self.m
        p = uc.reg_read(UC_ARM_REG_R0 + 1)
        if not (0x20000 <= p < RAM_SIZE - 256):
            return
        raw = bytes(m.ram[p:p + 200]).split(b'\0')[0]
        if len(raw) < 4 or raw[-1] != 10 or any(c < 9 or c > 126 for c in raw):
            return
        text = raw.decode('latin1').rstrip()
        args = [uc.reg_read(UC_ARM_REG_R0 + 2), uc.reg_read(UC_ARM_REG_R0 + 3)]
        sp = uc.reg_read(UC_ARM_REG_SP)
        args += [int.from_bytes(uc.mem_read(sp + 4 * i, 4), 'little') for i in range(4)]
        n = text.count('%') - 2 * text.count('%%')
        try:                                       # fill in the numbers when the format is simple
            text = re.sub(r'%[0-9l]*[dux]', lambda mo, it=iter(args): (
                '%d' if mo.group()[-1] != 'x' else '%#x') % next(it), text) if n else text
        except (StopIteration, TypeError, ValueError):
            pass
        t = m.u32(SCHED_NEXT - 0x10 + 4 * self.n)          # current thread of this core
        name = ''
        if 0x1C00000 <= t < 0x1C20000:
            np = m.u32(t + 0x28)
            name = bytes(m.ram[np:np + 10]).split(b'\0')[0].decode('latin1')[-3:]
        m.fwlog.append((m.turn, m.timers.clock, self.n, name, addr, text))
        if m.echo_log:
            print('[%6d c%d t%s %#x] %s' % (m.turn, self.n, name, addr, text), flush=True)

    def _on_wfi(self, uc, addr, size, _):
        if uc.reg_read(UC_ARM_REG_CPSR) & CPSR_T:
            self._wfi = addr

    def _on_nand_loop(self, uc, addr, size, _):
        """SPEED shortcut (Machine(nand_fast=True), the default): at the head of the driver's
        FIFO read loop, hand over all but the last four halfwords in one go - the same values
        to the same RAM the loop would have written - and leave the last round to the
        firmware's own code, so its registers and flags end as they always did. What changes:
        fewer instructions are run, so the time a page read takes in turns."""
        r0 = uc.reg_read(UC_ARM_REG_R0)
        n = (uc.reg_read(UC_ARM_REG_R0 + 6) - r0) // 2 - 4
        if n <= 0 or n & 3 or r0 >> 28 not in (0, 1, 8, 9) or uc.reg_read(UC_ARM_REG_R0 + 1) != 0x60001000:
            return
        m = self.m
        ctl = m.nand.ctl
        if sum(260 - e[1] for e in ctl.fifo) < n + 4:
            return                                  # would run dry: let the slow path show it
        out, left = [], n
        while left:
            e = ctl.fifo[0]
            take = min(left, 260 - e[1])
            out += e[0][e[1]:e[1] + take]
            e[1] += take
            left -= take
            if e[1] == 260:
                ctl.last_err = e[2]
                ctl.fifo.pop(0)
        dst = r0 & (RAM_SIZE - 1)
        struct.pack_into('<%dH' % n, m.ram, dst, *out)
        struct.pack_into('<H', m.hw_page(0x60001000), 0x1C, out[-1])
        m.nand_words += n
        uc.reg_write(UC_ARM_REG_R0, r0 + 2 * n)

    def _on_idle_delay(self, uc, addr, size, _):
        """SPEED shortcut (Machine(idle_fast=True), the default): the idle loop's delay
        (see IDLE_DELAY) is cut to its last round. Nothing but the number of instructions
        run changes; the firmware's own code still ends the loop and reaches `wfi`."""
        r4 = uc.reg_read(UC_ARM_REG_R0 + 4)
        if 1 < r4 < 0x10000 and uc.reg_read(UC_ARM_REG_R0) < r4 - 1:
            uc.reg_write(UC_ARM_REG_R0, r4 - 1)

    def _on_open(self, uc, addr, size, _):
        """Just behind an instruction that may have opened interrupts: if one is waiting and
        the I bit is clear, stop here; turn() takes it, exactly where the CPU would. The test
        is right at any address, so a pattern that was not really such an instruction does no
        harm."""
        if self._pend and self.m.gic.deliverable(self.n) and not uc.reg_read(UC_ARM_REG_CPSR) & CPSR_I:
            self._irq_at = addr
            uc.emu_stop()

    def _on_return(self, uc, addr, size, _):
        """At an exception return while an interrupt is waiting: stop, so that turn() can run
        this one instruction alone and look at the I bit it restored."""
        if self._pend and not self._pass and self.m.gic.deliverable(self.n):
            self._ret_at = addr
            uc.emu_stop()

    def _on_block(self, uc, addr, size, _):
        """irq_mode='blocks': the core's one block hook, called before every block.
        First the turn's budget, counted exactly as the native stub counts it (stop before
        this block when it is used up, else take the block's bytes off). Then interrupt
        delivery: if an interrupt is deliverable and the I bit is clear, stop before this
        block; turn() takes the interrupt here. Every instruction that can clear the I bit
        (cpsie, msr, an exception return) ends its block, so the first block start with the
        bit clear IS the instruction behind it - where the CPU takes the interrupt.
        Unlike the 'sites' way this also catches an interrupt that becomes deliverable while
        interrupts are already open (a software interrupt to the core itself, a device
        answering inside a register write, an enable bit set): it is taken at the next block
        start, not at the next listed place or the next turn."""
        b = self._budget
        if b.left <= 0:
            uc.emu_stop()
            return
        if self._pend and self.m.gic.deliverable(self.n) and not uc.reg_read(UC_ARM_REG_CPSR) & CPSR_I:
            self._irq_at = addr
            uc.emu_stop()
            return
        b.left -= size

    def _on_block_debug(self, uc, addr, size, _):
        self.last_blocks.append(addr)
        if addr not in self.seen:
            self.seen.add(addr)
            if self.m.trace:
                print('  core %d new block %#010x' % (self.n, addr))

    def _on_block_watch(self, uc, addr, size, _):
        """On only while an interrupt is pending but masked: stop at the first block that
        starts with interrupts open (the CPU takes it there too)."""
        if not uc.reg_read(UC_ARM_REG_CPSR) & CPSR_I:
            self._stop_at = addr
            uc.emu_stop()

    def _set_watch(self, on):
        if on == (self._watch is not None):
            return
        if on:
            self._watch = self.uc.hook_add(UC_HOOK_BLOCK, self._on_block_watch)
        else:
            self.uc.hook_del(self._watch)
            self._watch = None
        self.uc.ctl_flush_tb()          # translated code keeps the hooks it was built with

    def _cpsie_here(self, cpsr):
        """If the instruction at pc is `cpsie` with the i flag (in the current mode): the CPSR
        it leaves behind and the address behind it; else None."""
        pc = self.pc()
        a = pc & (RAM_SIZE - 1)
        if pc >> 28 not in (0, 1, 8, 9):
            return None
        if cpsr & CPSR_T:
            h = int.from_bytes(self.m.ram[a:a + 2], 'little')
            if h & 0xFFFA == 0xB662:
                return cpsr & ~((h & 7) << 6), pc + 2
        else:
            w = int.from_bytes(self.m.ram[a:a + 4], 'little')
            if w & 0xFFFFFE3F == 0xF1080000 and w & 0x80:
                return cpsr & ~(w & 0x1C0), pc + 4
        return None

    def take_irq(self, old=None, pc=None):
        """Enter IRQ mode the way the CPU does. Call only between instructions, I bit clear.
        old / pc: the CPSR and the address of the next instruction, when they are not the
        core's current ones (see _turn_sites: a `cpsie` done by hand)."""
        uc = self.uc
        if old is None:
            old, pc = self.cpsr(), self.pc()
        uc.reg_write(UC_ARM_REG_CPSR, (old & ~CPSR_ENTRY_CLEAR) | 0x12 | CPSR_I)
        uc.reg_write(UC_ARM_REG_SPSR, old)
        uc.reg_write(UC_ARM_REG_LR, pc + 4)       # handler returns to lr-4
        uc.reg_write(UC_ARM_REG_PC, IRQ_VECTOR)
        self.irqs_taken += 1

    def _go(self, count):
        """Run up to `count` instructions. False when the core stopped being runnable."""
        uc = self.uc
        self._wfi = self._stop_at = None
        pc0 = self.pc()
        thumb = self.cpsr() & CPSR_T
        b = self._budget
        try:
            if b is None:
                uc.emu_start(pc0 | (1 if thumb else 0), 0xFFFFFFFC, count=count)
            else:                       # count 1 = one block; else a budget in code bytes
                b.left = start = 1 if count == 1 else count * BYTES_PER_INSN
                uc.emu_start(pc0 | (1 if thumb else 0), 0xFFFFFFFC)
        except UcError as e:
            if self.state == 'run':
                self.state, self.why = 'dead', 'emulator error: %s at pc=%#x' % (e, self.pc())
            return False
        self.insns += count if b is None else (start - b.left) // BYTES_PER_INSN
        if self.state != 'run':
            return False
        pc = self.pc()
        if self._stop_at is not None and pc != self._stop_at:
            # our stop must land before the block runs, or an interrupt would cut a block
            self.state, self.why = 'dead', 'emulator stop landed at %#x, not at block %#x' % (
                pc, self._stop_at)
            return False
        if self._wfi is not None and pc == self._wfi + 2:
            self.state, self.why = 'sleep', 'wfi at %#x' % self._wfi
            return False
        if pc == pc0 and count > 1 and bytes(uc.mem_read(pc, 4))[:2 if thumb else 4] == (
                b'\xfe\xe7' if thumb else b'\xfe\xff\xff\xea'):
            self.state, self.why = 'parked', 'endless loop (b .) at %#x' % pc
            return False
        return True

    def turn(self, quantum):
        """Run up to `quantum` instructions. Returns True if the core did any work."""
        gic, n = self.m.gic, self.n
        if self.state == 'sleep' and gic.wakes(n):
            self.state = 'run'
        elif self.state == 'spin' and (gic.deliverable(n) or not self._sched_idle()):
            self.state = 'run'
        elif self.state == 'parked' and PARK_WAKES and gic.deliverable(n) and not self.cpsr() & 0x80:
            self.state = 'run'                      # see PARK_WAKES
        if self.state != 'run':
            return False
        self.m.cur = self
        left = quantum
        if self.m.irq_mode in ('sites', 'blocks'):
            return self._turn_sites(left)
        return self._turn_steps(left)

    def _turn_sites(self, left):
        """Interrupt delivery by hooks at the places where the firmware opens interrupts
        (unmask_sites). A waiting interrupt is taken at the turn's start if the I bit is
        clear, else at the first such place where it is - the instruction where the CPU would
        take it. No single steps (except one over an exception return), no block hook, no
        flush of the translated code. If the firmware opened interrupts at a place the pattern
        scan does not know, the interrupt is taken late (at the next known place or the next
        turn; never, if that place is the idle loop's) and the event is kept in
        machine.missed_unmask - test_irq_sites.py wants that list empty.
        irq_mode='blocks' runs the same loop: there the stop comes from the block hook
        (_on_block sets _irq_at), no place can be missing from a list, and the single step
        over an exception return never happens (_ret_at stays None). missed_unmask is kept
        as a tripwire and must stay empty."""
        gic, n, m = self.m.gic, self.n, self.m
        guard = 0
        while left > 0:
            blocked = False
            if self._pend and gic.deliverable(n):
                cpsr = self.cpsr()
                if not cpsr & CPSR_I:
                    self.take_irq()
                else:
                    # SPEED: a core woken from `wfi` stands at the idle loop's `cpsie i`. Do
                    # that one instruction by hand and take the interrupt right behind it,
                    # where the CPU takes it too - instead of starting the engine for one
                    # instruction (half of all engine starts on an idle screen).
                    done = self._cpsie_here(cpsr)
                    if done:
                        self.take_irq(*done)
                    else:
                        blocked = True
            self._irq_at = self._ret_at = None
            if not self._go(left):
                if blocked and self.state == 'sleep' and len(m.missed_unmask) < 200:
                    # went back to sleep with an interrupt waiting: the idle loop opened
                    # interrupts (wfi, then cpsie) at a place we do not watch
                    m.missed_unmask.append((m.turn, n, self.pc()))
                break
            if self._ret_at is not None:
                if self.pc() != self._ret_at:
                    self.state, self.why = 'dead', 'stop at return %#x landed at %#x' % (
                        self._ret_at, self.pc())
                    break
                left = left - 1 if self._budget is None else self._budget.left // BYTES_PER_INSN
                self._pass = True
                ok = self._go(1)
                self._pass = False
                if not ok:
                    break
                continue
            if self._irq_at is not None:
                if self.pc() != self._irq_at:
                    self.state, self.why = 'dead', 'stop at %#x landed at %#x' % (
                        self._irq_at, self.pc())
                    break
                guard += 1
                if guard > 4096:
                    self.state, self.why = 'dead', 'interrupt storm in one turn at %#x' % self.pc()
                    break
                left = left - 1 if self._budget is None else self._budget.left // BYTES_PER_INSN
                continue
            if blocked and self._pend and gic.deliverable(n) and not self.cpsr() & CPSR_I:
                if len(m.missed_unmask) < 200:           # opened somewhere we do not watch
                    m.missed_unmask.append((m.turn, n, self.pc()))
            break                                        # quantum used up
        return True

    def _turn_steps(self, left):
        """The delivery code as it was until 2026-11-20 (Machine(irq_mode='steps')): single
        steps, then a block hook, with a flush of all translated code each time. Exact, and
        about fifty times slower once the shooting screen is up. Kept to compare against."""
        gic, n = self.m.gic, self.n
        while left > 0:
            if not gic.deliverable(n):
                self._set_watch(False)
                self._go(left)
                break
            if not self.cpsr() & CPSR_I:
                self._set_watch(False)
                self.take_irq()
                continue
            # pending but masked: find the exact point where the firmware opens interrupts
            if self._watch is None:
                steps = 0
                while steps < STEP_LIMIT and self.cpsr() & CPSR_I and self._go(1):
                    steps += 1
                left -= steps
                if self.state != 'run':
                    break
                if not self.cpsr() & CPSR_I:
                    continue
                self._set_watch(True)
            if not self._go(left):
                break
            if self._stop_at is None:           # quantum used up, still masked
                break
            left -= 1                           # stopped at an open block: loop takes the irq
        return True


class CCore(Core):
    """One CPU of a Machine(core='c'). Its hooks for wfi, the scheduler loop, the idle delay
    and the interrupt-open places, its turn and its flags are in gx8core.c (ported line by
    line from Core, which stays the reference); this class only shows them under the names
    the rest of the code uses. The rare or optional hooks (_on_unmapped, _on_intr, _on_log,
    _on_nand_loop, _on_block_debug, and whatever other modules add) are Python as before."""
    WHY = {1: lambda a, b: 'scheduler: no thread ready',
           2: lambda a, b: 'wfi at %#x' % a,
           3: lambda a, b: 'endless loop (b .) at %#x' % a,
           4: lambda a, b: 'emulator error: %s at pc=%#x' % (UcError(a), b),
           5: lambda a, b: 'stop at return %#x landed at %#x' % (a, b),
           6: lambda a, b: 'stop at %#x landed at %#x' % (a, b),
           7: lambda a, b: 'interrupt storm in one turn at %#x' % a}

    def __init__(self, machine, n):
        self._cs = machine._cc.state.core[n]        # this core's part of the C state block
        self._why_text = None
        super().__init__(machine, n)
        self._turn_c, self._mp = machine._cc.lib.gx_turn, machine._cc.mp

    @property
    def state(self):
        return gx8ccore.STATES[self._cs.state]

    @state.setter
    def state(self, name):
        self._cs.state = gx8ccore.STATES.index(name)

    @property
    def why(self):
        s = self._cs
        if s.why == gx8ccore.WHY_PYTHON:
            return self._why_text
        return self.WHY[s.why](s.why_a, s.why_b) if s.why else None

    @why.setter
    def why(self, text):                            # set by Python code (Core._die, tools)
        if text is not None and text == self.why:
            return                                  # a saved state putting back what C made
        self._why_text = text
        self._cs.why = 0 if text is None else gx8ccore.WHY_PYTHON

    @property
    def insns(self):
        return self._cs.insns

    @insns.setter
    def insns(self, v):
        self._cs.insns = v

    @property
    def irqs_taken(self):
        return self._cs.irqs_taken

    @irqs_taken.setter
    def irqs_taken(self, v):
        self._cs.irqs_taken = v

    def turn(self, quantum):
        """Core.turn, done by gx_turn. The engine is started from C, so an exception raised
        in a Python hook is not raised again by Unicorn's binding: we do it (gx8ccore.py)."""
        m, uc = self.m, self.uc
        before, m.cur = m.cur, self
        uc._hook_exception = None
        worked = self._turn_c(self._mp, self.n, quantum, m.turn)
        if uc._hook_exception is not None:
            exc, uc._hook_exception = uc._hook_exception, None
            raise exc
        if not worked:
            m.cur = before                          # Core.turn names only a core that ran
            return False
        if self._cs.state == 4 or m._cc.state.limit:
            m._cc.check()
        return True

    def _go(self, count):
        raise RuntimeError("with the C core a turn is run by gx8core.c; use Machine(core='py') to patch Core._go")

    _turn_sites = _turn_steps = _go


class PinDict(dict):
    """machine.pins of a Machine(core='c'). The C side skips Python for a register that is
    in no device range and is no key of this dict, so it must hear of every new key
    (exp_vd.py and sdcard.py add some after the machine is built). Values may change freely."""
    on_keys = None

    def _keys_changed(name):                         # noqa: N805
        def method(self, *a, **k):
            n = len(self)
            r = getattr(dict, name)(self, *a, **k)
            if self.on_keys and (len(self) != n or name in ('update', '__ior__', 'clear')):
                self.on_keys()
            return r
        method.__name__ = name
        return method

    for _n in ('__setitem__', '__delitem__', 'setdefault', 'pop', 'popitem', 'update', '__ior__', 'clear'):
        locals()[_n] = _keys_changed(_n)
    del _n, _keys_changed


class DeviceList(list):
    """The machine's (first address, end, device) list. Looking a device up for every
    hardware access by walking the list cost time, so Machine.device() remembers its answers
    in `cache`; every change of the list forgets them. on_change, when set, is called after
    every change (the C core keeps its own copy of the ranges)."""
    on_change = None

    def __init__(self, *a):
        super().__init__(*a)
        self.cache = {}

    def _changed(name):                              # noqa: N805
        def method(self, *a, **k):
            self.cache.clear()
            r = getattr(list, name)(self, *a, **k)
            if self.on_change:
                self.on_change()
            return r
        method.__name__ = name
        return method

    for _n in ('append', 'extend', 'insert', 'remove', 'pop', 'clear', '__setitem__', '__delitem__',
               '__iadd__', 'sort', 'reverse'):
        locals()[_n] = _changed(_n)
    del _n, _changed


class Machine:
    def __init__(self, nand=DEFAULT_NAND, ncores=NCORES, trace=False, debug=False, pins=None,
                 log=False, dials=None, irq_mode=None, nand_fast=True, idle_fast=True, core=None,
                 hw_in_python=False, hw=None, tlb=None):
        """dials: the twelve readings of the second converter (default DIAL_ADC = the body idle
        on P); dials=False leaves that converter unanswered, as before 2026-11-19 (the
        firmware then takes the mode dial to be on Creative Video).
        core: 'py' = the classes of this file (the reference); 'c' = the same machine with
        the interrupt controller, the timers, the per-core hooks and the turn in gx8core.c
        (faster; test_ccore.py wants the two identical). None = gx8smp.CORE; if that says 'c' and the
        library cannot be built or loaded here, the Python core is used and one line says
        so. Asking for 'c' outright is an error then. irq_mode='steps' always runs on the
        Python core (it is the exact reference for where interrupts are taken, and tests
        patch Core._go there). self.core_kind tells which one a machine got.
        hw_in_python (C core only): every register access goes through Python, so that
        machine.mmio counts them all, as with the Python core. Without it the C core
        answers the interrupt controller and the timers itself and skips plain registers
        (in no device range, no pin): those accesses are not in machine.mmio.
        hw: 'mmio' or 'hooks', how register accesses are caught (None = gx8smp.HW_MODE,
        which see). self.hw_mode tells which one a machine got.
        tlb: 'virtual' or 'cpu', which of Unicorn's TLBs the cores use (None = gx8smp.TLB_MODE,
        which see). self.tlb_mode tells which one a machine got."""
        self.hw_mode = hw or HW_MODE
        if self.hw_mode not in ('mmio', 'hooks'):
            raise ValueError('hw %r' % (self.hw_mode,))
        # 'virtual' or 'cpu': see TLB_MODE. Single steps (irq_mode 'steps') stay on 'cpu'.
        self.tlb_mode = tlb or ('cpu' if (irq_mode or IRQ_MODE) == 'steps' else TLB_MODE)
        if self.tlb_mode not in ('virtual', 'cpu'):
            raise ValueError('tlb %r' % (self.tlb_mode,))
        self.trace = trace
        self.debug = debug or trace      # block hook on every core: slow, fills last_blocks
        self.ncores = ncores
        self.ram = ctypes.create_string_buffer(RAM_SIZE)
        self._hw = {}
        prog, base = IMAGE[0]
        data = open(os.path.join(DEC, prog), 'rb').read()
        ctypes.memmove(ctypes.addressof(self.ram) + base, data, len(data))
        self.irq_mode = irq_mode or IRQ_MODE        # 'blocks', 'sites' or 'steps': see IRQ_MODE
        if self.irq_mode not in ('blocks', 'sites', 'steps'):
            raise ValueError('irq_mode %r' % (self.irq_mode,))
        self.core_kind, self._cc = self._pick_core(core, hw_in_python)
        self.power_chip = PowerChip()
        self.serial = SerialPorts(reply=self.power_chip.reply)
        self.gic = gx8ccore.CGic(self, self._cc) if self._cc else Gic(self)
        self.pins = dict(PINS if pins is None else pins)
        self.timers = gx8ccore.CTimers(self, self._cc) if self._cc else Timers(self)
        self.uarts = Uarts()
        self.i2c = I2c(self)
        self.devices = DeviceList([(SerialPorts.BASE, SerialPorts.END, self.serial),
                        (PowerChip.BASE, PowerChip.END, self.power_chip),
                        (Gic.BASE, Gic.END, self.gic),
                        (Timers.BASE, Timers.END, self.timers),
                        (Switches.BASE, Switches.END, Switches()),
                        (Uarts.BASE, Uarts.END, self.uarts),
                        (I2c.BASE, I2c.END, self.i2c)])
        self.dial_adc = None
        if dials is not False:
            self.dial_adc = DialAdc(dials)
            self.devices.append((DialAdc.BASE, DialAdc.END, self.dial_adc))
        self.sd = SdHost(self)
        self.devices += [(lo, hi, self.sd) for lo, hi in SdHost.RANGES]
        self.nand = None
        if nand:
            self.nand = NandChip(nand)
            self.devices.append((NandChip.BASE, NandChip.END, self.nand))
        self.mmio = collections.OrderedDict()
        self.mpidr = mpidr_sites()
        self.nand_fast = nand_fast                  # see Core._on_nand_loop
        # see Core._on_idle_delay; only when the code there is the code we know
        self.idle_fast = idle_fast and data[IDLE_CODE[0] - base:IDLE_CODE[0] - base + len(IDLE_CODE[1])] == IDLE_CODE[1]
        self.unmask = unmask_sites() if self.irq_mode == 'sites' else ((), ())
        self._missed_unmask = []                    # (turn, core, pc): see Core._turn_sites
        self.wfi = wfi_sites()
        self.log_sites = log_sites() if log else []
        self.fwlog = []                  # (turn, clock, core, task, address, text)
        self.echo_log = False
        self.turn = 0
        self.nand_words = 0
        self.idle_skips = 0
        self.cur = None
        self.stop_reason = None
        if self._cc:
            # the C side decides which register accesses Python must see, from the device
            # ranges and the pin addresses: it is told again whenever one of them changes
            self.devices.on_change = self._sync_c
            self._wrap_pins()
        self.cores = [(CCore if self._cc else Core)(self, n) for n in range(ncores)]

    _warned = []                                     # the fallback line is printed once

    def _pick_core(self, core, hw_in_python):
        """('py', None) or ('c', the machine's gx8ccore.Ccore). See __init__."""
        want = core or CORE
        if want not in ('py', 'c'):
            raise ValueError("core must be 'py' or 'c', not %r" % (want,))
        if want == 'py' or self.irq_mode == 'steps':
            return 'py', None
        try:
            if native_stub() is None:
                raise gx8ccore.CcoreError('no native block budget on this system')
            return 'c', gx8ccore.Ccore(self, uclib, dict(
                reg_cpsr=UC_ARM_REG_CPSR, reg_spsr=UC_ARM_REG_SPSR, reg_lr=UC_ARM_REG_LR,
                reg_pc=UC_ARM_REG_PC, reg_r0=UC_ARM_REG_R0, irq_vector=IRQ_VECTOR,
                sched_next=SCHED_NEXT, ram_size=RAM_SIZE, bytes_per_insn=BYTES_PER_INSN),
                hw_in_python=hw_in_python)
        except gx8ccore.CcoreError as e:
            if core == 'c':
                raise
            if not Machine._warned:
                Machine._warned.append(1)
                print('gx8smp: the C core cannot be used here (%s): running on the Python core, slower' % e,
                      flush=True)
            return 'py', None

    def _sync_c(self):
        self._mmio_reads_n = len(MMIO_READS)
        self._cc.sync(MMIO_READS)

    def _wrap_pins(self):
        if type(self.pins) is not PinDict:
            self.pins = PinDict(self.pins)
        self.pins.on_keys = self._sync_c
        self._sync_c()

    @property
    def missed_unmask(self):
        """(turn, core, pc) of interrupts opened at a place we do not watch: see
        Core._turn_sites. With the C core the list is read from its state block."""
        return self._cc.missed() if self._cc else self._missed_unmask

    def hw_page(self, page):
        if page not in self._hw:
            self._hw[page] = ctypes.create_string_buffer(PAGE)
            if self._cc:
                self._cc.set_page(page, self._hw[page])
        return self._hw[page]

    def device(self, addr):
        try:
            return self.devices.cache[addr]
        except KeyError:
            pass
        found = None
        for lo, hi, dev in self.devices:
            if lo <= addr < hi:
                found = dev
                break
        self.devices.cache[addr] = found
        return found

    def note(self, core, addr, kind, value):
        e = self.mmio.get((addr, kind))
        if e is None:
            e = self.mmio[(addr, kind)] = {'n': 0, 'pcs': set(), 'vals': [], 'cores': set()}
        e['n'] += 1
        if e['n'] > 256 and e['n'] & 0xFF:       # busy register: sample 1 access in 256
            return
        e['cores'].add(core.n)
        if len(e['pcs']) < 8:
            e['pcs'].add(core.pc())
        if len(e['vals']) < 8 and value not in e['vals']:
            e['vals'].append(value)

    def u32(self, addr):
        return int.from_bytes(self.ram[addr:addr + 4], 'little')

    def run(self, turns, quantum=QUANTUM, until=None, seconds=None, clock=True):
        """Round-robin the cores. Stops when no core can run, after `turns` rounds, or when
        until(machine) is true (checked once per round). `seconds` is a wall-clock stop for
        exploring by hand; a test must not use it (not repeatable). clock=False stops when
        every core sleeps instead of jumping to the next timer interrupt."""
        import time
        t_end = time.time() + seconds if seconds else None
        if self._cc and (type(self.pins) is not PinDict or len(MMIO_READS) != self._mmio_reads_n):
            self._wrap_pins()                        # someone replaced the dict or added a fixed read
        for _ in range(turns):
            if t_end and time.time() > t_end:
                self.stop_reason = 'time limit (%d s) at turn %d' % (seconds, self.turn)
                return self.stop_reason
            self.turn += 1
            worked = False
            for c in self.cores:
                worked |= c.turn(quantum)
            if until and until(self):
                self.stop_reason = 'condition met at turn %d' % self.turn
                return self.stop_reason
            if worked:
                self.timers.advance(COUNTS_PER_TURN)
            elif clock and self.timers.next_expiry() is not None:
                self.idle_skips += 1                 # every core asleep: jump to the next timer
                self.timers.advance(self.timers.next_expiry())
            else:
                self.stop_reason = 'no core can run (turn %d): %s' % (
                    self.turn, ', '.join('%d=%s' % (c.n, c.state) for c in self.cores))
                return self.stop_reason
        self.stop_reason = 'turn budget used up (%d)' % turns
        return self.stop_reason

    def report(self, top=60):
        out = ['STOP: %s' % self.stop_reason]
        if self._cc:
            out.append('core: C (gx8core.c)%s' % (
                ', every register access through Python' if self._cc.hw_in_python else
                '; the registers of the interrupt controller and the timers and plain registers are NOT in the '
                'list of hardware accesses below (Machine(hw_in_python=True) counts them)'))
        for c in self.cores:
            out.append('core %d: %-6s %s | pc=%#x lr=%#x cpsr=%#x insns<=%d irqs=%d' % (
                c.n, c.state, c.why or '', c.pc(), c.uc.reg_read(UC_ARM_REG_LR), c.cpsr(),
                c.insns, c.irqs_taken))
            if c.last_blocks:
                out.append('   last blocks: ' + ' '.join('%#x' % b for b in list(c.last_blocks)[-10:]))
        g = self.gic
        t = self.timers
        out.append('timers: clock=%d idle skips=%d fired=%s' % (t.clock, self.idle_skips, dict(t.fired)))
        out += ['   %#x load=%#x value=%#x control=%#x' % (a, c[0], c[1] & 0xFFFFFFFF, c[2])
                for a, c in sorted(t.ch.items())]
        out.append('i2c transfers by (bus, chip address byte): %s' % {
            '%d:%#04x' % k: n for k, n in sorted(self.i2c.count.items())})
        for port, data in sorted(self.uarts.tx.items()):
            out.append('uart %d sent %d bytes: %r' % (port, len(data), bytes(data[:200])))
        out.append('interrupts enabled: shared %s, per-core %s' % (
            sorted(g.enabled), [sorted(s - set(range(16))) for s in g.enabled_local]))
        out.append('interrupts pending: %s  active: %s' % ([dict(p) for p in g.pending], g.active))
        out.append('interrupt log (turn core what id), last 30 of %d:' % len(g.log))
        out += ['   %s' % (e,) for e in list(g.log)[-30:]]
        out.append('hardware accesses (addr kind count cores values pcs), first %d:' % top)
        for (addr, kind), e in list(self.mmio.items())[:top]:
            out.append('  %#010x %s x%-6d c%s vals=%s pcs=%s' % (
                addr, kind, e['n'], ''.join(str(c) for c in sorted(e['cores'])),
                ','.join('%#x' % v for v in e['vals']),
                ','.join('%#x' % p for p in sorted(e['pcs']))))
        if self.nand:
            c = self.nand.ctl
            out.append('NAND: %d data words read' % self.nand_words)
            out.append('NAND: %d page reads (%d distinct), erases=%s, unknown commands=%s, '
                       'fifo underflow=%d' % (sum(self.nand.page_reads.values()),
                                              len(self.nand.page_reads), c.erases[:10],
                                              c.unexpected[:10], c.underflow))
        self.serial.flush()
        out.append('serial transfers (port sent received): %d' % len(self.serial.log))
        for port, sent, got in self.serial.log[:20]:
            out.append('  port %d  %s -> %s' % (port, sent.hex(), got.hex()))
        return '\n'.join(out)

    def to_json(self):
        return {'stop': self.stop_reason,
                'cores': [{'n': c.n, 'state': c.state, 'why': c.why, 'pc': c.pc()}
                          for c in self.cores],
                'mmio': [{'addr': a, 'kind': k, 'n': e['n'], 'vals': e['vals'],
                          'pcs': sorted(e['pcs']), 'cores': sorted(e['cores'])}
                         for (a, k), e in self.mmio.items()]}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--turns', type=lambda s: int(s, 0), default=1000)
    ap.add_argument('--quantum', type=lambda s: int(s, 0), default=QUANTUM)
    ap.add_argument('--cores', type=int, default=NCORES)
    ap.add_argument('--seconds', type=int, help='wall-clock stop (exploring only)')
    ap.add_argument('--trace', action='store_true', help='print each new code block')
    ap.add_argument('--debug', action='store_true', help='keep the last blocks per core (slow)')
    ap.add_argument('--log', action='store_true', help="print the firmware's own debug messages")
    ap.add_argument('--top', type=int, default=60)
    ap.add_argument('--nand', default=DEFAULT_NAND)
    ap.add_argument('--json')
    a = ap.parse_args()
    m = Machine(nand=a.nand if a.nand and os.path.exists(a.nand) else None, ncores=a.cores,
                trace=a.trace, debug=a.debug, log=a.log)
    m.echo_log = a.log
    print('NAND image: %s' % (a.nand if m.nand else 'none (controller reads as 0)'))
    m.run(a.turns, a.quantum, seconds=a.seconds)
    print(m.report(a.top))
    if a.json:
        json.dump(m.to_json(), open(a.json, 'w'), indent=1)


if __name__ == '__main__':
    main()
