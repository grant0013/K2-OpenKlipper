import pathlib
import re
import unittest

import jinja2

CONFIG = pathlib.Path(__file__).parents[1] / "config"


def render(name, file_first, filament, why="the tap missed the bed"):
    text = (CONFIG / name).read_text()
    m = re.search(r"^\[gcode_macro _HOME_DEBRIS\]\n(.*?)(?=^\[)", text,
                  re.S | re.M)
    body = m.group(1).split("gcode:\n", 1)[1]
    env = jinja2.Environment('{%', '%}', '{', '}')
    out = env.from_string(body).render(params={"WHY": why}, printer={
        "gcode_macro _FILAMENT_PROFILE": {"file_first": file_first},
        "filament_switch_sensor filament_sensor": {
            "filament_detected": filament}})
    return [l.strip() for l in out.splitlines()
            if l.strip() and not l.strip().startswith("#")]


class HomeDebrisMacroTest(unittest.TestCase):
    FILES = ("mainline_stage2.cfg", "mainline_stage2_k2plus.cfg")

    def test_warns_first_then_cleans_at_the_chute(self):
        for name in self.FILES:
            with self.subTest(name):
                lines = render(name, 250, True)
                self.assertTrue(lines[0].startswith(
                    'RESPOND TYPE=error MSG="Debris detected on the nozzle'))
                self.assertIn("the tap missed the bed", lines[0])
                order = [next(i for i, l in enumerate(lines) if l.startswith(c))
                         for c in ("CFS_PURGE_POSITION", "_HEAT_FAST",
                                   "G1 E3", "_COOL_WIPE")]
                self.assertEqual(order, sorted(order))

    def test_temperature_follows_the_file_within_limits(self):
        for first, want in ((0, 200), (250, 250), (320, 280)):
            lines = render(self.FILES[0], first, True)
            heat = next(l for l in lines if l.startswith("_HEAT_FAST"))
            self.assertEqual(float(heat.split("S=")[1]), want)

    def test_nothing_is_pushed_without_filament(self):
        self.assertFalse([l for l in render(self.FILES[0], 250, False)
                          if l.startswith("G1 E")])

    def test_never_moves_the_bed(self):
        # Z is not known here
        for name in self.FILES:
            self.assertFalse([l for l in render(name, 250, True)
                              if re.search(r"\bZ-?\d|G28", l)])

    def test_the_words_the_touchscreen_looks_for(self):
        # touchscreen/backend/service.py closes the box by these
        lines = render(self.FILES[0], 250, True)
        self.assertIn("Debris detected on the nozzle", lines[0])
        self.assertTrue(lines[-1].startswith('_STAGE TEXT="Nozzle cleaned'))


if __name__ == "__main__":
    unittest.main()
