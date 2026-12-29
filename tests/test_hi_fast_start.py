"""Hi print start, 20 Dec 2026: less waiting (8 min warm / 9.5 cold timed
on PL156 and PL133). Probing at 3 mm/s from 1 mm as the K2's mesh does,
first bed taps nearer a known bed, no PID settles before probing, and the
strip seal cooled with full fan."""
import pathlib
import re
import textwrap
import unittest

try:
    import jinja2
except ImportError:  # the Mac has no jinja2; the host's klippy-env does
    jinja2 = None

CFG = (pathlib.Path(__file__).parents[1] / "config"
       / "mainline_stage2_hi.cfg").read_text()


def section(name):
    start = CFG.index("[%s]" % name)
    end = CFG.find("\n[", start + 1)
    return CFG[start:end if end > 0 else None]


def code(sec):
    """The section without full-line comments (Klipper drops them)."""
    return "\n".join(l for l in sec.splitlines()
                     if not l.lstrip().startswith("#"))


def gcode(sec):
    body = sec[sec.index("gcode:\n") + 7:]
    return textwrap.dedent(code(body))


def setting(sec, key):
    m = re.search(r"^%s:\s*(\S+)" % re.escape(key), code(section(sec)), re.M)
    return m.group(1)


class ProbeSpeedTest(unittest.TestCase):
    def test_mesh_and_tilt_at_k2_speed(self):
        sp = code(section("gcode_macro START_PRINT"))
        calls = re.findall(r"BED_MESH_CALIBRATE[^\n]*", sp)
        self.assertEqual(len(calls), 3)
        for c in calls:
            self.assertIn("PROBE_SPEED=3", c)
        self.assertIn("Z_TILT_ADJUST PROBE_SPEED=3", sp)
        self.assertEqual(setting("bed_mesh", "horizontal_move_z"), "1")

    def test_blob_check_still_above_the_start_height(self):
        # a point reading above probe_arm_below_z is re-probed as a blob:
        # it must not sit below where each mesh point starts
        arm = float(setting("prtouch_mainline", "probe_arm_below_z"))
        self.assertGreaterEqual(
            arm, float(setting("bed_mesh", "horizontal_move_z")))

    def test_strip_touches_faster_but_bed_taps_not(self):
        sc = code(section("gcode_macro _NOZZLE_CLEAR_SCRUB"))
        self.assertEqual(sc.count("PROBE PROBE_SPEED=3"), 2)
        self.assertNotRegex(sc, r"(?m)^\s*PROBE\s*$")
        rub = code(section("gcode_macro _NOZZLE_CONTACT_RUB"))
        self.assertIn("PROBE PROBE_SPEED=3", rub)
        ho = code(section("homing_override"))
        for c in re.findall(r"PRTOUCH_HOME_Z[^\n]*", ho):
            self.assertIn("PROBE_SPEED=1", c)


class StripTapTest(unittest.TestCase):
    def test_same_floor_as_before(self):
        nc = code(section("gcode_macro NOZZLE_CLEAR"))
        real = float(re.search(r"G1 Z([\d.]+) F600\n\s*M400\n\s*"
                               r"SET_GCODE_VARIABLE [^\n]*z_from[^\n]*\n\s*"
                               r"SET_KINEMATIC_POSITION Z=", nc).group(1))
        claimed = float(re.search(r"SET_KINEMATIC_POSITION Z=([\d.]+)",
                                  nc).group(1))
        start = float(re.search(r"PRTOUCH_HOME_Z [^\n]*START_Z=([\d.]+)",
                                nc).group(1))
        # 3 mm claimed over real, as with the old Z5 claimed as 8: the
        # search floor (probe_minimum_z) and MAX_CONTACT_Z mean the same
        self.assertAlmostEqual(claimed - real, 3.0)
        self.assertEqual(start, claimed)
        self.assertIn("MAX_CONTACT_Z=2.8", nc)
        # and the nozzle is never sent below 2 mm over the bed to get there
        self.assertGreaterEqual(real, 2.0)


class TapStartTest(unittest.TestCase):
    def test_known_bed_starts_nearer(self):
        m = code(section("gcode_macro _HI_HOME_Z_MODE"))
        bed = float(re.search(r"variable_tap_start_bed: ([\d.]+)", m).group(1))
        strip = float(re.search(r"variable_tap_start_strip: ([\d.]+)",
                                m).group(1))
        # 20 Dec 2026: bed 1.18-1.19 above the strip zero; keep >= 1.5 mm
        # of air above where the bed should be
        self.assertGreaterEqual(bed - 0.0, 1.5)
        self.assertGreaterEqual(strip - 1.2, 1.5)
        floor = float(setting("prtouch_mainline", "probe_minimum_z"))
        self.assertLessEqual(floor, -1.0)
        ho = code(section("homing_override"))
        self.assertIn('{% if z_was_homed and z_from in ("bed", "strip") %}',
                      ho)
        # an unknown Z (top switches, a manual G28) keeps the full search
        i = ho.index('{% if z_was_homed and z_from in ("bed", "strip") %}')
        rest = ho[i:]
        self.assertRegex(rest, r"\{% else %\}\s*G4 P1000\s*"
                               r"PRTOUCH_HOME_Z PROBE_SPEED=1 ON_DIRTY=\w+\n")


class WaitsTest(unittest.TestCase):
    def test_no_settle_before_levelling(self):
        sp = code(section("gcode_macro START_PRINT"))
        self.assertNotIn("M109 S140", sp)
        a = sp.index("TEMPERATURE_WAIT SENSOR=heater_bed")
        b = sp.index("Z_TILT_ADJUST")
        self.assertIn("_HEAT_FAST S=140", sp[a:b])

    def test_seal_full_fan_heater_off(self):
        sc = code(section("gcode_macro _NOZZLE_CLEAR_SCRUB"))
        # M106.1: the fan itself; M106 is the Hi's wrapper that halves it
        i = sc.index("M106.1 S255")
        seal = sc[i - 20:i + 120]
        self.assertIn("M104 S0", seal)
        self.assertIn("TEMPERATURE_WAIT SENSOR=extruder MAXIMUM={seal_t + 2}",
                      seal)
        self.assertNotIn("M109 S{seal_t}", sc)

    def test_squash_does_not_wait_for_overshoot(self):
        nc = code(section("gcode_macro NOZZLE_CLEAR"))
        self.assertIn("_HEAT_FAST S={squash_t} UP_ONLY=1", nc)


@unittest.skipIf(jinja2 is None, "jinja2 not installed")
class HeatFastRenderTest(unittest.TestCase):
    def run_macro(self, temp, **params):
        env = jinja2.Environment(
            block_start_string='{%', block_end_string='%}',
            variable_start_string='{', variable_end_string='}')
        src = gcode(section("gcode_macro _HEAT_FAST"))
        printer = {"gcode_macro _HEAT_FAST": {"margin": 3},
                   "extruder": {"temperature": temp}}
        out = env.from_string(src).render(params=params, printer=printer)
        return [l.strip() for l in out.splitlines() if l.strip()]

    def test_overshoot_waits_without_up_only(self):
        out = self.run_macro(221.0, S="215")
        self.assertIn("TEMPERATURE_WAIT SENSOR=extruder MAXIMUM=218.0", out)

    def test_overshoot_ignored_with_up_only(self):
        out = self.run_macro(221.0, S="215", UP_ONLY="1")
        self.assertEqual(out, ["M104 S215.0"])

    def test_up_only_still_waits_when_cold(self):
        out = self.run_macro(150.0, S="215", UP_ONLY="1")
        self.assertIn("TEMPERATURE_WAIT SENSOR=extruder MINIMUM=212.0", out)


if __name__ == "__main__":
    unittest.main()
