"""Hi, 27 Dec 2026: the bed is back at its target and has soaked before it is
levelled, and the nozzle's growth with heat can be allowed for."""
import re
import unittest

import test_hi_fast_start as fs


@unittest.skipIf(fs.jinja2 is None, "jinja2 not installed")
class BedSoakTest(unittest.TestCase):
    def soak(self, temp, gap, target=65., seconds=120):
        env = fs.jinja2.Environment(
            block_start_string='{%', block_end_string='%}',
            variable_start_string='{', variable_end_string='}')
        out = env.from_string(
            fs.gcode(fs.section("gcode_macro _HI_BED_SOAK"))).render(
                params=dict(TARGET=str(target), GAP=str(gap)),
                printer={"gcode_macro _HI_BED_SOAK": {"seconds": seconds},
                         "heater_bed": {"temperature": temp}})
        return [l.strip() for l in out.splitlines() if l.strip()]

    def test_length(self):
        for gap, want in ((38, 120), (15, 120), (9, 75), (3.1, 30), (3, 0),
                          (-5, 0)):
            self.assertEqual(self.soak(65., gap).count("G4 P1000"), want, gap)

    def test_overshoot_is_waited_out_first(self):
        out = self.soak(70.4, 38)
        self.assertIn("settle to 65 C", out[0])
        self.assertEqual(
            out[1], "TEMPERATURE_WAIT SENSOR=heater_bed MAXIMUM=66.0")
        self.assertEqual(self.soak(70.4, 38, seconds=0), out[:2])

    def test_unheated_bed_never_waits(self):
        self.assertEqual(self.soak(28., -28., target=0.), [])


class OrderTest(unittest.TestCase):
    sp = fs.code(fs.section("gcode_macro START_PRINT"))

    def test_before_all_levelling(self):
        i = self.sp.index("_HI_BED_SOAK TARGET=")
        self.assertLess(self.sp.index("heater_bed MINIMUM"), i)
        self.assertLess(i, self.sp.index("Z_TILT_ADJUST"))
        self.assertLess(i, self.sp.index("BED_MESH_CALIBRATE"))

    def test_gap_is_read_from_the_start(self):
        self.assertLess(self.sp.index("set bed_gap"), self.sp.index("M140"))

    def test_heat_growth_raises_and_ships_off(self):
        self.assertIn("variable_hot_z_rate: 0.0", self.sp)
        self.assertIn("0.0 - hz.v + grown", self.sp)


if __name__ == "__main__":
    unittest.main()
