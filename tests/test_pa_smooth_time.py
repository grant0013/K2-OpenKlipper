#!/usr/bin/env python3
"""Both printer configs ship Creality's pressure advance smoothing (0.038).
0.06 left PETG corners bulging at the right pressure advance (19 Dec 2026)."""
import os
import re
import unittest

CONFIG = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                      "..", "config")


class SmoothTime(unittest.TestCase):
    def test_both_configs(self):
        for name in ("mainline_stage2.cfg", "mainline_stage2_k2plus.cfg"):
            with open(os.path.join(CONFIG, name), encoding="utf-8") as f:
                text = f.read()
            section = re.search(r"^\[extruder\]\n(.*?)(?=^\[)", text,
                                re.M | re.S).group(1)
            values = re.findall(r"^pressure_advance_smooth_time:\s*(\S+)",
                                section, re.M)
            self.assertEqual(values, ["0.038"], name)


if __name__ == "__main__":
    unittest.main()
