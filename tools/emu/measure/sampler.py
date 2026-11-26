"""Measure helper: a sampling profiler for the emulator thread that needs no install.

Sampler: a second Python thread stops the watched thread about 1000 times a second (Windows
SuspendThread / GetThreadContext), notes its instruction pointer and 64 stack words, and
lets it go. report(): the samples by library, by function (unicorn.dll: from the library's
unwind table; others: nearest exported name) and by exact place.
Samples taken while the watched thread waits for the interpreter lock are left out: the
sampler holds that lock while it samples, so they are its own doing.  [EMU] measuring only.
"""
import bisect
import collections
import ctypes
import threading
import time
from ctypes import wintypes

class Sampler(threading.Thread):
    """Where is the emulator thread? Suspend it, read its instruction pointer, let it go."""

    def __init__(self, tid, every=0.0005):
        super().__init__(daemon=True)
        k = self.k = ctypes.PyDLL('kernel32')     # keeps the GIL: the stopped thread can never be holding it
        k.OpenThread.restype = wintypes.HANDLE
        k.OpenThread.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        k.SuspendThread.argtypes = k.ResumeThread.argtypes = (wintypes.HANDLE,)
        k.GetThreadContext.argtypes = (wintypes.HANDLE, ctypes.c_void_p)
        self.h = k.OpenThread(0x0002 | 0x0008 | 0x0040, False, tid)    # suspend, get context, query
        raw = ctypes.create_string_buffer(1232 + 16)
        self.ctx = (ctypes.addressof(raw) + 15) & ~15
        self._raw = raw
        self.every = every
        self.on = False
        self.done = False
        self.label = None
        self.hits = collections.defaultdict(list)       # window label -> [rip, ...]
        self.tries = collections.Counter()

    def run(self):
        k, h, ctx = self.k, self.h, self.ctx
        flags = ctypes.c_uint32.from_address(ctx + 0x30)
        rip = ctypes.c_uint64.from_address(ctx + 0xF8)
        rsp = ctypes.c_uint64.from_address(ctx + 0x98)
        while not self.done:
            time.sleep(self.every)
            if not self.on:
                continue
            self.tries[self.label] += 1
            flags.value = 0x100001                       # CONTEXT_CONTROL (x64)
            if k.SuspendThread(h) == 0xFFFFFFFF:
                continue
            ok = k.GetThreadContext(h, ctx)
            k.ResumeThread(h)
            if ok:
                try:        # the thread runs again; its stack may have moved on: good enough for a sample
                    words = tuple((ctypes.c_uint64 * 64).from_address(rsp.value))
                except (OSError, ValueError):
                    words = ()
                self.hits[self.label].append((rip.value, words))


def modules():
    """[(base, end, name)] of every library in this process."""
    ps = ctypes.WinDLL('psapi')
    k = ctypes.WinDLL('kernel32')
    k.GetCurrentProcess.restype = wintypes.HANDLE
    proc = k.GetCurrentProcess()
    arr = (wintypes.HMODULE * 2048)()
    need = wintypes.DWORD()
    ps.EnumProcessModules.argtypes = (wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))
    ps.EnumProcessModules(proc, arr, ctypes.sizeof(arr), ctypes.byref(need))

    class MI(ctypes.Structure):
        _fields_ = [('base', ctypes.c_void_p), ('size', wintypes.DWORD), ('entry', ctypes.c_void_p)]
    ps.GetModuleInformation.argtypes = (wintypes.HANDLE, wintypes.HMODULE, ctypes.POINTER(MI), wintypes.DWORD)
    ps.GetModuleBaseNameW.argtypes = (wintypes.HANDLE, wintypes.HMODULE, wintypes.LPWSTR, wintypes.DWORD)
    out = []
    for i in range(need.value // ctypes.sizeof(wintypes.HMODULE)):
        mi = MI()
        name = ctypes.create_unicode_buffer(260)
        ps.GetModuleInformation(proc, arr[i], ctypes.byref(mi), ctypes.sizeof(mi))
        ps.GetModuleBaseNameW(proc, arr[i], name, 260)
        out.append((mi.base or 0, (mi.base or 0) + mi.size, name.value.lower()))
    return sorted(out)


def exports(base):
    """[(address, name)] of a loaded library's exported functions, sorted."""
    def u32(a):
        return ctypes.c_uint32.from_address(a).value
    pe = base + u32(base + 0x3C)
    rva = u32(pe + 0x88)
    if not rva:
        return []
    d = base + rva
    n, funcs, names, ords = u32(d + 0x18), base + u32(d + 0x1C), base + u32(d + 0x20), base + u32(d + 0x24)
    out = []
    for i in range(n):
        o = ctypes.c_uint16.from_address(ords + 2 * i).value
        out.append((base + u32(funcs + 4 * o), ctypes.string_at(base + u32(names + 4 * i)).decode('latin1')))
    return sorted(out)


def functions(base):
    """[(start, end)] offsets of a loaded 64-bit library's functions (its unwind table)."""
    def u32(a):
        return ctypes.c_uint32.from_address(a).value
    pe = base + u32(base + 0x3C)
    rva, size = u32(pe + 0x88 + 3 * 8), u32(pe + 0x88 + 3 * 8 + 4)
    return sorted((u32(base + rva + i), u32(base + rva + i + 4)) for i in range(0, size, 12))


def report(sampler, top=25):
    """Print what the sampler saw, one part per label."""
    mods = modules()
    exp = {}
    fns = {}

    def where(rip):
        for lo, hi, name in mods:
            if lo <= rip < hi:
                return name, rip - lo
        return 'translated code / other', 0
    def wname(rip):
        name, off = where(rip)
        if name != 'ntdll.dll':
            return ''
        ex = exp.setdefault(name, exports(rip - off))
        i = bisect.bisect_right(ex, (rip, '~')) - 1
        return ex[i][1] if i >= 0 else ''
    for label in sorted(sampler.hits):
        hits = [h for h in sampler.hits[label] if 'WaitForAlert' not in wname(h[0]) and 'SleepCondition' not in wname(h[0])]
        print('%s: %d of %d samples were waits (the sampler holds the interpreter lock: left out)' % (
            label, len(sampler.hits[label]) - len(hits), len(sampler.hits[label])))
        by = collections.Counter()
        pieces = collections.Counter()
        chains = collections.defaultdict(collections.Counter)
        ubase = next(lo for lo, hi, name in mods if name.startswith('unicorn'))
        uend = next(hi for lo, hi, name in mods if name.startswith('unicorn'))
        fl = functions(ubase)

        def fn_of(off):
            i = bisect.bisect_right(fl, (off, 1 << 40)) - 1
            return fl[i][0] if i >= 0 and off < fl[i][1] else off

        def is_return(w):               # a stack word that points just behind a call in unicorn.dll
            if not (ubase + 0x1000 <= w < uend):
                return False
            b = ctypes.string_at(w - 7, 7)
            return b[2] == 0xE8 or b[5] == 0xFF or b[4] == 0xFF or b[1] == 0xFF or b[0] == 0xFF
        for rip, words in hits:
            name, off = where(rip)
            by[name] += 1
            if name.startswith('unicorn'):
                key = '%#x' % fn_of(off)
            elif name == 'translated code / other':
                key = 'translated'
            else:
                ex = exp.setdefault(name, exports(rip - off))
                i = bisect.bisect_right(ex, (rip, '~')) - 1
                key = '%s!%s' % (name.split('_')[0], ex[i][1] if i >= 0 else '?')
            pieces[key] += 1
            chain = []
            for w in words:
                if is_return(w):
                    f = '%#x' % fn_of(w - ubase)
                    if not chain or chain[-1] != f:
                        chain.append(f)
                    if len(chain) == 4:
                        break
            chains[key][' < '.join(chain)] += 1
        print('\n%s: %d samples of %d tries' % (label, len(hits), sampler.tries[label]))
        for name, n in by.most_common(8):
            print('   %5.1f %%  %s' % (100.0 * n / len(hits), name))
        exact = collections.Counter()
        for rip, words in hits:
            name, off = where(rip)
            if name.startswith('unicorn') or name.startswith('gx8core'):
                exact['%s+%#x' % (name[:7], off)] += 1
        print('   exact places: ' + '  '.join('%s: %d' % kv for kv in exact.most_common(40)))
        print('   by function (unicorn.dll: start offset), with who called it (from the stack, may hold stale words):')
        for key, n in pieces.most_common(top):
            print('   %5.1f %%  %-22s %s' % (100.0 * n / len(hits), key, '   |   '.join(
                '%d: %s' % (v, c) for c, v in chains[key].most_common(3))))
