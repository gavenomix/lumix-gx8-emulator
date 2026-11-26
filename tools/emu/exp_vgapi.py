"""Survey: which graphics-library functions does the firmware call, and with what?

The DMP OpenVG / EGL library sits in postboot1 (EGL entry points 0x975719-0x978DC3 are named by
the firmware, see notes/dmp_gfx_api_table.md). OpenVG functions have no names. This run hooks
every function start inside the library range that is called from OUTSIDE the range, logs each
call's first four arguments, and prints them grouped. OpenVG calls can then be recognised by
their arguments (the standard's constants: 0x1100.. matrix modes, 0x1A00.. paint types,
handles, float coordinates ...).

Runs on top of the fake-frames and drawing-engine experiments. Offline.
Run:  python -P tools/emu/exp_vgapi.py [turns] [lib_lo hex] [lib_hi hex]
"""
import collections
import io
import contextlib
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(__file__))
import gx8smp  # noqa: E402
import exp_frames  # noqa: E402
import exp_gfx  # noqa: E402
sys.path.append(os.path.join(os.path.dirname(__file__), '..', 're'))
import funcs  # noqa: E402
from unicorn import UC_HOOK_CODE  # noqa: E402
from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_LR, UC_ARM_REG_SP  # noqa: E402

EGL = {}


def egl_names():
    d = open(os.path.join(gx8smp.DEC, 'postboot1.bin'), 'rb').read()
    base, q = 0x920000, 0xCB225C - 0x920000
    while True:
        n, f = struct.unpack_from('<II', d, q)
        if not (base <= n < base + len(d)):
            break
        s = d[n - base:d.find(b'\0', n - base)]
        if not (3 <= len(s) < 60):
            break
        EGL[f & ~1] = s.decode('latin1')
        q += 8


def main():
    turns = int(sys.argv[1]) if len(sys.argv) > 1 else 1500
    lo = int(sys.argv[2], 16) if len(sys.argv) > 2 else 0x975000
    hi = int(sys.argv[3], 16) if len(sys.argv) > 3 else 0x9C0000
    egl_names()
    ix = funcs.Index()
    api = sorted(t for t in ix.keys if lo <= t < hi and any(not (lo <= c < hi) for c in ix.callers(t)))
    api = sorted(set(api) | set(EGL))
    calls = collections.OrderedDict()
    order = []
    orig = gx8smp.Machine.__init__

    def init(self, *a, **k):
        orig(self, *a, **k)
        exp_gfx.attach(self)
        m = self

        def mk(c):
            def h(uc, addr, size, _):
                lr = uc.reg_read(UC_ARM_REG_LR) & ~1
                if lo <= lr < hi:                # call from inside the library: not an API call
                    return
                r = [uc.reg_read(UC_ARM_REG_R0 + i) for i in range(4)]
                e = calls.setdefault(addr, {'n': 0, 'args': [], 'lrs': collections.Counter()})
                e['n'] += 1
                e['lrs'][lr] += 1
                if len(e['args']) < 6 and r not in e['args']:
                    e['args'].append(r)
                if len(order) < 4000:
                    order.append((m.turn, addr, r, lr))
            for a_ in api:
                c.uc.hook_add(UC_HOOK_CODE, h, begin=a_, end=a_)
        for c in self.cores:
            mk(c)
    gx8smp.Machine.__init__ = init
    try:
        sys.argv = ['exp_frames', str(turns)]
        with contextlib.redirect_stdout(io.StringIO()):
            m = exp_frames.main()
    finally:
        gx8smp.Machine.__init__ = orig
    print('%d candidate entry points hooked in %#x-%#x; %d were called from outside; %d engine jobs' % (
        len(api), lo, hi, len(calls), len(m.engine.jobs)))
    for addr, e in calls.items():
        print('%#x %-28s x%-5d callers %s' % (addr, EGL.get(addr, ''), e['n'], ' '.join(
            '%#x' % l for l, _ in e['lrs'].most_common(3))))
        for r in e['args'][:4]:
            print('      args %s' % ' '.join('%#x' % v for v in r))
    import pickle
    pickle.dump(order, open(os.path.join(os.environ.get('TEMP', '.'), 'gx8_vgcalls.pkl'), 'wb'))


if __name__ == '__main__':
    main()
