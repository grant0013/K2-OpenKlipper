#!/usr/bin/env python3
"""The max flow cap from the last readings of a slot's filament
(hark_flow_cal history_*), through the whole FLOW_CAL_RUN command."""
import importlib
import json
import math
import os
import pathlib
import sys
import tempfile
import types
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).parents[1] / "klippy"))
fc = importlib.import_module("extras.hark_flow_cal")
AREA = math.pi * .875 ** 2


class Error(Exception):
    pass


class Config:
    error = Error

    def __init__(self, printer, path, **values):
        self.printer, self.values = printer, dict(values, state_path=path)

    def get_printer(self):
        return self.printer

    def get(self, key, default=None, **kw):
        return self.values.get(key, default)
    getfloat = getint = getfloatlist = get


class Gcmd:
    error = Error

    def __init__(self, **params):
        self.params, self.said = params, []

    def get(self, key, default=None, **kw):
        return self.params.get(key, default)

    def get_float(self, key, default=None, **kw):
        v = self.params.get(key, default)
        return None if v is None else float(v)

    def get_int(self, key, default=None, **kw):
        return int(self.params.get(key, default))

    def respond_info(self, msg, log=True):
        self.said.append(msg)


class Writer:
    def write(self, path, content, on_error=None):
        with open(path, "w") as f:
            f.write(content)


class Rig:
    """A printer whose gauge force bends upwards from self.bend mm^3/s."""

    def __init__(self, folder, **options):
        self.bend, self.breaks, self.temp = 14., None, 245.
        self.flow, self.now, self.ran = 0., 0., []
        self.slots = {'D': {'type': 'PETG', 'name': 'Elegoo PETG',
                            'color': 'FB8C00', 'pressure_advance': .079}}
        heater = types.SimpleNamespace(
            can_extrude=True, get_status=lambda t: {'target': self.temp})
        extruder = types.SimpleNamespace(
            filament_diameter=1.75, get_heater=lambda: heater,
            set_extrude_only_accel_limit=lambda a: a)

        def move(pos, velocity):
            self.flow = velocity * AREA
            self.now += 3.
        objects = {
            'toolhead': types.SimpleNamespace(
                get_extruder=lambda: extruder, move=move,
                get_position=lambda: [0., 0., 0., 0.],
                set_position=lambda p: None, wait_moves=lambda: None,
                get_last_move_time=lambda: self.now),
            'pa_pressure_log': types.SimpleNamespace(
                get_load_cell=lambda: types.SimpleNamespace(
                    add_client=lambda cb: None)),
            'gcode': types.SimpleNamespace(
                register_command=lambda *a, **k: None,
                run_script_from_command=self.ran.append),
            'hark_cfs_slots': types.SimpleNamespace(slots=self.slots),
            'k2_cfs': types.SimpleNamespace(
                get_status=lambda t: {'active_slot': 'D'}),
            'hark_file_writer': Writer()}
        self.printer = types.SimpleNamespace(
            get_reactor=lambda: types.SimpleNamespace(monotonic=lambda: 0.),
            lookup_object=lambda name, *d: objects.get(name, *d),
            register_event_handler=lambda *a: None,
            get_start_args=lambda: {})
        self.path = os.path.join(folder, "hark_flow_cal.json")
        self.options = options
        self.restart()

    def restart(self):
        self.cal = cal = fc.HarkFlowCal(
            Config(self.printer, self.path, **self.options))
        cal._wait_samples = lambda *a, **k: None
        cal._save_windows = lambda *a: None
        cal._rest_level = lambda *a: (self.now, 0.)
        cal._window = lambda *a: [self.force()] * 30
        cal._collector = lambda: ({'on': True, 'samples': []}, None)

    def force(self):
        f = self.flow
        if self.breaks and f >= self.breaks:
            return 1000.
        # 4% over the line at self.bend
        over = max(0., f - self.bend + 2.) / 2.
        return 15000. * f * (1. + .04 * over)

    def run(self, bend=None, **params):
        if bend is not None:
            self.bend = bend
        g = Gcmd(**dict({'APPLY': 1}, **params))
        self.cal.cmd_FLOW_CAL_RUN(g)
        self.said = g.said[-1]
        return self.cal.last['cap']


class SettledKnee(unittest.TestCase):
    def test_middle_of_the_readings(self):
        self.assertEqual(fc.settled_knee([14., 16., 14.6]), (14.6, True))
        # Even number: the lower of the two in the middle
        self.assertEqual(fc.settled_knee([14., 15., 16., 14.5]),
                         (14.5, True))

    def test_too_few_stand_alone(self):
        self.assertEqual(fc.settled_knee([14.]), (14., False))
        self.assertEqual(fc.settled_knee([16., 14.]), (14., False))

    def test_a_low_one_stands_alone(self):
        self.assertEqual(fc.settled_knee([15., 15., 12.]), (12., False))
        self.assertEqual(fc.settled_knee([None, None, 14.]), (14., False))

    def test_no_limit_found_counts_as_high(self):
        self.assertEqual(fc.settled_knee([14.5, 14., None]), (14.5, True))
        self.assertEqual(fc.settled_knee([None, None, None]), (None, True))


class FlowCapHistory(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = tmp.name
        self.rig = Rig(self.folder)

    def test_third_print_uses_the_middle(self):
        r = self.rig
        one, two = r.run(14.2), r.run(15.3)
        first = r.cal.last['knee']
        self.assertEqual(one, fc.cap_from_knee(
            r.cal.last['readings'][0], 3., 4.))
        self.assertEqual(two, fc.cap_from_knee(first, 3., 4.))
        three = r.run(14.8)
        knees = r.cal.last['readings']
        self.assertEqual(len(knees), 3)
        self.assertEqual(three, fc.cap_from_knee(sorted(knees)[1], 1.5, 4.))
        self.assertGreater(three, two)
        self.assertIn("slot D's last 3 readings", r.said)
        self.assertEqual(r.ran[-1], "SET_MAX_FLOW FLOW=%.1f" % three)

    def test_kept_over_a_restart_and_only_the_last_five(self):
        r = self.rig
        for i in range(7):
            r.run(14. + .1 * i)
            r.restart()
        self.assertEqual(len(r.cal.history['D']['knees']), 5)
        r.run(14.7)
        self.assertEqual(r.cal.last['settled'], 1)

    def test_low_reading_is_believed_at_once(self):
        r = self.rig
        for i in range(4):
            usual = r.run(16.)
        low = r.run(13.)
        self.assertEqual(low, fc.cap_from_knee(r.cal.last['knee'], 3., 4.))
        self.assertLess(low, usual - 3.)
        self.assertIn("part-blocked nozzle", r.said)

    def test_another_filament_or_temperature_starts_again(self):
        r = self.rig
        for change in (lambda: r.slots['D'].update(color='000000'),
                       lambda: setattr(r, 'temp', 255.),
                       lambda: r.slots['D'].update(name='Other')):
            for i in range(3):
                r.run(14.7)
            self.assertEqual(r.cal.last['settled'], 1)
            change()
            r.run(14.7)
            self.assertEqual(r.cal.last['settled'], 0)
            self.assertEqual(len(r.cal.last['readings']), 1)

    def test_saving_pressure_advance_keeps_the_readings(self):
        r = self.rig
        r.run(14.2)
        r.slots['D']['pressure_advance'] = .08
        r.run(14.2)
        self.assertEqual(len(r.cal.last['readings']), 2)

    def test_runs_with_own_settings_do_not_count(self):
        r = self.rig
        for i in range(3):
            r.run(14.7)
        cap = r.run(14.7, MARGIN=2)
        self.assertEqual(cap, fc.cap_from_knee(r.cal.last['knee'], 2., 4.))
        self.assertEqual(len(r.cal.history['D']['knees']), 3)

    def test_loss_of_force_is_not_averaged_away(self):
        r = self.rig
        for i in range(4):
            r.run(16.)
        r.breaks = 14.
        cap = r.run(16.)
        self.assertEqual(cap, 9.)
        self.assertEqual(len(r.cal.history['D']['knees']), 4)

    def test_no_slot_or_switched_off_is_as_before(self):
        self.rig.slots.clear()
        off = Rig(tempfile.mkdtemp(dir=self.folder), history_size=0)
        for r in (self.rig, off):
            for i in range(4):
                cap = r.run(14.7)
            self.assertEqual(cap, fc.cap_from_knee(
                r.cal.last['knee'], 3., 4.))
            self.assertFalse(os.path.exists(r.cal.history_path))

    def test_damaged_file_is_ignored(self):
        path = self.rig.cal.history_path
        for text in ("{", "[]", '{"D": {"knees": ["x"]}}', '{"D": 3}'):
            with open(path, "w") as f:
                f.write(text)
            self.rig.restart()
            self.assertEqual(self.rig.cal.history, {})
        with open(path, "w") as f:
            json.dump({'D': {'filament': None, 'knees': [14., None]}}, f)
        self.rig.restart()
        self.assertEqual(self.rig.cal.history['D']['knees'], [14., None])


if __name__ == "__main__":
    unittest.main()
