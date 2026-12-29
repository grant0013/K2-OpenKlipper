import importlib
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).parents[1] / "klippy"))
cfs_mod = importlib.import_module("extras.k2_cfs")


class Obj:
    def __init__(self, status):
        self.status = status

    def get_status(self, eventtime=None):
        return self.status


class FakeBus:
    """CoreXY: a ram at or beyond stop_x latches a stall on stall_motor
    (the Y motor on a real K2), and stall homing X latches one on Y. A
    latch stays until clear_faults."""
    def __init__(self, cfs, stop_x, noisy=(), stall_motor='x'):
        self.cfs, self.stop_x, self.noisy = cfs, stop_x, set(noisy)
        self.stall_motor = stall_motor
        self.latched = {'x': False, 'y': False}
        self.cleared = 0
        self.modes = []
        self.pull_x = -99.
        self.mode_ok = True

    def set_motor_stall_mode(self, name, mode):
        self.modes.append((name, mode))
        return self.mode_ok

    def ram(self, x):
        if x <= self.stop_x + 1e-9 or round(x, 2) in self.noisy:
            self.latched[self.stall_motor] = True
            # a pulse on the stall wire; the status query reads clean
            self.cfs._handle_cutter_stall(0., 1, 'PB11')
            self.cfs._handle_cutter_stall(0., 0, 'PB11')

    def homed(self):
        self.latched['y'] = True
        self.cfs._handle_cutter_stall(0., 1, 'PB12')

    def query_protection(self, name):
        return {'stalled': False, 'has_error': False}

    def clear_faults(self, name):
        self.cleared += 1
        self.latched[name] = False


class FakeGcode:
    def __init__(self, cfs):
        self.cfs = cfs
        self.scripts = []
        self.x = 50.

    def run_script_from_command(self, script):
        self.scripts.append(script)
        for line in script.splitlines():
            if line.startswith("G1 X-"):
                self.x = float(line.split()[1][1:])
                self.cfs.bus.ram(self.x)
            elif line.startswith("G1 X50"):
                if self.x <= self.cfs.bus.pull_x + 1e-9:
                    self.cfs._handle_cutter_stall(0., 1, 'PB11')
                self.x = 50.
            elif line.startswith("G28 X"):
                self.cfs.bus.homed()


class Cmd:
    def __init__(self, params):
        self.params = params
        self.info = []

    def get(self, name, default=None):
        return self.params.get(name, default)

    def get_int(self, name, default=None, **kw):
        return int(self.params.get(name, default))

    def get_float(self, name, default=None, **kw):
        v = self.params.get(name, default)
        return None if v is None else float(v)

    def respond_info(self, msg):
        self.info.append(msg)

    def error(self, msg):
        return RuntimeError(msg)


class Reactor:
    def monotonic(self):
        return 0.

    def pause(self, t):
        return t


def make_cfs(stop_x, noisy=(), stall_motor='x'):
    cfs = cfs_mod.K2CFS.__new__(cfs_mod.K2CFS)
    cfs.gcode = FakeGcode(cfs)
    bus = cfs.bus = FakeBus(cfs, stop_x, noisy, stall_motor)
    objects = {'k2_motor_bus': bus,
               'toolhead': Obj({'max_accel': 12000.})}

    class P:
        def lookup_object(self, name, default=None):
            return objects.get(name, default)

        def get_reactor(self):
            return Reactor()
    cfs.printer = P()
    cfs.status = {}
    cfs.cutter_cal_start_x = -5.
    cfs.cutter_cal_min_x = -9.5
    cfs.cutter_stall_offset = .4
    cfs.cutter_stall_pins = ('PB11', 'PB12')
    cfs.cutter_stall_trips = None
    cfs.cutter_x, cfs.cutter_y, cfs.cutter_speed = 10., 150., 200.
    cfs.cutter_ram_speed, cfs.cutter_ram_accel = 500., 5000.
    cfs.cutter_cut_x = -7.2
    cfs.cutter_switch_state = True
    cfs._require_idle = cfs._require_safe_motion = lambda *a: None
    cfs._nozzle_has_filament = lambda: False
    return cfs, bus


class CutterStallTest(unittest.TestCase):
    def run_cal(self, cfs, **params):
        p = {'METHOD': 'STALL', 'CONFIRM': '1'}
        p.update(params)
        cmd = Cmd(p)
        cfs.cmd_CFS_CUTTER_CALIBRATE(cmd)
        return cmd

    def test_two_hits_in_a_row_give_the_cut_position(self):
        cfs, bus = make_cfs(-8.0)
        cmd = self.run_cal(cfs)
        # hits at -8.0 and -8.1; cut 0.4 short of the second
        self.assertEqual(cfs.status['cutter_cal_x'], -7.7)
        self.assertIn('cutter_cut_x: -7.70', cmd.info[-1])
        # X homed once, at the end
        self.assertEqual(sum('G28 X' in s for s in cfs.gcode.scripts), 1)
        self.assertIn('G28 X', cfs.gcode.scripts[-1])

    def test_says_when_the_knife_stayed_stuck(self):
        # 29 Dec 2026, K2: stuck in the cut end left in an empty toolhead
        # None = a sensor that never changes (DXC2): nothing to say
        for state, warned in ((True, 0), (None, 0), (False, 1)):
            cfs, bus = make_cfs(-7.9)
            cfs.cutter_switch_state = state
            cmd = self.run_cal(cfs)
            self.assertEqual(cfs.status['cutter_cal_x'], -7.6)
            self.assertEqual(
                sum('knife has not come back' in m for m in cmd.info), warned)

    def test_same_result_as_creality_on_a_real_k2(self):
        # 19 Dec 2026: stock hit at -6.4 and -6.5 and saved -6.10
        cfs, bus = make_cfs(-6.4)
        self.run_cal(cfs)
        self.assertEqual(cfs.status['cutter_cal_x'], -6.1)
        rams = [s for s in cfs.gcode.scripts if 'G1 X-' in s]
        self.assertEqual(len(rams), 16)
        self.assertTrue(all('ACCEL=25000' in s and 'F6000' in s
                            for s in rams))

    def test_pulling_away_counts_like_creality(self):
        # 19 Dec 2026, same K2 without stock's 1.5 mm shift: pulses pulling
        # away from X-7.8 on, pushing from X-8.3 on. Stock -6.10 = -7.60.
        cfs, bus = make_cfs(-8.3)
        bus.pull_x = -7.8
        self.run_cal(cfs)
        self.assertEqual(cfs.status['cutter_cal_x'], -7.6)

    def test_x_motor_mode_is_set_and_put_back(self):
        cfs, bus = make_cfs(-6.4)
        self.run_cal(cfs)
        self.assertEqual(bus.modes, [('x', 3), ('x', 2)])
        cfs, bus = make_cfs(-20.)
        with self.assertRaises(RuntimeError):
            self.run_cal(cfs)
        self.assertEqual(bus.modes, [('x', 3), ('x', 2)])

    def test_no_push_when_the_mode_is_not_taken(self):
        cfs, bus = make_cfs(-6.4)
        bus.mode_ok = False
        with self.assertRaises(RuntimeError) as ctx:
            self.run_cal(cfs)
        self.assertIn('did not take', str(ctx.exception))
        self.assertFalse([s for s in cfs.gcode.scripts if 'G1 X-' in s])

    def test_needs_the_stall_wires(self):
        cfs, bus = make_cfs(-6.4)
        cfs.cutter_stall_pins = ()
        with self.assertRaises(RuntimeError):
            self.run_cal(cfs)
        self.assertEqual(bus.modes, [])

    def test_stops_at_the_stock_limit(self):
        cfs, bus = make_cfs(-20.)
        with self.assertRaises(RuntimeError):
            self.run_cal(cfs)
        deepest = min(float(l.split()[1][1:]) for s in cfs.gcode.scripts
                      for l in s.splitlines() if l.startswith('G1 X-'))
        self.assertEqual(deepest, -9.5)

    def test_a_stall_on_the_y_motor_is_a_hit(self):
        # 11-02 on a real K2: the ram stalled the Y motor, X read clean
        cfs, bus = make_cfs(-8.0, stall_motor='y')
        self.run_cal(cfs)
        self.assertEqual(cfs.status['cutter_cal_x'], -7.7)

    def test_the_stall_flag_homing_leaves_is_not_a_hit(self):
        # homing X after the first hit latches a stall on Y; without the
        # clear after homing, the next ram would read as a hit anyway
        cfs, bus = make_cfs(-8.0, noisy=(-6.0,), stall_motor='y')
        self.run_cal(cfs)
        self.assertEqual(cfs.status['cutter_cal_x'], -7.7)

    def test_a_single_noisy_hit_is_not_the_answer(self):
        cfs, bus = make_cfs(-8.0, noisy=(-6.0,))
        self.run_cal(cfs)
        self.assertEqual(cfs.status['cutter_cal_x'], -7.7)

    def test_never_hits_fails_and_changes_nothing(self):
        cfs, bus = make_cfs(-20.)
        with self.assertRaises(RuntimeError) as ctx:
            self.run_cal(cfs)
        self.assertIn('unchanged', str(ctx.exception))
        self.assertIsNone(cfs.status['cutter_cal_x'])
        self.assertTrue(cfs.gcode.scripts[-1].endswith(
            'RESTORE_GCODE_STATE NAME=K2_CUT_STALL'))

    def test_needs_confirm_and_no_filament(self):
        cfs, bus = make_cfs(-8.0)
        with self.assertRaises(RuntimeError):
            self.run_cal(cfs, CONFIRM='0')
        cfs._nozzle_has_filament = lambda: True
        with self.assertRaises(RuntimeError):
            self.run_cal(cfs)


if __name__ == '__main__':
    unittest.main()
