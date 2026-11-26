"""Saved states for the Stage-3 emulator: stop a run, keep everything, go on from there later.

Why: a boot to "buttons ready" takes tens of seconds; a saved state is loaded in a few.

How it works. A state is loaded INTO a machine that was built the normal way (same options,
same experiments attached), so every hook and every Python object already exists; loading
only overwrites what they hold:
  * RAM (256 MB, zlib) and the hardware register pages;
  * each core: Unicorn's own CPU context (all registers, banked ones, coprocessor state) and
    our flags (asleep / running, pages mapped on first touch);
  * the device models and experiments ("roots", see machine_roots): their attributes are
    pickled in one go; references between them, to the machine and to the cores are kept as
    names and tied to the live objects again on loading. Containers are filled in place, so
    hooks that hold on to a list or dict keep seeing the right one;
  * the NAND chip: only the pages that differ from the image file it was built from.
  * with the C core (gx8smp.Machine(core='c')): its state block (interrupt controller,
    timers, core flags) as bytes, in one piece. The objects that stand for those parts in Python
    (gx8ccore.CGic, ...) say with SNAPSHOT_KEEP which of their attributes are still pickled.
A state belongs to one emulator version, one kind of core and one chip image: save() stores
a key made from the sources in this folder (the C source too, for the C core) and the
image's size and date, load() refuses another key.

What is NOT in a state: Unicorn's translated code (rebuilt as it runs; the block budget makes
the stopping points independent of it, see gx8smp.native_stub) and anything a hook keeps in a
local variable of a closure. A callable waiting in the timer queue must be a bound method or
a functools.partial of one, not a lambda.

Test: test_snapshot.py (a run that was saved and loaded must end exactly like one that was
not; it fails when a part is left out).
[EMU] only: a state is a state of our emulator, nothing of the camera's.

Use:  import snapshot; snapshot.save(path, machine [, extra_roots, extra]);
      snapshot.load(path, machine [, extra_roots]) -> the `extra` object that was saved
"""
import collections
import ctypes
import glob
import hashlib
import io
import os
import pickle
import sys
import types
import zlib

sys.path.insert(0, os.path.dirname(__file__))
import gx8smp  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
FORMAT = 1
MACHINE_SKIP = {'ram', '_hw', 'cores', 'devices', 'unmask', 'mpidr', 'wfi', 'log_sites', '_cc'}
CORE_KEEP = ('state', 'why', 'insns', 'irqs_taken', '_wfi', '_mrc', '_pages', '_dyn', 'seen',
             'last_blocks')


def source_key(nand_path=None, core='py'):
    """Changes when the chip image changes, or the source of any module of this folder that
    the running program has loaded (the same program loads the same ones when it saves and
    when it loads; files it does not use do not matter), or the kind of core (a state of
    the C core holds its state block, one of the Python core the Python objects), or, for
    the C core, its C source."""
    h = hashlib.sha256(b'%d' % FORMAT)
    h.update(('core=%s' % core).encode())
    if core == 'c':
        import gx8ccore
        h.update(gx8ccore.source_hash().encode())
    used = {os.path.abspath(f) for f in (getattr(mod, '__file__', None) for mod in list(sys.modules.values())) if f}
    for fn in sorted(glob.glob(os.path.join(HERE, '*.py'))):
        if os.path.basename(fn).startswith('test_') or os.path.abspath(fn) not in used:
            continue
        h.update(os.path.basename(fn).encode())
        h.update(open(fn, 'rb').read().replace(b'\r\n', b'\n'))
    if nand_path and os.path.exists(nand_path):
        st = os.stat(nand_path)
        h.update(repr((os.path.basename(nand_path), st.st_size, int(st.st_mtime))).encode())
    return h.hexdigest()[:24]


def machine_roots(m):
    """The objects whose attributes make up the machine's state, by name."""
    roots = {'machine': m, 'gic': m.gic, 'timers': m.timers, 'serial': m.serial,
             'power_chip': m.power_chip, 'uarts': m.uarts, 'i2c': m.i2c, 'sd': m.sd}
    if m.dial_adc is not None:
        roots['dial_adc'] = m.dial_adc
    if m.nand is not None:
        roots['nand'] = m.nand
        roots['nand_ctl'] = m.nand.ctl
    for i, (_lo, _hi, dev) in enumerate(m.devices):          # anything else in the device list
        if not any(dev is r for r in roots.values()):
            roots['device%d_%s' % (i, type(dev).__name__)] = dev
    return roots


def _ours(obj):
    mod = type(obj).__module__
    return hasattr(obj, '__dict__') and not isinstance(obj, type) and (
        mod == '__main__' or os.path.exists(os.path.join(HERE, mod.split('.')[0] + '.py')))


def _state_dict(name, obj, m):
    skip = MACHINE_SKIP if obj is m else ()
    keep = getattr(obj, 'SNAPSHOT_KEEP', None)      # set: only these (the rest is C state)
    out = {}
    for k, v in obj.__dict__.items():
        if k in skip or isinstance(v, (types.FunctionType, types.ModuleType)) or (keep is not None and k not in keep):
            continue                    # closures made at build time exist again after a build
        if obj is getattr(m, 'nand', None) and k in ('nand', 'tm'):
            continue                    # the page store is saved as a difference, see _nand_delta
        out[k] = v
    return out


def _nand_delta(m, base_path):
    """Pages that differ from the image file: {page: bytes, or None for 'now blank'}."""
    store = m.nand.nand
    tm = m.nand.tm
    blank = b'\xff' * tm.PAGE
    delta = {}
    seen = set()
    with open(base_path, 'rb') as f:
        n = 0
        while True:
            raw = f.read(tm.PAGE)
            if len(raw) < tm.PAGE:
                break
            cur = store.pages.get(n)
            if cur is None:
                if raw != blank:
                    delta[n] = None
            elif cur != raw:
                delta[n] = bytes(cur)
            seen.add(n)
            n += 1
    for n, cur in store.pages.items():
        if n not in seen:
            delta[n] = bytes(cur)
    return delta


class _Pickler(pickle.Pickler):
    def __init__(self, f, m, roots):
        super().__init__(f, protocol=pickle.HIGHEST_PROTOCOL)
        self.m = m
        self.names = {id(o): n for n, o in roots.items()}
        self.store = m.nand.nand if m.nand is not None else None

    def persistent_id(self, obj):
        if obj is self.m:
            return ('machine',)
        n = self.names.get(id(obj))
        if n is not None:
            return ('root', n)
        if isinstance(obj, gx8smp.Core):
            return ('core', obj.n)
        if obj is self.m.ram:
            return ('ram',)
        if self.store is not None and obj is self.store:
            return ('nand_store',)
        if isinstance(obj, types.ModuleType):
            return ('module', obj.__name__)
        return None


class _Unpickler(pickle.Unpickler):
    def __init__(self, f, m, roots):
        super().__init__(f)
        self.m, self.roots = m, roots

    def persistent_load(self, pid):
        kind = pid[0]
        if kind == 'machine':
            return self.m
        if kind == 'root':
            return self.roots[pid[1]]
        if kind == 'core':
            return self.m.cores[pid[1]]
        if kind == 'ram':
            return self.m.ram
        if kind == 'nand_store':
            return self.m.nand.nand
        if kind == 'module':
            return sys.modules[pid[1]]
        raise pickle.UnpicklingError('unknown reference %r' % (pid,))


def assign(old, new):
    """Give back an object equal to `new`, re-using `old` and what it holds wherever the types
    match, so that references kept elsewhere (hooks, other objects) stay valid."""
    if old is new or type(old) is not type(new):
        return new
    if isinstance(old, dict):
        for k in [k for k in old if k not in new]:
            del old[k]
        for k, v in new.items():
            old[k] = assign(old[k], v) if k in old else v
        if list(old) != list(new):                   # same order as saved: runs iterate these
            items = [(k, old[k]) for k in new]
            old.clear()
            old.update(items)
        return old
    if isinstance(old, list):
        if len(old) == len(new):
            for i, v in enumerate(new):
                old[i] = assign(old[i], v)
        else:
            old[:] = new
        return old
    if isinstance(old, set):
        old.clear()
        old.update(new)
        return old
    if isinstance(old, collections.deque):
        old.clear()
        old.extend(new)
        return old
    if _ours(old):
        assign(old.__dict__, new.__dict__)
        return old
    return new


def save(path, m, extra_roots=None, extra=None, key=None):
    """Write the machine's state to `path`. extra_roots: more objects to keep the same way
    (name -> object, e.g. the bench rig and its call log); extra: any picklable object, handed
    back by load()."""
    roots = machine_roots(m)
    roots.update(extra_roots or {})
    nand_path = getattr(m.nand, 'image_path', None) if m.nand is not None else None
    buf = io.BytesIO()
    try:
        _Pickler(buf, m, roots).dump({
            'roots': {n: _state_dict(n, o, m) for n, o in roots.items()},
            'cores': [dict({k: getattr(c, k) for k in CORE_KEEP}, context=c.uc.context_save())
                      for c in m.cores],
            'extra': extra})
    except (pickle.PicklingError, TypeError, AttributeError) as e:
        raise RuntimeError('this machine cannot be saved right now: %s (a lambda in the timer '
                           'queue, or an object snapshot.py does not know?)' % e) from e
    head = {'format': FORMAT, 'key': key or source_key(nand_path, m.core_kind), 'turn': m.turn,
            'clock': m.timers.clock, 'ncores': m.ncores,
            'ccore': m._cc.dump() if m._cc else None,
            'hw': {page: bytes(b) for page, b in m._hw.items()},
            'nand_delta': _nand_delta(m, nand_path) if nand_path else None,
            'state': buf.getvalue()}
    tmp = path + '.tmp'
    with open(tmp, 'wb') as f:
        pickle.dump(head, f, protocol=pickle.HIGHEST_PROTOCOL)
        f.write(zlib.compress(bytes(m.ram), 1))
    os.replace(tmp, path)
    return head['key']


def peek(path):
    """(key, turn, clock) of a state file, or None if it cannot be read."""
    try:
        with open(path, 'rb') as f:
            h = pickle.load(f)
        return h['key'], h['turn'], h['clock']
    except Exception:
        return None


def load(path, m, extra_roots=None, key=None, skip_roots=()):
    """Put the state in `path` into the machine `m`, which must have been built the same way
    as the one that was saved. Returns the `extra` object. skip_roots: names left as they are
    (only for the test that wants to see a broken load)."""
    with open(path, 'rb') as f:
        head = pickle.load(f)
        ram = zlib.decompress(f.read())
    nand_path = getattr(m.nand, 'image_path', None) if m.nand is not None else None
    want = key or source_key(nand_path, m.core_kind)
    if head['format'] != FORMAT or head['key'] != want:
        raise ValueError('state %s was made by another emulator version, kind of core or chip image' % path)
    if head['ncores'] != m.ncores or len(ram) != gx8smp.RAM_SIZE or (head.get('ccore') is None) != (m._cc is None):
        raise ValueError('state %s does not fit this machine' % path)
    roots = machine_roots(m)
    roots.update(extra_roots or {})
    ctypes.memmove(ctypes.addressof(m.ram), ram, len(ram))
    for page, data in head['hw'].items():
        ctypes.memmove(ctypes.addressof(m.hw_page(page)), data, len(data))
    if head['nand_delta'] is not None:
        pages = m.nand.nand.pages
        for n, raw in head['nand_delta'].items():
            if raw is None:
                pages.pop(n, None)
            else:
                pages[n] = raw
    data = _Unpickler(io.BytesIO(head['state']), m, roots).load()
    missing = [n for n in data['roots'] if n not in roots]
    if missing:
        raise ValueError('state %s has parts this machine lacks: %s' % (path, missing))
    for name, d in data['roots'].items():
        if name not in skip_roots:
            live = roots[name].__dict__         # attributes that were not saved stay as built
            for k, v in d.items():
                live[k] = assign(live[k], v) if k in live else v
    if m._cc:
        m._cc.restore(head['ccore'], keep=skip_roots)
    for c, st in zip(m.cores, data['cores']):
        for page in st['_pages']:
            if page not in c._pages:
                c._map_hw(page)
        for k in CORE_KEEP:
            setattr(c, k, st[k])
        c.uc.context_restore(st['context'])
        c._pend = m.gic.pending[c.n]                 # the hooks test this very object
        c._irq_at = c._ret_at = None
        c._pass = False
    m.cur = None
    return data['extra']
