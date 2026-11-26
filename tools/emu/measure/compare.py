"""Real frames: is the quick painter's canvas the same as the reference's, every pixel?

Replays ALL frames of the recordings through three painters side by side:
  head   the painter as committed (ref/vgrender_head.py = `git show HEAD:tools/emu/vgrender.py`)
  ref    the working tree's vgrender.Renderer with fast = False
  fast   the working tree's vgrender.Renderer with fast = True
After every frame: img (float32 RGBA, the whole 1024 x 768) of fast and of ref must equal
head's bit for bit (np.array_equal on the raw bytes, so even a float32 one step off counts),
the painted / skipped / notes counters must agree, and the decoded PNG that save() writes
must equal head's picture. An exception inside a call is counted the way the bench's worker
does - and compared too, so a quick way that crashes does not pass as quick.

Run: C:/Python314/python -P compare.py explore.pkl explore2.pkl explore3.pkl [--no-png]
"""
import importlib.util
import io
import os
import pickle
import sys
import time

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
EMU = os.path.normpath(os.path.join(HERE, '..'))
MEAS = os.path.join(HERE, '..', 'measure')


def load_head():
    spec = importlib.util.spec_from_file_location('vgrender_head', os.path.join(HERE, 'ref', 'vgrender_head.py'))
    mod = importlib.util.module_from_spec(spec)
    sys.modules['vgrender_head'] = mod
    spec.loader.exec_module(mod)
    return mod


class Unp(pickle.Unpickler):
    """Loads a painter state with the Renderer class of a chosen module."""

    def __init__(self, f, mod):
        super().__init__(f)
        self.mod = mod

    def find_class(self, module, name):
        if module == 'vgrender':
            return getattr(self.mod, name)
        return super().find_class(module, name)


def same(a, b):
    return a.shape == b.shape and a.tobytes() == b.tobytes()


def main():
    sys.path.insert(0, EMU)
    import numpy as np
    from PIL import Image
    import vgrender
    head = load_head()
    png = '--no-png' not in sys.argv
    crop, bg = (0, 0, 720, 480), (48, 48, 48)
    total = bad = 0
    for fn in [a for a in sys.argv[1:] if not a.startswith('--')]:
        d = pickle.load(open(os.path.join(MEAS, fn), 'rb'))
        rs = {}
        for name, mod in (('head', head), ('ref', vgrender), ('fast', vgrender)):
            if d['blob'] is not None:
                rs[name] = Unp(io.BytesIO(d['blob']), mod).load()[0]
            else:
                rs[name] = mod.Renderer(1024, 768)
        rs['ref'].fast, rs['fast'].fast = False, True
        assert type(rs['head']).__module__ == 'vgrender_head' and not hasattr(rs['head'], 'fast')
        t = dict.fromkeys(rs, 0.0)
        nbad = 0
        for i, (phase, clk, recs) in enumerate(d['frames']):
            for name, r in rs.items():
                t0 = time.perf_counter()
                for rec in recs:
                    try:
                        r.call(rec)
                    except Exception as e:
                        r.skipped['error: %s' % type(e).__name__] += 1
                t[name] += time.perf_counter() - t0
            h = rs['head']
            why = []
            for name in ('ref', 'fast'):
                r = rs[name]
                if not same(r.img, h.img):
                    ne = (r.img != h.img).any(axis=2)
                    why.append('%s: %d pixels differ (largest difference %.3g)' % (
                        name, int(ne.sum()), float(np.abs(r.img - h.img).max())))
                for what in ('painted', 'skipped', 'notes'):
                    if dict(getattr(r, what)) != dict(getattr(h, what)):
                        why.append('%s: %s differs: %s / %s' % (name, what, dict(getattr(r, what)), dict(getattr(h, what))))
                if png:
                    b1, b2 = io.BytesIO(), io.BytesIO()
                    b1.name = b2.name = 'screen.png'
                    r.save(b1, crop=crop, bg=bg)
                    h.save(b2, crop=crop, bg=bg)
                    p1 = np.asarray(Image.open(io.BytesIO(b1.getvalue())).convert('RGB'))
                    p2 = np.asarray(Image.open(io.BytesIO(b2.getvalue())).convert('RGB'))
                    if b1.getvalue()[:8] != b'\x89PNG\r\n\x1a\n' or not same(p1, p2):
                        why.append('%s: the PNG differs' % name)
            total += 1
            if why:
                nbad += 1
                if nbad <= 5:
                    print('   %s frame %d (%s): %s' % (fn, i, phase, '; '.join(why)))
        bad += nbad
        print('%s: %d frames compared, %d differ. Paint time head %.1f s, ref %.1f s, fast %.1f s. painted %s skipped %s' % (
            fn, len(d['frames']), nbad, t['head'], t['ref'], t['fast'], dict(rs['fast'].painted), dict(rs['fast'].skipped)))
    print('TOTAL: %d frames compared (fast and reference, each against the committed painter: whole float canvas, '
          'counters%s), %d differ' % (total, ', decoded PNG' if png else '', bad))
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
