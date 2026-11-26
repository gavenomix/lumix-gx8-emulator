"""Gate A tests: synthetic raw NAND image -> parser must give byte-exact sections.

Run:  C:\\Python314\\python -P tools/nand/test_gx8nand.py

What this proves: the parser correctly implements the format as read from the driver code
(layout calibration, boot relocation, bad-block table, block-level FTL, duplicate resolution).
What it does NOT prove: that the format reading is right. Only a real dump can (Gate B).
"""
import os
import random
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import gx8nand as g  # noqa: E402

REF = os.path.normpath(os.path.join(HERE, "..", "..", "decrypted"))
SKIP_BIG = ("focus_selec", "osdover", "osddata", "music")   # speed for secondary tests


def _check(tc, raw, truth, skip=()):
    sections, rep = g.parse(raw, REF)
    for name, r in rep["compare_with_decrypted"].items():
        base = name.split("_copy")[0]
        if base in skip:
            continue
        tc.assertTrue(r["match"], f"{name} differs in {r['bytes_differ']} bytes")
    tc.assertEqual(rep["bad_blocks"], truth["bad"])
    tc.assertEqual(len(truth["bad"]), 7)                 # the traps really were set
    tc.assertEqual(len(truth["erase"]), 6)               # 2 duplicates + 1 out-of-range, x2 areas
    erased = {e["block"] for k in ("program_ftl", "storage_ftl")
              for e in rep[k]["firmware_would_erase_at_mount"]}
    tc.assertEqual(erased, truth["erase"])
    return rep


class GateA(unittest.TestCase):
    def test_layout_A_full(self):
        raw, truth = g.build_synthetic(REF, "A", seed=1)
        rep = _check(self, raw, truth)
        self.assertEqual(rep["layout"]["name"], "A")
        self.assertEqual(rep["descriptor"]["first_storage_block"], 0x53)

    def test_layout_B_relocated_boot(self):
        raw, truth = g.build_synthetic(REF, "B", relocate=True, seed=2, skip=SKIP_BIG)
        rep = _check(self, raw, truth, skip=SKIP_BIG)
        self.assertEqual(rep["layout"]["name"], "B")
        self.assertEqual(rep["boot_relocated_to_block"], 1)

    def test_bit_flips_then_majority_vote(self):
        raw, truth = g.build_synthetic(REF, "A", seed=3, skip=SKIP_BIG)
        rnd = random.Random(9)
        reads = []
        for _ in range(3):                      # three reads, each with its own bit flips
            r = bytearray(raw)
            for _ in range(200):
                i = rnd.randrange(len(r))
                r[i] ^= 1 << rnd.randrange(8)
            reads.append(bytes(r))
        merged, diffs = g.majority3(*reads)
        self.assertEqual(merged, raw)           # independent flips are voted out
        self.assertGreater(len(diffs), 0)
        _check(self, merged, truth, skip=SKIP_BIG)

    def test_unknown_layout_self_calibrates(self):
        odd = (0x000, 0x220, 0x430, 0x638)              # not in LAYOUTS
        raw, truth = g.build_synthetic(REF, odd, seed=5, skip=SKIP_BIG)
        rep = _check(self, raw, truth, skip=SKIP_BIG)
        self.assertEqual(rep["layout"]["name"], "empirical")

    def test_corruption_is_caught(self):
        raw, truth = g.build_synthetic(REF, "A", seed=6, skip=SKIP_BIG)
        _, rep0 = g.parse(raw, REF)
        # find the physical block holding program logical block 10, flip one data byte in it
        nand = g.Nand(raw, g.LAYOUTS["A"])
        first = rep0["descriptor"]["mgmt_b"] + 1
        phys = next(b for b in range(first, 0x53)
                    if not nand.erased(b * g.PPB) and nand.info(b * g.PPB)[2:4] == bytes([0, 10])
                    and b not in truth["erase"])
        r = bytearray(raw)
        r[phys * g.PPB * g.PAGE + 5 * g.PAGE + 100] ^= 0x01
        _, rep = g.parse(bytes(r), REF)
        self.assertFalse(rep["compare_with_decrypted"]["program"]["match"])
        self.assertEqual(rep["compare_with_decrypted"]["program"]["bytes_differ"], 1)
        self.assertTrue(rep["compare_with_decrypted"]["postboot1"]["match"])

    def test_real_body_config_0x880_layout_B(self):
        # Live driver state of the owner's body (2026-11-17): page 0x880, sector-0 pitch 0x216.
        raw, truth = g.build_synthetic(REF, "B", seed=7, skip=SKIP_BIG, ps=0x880)
        self.assertEqual(len(raw), g.image_size(0x880))
        rep = _check(self, raw, truth, skip=SKIP_BIG)
        self.assertEqual(rep["layout"]["name"], "B")
        self.assertEqual(rep["layout"]["page_size"], "0x880")

    def test_structural_calibration_without_matching_loader1(self):
        # Body runs a different firmware version: reference loader1 does not match the chip.
        raw, truth = g.build_synthetic(REF, "B", seed=8, skip=SKIP_BIG, ps=0x880)
        ref = g.load_ref(REF)
        ref["loader1"] = bytes(x ^ 0x5A for x in ref["loader1"])
        with self.assertRaises(g.ParseError):          # tags alone cannot tell A from B
            g.parse(raw, ref)
        _, rep = g.parse(raw, ref, layout_hint="B")    # live driver state says B
        self.assertIn("structural", rep["layout"]["name"])
        self.assertTrue(rep["layout"]["name"].startswith("B"))
        self.assertFalse(rep["compare_with_decrypted"]["loader1_copy0"]["match"])
        self.assertTrue(rep["compare_with_decrypted"]["program"]["match"])
        self.assertTrue(rep["compare_with_decrypted"]["postboot1"]["match"])

    def test_rejects_wrong_size_and_garbage(self):
        with self.assertRaises(g.ParseError):
            g.parse(b"\xff" * 1000, REF)
        with self.assertRaises(g.ParseError):
            g.parse(bytes(random.Random(4).randbytes(g.IMAGE_SIZE)), REF)


if __name__ == "__main__":
    unittest.main(verbosity=2)
