"""SPOOL_CUT_UNLOAD: the Hi without a CFS cuts the spool holder's filament
at the cutter (stock QUIT_MATERIAL for the filament rack) instead of only
tip-forming and pulling it (14 Dec 2026: UNLOAD_FILAMENT never used the
cutter once the CFS came off)."""
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from test_cfs_hi_layout import Cmd, cut_cfs  # noqa: E402

RAM = "G1 X279.600 Y130.000 F15000.000"


def spool_cfs(**kw):
    cfs, gcode = cut_cfs()
    cfs.fitted = False
    cfs.cutter_cut_attempts = 1
    cfs.cutter_free_push = 0.
    cfs.cutter_return_timeout = .5
    cfs._wait_knife_return = lambda t: kw.get('returns', True)
    calls = []
    cfs._set_runout_sensor_enabled = lambda on: calls.append(on)
    return cfs, gcode, calls


class SpoolCutTest(unittest.TestCase):
    def test_cuts_then_backs_out_at_the_chute(self):
        cfs, gcode, _ = spool_cfs()
        cmd = Cmd({'CONFIRM': '1'})
        cfs.cmd_SPOOL_CUT_UNLOAD(cmd)
        lines = gcode.lines()
        ram = lines.index(RAM)
        chute = lines.index("G1 X-18.500 Y130.000 F12000.000")
        back = lines.index("G1 E-10.000 F360.000")   # stock E-10 F360
        self.assertLess(ram, chute)
        self.assertLess(chute, back)
        self.assertIn("pull it out", cmd.info[-1])
        self.assertEqual(cfs.status['last_cut_unloaded_slot'], 'E')

    def test_no_tip_shaping_for_the_spool(self):
        cfs, gcode, _ = spool_cfs()
        cfs.cutter_retract_length, cfs.cutter_tip_length = 2., 7.
        cfs.cmd_SPOOL_CUT_UNLOAD(Cmd({'CONFIRM': '1'}))
        self.assertNotIn("G1 E7.000 F300.000", gcode.lines())

    def test_runout_switch_is_masked_and_restored(self):
        cfs, gcode, calls = spool_cfs()
        cfs.cmd_SPOOL_CUT_UNLOAD(Cmd({'CONFIRM': '1'}))
        self.assertEqual(calls, [False, True])

    def test_slow_retract_for_flexibles(self):
        cfs, gcode, _ = spool_cfs()
        cfs.cmd_SPOOL_CUT_UNLOAD(
            Cmd({'CONFIRM': '1', 'RETRACT': '10', 'RETRACT_SPEED': '1'}))
        self.assertIn("G1 E-10.000 F60.000", gcode.lines())

    def test_refused_with_a_cfs(self):
        cfs, gcode, _ = spool_cfs()
        cfs.fitted = True
        with self.assertRaises(RuntimeError):
            cfs.cmd_SPOOL_CUT_UNLOAD(Cmd({'CONFIRM': '1'}))
        self.assertEqual(gcode.lines(), [])

    def test_nothing_to_cut(self):
        cfs, gcode, _ = spool_cfs()
        cfs._nozzle_has_filament = lambda: False
        with self.assertRaises(RuntimeError):
            cfs.cmd_SPOOL_CUT_UNLOAD(Cmd({'CONFIRM': '1'}))

    def test_stuck_blade_fails_restores_and_keeps_the_switch(self):
        cfs, gcode, calls = spool_cfs(returns=False)
        with self.assertRaises(RuntimeError) as cm:
            cfs.cmd_SPOOL_CUT_UNLOAD(Cmd({'CONFIRM': '1'}))
        self.assertIn("did not return", str(cm.exception))
        lines = gcode.lines()
        self.assertEqual(lines[-1], "RESTORE_GCODE_STATE"
                         " NAME=K2_SPOOL_CUT_UNLOAD")
        self.assertIn("SET_VELOCITY_LIMIT ACCEL=12000.000", lines)
        self.assertEqual(calls, [False, True])
        # never backed the filament out with the blade still in
        self.assertFalse(any(ln.startswith("G1 E-10") for ln in lines))


if __name__ == "__main__":
    unittest.main()
