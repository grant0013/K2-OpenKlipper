import importlib.util
import pathlib
import unittest
from unittest import mock

PATH = pathlib.Path(__file__).parents[1] / "hi" / "ask.py"


class WaitTest(unittest.TestCase):
    """The printer's clock reads 2020 until the network sets it."""
    def run_wait(self, ready_at, seconds=240.):
        spec = importlib.util.spec_from_file_location("hi_ask", PATH)
        ask = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ask)
        up = [10.]

        def wall():
            # set while waiting, 20 s after power on
            return 1577836800. + up[0] + (220000000. if up[0] > 20. else 0.)

        def sleep(s):
            up[0] += s
        with mock.patch.object(ask.time, "time", wall), \
                mock.patch.object(ask.time, "monotonic", lambda: up[0]), \
                mock.patch.object(ask.time, "sleep", sleep), \
                mock.patch.object(ask, "state", lambda: "ready"
                                  if up[0] >= ready_at else "none"), \
                mock.patch("builtins.print"):
            return ask.wait(seconds), up[0]

    def test_the_clock_being_set_does_not_end_the_wait(self):
        self.assertEqual(self.run_wait(60.), (0, 60.))

    def test_it_still_gives_up(self):
        code, up = self.run_wait(1e9)
        self.assertEqual(code, 1)
        self.assertAlmostEqual(up, 250., delta=3.)


if __name__ == "__main__":
    unittest.main()
