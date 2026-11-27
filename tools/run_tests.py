"""Run every offline test. Nothing here talks to a camera.

Run:  C:\\Python314\\python -P tools/run_tests.py
"""
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TESTS = [  # (flag, script, extra args)
    ('-P', 'emu/test_backup_builder.py', []),
    ('-P', 'emu/test_restore_parser.py', []),
    ('-P', 'emu/test_restore_consumer.py', []),
    ('-P', 'emu/test_mount_dupes.py', []),
    ('-P', 'emu/test_boot_idle.py', []),
    ('-P', 'emu/test_smp_boot.py', []),
    ('-P', 'emu/test_irq_sites.py', []),
    ('-P', 'emu/test_ccore.py', ['--quick']),
    ('-P', 'emu/test_hw_mmio.py', ['--quick']),
    ('-P', 'emu/test_tlb_mode.py', ['--quick']),
    ('-P', 'emu/test_plain_pages.py', ['--quick']),
    ('-P', 'emu/test_osdlayer.py', []),
    ('-P', 'emu/test_vg_render.py', []),
    ('-P', 'emu/test_vglog.py', []),
    ('-P', 'emu/test_body_inputs.py', []),
    ('-P', 'emu/test_keys.py', []),
    ('-P', 'emu/test_bench_boot.py', []),
    ('-P', 'emu/test_snapshot.py', []),
    ('-P', 'emu/test_menu.py', []),
    ('-P', 'emu/test_menu.py', ['--no-card']),
    ('-P', 'emu/test_touch.py', []),
    ('-P', 'emu/test_sdcard.py', []),
    ('-P', 'emu/test_hello_code.py', []),
    ('-P', 'emu/test_cinelike_pasm.py', []),
    ('-P', 'emu/test_playback_start.py', []),
    ('-P', 'emu/test_menu_backdrop.py', []),
    ('-P', 'emu/test_frame_copy.py', []),
    ('-P', 'emu/test_lens.py', []),
    ('-P', 'emu/test_live_view.py', []),
    ('-P', 'emu/test_power_off.py', []),
    ('-P', 'emu/test_filelog.py', []),
    ('-P', 'emu/test_boot_chain.py', []),
    ('-I', 'nand/test_gx8nand.py', []),
    ('-I', 'nand/gx8_cbw.py', ['--selftest']),
    ('-I', 're/keydiff.py', ['--selftest']),
]


def main():
    bad = []
    for flag, script, extra in TESTS:
        t0 = time.time()
        r = subprocess.run([sys.executable, flag, os.path.join(HERE, script)] + extra,
                           capture_output=True, text=True)
        ok = r.returncode == 0
        print('%-4s %-32s %5.0f s' % ('ok' if ok else 'FAIL', script, time.time() - t0))
        if not ok:
            bad.append(script)
            print((r.stdout + r.stderr)[-1500:])
    print('RESULT: %s' % ('PASS (%d tests)' % len(TESTS) if not bad else 'FAIL: ' + ', '.join(bad)))
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
