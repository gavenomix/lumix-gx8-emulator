"""GX8 NAND chunk ECC (IC6003, layout B) — learned from the owner's raw dump, offline only.

Findings (2026-11-18, notes/full_dump_run_2026-11-18.md "ECC"):
  page 0x840 = chunk0 [512 data][8 tag][13 ECC][1 pad]  (0x216)
               chunk1..3 [512 data][1 marker 0xFF][13 ECC] (0x20E each)
  ECC = 104-bit cyclic code over GF(2^13) (shift operator has order 8191), message bits fed
  byte-ascending, MSB first. Column of a data bit at distance d from the data's end = Y[d]
  (Y[k+1] = B Y[k]) in every chunk. Chunk0's 8 tag bytes sit at Y[8127..8190] (= -64..-1 mod 8191,
  i.e. cyclically just before the data); seen directly for 10 of the 64 tag bits, rest by structure.
  ECC is affine: ECC = sum(columns of set bits) XOR const (const differs per chunk kind).
  Erased chunks (all 0xFF incl. ECC) are skipped, as the controller does.

usage:
  python -P gx8ecc.py learn IMAGE              -> writes ecc_model.json next to this file
  python -P gx8ecc.py check IMAGE [--fix OUT]  -> syndrome of every chunk; single-bit fixes -> OUT
  python -P gx8ecc.py selftest
Reads only files. Never touches the camera."""
import json
import os
import random
import sys

PAGE = 0x840
PAGES = 65536
STARTS = (0, 0x216, 0x424, 0x632)
W = 104                               # parity bits
KINDS = {0: (520, 520), 1: (512, 513)}  # kind -> (message bytes, ECC offset in chunk)
MODEL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ecc_model.json")


def msg_int(b):
    """Message bytes -> int with feed order MSB-first, byte ascending: first-fed bit = top bit."""
    return int.from_bytes(b, "big")


def ecc_int(b):
    return int.from_bytes(b, "little")


def chunk_iter(img, kind):
    ml, eo = KINDS[kind]
    for p in range(len(img) // PAGE):
        for c in ((0,) if kind == 0 else (1, 2, 3)):
            o = p * PAGE + STARTS[c]
            yield p, c, o, img[o:o + ml], img[o + eo:o + eo + 13]


def erased(d, e):
    return d.count(255) == len(d) and e.count(255) == len(e)


# ---- learning: affine GF(2) map, retried until a clean basis (an error sample poisons it) ----
def _learn_affine(samples, nbits, seed, extra=3000):
    const_bit = 1 << nbits
    basis, inc, red = {}, 0, 0
    s = samples[:]
    random.Random(seed).shuffle(s)
    for vin, vout in s:
        vin |= const_bit
        while vin:
            piv = vin.bit_length() - 1
            if piv in basis:
                bi, bo = basis[piv]
                vin ^= bi
                vout ^= bo
            else:
                basis[piv] = (vin, vout)
                break
        else:
            red += 1
            inc += bool(vout)
        if red >= extra:
            break
    return basis, inc, red


def _solve(basis, x):
    """Image of x (must lie in the span) through the learned map."""
    v = 0
    while x:
        p = x.bit_length() - 1
        bi, bo = basis[p]
        x ^= bi
        v ^= bo
    return v


def learn(img):
    s1 = [(msg_int(d), ecc_int(e)) for _, _, _, d, e in chunk_iter(img, 1) if not erased(d, e)]
    for seed in range(1, 200):
        basis, inc, red = _learn_affine(s1, 4096, seed)
        if len(basis) == 4097 and inc <= red // 500:
            break
    else:
        raise SystemExit("no clean basis found")
    # columns by distance from the END of the message (d = 0 -> last-fed bit = int bit 0)
    cols = [_solve(basis, 1 << d) for d in range(4096)]
    const1 = _solve(basis, 1 << 4096)
    # shift operator B: col[d+1] = B col[d]; learn it from the consecutive pairs
    sb = {}
    for d in range(4095):
        u, v = cols[d], cols[d + 1]
        while u:
            p = u.bit_length() - 1
            if p in sb:
                u ^= sb[p][0]
                v ^= sb[p][1]
            else:
                sb[p] = (u, v)
                break
        else:
            if v:
                raise SystemExit("columns are not shift-structured")
    B = [_solve(sb, 1 << i) for i in range(W)]
    # chunk 0: data columns = Y[0..4095], tag columns = Y[8127..8190]; constant by majority vote
    Y = cols + []
    while len(Y) < 8191:
        Y.append(apply(B, Y[-1]))
    ext = [Y[(d - 64) % 8191] for d in range(4160)]
    from collections import Counter
    c0 = Counter()
    for _, _, _, d, e in chunk_iter(img, 0):
        if not erased(d, e):
            c0[ecc_int(e) ^ syn_lin(ext, msg_int(d))] += 1
            if sum(c0.values()) >= 2000:
                break
    const0, votes = c0.most_common(1)[0]
    model = {"note": "GX8 NAND chunk ECC, learned 2026-11-18 from the owner's dump; not private",
             "last_col": hex(cols[0]), "B": [hex(x) for x in B],
             "const": {"0": hex(const0), "1": hex(const1)},
             "learn": {"seed": seed, "redundant": red, "inconsistent": inc,
                       "const0_votes": f"{votes}/{sum(c0.values())}"}}
    return model


def apply(A, x):
    r, i = 0, 0
    while x:
        if x & 1:
            r ^= A[i]
        x >>= 1
        i += 1
    return r


def syn_lin(cols, m):
    """Linear part: XOR of the columns of the set message bits (bit d of m = distance d from end)."""
    r, d = 0, 0
    while m:
        low = m & -m
        d = low.bit_length() - 1
        r ^= cols[d]
        m ^= low
    return r


class Code:
    def __init__(self, model):
        self.B = [int(x, 16) for x in model["B"]]
        self.const = {int(k): int(v, 16) for k, v in model["const"].items()}
        Y = [int(model["last_col"], 16)]
        while len(Y) < 8191:
            Y.append(apply(self.B, Y[-1]))
        # columns by distance d from the message end: kind 1 = data only, kind 0 = data || tag
        self.cols = {1: Y[:4096], 0: [Y[(d - 64) % 8191] for d in range(4160)]}
        # byte tables: tbl[kind][k][v] = contribution of byte value v at byte position k from the end
        self.tbl = {}
        for kind, cols in self.cols.items():
            rows = []
            for k in range(len(cols) // 8):
                row = [0] * 256
                for bit in range(8):
                    c = cols[k * 8 + bit]
                    for v in range(256):
                        if (v >> bit) & 1:
                            row[v] ^= c
                rows.append(row)
            self.tbl[kind] = rows
        self.lookup = {}

    def ecc(self, kind, msg):
        r = self.const[kind]
        n = len(msg)
        t = self.tbl[kind]
        for i, v in enumerate(msg):
            r ^= t[n - 1 - i][v]
        return r

    def single(self, kind, syn):
        """Syndrome -> ('msg', byte, bit) or ('ecc', byte, bit) for a single-bit error, else None."""
        if kind not in self.lookup:
            n = KINDS[kind][0]
            lk = {}
            for d in range(n * 8):
                lk[self.cols[kind][d]] = ("msg", n - 1 - d // 8, d % 8)
            for j in range(W):
                lk.setdefault(1 << j, ("ecc", j // 8, j % 8))
            self.lookup[kind] = lk
        return self.lookup[kind].get(syn)


class BCH8:
    """Full t = 8 decoder for the chunk code (proof: tools/nand/bch_strength.py).
    Positions in the cyclic code (exponents of x mod g, period 8191), found from the model:
    data bit at distance d from the data end -> d (0..4095); chunk-0 tag bits -> 8127..8190;
    ECC bit k (int bit of the 13 stored bytes) -> pk[k] (8023..8126)."""
    N, M, P = 8191, 13, (1 << 13) | 0b11011          # GF(2^13), x^13+x^4+x^3+x+1 (primitive)

    def __init__(self, code):
        self.code = code
        Y = code.cols[1]
        # minimal polynomial g of the shift operator (Berlekamp-Massey over GF(2))
        v, seq = Y[0], []
        for _ in range(4 * 104):
            seq.append(v & 1)
            v = apply(code.B, v)
        C, L = self._bm2(seq)
        self.L = L
        self.g = sum(c << (L - i) for i, c in enumerate(C))
        # T^-1 : syndrome vector -> remainder polynomial (x^d -> Y[d] for d < 104)
        self.rows = {}
        for d in range(104):
            u, w = Y[d], 1 << d
            while u:
                piv = u.bit_length() - 1
                if piv in self.rows:
                    u ^= self.rows[piv][0]
                    w ^= self.rows[piv][1]
                else:
                    self.rows[piv] = (u, w)
                    break
        xp, a = {}, 1
        for q in range(self.N):
            xp[a] = q
            a = self._pmod(a << 1)
        self.pk = [xp[self._tinv(1 << k)] for k in range(104)]
        # field tables + a primitive beta with beta^1..beta^16 all roots of g
        self.exp, self.log = [0] * (2 * self.N), [0] * (self.N + 1)
        a = 1
        for i in range(self.N):
            self.exp[i] = self.exp[i + self.N] = a
            self.log[a] = i
            a <<= 1
            if a >> self.M:
                a ^= self.P
        roots = {i for i in range(self.N) if self._peval(self.g, i) == 0}
        self.r = next(r for r in sorted(roots)
                      if all((j * r) % self.N in roots for j in range(1, 17)))
        self.pos = {1: [(q, ("msg", 511 - q // 8, q % 8)) for q in range(4096)],
                    0: [(q, ("msg", 519 - (q + 64) // 8, (q + 64) % 8)) for q in range(4096)]
                       + [(q, ("msg", 519 - (q - 8127) // 8, (q - 8127) % 8)) for q in range(8127, 8191)]}
        for kind in (0, 1):
            self.pos[kind] += [(self.pk[k], ("ecc", k // 8, k % 8)) for k in range(104)]

    @staticmethod
    def _bm2(s):
        C, Bp, L, m = [1], [1], 0, 1
        for n in range(len(s)):
            d = s[n]
            for i in range(1, L + 1):
                d ^= C[i] & s[n - i]
            if not d:
                m += 1
                continue
            T = C[:]
            C = C + [0] * max(0, len(Bp) + m - len(C))
            for i, c in enumerate(Bp):
                C[i + m] ^= c
            if 2 * L <= n:
                L, Bp, m = n + 1 - L, T, 1
            else:
                m += 1
        return C[:L + 1], L

    def _pmod(self, a):
        while a.bit_length() - 1 >= self.L:
            a ^= self.g << (a.bit_length() - 1 - self.L)
        return a

    def _tinv(self, s):
        w = 0
        while s:
            piv = s.bit_length() - 1
            s ^= self.rows[piv][0]
            w ^= self.rows[piv][1]
        return w

    def _mul(self, a, b):
        return self.exp[self.log[a] + self.log[b]] if a and b else 0

    def _peval(self, poly, i):                        # poly(gamma^i), GF(2) coefficients
        r, k = 0, poly.bit_length() - 1
        while k >= 0:
            r = self.exp[self.log[r] + i] if r else 0
            if (poly >> k) & 1:
                r ^= 1
            k -= 1
        return r

    def decode(self, kind, syn):
        """Syndrome (104-bit, as in check) -> list of (where, byte, bit) to flip, or None."""
        R = self._tinv(syn)
        S = [0] + [self._peval(R, (j * self.r) % self.N) for j in range(1, 17)]
        if not any(S[1:]):
            return None
        # Berlekamp-Massey over GF(2^13)
        lam, bp, L, m, b = [1], [1], 0, 1, 1
        for n in range(16):
            d = S[n + 1]
            for i in range(1, L + 1):
                if i < len(lam):
                    d ^= self._mul(lam[i], S[n + 1 - i])
            if not d:
                m += 1
                continue
            coef = self._mul(d, self.exp[(self.N - self.log[b]) % self.N])
            new = lam + [0] * max(0, len(bp) + m - len(lam))
            for i, c in enumerate(bp):
                new[i + m] ^= self._mul(coef, c)
            if 2 * L <= n:
                bp, L, b, m = lam, n + 1 - L, d, 1
            else:
                m += 1
            lam = new
        if L > 8:
            return None
        # Chien search over the valid positions only
        out = []
        for q, what in self.pos[kind]:
            e = (-q * self.r) % self.N                # beta^-q
            v = 0
            for i, c in enumerate(lam):
                if c:
                    v ^= self.exp[self.log[c] + (e * i) % self.N]
            if v == 0:
                out.append(what)
        return out if len(out) == L else None


def check(img, code, fix_out=None):
    out = bytearray(img) if fix_out else None
    stats = {"chunks": 0, "erased": 0, "clean": 0, "fixed_1bit": [], "uncorrectable": []}
    bch = None
    for kind in (0, 1):
        ml, eo = KINDS[kind]
        for p, c, o, d, e in chunk_iter(img, kind):
            stats["chunks"] += 1
            if erased(d, e):
                stats["erased"] += 1
                continue
            syn = code.ecc(kind, d) ^ ecc_int(e)
            if not syn:
                stats["clean"] += 1
                continue
            hit = code.single(kind, syn)
            if hit is None:
                if bch is None:
                    bch = BCH8(code)
                fixes = bch.decode(kind, syn)
                if not fixes:
                    stats["uncorrectable"].append([p, c, bin(syn).count("1")])
                    continue
                stats.setdefault("fixed_multibit", []).append([p, c, len(fixes)])
                for where, byte, bit in fixes:
                    off = o + (byte if where == "msg" else eo + byte)
                    if out is not None:
                        out[off] ^= 1 << bit
                continue
            where, byte, bit = hit
            off = o + (byte if where == "msg" else eo + byte)
            stats["fixed_1bit"].append([p, c, where, byte, bit, hex(off)])
            if out is not None:
                out[off] ^= 1 << bit
    if fix_out:
        with open(fix_out, "xb") as fh:
            fh.write(out)
    return stats


def _selftest():
    rnd = random.Random(5)
    model = json.load(open(MODEL))
    code = Code(model)
    # build a fake 2-page image from the model, flip bits, check the fixes land on them
    img = bytearray(b"\xff" * (PAGE * 2))
    for p in range(2):
        for c in range(4):
            kind = 0 if c == 0 else 1
            ml, eo = KINDS[kind]
            o = p * PAGE + STARTS[c]
            msg = bytes(rnd.randrange(256) for _ in range(ml))
            img[o:o + ml] = msg
            img[o + eo:o + eo + 13] = code.ecc(kind, msg).to_bytes(13, "little")
            if kind == 0:
                img[o + 533] = 0
    good = bytes(img)
    st = check(good, code)
    assert st["clean"] == 8 and not st["fixed_1bit"] and not st["uncorrectable"], st
    bad = bytearray(good)
    flips = [STARTS[0] + 7, PAGE + STARTS[0] + 515, STARTS[2] + 513 + 4, PAGE + STARTS[3] + 300]
    for f in flips:
        bad[f] ^= 0x10
    bad[PAGE + STARTS[1] + 10] ^= 0x03          # 2 bits in one chunk: needs the BCH-8 path
    st = check(bytes(bad), code)
    got = sorted(int(x[5], 16) for x in st["fixed_1bit"])
    assert got == sorted(flips), (got, flips)
    assert not st["uncorrectable"] and len(st.get("fixed_multibit", [])) == 1, st
    fixed_out = os.path.join(os.path.dirname(MODEL), "_selftest_fixed.tmp")
    if os.path.exists(fixed_out):
        os.remove(fixed_out)
    check(bytes(bad), code, fixed_out)                # the repaired image must equal the original
    with open(fixed_out, "rb") as fh:
        repaired = fh.read()
    os.remove(fixed_out)
    assert repaired == good
    # full BCH-8 decoder: 1..8 random errors anywhere (data, tag, ECC) are found exactly
    bch = BCH8(code)
    for trial in range(60):
        kind = trial % 2
        ml, eo = KINDS[kind]
        msg = bytearray(rnd.randrange(256) for _ in range(ml))
        ecc = bytearray(code.ecc(kind, bytes(msg)).to_bytes(13, "little"))
        spots = set()
        while len(spots) < 1 + trial % 8:
            spots.add(("ecc", rnd.randrange(13), rnd.randrange(8)) if rnd.random() < 0.2
                      else ("msg", rnd.randrange(ml), rnd.randrange(8)))
        for w, by, bi in spots:
            (msg if w == "msg" else ecc)[by] ^= 1 << bi
        got = bch.decode(kind, code.ecc(kind, bytes(msg)) ^ ecc_int(bytes(ecc)))
        assert got is not None and set(got) == spots, (trial, spots, got)
    print("selftest OK: clean chunks pass; 4 single-bit flips (data, tag, ECC) located exactly; "
          "BCH-8 decoder repairs a 2-bit chunk byte-exact and 1..8 random errors in 60 trials")


def main(argv):
    if len(argv) >= 2 and argv[1] == "selftest":
        _selftest()
        return 0
    if len(argv) >= 3 and argv[1] == "learn":
        img = open(argv[2], "rb").read()
        model = learn(img)
        with open(MODEL, "w") as fh:
            json.dump(model, fh, indent=1)
        print("model written:", MODEL, model["learn"])
        return 0
    if len(argv) >= 3 and argv[1] == "check":
        img = open(argv[2], "rb").read()
        code = Code(json.load(open(MODEL)))
        fix = argv[argv.index("--fix") + 1] if "--fix" in argv else None
        st = check(img, code, fix)
        print(f"chunks {st['chunks']}: erased {st['erased']}, clean {st['clean']}, "
              f"single-bit fixed {len(st['fixed_1bit'])}, uncorrectable {len(st['uncorrectable'])}")
        for x in st["fixed_1bit"]:
            print("  fixed: page", x[0], "chunk", x[1], x[2], "byte", x[3], "bit", x[4], "file off", x[5])
        for x in st["uncorrectable"][:50]:
            print("  NOT fixed: page", x[0], "chunk", x[1], "syndrome weight", x[2])
        if fix:
            print("corrected image:", fix)
        return 0 if not st["uncorrectable"] else 1
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
