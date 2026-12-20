"""A Z home tap that misses searches once more, but only with a live sensor."""
import importlib
import pathlib
import sys
import types
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).parents[1] / "klippy"))
mod = importlib.import_module("extras.prtouch_mainline")
endstop = importlib.import_module("extras.prtouch_open.endstop")

# K2, 20 Dec 2026: Z was homed cold with a 1.09 mm blob on the nozzle, the
# print start wiped it off, and the tap ended at Z=-0.6 above the bed.
REAL_MISS = [
    -507, -506, -506, -135, 80, 123, 131, 133, 301, 313, 315, 327, 329, 295,
    288, 287, 287, 270, 290, 294, 295, 295, 295, 170, -78, -77, -95, -92, -92,
    -92, -119, -124, -125, -185, -258, -129, -129, -135, -136, -381, -385,
    -385, -385, -385, -36, -36, -165, -180, -183, -183, -183, -183, 1, 541,
    -261, -388, -413, -418, -419, -419, -51, -1859, -1771, -622]


class Err(Exception):
    pass


class Toolhead:
    def __init__(self):
        self.pos = [130., 125., 5., 0.]
        self.homed = True

    def get_position(self):
        return list(self.pos)

    def manual_move(self, pos, speed):
        self.pos = list(pos)

    def wait_moves(self):
        pass

    def set_position(self, pos, homing_axes=""):
        self.pos = list(pos)

    def get_kinematics(self):
        return types.SimpleNamespace(
            clear_homing_state=lambda axes: setattr(self, "homed", False))


class Gcmd:
    def __init__(self, **params):
        self.params = params
        self.info = []

    def get_int(self, name, default, **kw):
        return self.params.get(name, default)

    get_float = get_int

    def respond_info(self, msg):
        self.info.append(msg)

    def error(self, msg):
        return Err(msg)


class Bed:
    """contacts: the real contact Z at each tap (the last one repeats)."""

    def __init__(self, contacts, clean=True, search=3., position_min=-10.,
                 samples=3, cleanup_ok=True, state="standby", debris=True,
                 macro=True, after_clean=None, clean_error=False):
        self.contacts = list(contacts)
        self.cleaned = []
        self.targets = []
        self.toolhead = th = Toolhead()

        class Phoming:
            def probing_move(_, driver, movepos, speed, check_movement):
                self.targets.append(round(movepos[2], 4))
                z = (self.contacts.pop(0) if len(self.contacts) > 1
                     else self.contacts[0])
                if z < movepos[2]:
                    th.pos = list(movepos)
                    raise Err(mod._NO_TRIGGER_ERROR)
                th.pos[2] = z
                return [movepos[0], movepos[1], z]

        def run_script(script):
            self.cleaned.append(script)
            if clean_error:
                raise Err("wipe failed")
            th.pos = [205., 261., th.pos[2], -3.]
            if after_clean is not None:
                self.contacts[:] = after_clean

        objects = {
            "toolhead": th, "homing": Phoming(),
            "gcode": types.SimpleNamespace(
                Coord=tuple, run_script_from_command=run_script),
            "print_stats": types.SimpleNamespace(
                get_status=lambda t: {"state": state})}
        if macro:
            objects["gcode_macro _HOME_DEBRIS"] = object()
        p = self.probe = mod.PRTouchMainlineProbe.__new__(
            mod.PRTouchMainlineProbe)
        p.printer = types.SimpleNamespace(
            command_error=Err, is_shutdown=lambda: False,
            get_reactor=lambda: types.SimpleNamespace(
                monotonic=lambda: 0., pause=lambda t: None),
            lookup_object=lambda name, default=None: objects.get(
                name, default))
        p.config = types.SimpleNamespace()
        p.param_helper = types.SimpleNamespace(
            get_probe_params=lambda gcmd: {"lift_speed": 5.,
                                           "probe_speed": 1.})
        p.driver = types.SimpleNamespace(
            last_no_trigger=True, last_cleanup_ok=cleanup_ok,
            miss_was_clean=lambda: clean)
        p.cmd_helper = types.SimpleNamespace()
        p._z_frame = lambda: "frame"
        p.no_trigger_retries, p.no_trigger_retry_max_distance = 0, 2.
        p.home_samples, p.home_start_z, p.home_tolerance = samples, 5., .02
        p.home_settle_time, p.home_followup_guard = .5, .5
        p.home_max_touches, p.home_allowed_noisy = 10, 3
        p.home_contact_max_z, p.probe_minimum_z = 1.5, -.6
        p.home_miss_search = search
        p.home_debris_clean, p.scrub_travel_speed = debris, 100.
        self.position_min = position_min

    def home(self):
        gcmd = Gcmd()
        old = mod.probe_helpers.lookup_minimum_z
        mod.probe_helpers.lookup_minimum_z = lambda cfg: self.position_min
        try:
            self.probe.cmd_PRTOUCH_HOME_Z(gcmd)
        finally:
            mod.probe_helpers.lookup_minimum_z = old
            self.gcmd = gcmd
        return gcmd


class HomeMiss(unittest.TestCase):
    def test_bed_where_expected_is_unchanged(self):
        bed = Bed([.01])
        bed.home()
        self.assertEqual(bed.targets, [-.6, -.49, -.49])
        self.assertAlmostEqual(bed.toolhead.pos[2], 4.99)

    def test_blob_gone_finds_the_bed(self):
        bed = Bed([-1.085])
        info = bed.home().info
        # -0.6 misses, the wider search finds it, then normal short taps
        self.assertEqual(bed.targets, [-.6, -3., -1.585, -1.585])
        self.assertAlmostEqual(bed.toolhead.pos[2], 6.085)
        self.assertTrue(bed.toolhead.homed)
        self.assertFalse(any("KZ_ALIGN_MEASURE" in m for m in info))

    def test_blob_coming_off_between_taps(self):
        bed = Bed([.01, -1.08, -1.08, -1.08, -1.08])
        bed.home()
        self.assertEqual(bed.targets[:3], [-.6, -.49, -3.])
        self.assertAlmostEqual(bed.toolhead.pos[2], 6.08)

    def refused(self, bed, targets):
        with self.assertRaises(Err):
            bed.home()
        self.assertEqual(bed.targets, targets)
        self.assertFalse(bed.toolhead.homed)
        self.assertEqual(bed.toolhead.pos[2], 5.)
        self.assertIsNone(bed.probe.contact_plane_frame)
        self.assertEqual(
            sum("KZ_ALIGN_MEASURE" in m for m in bed.gcmd.info), 1)

    def test_doubtful_sensor_goes_no_further(self):
        self.refused(Bed([-1.], clean=False), [-.6])

    def test_failed_cleanup_goes_no_further(self):
        self.refused(Bed([-1.], cleanup_ok=False), [-.6])

    def test_only_one_wider_search(self):
        self.refused(Bed([-4.]), [-.6, -3.])

    def test_off(self):
        self.refused(Bed([-1.], search=0.), [-.6])

    def test_never_below_position_min(self):
        self.refused(Bed([-4.], position_min=-2.), [-.6, -2.])


class Debris(unittest.TestCase):
    """During a print start: warn, clean the nozzle once, tap again."""

    def test_miss_cleans_then_searches(self):
        bed = Bed([-1.085], state="printing")
        bed.home()
        self.assertEqual(len(bed.cleaned), 1)
        self.assertEqual(bed.targets, [-.6, -3., -1.585, -1.585])
        self.assertEqual(bed.toolhead.pos[:2], [130., 125.])
        self.assertAlmostEqual(bed.toolhead.pos[2], 6.085)

    def test_contact_too_high_is_cleaned_off(self):
        bed = Bed([2.2], state="printing", after_clean=[.01])
        bed.home()
        self.assertEqual(len(bed.cleaned), 1)
        self.assertIn("before the nozzle", bed.cleaned[0])
        self.assertEqual(bed.targets, [-.6, -.6, -.6, -.49, -.49])
        self.assertAlmostEqual(bed.toolhead.pos[2], 4.99)
        self.assertTrue(bed.toolhead.homed)

    def test_soft_blob_with_unequal_taps_is_cleaned_off(self):
        bed = Bed([.9, .8, .7, .6, .5, .4, .35, .28, .2, .1, .1],
                  state="printing", after_clean=[.01])
        bed.home()
        self.assertEqual(len(bed.cleaned), 1)
        self.assertIn("do not agree", bed.cleaned[0])
        self.assertAlmostEqual(bed.toolhead.pos[2], 4.99)

    def test_cleaned_only_once(self):
        for contacts, after in (([2.2], [2.2]), ([-4.], [-4.]),
                                ([2.2], [-4.])):
            bed = Bed(contacts, state="printing", after_clean=after)
            with self.assertRaises(Err):
                bed.home()
            self.assertEqual(len(bed.cleaned), 1)
            self.assertFalse(bed.toolhead.homed)

    def test_not_outside_a_print_start(self):
        for kw in ({"state": "standby"}, {"state": "paused"},
                   {"state": "printing", "debris": False},
                   {"state": "printing", "macro": False}):
            bed = Bed([2.2], **kw)
            with self.assertRaises(Err):
                bed.home()
            self.assertEqual(bed.cleaned, [])
            self.assertFalse(bed.toolhead.homed)

    def test_doubtful_sensor_is_not_cleaned(self):
        bed = Bed([-1.], clean=False, state="printing")
        with self.assertRaises(Err):
            bed.home()
        self.assertEqual((bed.cleaned, bed.targets), ([], [-.6]))

    def test_failed_clean_leaves_z_unhomed(self):
        for contacts in ([2.2], [-1.]):
            bed = Bed(contacts, state="printing", clean_error=True)
            with self.assertRaisesRegex(Err, "wipe failed"):
                bed.home()
            self.assertFalse(bed.toolhead.homed)

    def test_good_taps_do_not_clean(self):
        bed = Bed([.01], state="printing")
        bed.home()
        self.assertEqual(bed.cleaned, [])


class CleanMiss(unittest.TestCase):
    def clean(self, values, missed=True):
        e = endstop.PRTouchEndstopWrapper.__new__(
            endstop.PRTouchEndstopWrapper)
        e.cfg = types.SimpleNamespace(min_hold=4000)
        e.last_no_trigger = missed
        e.last_miss_samples = list(values)
        return e.miss_was_clean()

    def test_real_miss(self):
        self.assertTrue(self.clean(REAL_MISS))

    def test_no_miss(self):
        self.assertFalse(self.clean(REAL_MISS, missed=False))

    def test_dead_sensor(self):
        self.assertFalse(self.clean([]))
        self.assertFalse(self.clean([0] * 64))
        self.assertFalse(self.clean([-507, -506] * 32))

    def test_few_samples(self):
        self.assertFalse(self.clean(REAL_MISS[:20]))

    def test_pressing_without_a_trigger(self):
        # On the bed, rising force, but the trigger line stayed quiet
        self.assertFalse(self.clean([300 * i for i in range(64)]))
        self.assertFalse(self.clean([-300 * i for i in range(64)]))
        # Pressed all along: steady, high force
        self.assertFalse(self.clean([9000 + i for i in range(64)]))


class ReadMiss(unittest.TestCase):
    def test_samples_are_kept_with_the_log_off(self):
        for dump in (True, False):
            e = endstop.PRTouchEndstopWrapper.__new__(
                endstop.PRTouchEndstopWrapper)
            sent = []
            e.step_mcu = types.SimpleNamespace(is_fileoutput=lambda: False)
            e.pres_oid, e.last_miss_samples = 1, []
            e.cfg = types.SimpleNamespace(probe_fail_dump=dump)
            e.obj = types.SimpleNamespace(gcode=types.SimpleNamespace(
                respond_info=sent.append))

            def read(args):
                return {"len": 16, "datas": b"d", "ticks": b"t",
                        "tri_chxs": 0, "buf_len": 64}
            e.sampler = types.SimpleNamespace(proto=types.SimpleNamespace(
                read=types.SimpleNamespace(send=read)))
            old = endstop.zip_mod.unzip_data
            endstop.zip_mod.unzip_data = (
                lambda data, signed: (16, list(range(16))))
            try:
                e._read_miss_buffer()
            finally:
                endstop.zip_mod.unzip_data = old
            self.assertEqual(len(e.last_miss_samples), 64)
            self.assertEqual(len(sent), 1 if dump else 0)


if __name__ == "__main__":
    unittest.main()
