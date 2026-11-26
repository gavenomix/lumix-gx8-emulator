"""Why is a function never reached? Walk up its callers (static call graph) and run the boot
with a hook on every function found. Prints each level with RAN / never, so the "frontier" shows:
a function that runs but whose callee on the path does not.

Offline. Run:  python -P tools/emu/frontier.py <hex target> [levels] [turns] [irq,irq...]
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import gx8smp  # noqa: E402
# tools/re holds a script called dis.py; keep it behind the standard library on the path
sys.path.append(os.path.join(os.path.dirname(__file__), '..', 're'))
import funcs  # noqa: E402
from unicorn import UC_HOOK_CODE  # noqa: E402


def main():
    target = int(sys.argv[1], 16)
    levels = int(sys.argv[2]) if len(sys.argv) > 2 else 5
    turns = int(sys.argv[3]) if len(sys.argv) > 3 else 2500
    irqs = [int(x) for x in sys.argv[4].split(',')] if len(sys.argv) > 4 else []
    ix = funcs.Index()
    start = ix.enclosing(target)
    tree, seen, cur = [], {start}, [start]
    edges = {}
    for _ in range(levels):
        nxt = []
        for f in cur:
            for site in ix.callers(f):
                p = ix.enclosing(site)
                edges.setdefault(f, []).append((p, site))
                if p not in seen:
                    seen.add(p)
                    nxt.append(p)
        tree.append(cur)
        cur = nxt
        if not cur:
            break
    tree.append(cur)
    m = gx8smp.Machine()
    for q in irqs:
        m.timers.add_periodic(q, 450000)
    hits = {}
    sites = {s for f in edges for _, s in edges[f]}

    def mk(c):
        def h(uc, a, s, _):
            hits[a] = hits.get(a, 0) + 1
        for a in seen | sites:
            c.uc.hook_add(UC_HOOK_CODE, h, begin=a, end=a)
    for c in m.cores:
        mk(c)
    m.run(turns)
    for lvl, fs in enumerate(tree):
        for f in fs:
            print('%s%#x  %s' % ('  ' * lvl, f, 'RAN x%d' % hits[f] if f in hits else 'never'))
            for p, site in edges.get(f, []):
                print('%s    called at %#x (in %#x)  %s' % (
                    '  ' * lvl, site, p, 'site reached x%d' % hits[site] if site in hits else 'site never reached'))


if __name__ == '__main__':
    main()
