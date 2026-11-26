"""Log every public OpenVG call the firmware makes, in order, with its data.

Hooks the 98 public entry points named in vgnames.py (and eglSwapBuffers as the frame mark).
For each call: turn, name, r0-r3 + six stack words, the caller, the return value (when the call
came from an ordinary `bl`), and for calls that pass a pointer the data behind it (path
segments and coordinates, matrices, parameter vectors, image pixels).

Runs on top of five experiments: fake frames (exp_frames.py), the drawing engine's "done"
(exp_gfx.py), the JPEG block's "done" (exp_jpeg.py), the display tick (exp_vd.py) and the
normal power-on path (exp_wake.py). So this is the emulator with five stand-ins switched on,
not the camera [EMU].

Offline. Run:  python -P tools/emu/vglog.py [turns] [out.pkl] [--text]
  out.pkl   list of dicts (default %TEMP%/gx8_vglog.pkl); --text prints every call.
"""
import collections
import contextlib
import ctypes
import io
import os
import pickle
import struct
import sys

sys.path.insert(0, os.path.dirname(__file__))
import gx8smp  # noqa: E402
import exp_frames  # noqa: E402
import exp_gfx  # noqa: E402
import exp_jpeg  # noqa: E402
import exp_vd  # noqa: E402
import exp_wake  # noqa: E402
import vgnames  # noqa: E402
from unicorn import UC_HOOK_CODE  # noqa: E402
from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_LR, UC_ARM_REG_SP  # noqa: E402
sys.path.append(os.path.join(os.path.dirname(__file__), '..', 're'))
import funcs  # noqa: E402

COORDS = {0: 0, 1: 2, 2: 2, 3: 1, 4: 1, 5: 4, 6: 6, 7: 2, 8: 4, 9: 5, 10: 5, 11: 5, 12: 5}
DSIZE = {0: 1, 1: 2, 2: 4, 3: 4}
DFMT = {0: 'b', 1: 'h', 2: 'i', 3: 'f'}
MAX_BLOB = 1 << 20
EXTERNAL_IMAGE = 'vg_unnamed_9fba30'    # makes an image from a buffer in RAM and returns its handle [EMU]
BACKDROP = 0x0F0B4000                   # the menus' backdrop buffer (ADDED 2026-11-24; see EXTERNAL_IMAGE below)
# SPEED 2026-11-21 (night): a logged call cost about 20 microseconds, most of it six register
# reads and one memory read through Unicorn's Python binding; while the firmware draws a
# frame that was a fifth of the emulator's time [EMU, measure/slide.py --window 0.2]. The
# quick way reads the six registers with one library call and takes stack words and data
# straight from the machine's RAM buffer (the same bytes Unicorn would hand out). FAST =
# False is the way before it and the reference; CHECK = True does both for every call and
# raises when they differ (test_vglog.py). WRONG is for that test: the quick way then reads
# the stack one word off.
FAST = os.environ.get('GX8_VGLOG', 'fast') != 'slow'
CHECK = False
WRONG = False
_REG_IDS = (ctypes.c_int * 6)(UC_ARM_REG_R0, UC_ARM_REG_R0 + 1, UC_ARM_REG_R0 + 2, UC_ARM_REG_R0 + 3,
                              UC_ARM_REG_SP, UC_ARM_REG_LR)
_VALS = (ctypes.c_uint32 * 6)()         # one emulator thread: the hooks never run two at a time
_PTRS = (ctypes.c_void_p * 6)(*[ctypes.addressof(_VALS) + 4 * i for i in range(6)])
_RAM_TOPS = tuple(v >> 28 for v in gx8smp.RAM_VIEWS)


def f32(w):
    return struct.unpack('<f', struct.pack('<I', w & 0xFFFFFFFF))[0]


class Log:
    def __init__(self, machine):
        self.m = machine
        self.calls = []                 # dicts, in order
        self.pending = {}               # sp at entry -> record waiting for its return value
        self.path_type = {}             # path handle -> datatype
        self.frame = 0
        self.checked = 0                # calls compared by CHECK
        self.checked_reads = 0          # data blocks compared by CHECK

    # Nothing of the quick way is kept on the object: snapshot.py saves a Log's attributes as
    # they are, and the register buffers are ctypes arrays (module level, _VALS / _PTRS).
    def ram_at(self, addr, n):
        """Offset of [addr, addr + n) in the machine's RAM buffer, or None when it is not
        wholly inside one of the RAM views."""
        if addr >> 28 in _RAM_TOPS:
            off = addr & 0x0FFFFFFF
            if off + n <= gx8smp.RAM_SIZE:
                return off
        return None

    def rd(self, uc, addr, n):
        if not addr or n <= 0:
            return b''
        if FAST:
            n = min(n, MAX_BLOB)
            off = self.ram_at(addr, n)
            if off is not None:
                got = self.m.ram[off:off + n]
                if CHECK:
                    want = bytes(uc.mem_read(addr, n))
                    if got != want:
                        raise AssertionError('vglog: quick read of %#x (%d bytes) differs from the reference' % (addr, n))
                    self.checked_reads += 1
                return got
        try:
            return bytes(uc.mem_read(addr, min(n, MAX_BLOB)))
        except Exception:
            return None

    def words(self, uc, addr, n):
        d = self.rd(uc, addr, 4 * n)
        return list(struct.unpack('<%dI' % (len(d) // 4), d)) if d else d

    def floats(self, uc, addr, n):
        d = self.rd(uc, addr, 4 * n)
        return list(struct.unpack('<%df' % (len(d) // 4), d)) if d else d

    def path_data(self, uc, rec, nseg, segs, data, dtype):
        s = self.rd(uc, segs, nseg)
        rec['segs'] = s
        if s is None or dtype not in DSIZE:
            return
        n = sum(COORDS.get((c & 0x1E) >> 1, 0) for c in s)
        d = self.rd(uc, data, n * DSIZE[dtype])
        rec['dtype'] = dtype
        rec['coords'] = list(struct.unpack('<%d%s' % (n, DFMT[dtype]), d)) if d and len(d) == n * DSIZE[dtype] else d

    def regs_slow(self, uc):
        """(r0-r3 + six stack words, sp, lr): the reference."""
        r = [uc.reg_read(UC_ARM_REG_R0 + i) for i in range(4)]
        sp = uc.reg_read(UC_ARM_REG_SP)
        lr = uc.reg_read(UC_ARM_REG_LR) & ~1
        d = None
        if sp:
            try:
                d = bytes(uc.mem_read(sp, 24))
            except Exception:
                d = None
        st = list(struct.unpack('<%dI' % (len(d) // 4), d)) if d else []
        return r + st, sp, lr

    def regs_fast(self, uc):
        v = _VALS
        gx8smp.uclib.uc_reg_read_batch(uc._uch, _REG_IDS, _PTRS, 6)
        sp = v[4]
        off = self.ram_at(sp + (4 if WRONG else 0), 24) if sp else None
        if off is None:
            return self.regs_slow(uc)
        return v[0:4] + list(struct.unpack_from('<6I', self.m.ram, off)), sp, v[5] & ~1

    def on_call(self, uc, addr):
        if FAST:
            a, sp, lr = self.regs_fast(uc)
            if CHECK:
                want = self.regs_slow(uc)
                if (a, sp, lr) != want:
                    raise AssertionError('vglog: quick registers %r, reference %r' % ((a, sp, lr), want))
                self.checked += 1
        else:
            a, sp, lr = self.regs_slow(uc)
        name = vgnames.NAMES[addr]
        rec = {'i': len(self.calls), 'turn': self.m.turn, 'frame': self.frame, 'name': name,
               'addr': addr, 'args': a, 'lr': lr}
        self.calls.append(rec)
        self.pending[sp] = rec
        try:
            self.extra(uc, name, a, rec)
        except Exception as e:                       # a decoder slip must not stop the run
            rec['decode_error'] = repr(e)

    def extra(self, uc, name, a, rec):
        if name in ('vgLoadMatrix', 'vgMultMatrix'):
            rec['matrix'] = self.floats(uc, a[0], 9)
        elif name in ('vgSetfv',):
            rec['values'] = self.floats(uc, a[2], min(a[1], 64))
        elif name in ('vgSetiv',):
            rec['values'] = self.words(uc, a[2], min(a[1], 64))
        elif name == 'vgSetParameterfv':
            rec['values'] = self.floats(uc, a[3], min(a[2], 256))
        elif name == 'vgSetParameteriv':
            rec['values'] = self.words(uc, a[3], min(a[2], 256))
        elif name == 'vgAppendPathData':
            self.path_data(uc, rec, a[1], a[2], a[3], self.path_type.get(a[0], 3))
        elif name == 'vgCreatePath':
            rec['dtype'] = a[1]
        elif name == 'vgImageSubData':                # image, data, stride, format, x, y, w, h
            stride, h = a[2], a[7]
            if stride & 0x80000000:
                stride = 0x100000000 - stride
            rec['pixels'] = self.rd(uc, a[1], stride * h)
        elif name == 'vgCreateImageStandardDataDMP':
            # seen: (format, width, height, bytes, data, 4, bytes, 4, ...) [EMU]; the meaning of
            # the arguments after `data` is not known. Pixels are kept as they are at the call.
            rec['pixels'] = self.rd(uc, a[4], a[3]) if a[3] <= 4 * MAX_BLOB else None
        elif name == EXTERNAL_IMAGE:
            # ADDED 2026-11-23: an image made from a picture buffer in RAM (Playback's
            # thumbnails; see vgrender.external_image). The firmware's buffer is empty here -
            # nothing decodes into emulated memory - so the VIEWER's picture for that buffer
            # (exp_isp ties each PC decode to the image processor's output address) is put
            # beside the call: 'viewer_pixels' = (width, height, RGB bytes). Ours, not the
            # firmware's; absent when no decode is tied to the address.
            isp = getattr(self.m, 'isp', None)
            pic = isp.buffers.get(a[5] & 0x0FFFFFFF) if isp is not None and len(a) > 5 else None
            if pic is None and isp is not None:
                # ADDED 2026-11-23 (later): a buffer no image-processor job named. Seen once:
                # the calendar view draws a 640 x 480 picture from RAM 0x0F0B4000 right after
                # a 640 x 480 JPEG job whose input is the firmware's own data at 0x0F168000
                # (the same job runs twice at power-on). [INF: the JPEG block decodes
                # straight into that buffer; where it is told its output is not found.] So:
                # the newest decode of this height made in the last pretend second.
                now, best = self.m.timers.clock, None
                for j in getattr(self.m, 'jpeg', ()):
                    for p in getattr(j, 'pictures', ()):
                        if p.get('image') is not None and p['size'][1] == a[2] and 0 <= now - p['clock'] <= 27000000:
                            if best is None or p['clock'] > best['clock']:
                                best = p
                pic = best
            if pic is None and len(a) > 5 and a[5] & 0x0FFFFFFF == BACKDROP:
                # ADDED 2026-11-24: the menus' (and Silent Mode's) full-screen backdrop, made
                # from RAM 0x0F0B4000 once per screen [EMU: a test picture there fills the
                # screen behind the menu rows]. The body's own first 37 rows of that buffer
                # (ram/playback2/r3a_Z1.bin, its end) are the firmware's dark picture,
                # brightness 29 [HW]. Our picture: the NEWEST of the firmware's own decodes
                # (exp_jpeg.OWN_INPUT; at power-on the flat one is decoded second, and the
                # calendar decodes it again right before it makes an image from this buffer)
                # [INF: which of the two built-in pictures the body has there is not shown -
                # both start with the same rows]. Works on every rig (no image processor needed).
                own = [p for j in getattr(self.m, 'jpeg', ()) for p in getattr(j, 'own', ())]
                pic = max(own, key=lambda p: p['clock']) if own else None
            if pic is not None and pic.get('image') is not None:
                im = pic['image'].convert('RGB')
                rec['viewer_pixels'] = (im.width, im.height, im.tobytes())
        elif name in ('vgDrawPathDataDMP', 'vgDrawPathDataArraysDMP', 'vgCreateImageDataDMP',
                      'vgCreateImageStandardDataDMP', 'vgDrawSubImageDMP', 'vgDrawSubImagesDMP',
                      'vgMultiDrawImageDMP') or name.startswith('vg_unnamed'):
            # signatures not known: keep what each argument points at, to study offline
            rec['peek'] = {k: self.rd(uc, v, 64) for k, v in enumerate(a)
                           if 0x100000 <= v < 0x10000000}

    def on_return(self, uc, addr):
        sp = uc.reg_read(UC_ARM_REG_SP)
        rec = self.pending.get(sp)
        if rec is None or rec['lr'] != addr:
            return
        del self.pending[sp]
        rec['ret'] = uc.reg_read(UC_ARM_REG_R0)
        if rec['name'] == 'vgCreatePath' and rec['ret']:
            self.path_type[rec['ret']] = rec['dtype']

    def on_swap(self, uc):
        self.calls.append({'i': len(self.calls), 'turn': self.m.turn, 'frame': self.frame,
                           'name': 'eglSwapBuffers', 'addr': vgnames.SWAP, 'args': [
                               uc.reg_read(UC_ARM_REG_R0 + i) for i in range(4)],
                           'lr': uc.reg_read(UC_ARM_REG_LR) & ~1})
        self.frame += 1


def attach(m, returns='all'):
    """Add the call log to a built machine. Returns the Log.

    returns='all' hooks the return of every call (about 2,700 sites; the run is about three
    times slower). returns='handles' hooks only the calls whose result the painter needs (the
    vgCreate... calls, which hand back a path / paint / image handle); other records then have
    no 'ret'."""
    log = Log(m)
    ix = funcs.Index()
    rets = set()
    img = vgnames.image()                 # the plug-in is not in RAM yet when we attach
    for a in vgnames.NAMES:
        if returns == 'handles' and 'Create' not in vgnames.NAMES[a] and vgnames.NAMES[a] != EXTERNAL_IMAGE:
            continue
        for site in ix.callers(a):
            o = site - vgnames.BASE
            if not 0 <= o < len(img) - 4:
                continue
            if img[o + 1] & 0xF8 == 0xF0 and img[o + 3] & 0xC0 == 0xC0:   # bl / blx, not a b.w tail call
                rets.add(site + 4)
    log.return_sites = len(rets)
    for c in m.cores:
        for a in vgnames.NAMES:
            c.uc.hook_add(UC_HOOK_CODE, lambda uc, addr, size, _: log.on_call(uc, addr), begin=a, end=a)
        for a in rets:
            c.uc.hook_add(UC_HOOK_CODE, lambda uc, addr, size, _: log.on_return(uc, addr), begin=a, end=a)
        c.uc.hook_add(UC_HOOK_CODE, lambda uc, addr, size, _: log.on_swap(uc),
                      begin=vgnames.SWAP, end=vgnames.SWAP)
    m.vglog = log
    return log


def run(turns):
    """Boot with fake frames + engine stand-in + JPEG "done" + call log. Returns (machine, log)."""
    orig = gx8smp.Machine.__init__

    def init(self, *a, **k):
        orig(self, *a, **k)
        exp_gfx.attach(self)
        exp_jpeg.attach(self)
        exp_vd.attach(self)
        exp_wake.attach(self)         # normal power-on path; without it the first screen is "Sleep Cancel"
        attach(self)
    gx8smp.Machine.__init__ = init
    argv = sys.argv
    try:
        sys.argv = ['exp_frames', str(turns)]
        with contextlib.redirect_stdout(io.StringIO()):
            m = exp_frames.main()
    finally:
        gx8smp.Machine.__init__ = orig
        sys.argv = argv
    return m, m.vglog


def describe(rec):
    a = rec['args']
    s = '%5d t%-5d f%d %-28s %s' % (rec['i'], rec['turn'], rec['frame'], rec['name'],
                                    ' '.join('%x' % v for v in a[:4]))
    if 'ret' in rec:
        s += '  -> %x' % rec['ret']
    for k in ('matrix', 'values', 'coords'):
        v = rec.get(k)
        if isinstance(v, list):
            s += '\n          %s %s' % (k, ' '.join(('%.6g' % x) if isinstance(x, float) else '%x' % x
                                                  for x in v[:40])) + (' ...' if len(v) > 40 else '')
    if rec.get('segs'):
        s += '\n          segs %s' % rec['segs'].hex()
    return s


def main():
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    turns = int(args[0]) if args else 1300
    out = args[1] if len(args) > 1 else os.path.join(os.environ.get('TEMP', '.'), 'gx8_vglog.pkl')
    m, log = run(turns)
    pickle.dump(log.calls, open(out, 'wb'))
    n = collections.Counter(r['name'] for r in log.calls)
    print('%d turns: %d OpenVG calls, %d eglSwapBuffers, %d engine jobs; %d return sites hooked' % (
        m.turn, len(log.calls) - n['eglSwapBuffers'], n['eglSwapBuffers'], len(m.engine.jobs),
        log.return_sites))
    for name, c in n.most_common():
        print('  %5d  %s' % (c, name))
    errs = collections.Counter(r.get('ret') for r in log.calls if r['name'] == 'vgGetError')
    print('vgGetError results: %s' % ', '.join(
        '%s x%d' % ('no return seen' if k is None else '%#x' % k, v) for k, v in errs.most_common()))
    noret = collections.Counter(r['name'] for r in log.calls if 'ret' not in r and r['name'] != 'eglSwapBuffers')
    print('calls with no return value captured: %d %s' % (sum(noret.values()), dict(noret.most_common(6))))
    bad = [r for r in log.calls if 'decode_error' in r]
    print('decoder slips: %d%s' % (len(bad), (' first: ' + bad[0]['name'] + ' ' + bad[0]['decode_error']) if bad else ''))
    print('saved %s' % out)
    if '--text' in sys.argv:
        for r in log.calls:
            print(describe(r))
    return m


if __name__ == '__main__':
    main()
