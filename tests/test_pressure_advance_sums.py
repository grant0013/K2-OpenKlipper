# Pressure advance smoothing is worked out from running sums instead of a walk
# over every move in the window. Both are in kin_extruder.c: they must agree
# to far below a motor step, for any mix of short moves, travels, retractions
# and slow purges. Needs a C compiler (the K2 has none).
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

HERE = pathlib.Path(__file__).parent
CHELPER = HERE.parent / "klippy" / "chelper"
CC = os.environ.get("CC") or shutil.which("cc") or shutil.which("gcc")


@unittest.skipUnless(CC, "no C compiler")
class PressureAdvanceSumsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.prog = os.path.join(tmp.name, "check")
        subprocess.run(
            [CC, "-O2", "-w", "-I%s" % CHELPER, "-o", cls.prog,
             str(HERE / "pressure_advance_check.c"),
             str(CHELPER / "trapq.c"), "-lm"], check=True)

    def test_same_position_as_the_walk(self):
        seed = 0
        for usual_time in (.00005, .0005, .003, .02):
            for smooth_time in (.01, .038, .06, .2):
                seed += 1
                with self.subTest(move=usual_time, smooth=smooth_time):
                    out = subprocess.run(
                        [self.prog, str(seed), str(usual_time),
                         str(smooth_time), "2000"], check=True,
                        stdout=subprocess.PIPE).stdout.split()
                    self.assertGreater(int(out[0]), 50000)
                    # mm: a K2 extruder step is over .001
                    self.assertLess(float(out[1]), 1e-10)


if __name__ == '__main__':
    unittest.main()
