"""The knife staying stuck in the filament after a cut (19 Dec 2026, stock K2
extruder, PETG): free it with small filament moves, cut again deeper."""
import re
import unittest

from test_cfs_unload_wipe import Cmd, make_cfs


class Knife:
    """Sensor and filament: a ram that stops short of `through` leaves the
    knife stuck until the filament has made `moves` moves."""

    def __init__(self, cfs, through, moves=2):
        self.cfs, self.through, self.moves = cfs, through, moves
        self.left = 0
        self.rams, self.nudges = [], []
        self.freeing = False
        self.scripts = cfs.gcode.scripts
        cfs.gcode.run_script_from_command = self.run

    def sensor(self, state):
        if state != self.cfs.cutter_switch_state:
            self.cfs._handle_cutter_switch(0., state)

    def run(self, script):
        self.scripts.append(script)
        if 'NAME=K2_CFS_FREE_KNIFE' in script:
            self.freeing = script.startswith('SAVE')
        m = re.search(r'G1 X(-[\d.]+) Y[\d.]+ F[\d.]+\nG1 X-1\.7', script)
        if m:
            x = float(m.group(1))
            self.rams.append(x)
            self.sensor(False)
            if x <= self.through:
                self.sensor(True)
            else:
                self.left = self.moves
            return
        m = re.match(r'M83\nG1 E(-?[\d.]+) F([\d.]+)\nM400$', script)
        if m and self.freeing:
            self.nudges.append(float(m.group(1)))
            self.left -= 1
            if self.left == 0:
                self.sensor(True)


class StuckKnifeTest(unittest.TestCase):
    def make(self, through, moves=2, cut_x=-7.2):
        cfs = make_cfs('none')
        cfs.cutter_x, cfs.cutter_y = 10., 150.
        cfs.cutter_cut_x, cfs.cutter_release_x = cut_x, -1.7
        cfs.cut_recovery_min_x = -9.5
        cfs.cutter_stall_offset = .4
        cfs.knife_free_distance, cfs.knife_free_depth = 2., .8
        cfs.unloads = []
        cfs._cmd_CFS_UNLOAD_AFTER_CUT = cfs.unloads.append
        return cfs, Knife(cfs, through, moves)

    def unload(self, cfs):
        said = []
        cmd = Cmd({'SLOT': 'C', 'CONFIRM': '1'})
        cmd.respond_info = said.append
        try:
            cfs.cmd_CFS_CUT_UNLOAD(cmd)
        except RuntimeError as exc:
            return str(exc), said
        return None, said

    def test_a_good_cut_is_left_alone(self):
        cfs, knife = self.make(-7.)
        err, said = self.unload(cfs)
        self.assertIsNone(err)
        self.assertEqual(knife.rams, [-7.2])
        self.assertEqual(knife.nudges, [])
        self.assertNotIn('knife_stuck', cfs.status)

    def test_19_dec_freed_by_half_a_mm_then_cut_at_8(self):
        cfs, knife = self.make(-7.9)
        err, said = self.unload(cfs)
        self.assertIsNone(err)
        self.assertEqual(knife.nudges, [.5, -.5])
        self.assertEqual(knife.rams, [-7.2, -8.])
        self.assertEqual(len(cfs.unloads), 1)
        self.assertEqual((cfs.status['knife_stuck'],
                          cfs.status['knife_freed']), (1, 1))
        self.assertTrue(any('check the cutter blade' in m for m in said))

    def test_stops_nudging_the_moment_it_is_free(self):
        for n in (1, 3, 7, 16):
            cfs, knife = self.make(-7.9, moves=n)
            self.assertIsNone(self.unload(cfs)[0])
            self.assertEqual(len(knife.nudges), n)
            self.assertLessEqual(max(map(abs, knife.nudges)), 2.)

    def test_will_not_come_free_stops_with_the_filament_loaded(self):
        cfs, knife = self.make(-7.9, moves=99)
        err, said = self.unload(cfs)
        self.assertIn('cutter did not return', err)
        self.assertEqual(knife.rams, [-7.2])
        self.assertEqual(len(knife.nudges), 16)
        self.assertAlmostEqual(sum(knife.nudges), 0.)
        self.assertEqual(cfs.unloads, [])
        self.assertTrue(any('ACCEL=12000' in s for s in cfs.gcode.scripts))

    def test_stuck_twice_stops_but_leaves_the_knife_free(self):
        cfs, knife = self.make(-9.)
        err, said = self.unload(cfs)
        self.assertIn('stuck in the filament twice (X-7.20 and X-8.00)', err)
        self.assertEqual(knife.rams, [-7.2, -8.])
        self.assertTrue(cfs.cutter_switch_state)
        self.assertEqual(cfs.unloads, [])

    def test_never_past_the_deepest_cut_nor_shallower(self):
        cfs, knife = self.make(-9.5, cut_x=-9.2)
        self.assertIsNone(self.unload(cfs)[0])
        self.assertEqual(knife.rams, [-9.2, -9.5])
        cfs, knife = self.make(-9.9, cut_x=-9.8)
        self.unload(cfs)
        self.assertEqual(knife.rams, [-9.8, -9.8])

    def test_limit_follows_the_calibrated_cut(self):
        # K2 Plus, PR 58: stop felt at X-8.90 and X-9.00, cut set to X-8.60.
        # K2: X-7.90 and X-8.00, cut X-7.60
        for cut, stop in ((-8.6, -8.9), (-7.6, -7.9)):
            cfs, knife = self.make(stop, cut_x=cut)
            cfs.cut_recovery_min_x = None
            self.assertIsNone(self.unload(cfs)[0])
            self.assertEqual(knife.rams, [cut, stop])
            # the re-cut after a cut that didn't go through: same limit,
            # however often it is tried
            self.assertEqual(cfs._deeper_cut(cut, .4), stop)
            self.assertEqual(cfs._deeper_cut(stop, .4), stop)

    def test_own_limit_wins(self):
        cfs, knife = self.make(-8.8, cut_x=-8.6)
        cfs.cut_recovery_min_x = -8.8
        self.assertIsNone(self.unload(cfs)[0])
        self.assertEqual(knife.rams, [-8.6, -8.8])

    def test_second_cut_is_2mm_further_on(self):
        cfs, knife = self.make(-7.9)
        self.unload(cfs)
        s = cfs.gcode.scripts
        rams = [i for i, x in enumerate(s) if 'X-1.7' in x and 'ACCEL' in x]
        self.assertEqual(len(rams), 2)
        self.assertTrue(any(x.startswith('M83\nG1 E-1.000')
                            for x in s[rams[0]:rams[1]]))

    def test_retry_after_a_jam_frees_the_knife_first(self):
        # Still pressed from the last try: free it, then cut as normal
        cfs, knife = self.make(-7.)
        cfs.cutter_switch_state = False
        knife.left = 2
        self.assertIsNone(self.unload(cfs)[0])
        self.assertEqual(knife.nudges, [.5, -.5])
        self.assertEqual(knife.rams, [-7.2])

    def test_off(self):
        cfs, knife = self.make(-7.9)
        cfs.knife_free_distance = 0.
        err, said = self.unload(cfs)
        self.assertIn('cutter did not return', err)
        self.assertEqual(knife.nudges, [])

    def test_stuck_since_before_the_restart(self):
        # Klipper never reported it (None): free it all the same
        cfs, knife = self.make(-7.)
        cfs.cutter_switch_state = None
        knife.left = 2
        self.assertIsNone(self.unload(cfs)[0])
        self.assertEqual(knife.nudges, [.5, -.5])
        self.assertEqual(knife.rams, [-7.2])

    def test_never_reported_and_stays_silent_never_cuts(self):
        cfs, knife = self.make(-7., moves=99)
        cfs.cutter_switch_state = None
        err, said = self.unload(cfs)
        self.assertIn('not in its returned state', err)
        self.assertAlmostEqual(sum(knife.nudges), 0.)
        self.assertEqual(knife.rams, [])

    def test_sensor_that_never_changes_as_on_the_dxc2(self):
        cfs, knife = self.make(-7.)
        knife.sensor = lambda state: None
        self.assertIsNone(self.unload(cfs)[0])
        self.assertEqual(knife.nudges, [])
        self.assertEqual(knife.rams, [-7.2])
        self.assertEqual(cfs.status['cut_sensor_misses'], 1)


class RearSpoolCutTest(StuckKnifeTest):
    """CFS_CUTTER_CUT, the cut in UNLOAD_FILAMENT for the rear spool: the
    same check, freeing and second cut, with no CFS and nothing pulled
    back."""
    def make(self, *args, **kw):
        cfs, knife = super().make(*args, **kw)
        # As on a printer without a CFS: any use of it is an error
        def no_cfs(*args):
            raise AssertionError("the rear spool's cut used the CFS")
        for name in ('_require_cfs', '_run_query', '_measuring',
                     '_cmd_CFS_UNLOAD_AFTER_CUT'):
            setattr(cfs, name, no_cfs)
        return cfs, knife

    def unload(self, cfs):
        said = []
        cmd = Cmd({'CONFIRM': '1'})
        cmd.respond_info = said.append
        try:
            cfs.cmd_CFS_CUTTER_CUT(cmd)
        except RuntimeError as exc:
            return str(exc), said
        return None, said

    def test_19_dec_freed_by_half_a_mm_then_cut_at_8(self):
        cfs, knife = self.make(-7.9)
        err, said = self.unload(cfs)
        self.assertIsNone(err)
        self.assertEqual(knife.nudges, [.5, -.5])
        self.assertEqual(knife.rams, [-7.2, -8.])
        self.assertTrue(all(m.startswith('External spool: ') for m in said))
        self.assertTrue(any('check the cutter blade' in m for m in said))

    def test_acceleration_is_put_back_whatever_happens(self):
        for through, moves in ((-7., 2), (-7.9, 2), (-7.9, 99), (-9., 2)):
            cfs, knife = self.make(through, moves)
            self.unload(cfs)
            self.assertTrue(cfs.gcode.scripts[-1].startswith(
                'SET_VELOCITY_LIMIT ACCEL=12000'))

    def test_a_failed_cut_says_the_filament_is_still_loaded(self):
        for through, moves in ((-7.9, 99), (-9., 2)):
            cfs, knife = self.make(through, moves)
            self.assertIn('still loaded', self.unload(cfs)[0])

    def test_only_cuts_at_the_cutter(self):
        cfs, knife = self.make(-7.)
        del cfs._require_position
        cfs.purge_position_tolerance = .5
        self.assertIn('requires the toolhead at X10.000 Y150.000',
                      self.unload(cfs)[0])
        self.assertEqual(knife.rams, [])
        cfs._require_safe_motion = lambda *a: (10., 150., 10.)
        self.assertIsNone(self.unload(cfs)[0])
        self.assertEqual(knife.rams, [-7.2])


if __name__ == '__main__':
    unittest.main()
