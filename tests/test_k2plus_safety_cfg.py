"""K2 Plus safety settings (issues #23, #24, #28) in the generated config."""
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).parents[1]
PLUS = (ROOT / "config" / "mainline_stage2_k2plus.cfg").read_text()
K2 = (ROOT / "config" / "mainline_stage2.cfg").read_text()


def section(text, name):
    m = re.search(r"^\[%s\]\n(.*?)(?=^\[)" % re.escape(name), text,
                  re.S | re.M)
    assert m, name
    return m.group(1)


def option(text, sect, name):
    m = re.search(r"^%s:\s*(\S+)" % re.escape(name), section(text, sect),
                  re.M)
    return m and m.group(1)


class K2PlusSafetyTest(unittest.TestCase):
    def test_z_max_below_every_measured_bottom(self):
        # Bottom switches measured 349.85 to 352.6; 360 hit the stop (#28)
        self.assertLessEqual(float(option(PLUS, "stepper_z", "position_max")),
                             349.85)

    def test_measure_reaches_past_position_max(self):
        pmax = float(option(PLUS, "stepper_z", "position_max"))
        mmax = float(option(PLUS, "k2_z_align", "measure_max"))
        self.assertGreater(mmax, 352.6)
        self.assertLess(mmax, 360)
        self.assertGreater(mmax, pmax)

    def test_k2_plus_arming_window(self):
        self.assertEqual(option(PLUS, "prtouch_mainline", "pres_ded_tkms"),
                         "164")
        self.assertIsNone(option(K2, "prtouch_mainline", "pres_ded_tkms"))

    def test_pa_cal_run_needs_a_range_on_the_plus(self):
        plus = section(PLUS, "gcode_macro PA_CAL_RUN")
        self.assertNotIn("default(113)", plus)
        self.assertIn("params.XA is not defined", plus)
        self.assertIn("default(113)", section(K2, "gcode_macro PA_CAL_RUN"))

    def test_k2_z_limits_unchanged(self):
        self.assertEqual(option(K2, "stepper_z", "position_max"), "270")
        self.assertIsNone(option(K2, "k2_z_align", "measure_max"))


if __name__ == "__main__":
    unittest.main()
