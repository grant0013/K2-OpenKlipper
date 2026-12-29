"""PRTOUCH_HOME_Z: follow-up taps start home_followup_start above the
contact already measured, and the home still ends retracted at START_Z."""
import importlib
import pathlib
import sys
import types
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).parents[1] / "klippy"))
pm = importlib.import_module("extras.prtouch_mainline")


class FakeToolhead:
    def __init__(self):
        self.pos = [130., 130., 5., 0.]
        self.moves = []
        self.homed = None

    def get_position(self):
        return list(self.pos)

    def manual_move(self, pos, speed):
        self.pos = list(pos)
        self.moves.append(round(pos[2], 4))

    def wait_moves(self):
        pass

    def set_position(self, pos, homing_axes=""):
        self.pos = list(pos)
        self.homed = homing_axes

    def get_kinematics(self):
        return types.SimpleNamespace(clear_homing_state=lambda axes: None)


class Cmd:
    def __init__(self, **p):
        self.p = p
        self.info = []

    def get_int(self, k, d, **kw):
        return int(self.p.get(k, d))

    def get_float(self, k, d, **kw):
        v = self.p.get(k, d)
        return None if v is None else float(v)

    def get(self, k, d=None):
        return self.p.get(k, d)

    def respond_info(self, m):
        self.info.append(m)

    def error(self, m):
        return RuntimeError(m)


def make(followup, contacts, retry=True):
    th = FakeToolhead()
    feed = iter(contacts)
    starts = []

    targets = []

    def probing_move(movepos, speed, start_z, gcmd, hint=True):
        starts.append(round(th.pos[2], 4))
        targets.append(round(movepos[2], 4))
        z = next(feed)
        if z is None:
            # no contact down to the target
            th.pos[2] = movepos[2]
            raise RuntimeError(pm._NO_TRIGGER_ERROR)
        th.pos[2] = z
        return z

    th.scripts = []

    def script(text):
        th.scripts.append((text, list(th.pos)))
        th.pos = [98., 266., 30., 0.]          # ends somewhere else
        if text == "FAILS":
            raise RuntimeError("wiper trouble")

    objs = {"toolhead": th,
            "gcode": types.SimpleNamespace(
                Coord=lambda c: c, run_script_from_command=script)}
    reactor = types.SimpleNamespace(pause=lambda t: None, monotonic=lambda: 0.)
    printer = types.SimpleNamespace(
        lookup_object=lambda n, d=None: objs.get(n, d),
        get_reactor=lambda: reactor, command_error=RuntimeError,
        is_shutdown=lambda: False)
    self = types.SimpleNamespace(
        printer=printer, config=None,
        param_helper=types.SimpleNamespace(get_probe_params=lambda g: {
            "probe_speed": 1., "lift_speed": 5.}),
        home_samples=3, home_start_z=5., home_tolerance=0.03,
        home_max_touches=5, home_allowed_noisy=1, home_settle_time=0.,
        home_followup_guard=0.5, home_followup_start=followup,
        probe_minimum_z=-1.5, contact_plane_frame=None,
        home_followup_full_retry=retry, home_contact_max_z=0.,
        driver=types.SimpleNamespace(last_no_trigger=True,
                                     last_cleanup_ok=True),
        _z_frame=lambda: "frame", probing_move=probing_move,
        cmd_helper=types.SimpleNamespace())
    self._clean_dirty_nozzle = types.MethodType(
        pm.PRTouchMainline._clean_dirty_nozzle, self) \
        if hasattr(pm, "PRTouchMainline") else types.MethodType(
            [c for c in vars(pm).values() if isinstance(c, type)
             and hasattr(c, "cmd_PRTOUCH_HOME_Z")][0]._clean_dirty_nozzle,
            self)
    th.cleared = []
    th.get_kinematics = lambda: types.SimpleNamespace(
        clear_homing_state=th.cleared.append)
    self.th = th
    th.targets = targets
    return self, th, starts


class FollowupTest(unittest.TestCase):
    def setUp(self):
        self._lmz = pm.probe_helpers.lookup_minimum_z
        pm.probe_helpers.lookup_minimum_z = lambda cfg: -1.5

    def tearDown(self):
        pm.probe_helpers.lookup_minimum_z = self._lmz

    def run_home(self, followup, contacts, retry=True, **params):
        self_, th, starts = make(followup, contacts, retry)
        self.th = th
        gcmd = Cmd(**params)
        pm.PRTouchMainline.cmd_PRTOUCH_HOME_Z(self_, gcmd) \
            if hasattr(pm, "PRTouchMainline") else \
            [c for c in vars(pm).values() if isinstance(c, type)
             and hasattr(c, "cmd_PRTOUCH_HOME_Z")][0].cmd_PRTOUCH_HOME_Z(
                self_, gcmd)
        return th, starts, gcmd

    def test_followups_start_near_the_first_contact(self):
        th, starts, gcmd = self.run_home(1.0, [-0.40, -0.41, -0.40])
        self.assertEqual(starts, [5.0, 0.6, 0.595])
        # ends retracted at START_Z, Z=0 at the median contact
        self.assertAlmostEqual(th.pos[2], 5.0 + 0.40)
        self.assertEqual(th.homed, "z")

    def test_off_keeps_start_z(self):
        th, starts, gcmd = self.run_home(0.0, [-0.40, -0.41, -0.40])
        self.assertEqual(starts, [5.0, 5.0, 5.0])
        self.assertAlmostEqual(th.pos[2], 5.40)

    def test_never_starts_above_start_z(self):
        th, starts, gcmd = self.run_home(5.0, [4.2, 4.21, 4.2])
        self.assertEqual(starts, [5.0, 5.0, 5.0])

    def test_followup_searches_below_the_lowest_contact(self):
        th, starts, gcmd = self.run_home(1.0, [-0.40, -0.10, -0.41, -0.40])
        # the third tap searches 0.5 below the LOWEST contact (-0.40), not
        # the median of -0.40 / -0.10
        self.assertAlmostEqual(th.targets[2], -0.9)

    def test_ooze_contact_gets_one_full_depth_retry(self):
        # 29 Nov 2026: tap 1 read 0.955 (ooze on the tip), tap 2 searched
        # only to 0.455 and found nothing, and the print was aborted
        th, starts, gcmd = self.run_home(
            1.0, [0.955, None, -0.20, -0.21, -0.20])
        self.assertEqual(th.targets[2], -1.5)      # the full-depth retry
        self.assertEqual(starts[2], 5.0)           # from START_Z
        self.assertTrue(any("ooze" in m for m in gcmd.info))
        self.assertEqual(th.homed, "z")

    def test_retry_off_still_aborts(self):
        with self.assertRaises(RuntimeError):
            self.run_home(1.0, [0.955, None, -0.20, -0.21], retry=False)

    def test_false_strip_contact_is_tapped_again(self):
        # 14 Dec 2026 on the Hi: NOZZLE_CLEAR's strip tap read 3.03 (a good
        # one reads 0.99 to 2.27) and the print stopped at the next touch
        strip = dict(START_Z=8, SAMPLES=1, MAX_TOUCHES=1, ALLOWED_NOISY=0,
                     MAX_CONTACT_Z=2.8)
        th, starts, gcmd = self.run_home(1.0, [3.03, 1.43], **strip)
        self.assertEqual(starts, [8.0, 8.0])
        self.assertAlmostEqual(th.pos[2], 8.0 - 1.43)
        self.assertEqual(th.homed, "z")
        self.assertTrue(any("tapping again" in m for m in gcmd.info))

    def test_two_false_contacts_leave_z_unhomed(self):
        with self.assertRaisesRegex(RuntimeError, "Z home refused"):
            self.run_home(1.0, [3.03, 3.01], SAMPLES=1, MAX_TOUCHES=1,
                          ALLOWED_NOISY=0, MAX_CONTACT_Z=2.8)

    # A dirty nozzle is cleaned once, then tapped again (23 Dec 2026)
    BED = dict(MAX_CONTACT_Z=2.0, ON_DIRTY="CLEAN")
    STRIP = dict(START_Z=5, SAMPLES=1, MAX_TOUCHES=1, ALLOWED_NOISY=0,
                 MAX_CONTACT_Z=2.8, ON_DIRTY="CLEAN", ASSUME_Z=1.6)

    def test_dirty_first_tap_is_cleaned_and_tapped_again(self):
        th, starts, gcmd = self.run_home(
            1.0, [4.671, 4.744, 1.19, 1.20, 1.19], **self.BED)
        self.assertEqual([s for s, _ in th.scripts], ["CLEAN"])
        # Z was still known while it cleaned, and is homed after
        self.assertEqual((th.cleared, th.homed), ([], "z"))
        self.assertAlmostEqual(th.pos[2], 5. - 1.19)
        # back over the bed centre before it came down again
        self.assertEqual(th.pos[:2], [130., 130.])
        self.assertEqual(starts[2], 5.0)
        self.assertTrue(any("looks dirty" in m and "4.671" in m
                            for m in gcmd.info))

    def test_one_false_contact_needs_no_clean(self):
        th, _, _ = self.run_home(1.0, [4.6, .01, .02, .01], **self.BED)
        self.assertEqual(th.scripts, [])

    def test_taps_that_do_not_agree_are_a_dirty_nozzle_too(self):
        th, _, _ = self.run_home(
            1.0, [.9, .7, .5, .3, .1, 0., .01, 0.], **self.BED)
        self.assertEqual(len(th.scripts), 1)
        self.assertAlmostEqual(th.pos[2], 5.)

    def test_still_there_after_the_clean_stops(self):
        with self.assertRaisesRegex(RuntimeError, "cleaned and tapped again"
                                    ".*home refused.*4.700, 4.710"):
            self.run_home(1.0, [4.67, 4.74, 4.70, 4.71, 0., 0., 0.],
                          **self.BED)
        self.assertEqual(len(self.th.scripts), 1)
        self.assertEqual((self.th.cleared, self.th.homed), (["z"], None))

    def test_a_failed_clean_leaves_z_unhomed(self):
        with self.assertRaisesRegex(RuntimeError, "wiper trouble"):
            self.run_home(1.0, [4.67, 4.74], MAX_CONTACT_Z=2.0,
                          ON_DIRTY="FAILS")
        self.assertEqual((self.th.cleared, self.th.homed), (["z"], None))

    def test_no_bed_at_all_is_not_a_dirty_nozzle(self):
        with self.assertRaisesRegex(RuntimeError, pm._NO_TRIGGER_ERROR[:20]):
            self.run_home(1.0, [None], **self.BED)
        self.assertEqual((self.th.scripts, self.th.cleared), ([], ["z"]))

    def test_strip_goes_on_with_a_blob_that_stays(self):
        th, _, gcmd = self.run_home(1.0, [4.9, 4.9, 4.8, 4.8], **self.STRIP)
        self.assertEqual((len(th.scripts), th.homed), (1, "z"))
        self.assertAlmostEqual(th.pos[2], 5. - 1.6)
        self.assertTrue(any("usual height 1.60" in m for m in gcmd.info))

    def test_strip_zero_is_never_on_top_of_a_blob(self):
        for contact, zero in ((2.5, 1.6), (1.2, 1.2), (.99, .99)):
            th, _, _ = self.run_home(1.0, [contact], **self.STRIP)
            self.assertAlmostEqual(th.pos[2], 5. - zero)
            self.assertEqual(th.scripts, [])


if __name__ == "__main__":
    unittest.main()
