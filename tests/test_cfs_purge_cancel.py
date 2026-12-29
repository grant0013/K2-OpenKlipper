# CANCEL_PRINT during the purge of a print start (issue 44): the rest of the
# pushes are left out, but the strand is still cooled, retracted and wiped
# off. An uncancelled purge sends what it always did.
import importlib
import pathlib
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).parents[1] / "klippy"))
cfs_mod = importlib.import_module("extras.k2_cfs")
gcode_mod = importlib.import_module("gcode")


class Cmd:
    error = RuntimeError

    def __init__(self, **params):
        self.params, self.info = params, []

    def get_int(self, name, default=None, **kw):
        return int(self.params.get(name, default))

    def get_float(self, name, default=None, **kw):
        value = self.params.get(name, default)
        return None if value is None else float(value)

    def respond_info(self, msg):
        self.info.append(msg)


class FakeGcode:
    def __init__(self, cancel_at=None):
        self.lines, self.start_cancel = [], False
        self.cancel_at = cancel_at

    def run_script_from_command(self, script):
        self.lines += script.split('\n')
        if self.cancel_at and len(
                [l for l in self.lines if l.startswith('G1 E')]
                ) >= self.cancel_at:
            self.start_cancel = True

    def check_start_cancel(self):
        if self.start_cancel:
            raise gcode_mod.StartCancelled("Print start cancelled")


def purge(cancel_at=None, wheel=None, **params):
    cfs = cfs_mod.K2CFS.__new__(cfs_mod.K2CFS)
    cfs.gcode = FakeGcode(cancel_at)
    cfs.printer = types.SimpleNamespace(
        lookup_object=lambda name: types.SimpleNamespace(
            get_status=lambda t: {'max_accel': 20000.}))
    for name in ('_require_cfs', '_require_actuation', '_require_idle',
                 '_require_position', '_require_hot_extruder', '_set_fans'):
        setattr(cfs, name, mock.Mock())
    cfs._require_safe_motion = lambda *a: [0., 0., 0.]
    cfs._nozzle_has_filament = lambda: True
    cfs._measuring = lambda: {}
    cfs._path_mask = lambda m: cfs.SLOT_MASKS['C']
    cfs._run_query = lambda n: {'box_mode_code': cfs.BOX_MODE_IDLE}
    cfs._purge_fan = lambda slots: 0
    cfs._fan_speeds = lambda: {}
    cfs._purge_wipe_script = lambda final: 'WIPE FINAL=%d' % final
    cfs.status, cfs.sensor_stuck = {'last_unloaded_slot': 'A'}, False
    cfs.purge_x = cfs.purge_y = 0.
    cfs.purge_extrude_length, cfs.purge_extrude_speed = 180., 6.
    cfs.purge_minimum_actual_length, cfs.purge_chunk_length = 160., 90.
    cfs.purge_retract_length, cfs.purge_retract_speed = 2., 30.
    cfs.purge_cool_time, cfs.purge_cool_fan = 5., 1.
    cfs.clean_accel = 5000.
    cfs._purge_flow_speed = lambda slots: 6.
    cfs.purge_clog_check = wheel is not None
    cfs._read_wheel = lambda: 0.
    cfs._check_purge_wheel = lambda before, length: wheel.append(length)
    error = None
    try:
        cfs.cmd_CFS_PURGE(Cmd(CONFIRM=1, **params))
    except Exception as e:
        error = e
    return cfs.gcode.lines, error


END = ['M400', 'M106 S255', 'G4 P5000', 'M106 S0', 'G1 E-2.000 F1800.000']
RESTORE = ['SET_VELOCITY_LIMIT ACCEL=20000.000',
           'RESTORE_GCODE_STATE NAME=K2_CFS_PURGE']


class PurgeCancelTest(unittest.TestCase):
    def test_uncancelled_purge_is_unchanged(self):
        lines, error = purge()
        self.assertIsNone(error)
        push = ['G1 E16.200 F360.000', 'G1 E1.800 F60']
        self.assertEqual(lines, (
            ['SAVE_GCODE_STATE NAME=K2_CFS_PURGE', 'M220 S100', 'M221 S100',
             'SET_VELOCITY_LIMIT ACCEL=5000.000', 'M83', 'M106 S0']
            + push * 5 + END + ['WIPE FINAL=0', 'M83', 'M106 S0',
                                'G1 E18.200 F360.000', 'G1 E1.800 F60']
            + push * 4 + END + ['WIPE FINAL=1'] + RESTORE))

    def test_cancel_in_the_first_block(self):
        lines, error = purge(cancel_at=3)
        self.assertIsInstance(error, gcode_mod.StartCancelled)
        pushes = [l for l in lines if l.startswith('G1 E') and '-' not in l]
        self.assertEqual(len(pushes), 3)
        self.assertEqual(lines[-8:], END + ['WIPE FINAL=1'] + RESTORE)

    def test_cancel_at_the_very_end(self):
        lines, error = purge(cancel_at=20)
        self.assertIsInstance(error, gcode_mod.StartCancelled)
        self.assertEqual(lines[-8:], END + ['WIPE FINAL=1'] + RESTORE)

    def test_a_purge_cut_short_is_not_taken_for_a_clog(self):
        for cancel_at, checks in ((None, [90., 90.]), (3, []), (14, [90.])):
            wheel = []
            purge(cancel_at=cancel_at, wheel=wheel)
            self.assertEqual(wheel, checks, cancel_at)


if __name__ == '__main__':
    unittest.main()
