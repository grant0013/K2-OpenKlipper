"""install.sh turns Creality's saved cutter calibration into our cut depth.

Creality's X is off by half of the belt-motor nudge at the end of its G28
(X-6.10 there is X-7.60 here; both calibrations run on one K2, 19 Dec 2026)."""
import pathlib
import subprocess
import sys
import tempfile
import unittest

TEXT = (pathlib.Path(__file__).parents[1] / "install.sh").read_text()


def cut(*args):
    code = TEXT.split("    CUT_X=$(python3 - ")[1].split("<<'PY'\n")[1]
    return subprocess.run([sys.executable, "-c", code.split("\nPY\n")[0]]
                          + list(args), capture_output=True, text=True,
                          check=True).stdout.strip()


class CutDepth(unittest.TestCase):
    def test_stock_extruder(self):
        self.assertEqual(cut("stock", "-6.10", "-3"), "-7.60")
        # a Creality config without the nudge needs no correction
        self.assertEqual(cut("stock", "-6.10", ""), "-6.10")
        # no calibration, or one outside Creality's own limits
        self.assertEqual(cut("stock", "", "-3"), "-7.60")
        self.assertEqual(cut("stock", "-12", "-3"), "-7.60")
        # never past the deepest our config takes
        self.assertEqual(cut("stock", "-9.5", "-3"), "-10.00")

    def test_dxc2_is_unchanged(self):
        self.assertEqual(cut("dxc2", "-6.10", "-3"), "-8.00")
        self.assertEqual(cut("dxc2", "", ""), "-8.00")

    def test_reads_the_nudge_from_crealitys_config(self):
        line = [l for l in TEXT.splitlines() if "STOCK_NUDGE=$(" in l][0]
        with tempfile.TemporaryDirectory() as tmp:
            cfg = pathlib.Path(tmp) / "sensorless.cfg"
            line = line.replace("/mnt/UDISK/printer_data/config", tmp)
            for text, want in (
                    # an unrelated move before the homing section (real file)
                    ("[gcode_macro LEAVE_FLUSH_AREA]\n  FORCE_MOVE"
                     " STEPPER=stepper_y DISTANCE=100 VELOCITY=50\n"
                     "[homing_override]\n  {% if home_all %}\n    FORCE_MOVE STEPPER=stepper_y"
                     " DISTANCE=-3 VELOCITY=10\n  {% endif %}\n"
                     "    FORCE_MOVE STEPPER=stepper_y DISTANCE=-3"
                     " VELOCITY=10\n", "-3"),
                    ("[homing_override]\n# FORCE_MOVE STEPPER=stepper_y DISTANCE=-3\n"
                     "FORCE_MOVE STEPPER=stepper_z DISTANCE=0.1\n", "")):
                cfg.write_text(text)
                out = subprocess.run(
                    ["sh", "-c", line + '\necho "$STOCK_NUDGE"'],
                    capture_output=True, text=True, check=True)
                self.assertEqual(out.stdout.strip(), want)


if __name__ == "__main__":
    unittest.main()
