"""SAVE_CONFIG with this project's config layout.

printer.cfg only includes k2-openklipper.cfg (the release's) and
printer-overrides.cfg (the owner's). Stock Klipper refuses to save a value
set in an included file, so no shaper, PID or Z offset result could be saved.
"""
import os
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).parents[1] / "klippy"))
import configfile

MAIN = "# pointer\n[include k2-openklipper.cfg]\n[include printer-overrides.cfg]\n"
MANAGED = """[input_shaper]
shaper_type_x: mzv
shaper_freq_x: 54.8  # measured
shaper_type_y: mzv
shaper_freq_y: 45.4
[extruder]
control: pid
pid_Kp: 16.5
nozzle_diameter: 0.4
"""
OVERRIDES = """# my notes
[input_shaper]
shaper_type_x: ei
shaper_freq_x: 62.0
damping_ratio_x: 0.057

[fan]
max_power: 0.9
"""


class CommandError(Exception):
    pass


class Gcode:
    restarts = 0

    def register_command(self, *a, **k):
        pass

    def request_restart(self, kind):
        self.restarts += 1


class Printer:
    command_error = CommandError

    def __init__(self, cfg):
        self.cfg, self.gcode = cfg, Gcode()

    def lookup_object(self, name):
        return self.gcode

    def get_start_args(self):
        return {'config_file': self.cfg}


class Gcmd:
    error = CommandError

    def __init__(self):
        self.said = []

    def respond_info(self, msg):
        self.said.append(msg)


class SaveConfigIncludes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.write("printer.cfg", MAIN)
        self.write("k2-openklipper.cfg", MANAGED)
        self.write("printer-overrides.cfg", OVERRIDES)

    def path(self, name):
        return os.path.join(self.tmp.name, name)

    def write(self, name, data):
        with open(self.path(name), "w") as f:
            f.write(data)

    def read(self, name):
        with open(self.path(name)) as f:
            return f.read()

    def load(self):
        auto = configfile.ConfigAutoSave(Printer(self.path("printer.cfg")))
        return auto, auto.load_main_config()[0]

    def save(self, values):
        auto, _ = self.load()
        for (section, option), value in values.items():
            auto.set(section, option, value)
        gcmd = Gcmd()
        auto.cmd_SAVE_CONFIG(gcmd)
        self.assertEqual(auto.printer.gcode.restarts, 1)
        return gcmd

    SHAPER = {("input_shaper", "shaper_type_x"): "zv",
              ("input_shaper", "shaper_freq_x"): "56.4",
              ("input_shaper", "shaper_type_y"): "ei",
              ("input_shaper", "shaper_freq_y"): "45.2"}

    def test_shaper_result_is_saved_and_used(self):
        gcmd = self.save(self.SHAPER)
        cfg = self.load()[1]
        for (section, option), value in self.SHAPER.items():
            self.assertEqual(cfg.get(section, option), value)
        # What the calibration did not measure stays as the owner set it
        self.assertEqual(cfg.get("input_shaper", "damping_ratio_x"), "0.057")
        self.assertEqual(cfg.get("fan", "max_power"), "0.9")
        self.assertEqual(len(gcmd.said), 1)
        self.assertIn("printer-overrides.cfg", gcmd.said[0])

    def test_owner_file_is_backed_up_and_release_file_untouched(self):
        self.save(self.SHAPER)
        self.assertEqual(self.read("k2-openklipper.cfg"), MANAGED)
        now = self.read("printer-overrides.cfg")
        self.assertEqual(now, OVERRIDES.replace(
            "shaper_type_x", "#shaper_type_x").replace(
            "shaper_freq_x", "#shaper_freq_x"))
        backups = [n for n in os.listdir(self.tmp.name)
                   if n.startswith("printer-overrides-")]
        self.assertEqual(len(backups), 1)
        self.assertEqual(self.read(backups[0]), OVERRIDES)

    def test_pid_result_over_the_release_default(self):
        gcmd = self.save({("extruder", "pid_Kp"): "20.1"})
        self.assertEqual(self.load()[1].get("extruder", "pid_kp"), "20.1")
        self.assertEqual(self.read("printer-overrides.cfg"), OVERRIDES)
        self.assertEqual(gcmd.said, [])

    def test_value_set_by_hand_later_wins_over_the_saved_one(self):
        self.save(self.SHAPER)
        self.write("printer-overrides.cfg",
                   "[input_shaper]\nshaper_freq_x: 70\n")
        cfg = self.load()[1]
        self.assertEqual(cfg.get("input_shaper", "shaper_freq_x"), "70")
        self.assertEqual(cfg.get("input_shaper", "shaper_freq_y"), "45.2")

    def test_saved_values_survive_a_second_save(self):
        self.save(self.SHAPER)
        self.save({("extruder", "pid_Kp"): "20.1"})
        cfg = self.load()[1]
        self.assertEqual(cfg.get("input_shaper", "shaper_freq_x"), "56.4")
        self.assertEqual(cfg.get("extruder", "pid_kp"), "20.1")

    def test_updated_release_config_keeps_the_saved_values(self):
        self.save(self.SHAPER)
        self.write("k2-openklipper.cfg", MANAGED.replace("54.8", "50.0"))
        self.assertEqual(
            self.load()[1].get("input_shaper", "shaper_freq_x"), "56.4")


if __name__ == "__main__":
    unittest.main()
