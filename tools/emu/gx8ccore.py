"""The C core of the Stage 3 emulator: build, load, and the Python side of it.

gx8smp.Machine(core='c') keeps the hot part of the machine in tools/emu/ccore/gx8core.c: the
interrupt controller, the per-core hooks and one core's turn (stage 1), and the timers
(stage 2). The Python classes in gx8smp.py stay as the reference (Machine(core='py')); tools/emu/test_ccore.py runs both
side by side and wants the same machine after every round.

What is here:
  * load(): compiles gx8core.c with clang into ccore/build/ (git-ignored) under a name made
    from a hash of the source, so a stale build is never loaded; declares every exported
    function's argument and result types (pointers are 64 bit: without them ctypes cuts
    them to 32); checks our mirror of the C state block against the library's own sizes
    and offsets. Raises CcoreError with the reason when any of that fails.
  * Ccore: one machine's C side - the state block (plain data, allocated here so that
    snapshot.py can save it as bytes), the settings, the callbacks into Python.
  * CGic, CTimers: stand where gx8smp.Gic and gx8smp.Timers stand (machine.gic,
    machine.timers) and offer the same names; what they show is read from the C state at
    the moment of asking. A list or dict they hand out (timers.ch, timers.fired, ...) is a
    copy: changing it changes nothing.

Exceptions. Unicorn's Python binding keeps an exception raised inside a hook in
uc._hook_exception, stops the engine and raises it again from ITS emu_start. With the C core
the library starts the engine itself, so nothing would raise it: gx8smp.CCore.turn clears
the slot before a turn and raises what it finds there afterwards, and our own callbacks
(register accesses the C side hands to Python) store their exceptions the same way.

[EMU] only. Offline; nothing here talks to a camera.
"""
import collections
import collections.abc
import ctypes
import hashlib
import os
import shutil
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, 'ccore', 'gx8core.c')
BUILD = os.path.join(HERE, 'ccore', 'build')
CFLAGS = ['-O2', '-Wall', '-shared']
VERSION = 3                     # GX_VERSION in gx8core.c
NC, MAXPEND, MAXACT, MAXIRQ, MAXMISS = 4, 96, 16, 1024, 200
MAXCHAN, MAXPER, MAXEV, MAXTWRITES = 32, 32, 256, 200
IN_C_GIC, IN_C_TIMERS = 1, 2
STATES = ('run', 'sleep', 'spin', 'parked', 'dead')
WHY_PYTHON = 8
LIMITS = {1: 'more than %d interrupts pending on one core' % MAXPEND,
          2: 'more than %d interrupts active on one core' % MAXACT,
          4: 'an interrupt id of %d or more' % MAXIRQ,
          8: 'a register page the C side was not told about',
          16: 'more than %d timer channels' % MAXCHAN, 32: 'more than %d one-shot timer events waiting' % MAXEV,
          64: 'more than %d periodic interrupt sources' % MAXPER}


class CcoreError(Exception):
    pass


class GxCoreState(ctypes.Structure):
    _fields_ = [(n, ctypes.c_uint32) for n in (
        'state', 'why', 'why_a', 'why_b', 'wfi', 'wfi_set', 'irq_at', 'irq_at_set', 'ret_at',
        'ret_at_set', 'passing', 'pad')] + [('insns', ctypes.c_uint64), ('irqs_taken', ctypes.c_uint64)]


class GxGicState(ctypes.Structure):
    _fields_ = [('enabled', ctypes.c_uint32 * (MAXIRQ // 32)),
                ('enabled_local', ctypes.c_uint32 * NC),
                ('npend', ctypes.c_uint32 * NC),
                ('pend_irq', ctypes.c_uint32 * MAXPEND * NC),
                ('pend_src', ctypes.c_uint32 * MAXPEND * NC),
                ('nactive', ctypes.c_uint32 * NC),
                ('active', ctypes.c_uint32 * MAXACT * NC),
                ('acks', ctypes.c_uint32 * MAXIRQ * NC),
                ('log_count', ctypes.c_uint32), ('pad', ctypes.c_uint32)]


class GxChan(ctypes.Structure):
    _fields_ = [('addr', ctypes.c_uint32), ('load', ctypes.c_uint32), ('control', ctypes.c_uint32),
                ('ended', ctypes.c_uint32), ('value', ctypes.c_int64), ('reads', ctypes.c_uint64)]


class GxPeriodic(ctypes.Structure):
    _fields_ = [('irq', ctypes.c_uint32), ('pad', ctypes.c_uint32), ('period', ctypes.c_int64),
                ('left', ctypes.c_int64)]


class GxEvent(ctypes.Structure):
    _fields_ = [('counts', ctypes.c_int64), ('id', ctypes.c_uint32), ('pad', ctypes.c_uint32)]


class GxTimerState(ctypes.Structure):
    _fields_ = [('clock', ctypes.c_uint64),
                ('nchan', ctypes.c_uint32), ('nperiodic', ctypes.c_uint32), ('nevents', ctypes.c_uint32),
                ('nwrites', ctypes.c_uint32),
                ('chan', GxChan * MAXCHAN), ('periodic', GxPeriodic * MAXPER), ('events', GxEvent * MAXEV),
                ('writes', ctypes.c_uint32 * 2 * MAXTWRITES),
                ('fired', ctypes.c_uint64 * MAXIRQ)]


class GxState(ctypes.Structure):
    _fields_ = [('version', ctypes.c_uint32), ('size', ctypes.c_uint32), ('ncores', ctypes.c_uint32),
                ('nmissed', ctypes.c_uint32), ('limit', ctypes.c_uint32), ('pad', ctypes.c_uint32),
                ('missed', ctypes.c_uint32 * 3 * MAXMISS),
                ('core', GxCoreState * NC),
                ('gic', GxGicState),
                ('timers', GxTimerState)]


class GxConfig(ctypes.Structure):
    _fields_ = [(n, ctypes.c_void_p) for n in ('emu_start', 'emu_stop', 'reg_read', 'reg_write', 'py_hw',
                                               'py_event', 'py_page')] + [
        (n, ctypes.c_int32) for n in ('reg_cpsr', 'reg_spsr', 'reg_lr', 'reg_pc', 'reg_r0')] + [
        (n, ctypes.c_uint32) for n in ('irq_vector', 'sched_next', 'ram_size', 'bytes_per_insn',
                                       'gic_base', 'gic_end', 'timer_base', 'timer_end', 'timer_irq_table',
                                       'in_c', 'wrong')]


class GxRegion(ctypes.Structure):       # gx_region: one register page of one core as a callback region
    _fields_ = [('c', ctypes.c_void_p), ('buf', ctypes.c_void_p), ('page', ctypes.c_uint32), ('pad', ctypes.c_uint32)]


PY_HW = ctypes.CFUNCTYPE(None, ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_int, ctypes.c_int64)
PY_EVENT = ctypes.CFUNCTYPE(None, ctypes.c_uint32)
PY_PAGE = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_int)

_P, _I, _U, _U64, _I64 = ctypes.c_void_p, ctypes.c_int, ctypes.c_uint32, ctypes.c_uint64, ctypes.c_int64
_U32P = ctypes.POINTER(ctypes.c_uint32)
_I64P = ctypes.POINTER(ctypes.c_int64)
PROTOTYPES = {                  # name: (result, arguments)
    'gx_machine_size': (_U, ()),
    'gx_layout': (_U, (_U32P,)),
    'gx_init': (None, (_P, ctypes.POINTER(GxState), _P, ctypes.POINTER(GxConfig), _I)),
    'gx_core_setup': (_P, (_P, _I, _P, _P)),
    'gx_set_page': (_I, (_P, _U, _P)),
    'gx_set_ranges': (_I, (_P, _U32P, _U32P, _I)),
    'gx_set_special': (_I, (_P, _U32P, _I)),
    'gx_raise_irq': (None, (_P, _U, _I, _U)),
    'gx_pend_remove': (None, (_P, _I, _U)),
    'gx_deliverable': (_I, (_P, _I)),
    'gx_gic_read': (_I, (_P, _U, _U32P)),
    'gx_gic_write': (None, (_P, _U, _U)),
    'gx_turn': (_I, (_P, _I, _I64, _U)),
    'gx_timer_read': (_I, (_P, _U, _U32P)),
    'gx_timer_write': (None, (_P, _U, _U)),
    'gx_set_timer_reload': (None, (_I,)),
    'gx_set_park_wake': (None, (_I,)),
    'gx_timer_after': (_I, (_P, _I64, _U)),
    'gx_timer_add_periodic': (_I, (_P, _U, _I64)),
    'gx_timer_next': (_I, (_P, _I64P)),
    'gx_timer_advance': (_I, (_P, _I64)),
    'gx_py_error': (None, (_P,)),
    'gx_skip_write': (None, (_P, _I, _U)),
    'gx_starts': (_U64, (_P,)),
    'gx_page_mapped': (None, (_P, _I, _U)),
    'gx_fills': (_U64, (_P,)),
}
HOOKS = {                       # Core method -> the C function that does its work
    '_on_hw_read': 'gx_hook_read', '_on_hw_write': 'gx_hook_write', '_on_wfi': 'gx_hook_wfi',
    '_on_sched': 'gx_hook_sched', '_on_idle_delay': 'gx_hook_idle', '_on_open': 'gx_hook_open',
    '_on_return': 'gx_hook_return', '_on_block': 'gx_hook_block', '_on_tlb_fill': 'gx_hook_tlb',
}


def _clang():
    for c in (os.environ.get('GX8_CLANG'), r'C:\Program Files\LLVM\bin\clang.exe', shutil.which('clang')):
        if c and os.path.exists(c):
            return c
    return None


def source_hash():
    """Changes with the C source (line ends aside) and the compiler flags."""
    h = hashlib.sha256(' '.join(CFLAGS).encode())
    h.update(open(SRC, 'rb').read().replace(b'\r\n', b'\n'))
    return h.hexdigest()[:16]


def build():
    """Path of the library built from the present source; compiles it if it is not there."""
    if os.name != 'nt' or ctypes.sizeof(ctypes.c_void_p) != 8:
        raise CcoreError('the C core is built for 64-bit Windows only')
    if not os.path.exists(SRC):
        raise CcoreError('source %s is missing' % SRC)
    dll = os.path.join(BUILD, 'gx8core_%s.dll' % source_hash())
    if os.path.exists(dll):
        return dll
    clang = _clang()
    if not clang:
        raise CcoreError('no clang found (set GX8_CLANG to its path)')
    os.makedirs(BUILD, exist_ok=True)
    tmp = os.path.join(BUILD, 'tmp%d_%s' % (os.getpid(), os.path.basename(dll)))
    r = subprocess.run([clang] + CFLAGS + ['-o', tmp, SRC], capture_output=True, text=True)
    if r.returncode or not os.path.exists(tmp):
        raise CcoreError('clang failed: %s' % (r.stdout + r.stderr).strip()[-600:])
    if r.stderr.strip():
        print('gx8ccore: compiler said:\n%s' % r.stderr.strip(), flush=True)
    try:
        os.replace(tmp, dll)
    except OSError:                         # another process built it meanwhile and has it loaded
        if not os.path.exists(dll):
            raise CcoreError('could not put the built library in place')
    for junk in (tmp, tmp[:-4] + '.lib', tmp[:-4] + '.exp'):
        try:
            os.remove(junk)
        except OSError:
            pass
    return dll


_loaded = []                    # [library] or [None, reason]: built and checked once per process


def load():
    """The library, ready to call. Raises CcoreError (the same one every time) if it cannot
    be had on this PC."""
    if not _loaded:
        try:
            _loaded.append(_load())
        except CcoreError as e:
            _loaded.extend([None, str(e)])
        except OSError as e:
            _loaded.extend([None, 'could not load the library: %s' % e])
    if _loaded[0] is None:
        raise CcoreError(_loaded[1])
    return _loaded[0]


def _load():
    if os.environ.get('GX8_NO_CCORE'):
        raise CcoreError('switched off by GX8_NO_CCORE')
    lib = ctypes.CDLL(build())
    for name, (res, args) in PROTOTYPES.items():
        try:
            f = getattr(lib, name)
        except AttributeError:
            raise CcoreError('the library has no %s' % name)
        f.restype, f.argtypes = res, args
    lib.gx_set_timer_reload(1 if os.environ.get('GX8_TIMER_RELOAD', '1') == '1' else 0)   # gx8smp.RELOAD_RESTARTS
    lib.gx_set_park_wake(1 if os.environ.get('GX8_PARK_WAKE', '1') == '1' else 0)         # gx8smp.PARK_WAKES
    for name in list(HOOKS.values()) + ['gx_mmio_read', 'gx_mmio_write']:
        if not hasattr(lib, name):
            raise CcoreError('the library has no %s' % name)
    out = (ctypes.c_uint32 * 16)()
    version = lib.gx_layout(out)
    ours = [ctypes.sizeof(GxState), ctypes.sizeof(GxCoreState), ctypes.sizeof(GxGicState),
            ctypes.sizeof(GxConfig), GxState.missed.offset, GxState.core.offset, GxState.gic.offset,
            GxState.gic.offset + GxGicState.pend_irq.offset, GxState.gic.offset + GxGicState.acks.offset,
            GxState.gic.offset + GxGicState.log_count.offset,
            GxState.core.offset + ctypes.sizeof(GxCoreState) + GxCoreState.insns.offset,
            GxState.timers.offset, ctypes.sizeof(GxTimerState),
            GxState.timers.offset + GxTimerState.periodic.offset,
            GxState.timers.offset + GxTimerState.events.offset,
            GxState.timers.offset + GxTimerState.fired.offset]
    if version != VERSION or list(out[:len(ours)]) != ours:
        raise CcoreError('state layout differs: library version %d %s, gx8ccore.py version %d %s' % (
            version, list(out[:len(ours)]), VERSION, ours))
    return lib


def _addr(fn):
    return ctypes.cast(fn, ctypes.c_void_p).value


class _Bits(collections.abc.MutableSet):
    """A set of interrupt ids kept as bits in the C state (machine.gic.enabled and the
    four machine.gic.enabled_local). Reads and changes act on the C state at once."""

    def __init__(self, words, first, nwords):
        self._w, self._first, self._n = words, first, nwords * 32

    @classmethod
    def _from_iterable(cls, it):            # results of `a - b`, `a | b` are plain sets
        return set(it)

    def __contains__(self, irq):
        return isinstance(irq, int) and 0 <= irq < self._n and bool(self._w[self._first + (irq >> 5)] >> (irq & 31) & 1)

    def __iter__(self):
        for i in range(self._n // 32):
            w = self._w[self._first + i]
            while w:
                low = w & -w
                yield i * 32 + low.bit_length() - 1
                w ^= low

    def __len__(self):
        return sum(self._w[self._first + i].bit_count() for i in range(self._n // 32))

    def add(self, irq):
        if not 0 <= irq < self._n:
            raise ValueError('interrupt id %r is outside the C core\'s table (0-%d)' % (irq, self._n - 1))
        self._w[self._first + (irq >> 5)] |= 1 << (irq & 31)

    def discard(self, irq):
        if irq in self:
            self._w[self._first + (irq >> 5)] &= ~(1 << (irq & 31))

    def __repr__(self):
        return repr(set(self))


class _Pending(collections.abc.Mapping):
    """One core's pending interrupts, id -> source core, in the order they became pending
    (gx8smp.Gic.pending[n], an OrderedDict there)."""

    def __init__(self, cc, n):
        self._cc, self._g, self._c = cc, cc.state.gic, n

    def __len__(self):
        return self._g.npend[self._c]

    def __iter__(self):
        return iter(self._g.pend_irq[self._c][:self._g.npend[self._c]])

    def __getitem__(self, irq):
        row = self._g.pend_irq[self._c][:self._g.npend[self._c]]
        if irq not in row:
            raise KeyError(irq)
        return self._g.pend_src[self._c][row.index(irq)]

    def setdefault(self, irq, source=0):
        self._cc.lib.gx_raise_irq(self._cc.mp, irq, self._c, source)
        return self[irq]

    def pop(self, irq, *default):
        try:
            src = self[irq]
        except KeyError:
            if default:
                return default[0]
            raise
        self._cc.lib.gx_pend_remove(self._cc.mp, self._c, irq)
        return src

    def __repr__(self):
        return repr(dict(self))


class _Acks(collections.abc.Mapping):
    """(core, id) -> times acknowledged; 0 for what never was, like the Counter it stands for."""

    def __init__(self, g):
        self._g = g

    def __getitem__(self, key):
        core, irq = key
        return self._g.acks[core][irq] if 0 <= core < NC and 0 <= irq < MAXIRQ else 0

    def __iter__(self):
        for core in range(NC):
            row = self._g.acks[core][:]
            for irq, n in enumerate(row):
                if n:
                    yield (core, irq)

    def __len__(self):
        return sum(1 for _ in self)


class _Log:
    """The Python Gic keeps the last 20,000 events; only the length is used anywhere, so the
    C core only counts them."""

    def __init__(self, g):
        self._g = g

    def __len__(self):
        return min(self._g.log_count, 20000)

    def __iter__(self):
        return iter(())


class CGic:
    """machine.gic with the C core: same names as gx8smp.Gic, state in gx8core.c.
    Not kept: `raw` (last value written per register; nothing reads it) and the event log's
    entries (see _Log)."""
    BASE, END = 0x70000000, 0x70020000
    SPURIOUS = 0x3FF
    SNAPSHOT_KEEP = ()              # snapshot.py: nothing of this object is pickled; the state
    #                                 is in the C block, saved as bytes

    def __init__(self, machine, cc):
        self.m, self._cc = machine, cc
        g = cc.state.gic
        self.enabled = _Bits(g.enabled, 0, MAXIRQ // 32)
        self.enabled_local = [_Bits(g.enabled_local, c, 1) for c in range(NC)]
        self.pending = [_Pending(cc, c) for c in range(NC)]
        self.acks = _Acks(g)
        self.log = _Log(g)
        self._raise, self._mp = cc.lib.gx_raise_irq, cc.mp

    @property
    def active(self):
        g = self._cc.state.gic
        return [g.active[c][:g.nactive[c]] for c in range(NC)]

    def is_enabled(self, core, irq):
        return irq in (self.enabled_local[core] if irq < 32 else self.enabled)

    def raise_irq(self, irq, core=None, source=0):
        """Make `irq` pending on one core, or on every core when core is None."""
        self._raise(self._mp, irq, -1 if core is None else core, source)

    def deliverable(self, core):
        return bool(self._cc.lib.gx_deliverable(self._mp, core))

    def wakes(self, core):
        return bool(self._cc.state.gic.npend[core])

    def read(self, addr, size):
        v = ctypes.c_uint32()
        return v.value if self._cc.lib.gx_gic_read(self._mp, addr, ctypes.byref(v)) else None

    def write(self, addr, size, value):
        self._cc.lib.gx_gic_write(self._mp, addr, value & 0xFFFFFFFF)


class CTimers:
    """machine.timers with the C core: same names as gx8smp.Timers (which has the story of
    the registers), state in gx8core.c. The callables of one-shot events stay here, by
    number (`_fns`); the C side holds (counts left, number) and asks for a call when one is
    due. `ch`, `fired`, `reads`, `writes`, `periodic`, `events` are copies made on asking."""
    BASE, END = 0x7F020000, 0x7F02D000
    IRQ_TABLE = 0x01C00150
    SNAPSHOT_KEEP = ('_fns', '_next_id')    # snapshot.py pickles only these; the rest is C state

    def __init__(self, machine, cc):
        self.m, self._cc = machine, cc
        self._t = cc.state.timers
        self._fns = {}                      # number -> callable of a waiting one-shot event
        self._next_id = 1
        self._mp, self._out = cc.mp, ctypes.c_int64()
        self._advance, self._next = cc.lib.gx_timer_advance, cc.lib.gx_timer_next

    @property
    def clock(self):
        return self._t.clock

    @clock.setter
    def clock(self, v):
        self._t.clock = v

    def after(self, counts, fn):
        """Call fn() once, `counts` timer counts from now (device models use this for delays)."""
        if counts != int(counts):
            raise ValueError('timer counts must be whole numbers, not %r' % (counts,))
        n = self._next_id
        self._next_id = n + 1 if n < 0xFFFFFFFF else 1
        self._fns[n] = fn
        if not self._cc.lib.gx_timer_after(self._mp, int(counts), n):
            del self._fns[n]
            raise RuntimeError('C core: more than %d one-shot timer events waiting' % MAXEV)

    def add_periodic(self, irq, period):
        """A device that raises `irq` every `period` timer counts (27,000 = one tick)."""
        if period != int(period) or period <= 0 or not 0 <= irq < MAXIRQ:
            raise ValueError('periodic source: irq %r, period %r' % (irq, period))
        if not self._cc.lib.gx_timer_add_periodic(self._mp, irq, int(period)):
            raise RuntimeError('C core: more than %d periodic interrupt sources' % MAXPER)

    def next_expiry(self):
        return self._out.value if self._next(self._mp, self._out) else None

    def advance(self, counts):
        if not self._advance(self._mp, counts):
            self._cc.raise_kept()
        if self._cc.state.limit:
            self._cc.check()

    def call_event(self, n):
        self._fns.pop(n)()

    # ---- the names other code reads ----
    @property
    def ch(self):
        t = self._t
        return {c.addr: [c.load, c.value, c.control, c.ended] for c in t.chan[:t.nchan]}

    @property
    def reads(self):
        t = self._t
        return collections.Counter({c.addr: c.reads for c in t.chan[:t.nchan] if c.reads})

    @property
    def writes(self):
        t = self._t
        return [tuple(w[:]) for w in t.writes[:t.nwrites]]

    @property
    def fired(self):
        return collections.Counter({irq: n for irq, n in enumerate(self._t.fired[:]) if n})

    @property
    def periodic(self):
        t = self._t
        return [[p.irq, p.period, p.left] for p in t.periodic[:t.nperiodic]]

    @property
    def events(self):
        t = self._t
        return [[e.counts, self._fns.get(e.id)] for e in t.events[:t.nevents]]

    # ---- register access from Python (Machine(hw_in_python=True), first touch of a page) ----
    def read(self, addr, size):
        v = ctypes.c_uint32()
        return v.value if self._cc.lib.gx_timer_read(self._mp, addr, ctypes.byref(v)) else None

    def write(self, addr, size, value):
        self._cc.lib.gx_timer_write(self._mp, addr, value & 0xFFFFFFFF)


class Ccore:
    """One machine's C side. Built by gx8smp.Machine before its devices and cores."""
    HOOKS = HOOKS

    def __init__(self, machine, uclib, consts, hw_in_python=False):
        """consts: the names of gx8smp the C side needs (register ids, addresses).
        hw_in_python: every register access is handed to Python (the interrupt controller's
        too), so machine.mmio counts them all; for exploring, slower."""
        self.m = machine
        self.lib = lib = load()
        self.hw_in_python = hw_in_python
        self.state = GxState()
        self.state.ncores = machine.ncores
        self._mem = ctypes.create_string_buffer(lib.gx_machine_size())
        self.mp = ctypes.addressof(self._mem)
        self._py_hw = PY_HW(self._on_py_hw)
        self._py_event = PY_EVENT(self._on_py_event)
        self._py_page = PY_PAGE(self._on_py_page)
        self._kept = None               # an exception from a timer event's callable
        wrong = os.environ.get('GX8_CCORE_WRONG', '')
        self.config = GxConfig(
            _addr(uclib.uc_emu_start), _addr(uclib.uc_emu_stop), _addr(uclib.uc_reg_read),
            _addr(uclib.uc_reg_write), _addr(self._py_hw), _addr(self._py_event), _addr(self._py_page),
            consts['reg_cpsr'], consts['reg_spsr'], consts['reg_lr'], consts['reg_pc'], consts['reg_r0'],
            consts['irq_vector'], consts['sched_next'], consts['ram_size'], consts['bytes_per_insn'],
            CGic.BASE, CGic.END, CTimers.BASE, CTimers.END, CTimers.IRQ_TABLE,
            0 if hw_in_python else IN_C_GIC | IN_C_TIMERS,
            (1 if wrong == 'ack' else 0) | (2 if os.environ.get('GX8_HW_WRONG') == 'store' else 0)
            | (4 if os.environ.get('GX8_TLB_WRONG') == 'it' else 0))
        lib.gx_init(self.mp, ctypes.byref(self.state), ctypes.addressof(machine.ram), ctypes.byref(self.config), 1)
        self._uclib = uclib
        self._ctx = {}                  # core number -> address of its gx_core_ctx
        self._regions = {}              # (core number, page) -> its GxRegion, kept alive here

    # ---- set-up ----
    def core_setup(self, core, budget):
        self._ctx[core.n] = self.lib.gx_core_setup(self.mp, core.n, core.uc._uch, ctypes.addressof(budget))

    def hook_add(self, core, htype, name, begin=1, end=0):
        """Put the C function that stands for Core.<name> into the core's hook list."""
        handle = ctypes.c_size_t()
        err = self._uclib.uc_hook_add(core.uc._uch, ctypes.byref(handle), htype,
                                      ctypes.c_void_p(_addr(getattr(self.lib, HOOKS[name]))),
                                      ctypes.c_void_p(self._ctx[core.n]),
                                      ctypes.c_uint64(begin), ctypes.c_uint64(end))
        if err:
            raise RuntimeError('C hook %s: unicorn error %d' % (name, err))

    def mmio_map(self, core, page, buf):
        """Core._map_hw with the C core: the page becomes a callback region of this core,
        answered by gx_mmio_read / gx_mmio_write. buf: the page's buffer (machine.hw_page)."""
        r = GxRegion(self._ctx[core.n], ctypes.addressof(buf), page, 0)
        self._regions[(core.n, page)] = r
        user = ctypes.c_void_p(ctypes.addressof(r))
        err = self._uclib.uc_mmio_map(core.uc._uch, ctypes.c_uint64(page), ctypes.c_size_t(0x1000),
                                      ctypes.c_void_p(_addr(self.lib.gx_mmio_read)), user,
                                      ctypes.c_void_p(_addr(self.lib.gx_mmio_write)), user)
        if err:
            raise RuntimeError('C core: callback region at %#x: unicorn error %d' % (page, err))

    def skip_write(self, core, addr):
        self.lib.gx_skip_write(self.mp, core.n, addr)

    def set_page(self, page, buf):
        if not self.lib.gx_set_page(self.mp, page, ctypes.addressof(buf)):
            raise RuntimeError('C core: too many register pages')

    def sync(self, extra_addresses=()):
        """Tell the C side which register accesses Python must see: the ranges of
        machine.devices (not those of the interrupt controller and the timers, which are
        done in C) and the single addresses in machine.pins and `extra_addresses`
        (gx8boot.MMIO_READS). Called again whenever one of them changes."""
        m = self.m
        if self.hw_in_python:
            ranges, special = [(0, 0xFFFFFFFF)], [0xFFFFFFFF]
        else:
            ours = [(type(d).BASE, type(d).END, d) for d in (m.gic, getattr(m, 'timers', None)) if d is not None]
            for base, end, dev in ours:
                # Machine.device() takes the FIRST entry that holds an address; the C side
                # answers these ranges itself, so nothing may stand before them or overlap
                first = next(((lo, hi, d) for lo, hi, d in m.devices if lo < end and hi > base), None)
                if first is not None and (first[2] is not dev or sum(1 for lo, hi, d in m.devices if lo < end and hi > base) != 1):
                    raise RuntimeError('a device range overlaps %#x-%#x, which the C core answers itself: '
                                       "use Machine(core='py') or hw_in_python=True" % (base, end))
            ranges = [(lo, hi) for lo, hi, dev in m.devices if not any(dev is d for _b, _e, d in ours)]
            special = sorted(set(m.pins) | set(extra_addresses))
        n = len(ranges)
        lo, hi = (ctypes.c_uint32 * n)(*[r[0] for r in ranges]), (ctypes.c_uint32 * n)(*[r[1] for r in ranges])
        sp = (ctypes.c_uint32 * len(special))(*special)
        if not self.lib.gx_set_ranges(self.mp, lo, hi, n) or not self.lib.gx_set_special(self.mp, sp, len(special)):
            raise RuntimeError('C core: too many device ranges (%d) or pin addresses (%d)' % (n, len(special)))
        self.synced = (len(m.devices), len(special))

    # ---- while running ----
    def fail(self, uc, exc):
        """An exception in one of our callbacks: keep it where Unicorn's binding keeps its
        own, stop the engine; CCore.turn raises it."""
        if uc._hook_exception is None:
            uc._hook_exception = exc
        self.lib.gx_py_error(self.mp)
        uc.emu_stop()

    def _on_py_hw(self, n, is_write, addr, size, value):
        core = self.m.cores[n]
        try:
            self.m.cur = core
            if is_write:
                core._on_hw_write(core.uc, 0, addr, size, value, None)
            else:
                core._on_hw_read(core.uc, 0, addr, size, 0, None)
        except BaseException as e:      # noqa: B902 - as in unicorn's own uccallback
            self.fail(core.uc, e)

    def _on_py_page(self, n, vaddr, access):
        """gx_hook_tlb met a page this core has not mapped: Core._first_touch maps it."""
        core = self.m.cores[n]
        try:
            self.m.cur = core
            core._first_touch(vaddr)
            return 1
        except BaseException as e:      # noqa: B902 - as in unicorn's own uccallback
            self.fail(core.uc, e)
            return 0

    def page_mapped(self, core, page):
        """Core has put `page` into its address space (gx_hook_tlb asks nobody for it then)."""
        self.lib.gx_page_mapped(self.mp, core.n, page)

    def fills(self):
        return self.lib.gx_fills(self.mp)

    def _on_py_event(self, n):
        try:
            self.m.timers.call_event(n)
        except BaseException as e:      # noqa: B902 - kept, raised by CTimers.advance
            if self._kept is None:
                self._kept = e
            self.lib.gx_py_error(self.mp)

    def raise_kept(self):
        exc, self._kept = self._kept, None
        raise exc if exc is not None else RuntimeError('C core: a timer callback failed')

    def check(self):
        """Raise if a fixed-size table of the C side was too small (see LIM_* there)."""
        lim = self.state.limit
        if lim:
            raise RuntimeError('C core limit reached: %s. From here it may differ from the Python core.' % (
                '; '.join(text for bit, text in LIMITS.items() if lim & bit)))

    def missed(self):
        s = self.state
        return [tuple(s.missed[i][:]) for i in range(s.nmissed)]

    # ---- saved states (snapshot.py) ----
    def dump(self):
        return bytes(self.state)

    def restore(self, blob, keep=()):
        """Put a saved state block back. keep: parts left as they are ('gic', 'timers'), only
        for the test that wants to see a broken load."""
        if len(blob) != ctypes.sizeof(self.state):
            raise ValueError('saved C state has another size')
        old = bytes(self.state)
        if blob[:8] != old[:8]:
            raise ValueError('saved C state has another version')
        new = bytearray(blob)
        for name in keep:
            f = getattr(GxState, name, None)
            if f is not None:
                new[f.offset:f.offset + f.size] = old[f.offset:f.offset + f.size]
        ctypes.memmove(ctypes.addressof(self.state), bytes(new), len(new))
