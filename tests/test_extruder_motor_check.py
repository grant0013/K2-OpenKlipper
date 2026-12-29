"""After an extruder overcurrent the motor controller switches its output off
and "ok" after a clear does not mean it is back on (#54). The fake controller
here follows what Creality's motor firmware does: the output comes back only
when the enable line goes off and on with no fault latched, and while it is
off the live values keep their last numbers."""
import math
import os
import pathlib
import re
import struct
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "klippy"))

from extras import hark_safety  # noqa: E402
from extras import k2_motor_bus as bus  # noqa: E402
from extras import k2_motor_proto as proto  # noqa: E402

OVERCURRENT = 1 << 3
CONFIGS = ('mainline_stage2.cfg', 'mainline_stage2_k2plus.cfg')


class CommandError(Exception):
    pass


class Controller:
    def __init__(self):
        self.code = 0
        self.output = True
        self.position = 0.442
        self.recovers = True        # enable off/on switches the output on
        self.jammed = False         # trips again as soon as it is driven
        self.answers = True

    def trip(self, code=OVERCURRENT):
        self.code, self.output = code, False

    def enable_line(self, on):
        if not on:
            self.output = False
        elif self.code == 0 and self.recovers:
            self.output = True

    def turn(self, mm):
        if self.output:
            self.position = (self.position + mm / 6.9 * 2 * math.pi) % (
                2 * math.pi)
            if self.jammed:
                self.trip()

    def reply(self, addr, payload):
        payload = tuple(payload)
        if not self.answers:
            return b''
        if payload == bus.CLEAR_ERRORS:
            self.code = 0
            return b''
        if payload == bus.STATUS:
            return proto.build_frame(addr, bytes(
                [2 if self.code else 0, 0x0c])
                + struct.pack('<II', self.code, 0))
        if payload == bus.HANDSHAKE:
            return proto.build_frame(addr, [0, 0x0e, addr])
        if payload[1] == proto.FUNC_GET:
            return proto.build_frame(
                addr, bytes([0, 8]) + struct.pack('<f', self.position))
        return b''


class Toolhead:
    def __init__(self, motor, heater):
        self.motor, self.heater = motor, heater
        self.pos = [10., 20., 5., 100.]
        self.moves = []

    def get_extruder(self):
        return types.SimpleNamespace(get_heater=lambda: self.heater)

    def get_position(self):
        return list(self.pos)

    def manual_move(self, coord, speed):
        assert coord[:3] == [None, None, None]
        self.moves.append(coord[3] - self.pos[3])
        self.motor.turn(coord[3] - self.pos[3])
        self.pos[3] = coord[3]

    def wait_moves(self):
        pass


class Heater:
    def __init__(self, temp=260., target=260.):
        self.temp, self.target = temp, target

    @property
    def can_extrude(self):
        return self.temp >= 170.

    def get_temp(self, eventtime):
        return self.temp, self.target


class Gcmd:
    error = CommandError

    def __init__(self, **params):
        self.params, self.info, self.raw = params, [], []

    def get_int(self, name, default, **kw):
        return self.params.get(name, default)

    def respond_info(self, msg):
        self.info.append(msg)

    def respond_raw(self, msg):
        self.raw.append(msg)


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.note = os.path.join(self.dir.name, bus.E_CHECK_FILE)
        self.motor = Controller()
        self.heater = Heater()
        self.toolhead = Toolhead(self.motor, self.heater)
        self.enables = []

        def set_motors_enable(names, on):
            self.assertEqual(names, ['extruder'])
            self.enables.append(on)
            self.motor.enable_line(on)
        objects = {'toolhead': self.toolhead,
                   'stepper_enable': types.SimpleNamespace(
                       set_motors_enable=set_motors_enable)}
        b = self.bus = bus.K2MotorBus.__new__(bus.K2MotorBus)
        b.printer = types.SimpleNamespace(command_error=CommandError,
                                          lookup_object=objects.get)
        b.reactor = types.SimpleNamespace(monotonic=lambda: 0.,
                                          pause=lambda t: t)
        b.bus_motors, b.extruder_addr = (), 0x81
        b.e_send = object()
        b.last_faults = {}
        b.e_check_path, b.e_motor = self.note, 'ok'
        b.e_xfer = lambda addr, payload: (b'', self.motor.reply(addr,
                                                                payload))

    def check(self, **params):
        gcmd = Gcmd(**params)
        self.bus.cmd_MOTOR_CHECK_E(gcmd)
        return gcmd

    def fault(self):
        self.motor.trip()
        self.bus.query_protection('e')      # the safety watch's poll


class CheckTest(Base):
    def test_the_report(self):
        """Clear alone: "ok", output still off, values frozen."""
        self.fault()
        before, after, persistent = self.bus.recover_faults()
        self.assertEqual(proto.describe_protection(after['e']), 'ok')
        self.assertFalse(persistent)
        self.assertFalse(self.motor.output)
        self.assertIs(self.bus._extruder_turns(), False)
        self.assertEqual(self.bus.e_motor, 'check')

    def test_no_fault_does_nothing(self):
        self.check()
        self.assertEqual((self.toolhead.moves, self.enables), ([], []))

    def test_fault_then_check_switches_it_back_on(self):
        self.fault()
        self.assertTrue(os.path.exists(self.note))
        self.check()
        self.assertTrue(self.motor.output)
        self.assertEqual(self.enables, [False, True])
        self.assertEqual(self.bus.e_motor, 'ok')
        self.assertFalse(os.path.exists(self.note))
        self.assertAlmostEqual(sum(self.toolhead.moves), 0.)
        self.check()                        # and only once
        self.assertEqual(len(self.toolhead.moves), 2)

    def test_dead_motor_is_refused_from_then_on(self):
        self.fault()
        self.motor.recovers = False
        with self.assertRaisesRegex(CommandError, "motor is off: power cycle"):
            self.check()
        self.assertEqual(self.bus.e_motor, 'off')
        self.heater.temp = self.heater.target = 0.
        with self.assertRaisesRegex(CommandError, "motor is off: power cycle"):
            self.check(EARLY=1)
        self.assertEqual(len(self.toolhead.moves), 2)
        self.assertTrue(os.path.exists(self.note))

    def test_force_can_find_it_back_on(self):
        self.bus.e_motor = 'off'
        self.check(FORCE=1)
        self.assertEqual(self.bus.e_motor, 'ok')

    def test_a_later_fault_does_not_hide_off(self):
        self.bus.e_motor = 'off'
        self.fault()
        self.assertEqual(self.bus.e_motor, 'off')

    def test_never_moves_cold(self):
        for temp, target in ((25., 0.), (25., 260.), (240., 260.),
                             (260., 0.), (140., 140.)):
            self.fault()
            self.heater.temp, self.heater.target = temp, target
            with self.assertRaisesRegex(CommandError, "nozzle hot"):
                self.check()
            self.assertEqual((self.toolhead.moves, self.enables), ([], []))

    def test_force_cold_with_no_fault_does_not_claim_one(self):
        self.heater.temp = 25.
        with self.assertRaises(CommandError) as err:
            self.check(FORCE=1)
        self.assertIn("must be hot", str(err.exception))
        self.assertNotIn("faulted", str(err.exception))
        self.assertEqual((self.toolhead.moves, self.enables), ([], []))

    def test_early_lets_an_unchecked_motor_heat_up(self):
        self.fault()
        self.heater.temp = 25.
        self.check(EARLY=1)
        self.assertEqual(self.toolhead.moves, [])

    def test_jam_trips_again(self):
        self.fault()
        self.motor.jammed = True
        with self.assertRaisesRegex(CommandError, "clog or jam"):
            self.check()
        self.assertEqual(self.bus.e_motor, 'check')

    def test_no_answer_is_not_called_off(self):
        self.fault()
        self.motor.answers = False
        with self.assertRaisesRegex(CommandError, "does not answer"):
            self.check()
        self.assertEqual(self.bus.e_motor, 'check')

    def test_position_wraps_at_one_turn(self):
        self.motor.position = 0.05
        self.fault()
        self.check()
        self.assertEqual(self.bus.e_motor, 'ok')
        self.assertAlmostEqual(proto.angle_between(0.1, 6.2), 0.1832, 3)


class RestartTest(unittest.TestCase):
    """The note on disk outlives Klipper; set up by the real __init__."""
    def make(self, folder):
        printer = mock.MagicMock()
        printer.get_start_args.return_value = {
            'config_file': os.path.join(folder, 'printer.cfg')}
        config = mock.MagicMock()
        config.get_printer.return_value = printer
        config.get.side_effect = lambda n, d=None, **k: d
        for getter in ('getint', 'getfloat', 'getboolean', 'getlist',
                       'getchoice'):
            getattr(config, getter).side_effect = (
                (lambda n, c, d, **k: c[d]) if getter == 'getchoice'
                else (lambda n, d=None, **k: d))
        return bus.K2MotorBus(config)

    def test_state_survives_a_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            first = self.make(folder)
            self.assertEqual(first.e_motor, 'ok')
            first._set_e_motor('off')
            second = self.make(folder)      # maybe power cycled: look again
            self.assertEqual(second.e_motor, 'check')
            self.assertEqual(second.get_status(0.)['extruder_motor'], 'check')
            second._set_e_motor('ok')
            self.assertEqual(self.make(folder).e_motor, 'ok')


class ClearFaultsTest(Base):
    def clear(self):
        gcmd = Gcmd()
        self.bus.cmd_MOTOR_CLEAR_FAULTS(gcmd)
        return " ".join(gcmd.info)

    def test_clean_motor_says_nothing_new(self):
        self.assertNotIn("extruder motor", self.clear())

    def test_hot_checks_at_once(self):
        self.motor.trip()
        self.assertIn("turns again", self.clear())
        self.assertTrue(self.motor.output)

    def test_hot_and_dead_is_an_error(self):
        self.motor.trip()
        self.motor.recovers = False
        with self.assertRaisesRegex(CommandError, "power cycle"):
            self.clear()

    def test_cold_says_it_may_be_off(self):
        self.motor.trip()
        self.heater.temp = 25.
        self.assertIn("may still be off", self.clear())
        self.assertEqual(self.toolhead.moves, [])


class WakeTest(Base):
    def wake(self):
        self.bus._pause = lambda t: None
        self.assertTrue(self.bus._start_motor(
            'e', 0x81, self.motor.reply, (bus.STATUS, bus.CLEAR_ERRORS)))

    def test_fault_cleared_by_the_wake_is_remembered(self):
        self.motor.trip()
        self.wake()
        self.assertEqual(self.bus.e_motor, 'check')

    def test_power_on_tracking_error_is_normal(self):
        self.motor.code = proto.ERROR_TRACKING
        self.wake()
        self.assertEqual(self.bus.e_motor, 'ok')


class SafetyActionTest(unittest.TestCase):
    def watch(self, e_action):
        deprecated = []
        printer = types.SimpleNamespace(
            get_reactor=lambda: None, load_object=lambda c, n: None,
            lookup_object=lambda n: types.SimpleNamespace(
                register_command=lambda *a, **k: None),
            register_event_handler=lambda *a: None)
        config = types.SimpleNamespace(
            get_printer=lambda: printer,
            getfloat=lambda n, d=None, **k: d, getint=lambda n, d=None, **k: d,
            getchoice=lambda n, c, d: (c[e_action] if n == 'e_action'
                                       else c[d]),
            deprecate=lambda *a: deprecated.append(a))
        return hark_safety.HarkSafety(config), deprecated

    def test_log_becomes_pause(self):
        watch, deprecated = self.watch('log')
        self.assertEqual(watch.e_action, 'pause')
        self.assertEqual(deprecated, [('e_action', 'log')])

    def test_others_are_kept(self):
        for action in ('pause', 'cancel'):
            watch, deprecated = self.watch(action)
            self.assertEqual((watch.e_action, deprecated), (action, []))


class MacroOrderTest(unittest.TestCase):
    """The check sits after the nozzle is hot and before filament moves."""
    HOT = {'START_PRINT': r'CFS_PRINT_START|_SPOOL_PRINT_START',
           'CFS_LOAD_SLOT': r'CFS_CHANGE_SLOT',
           'CFS_UNLOAD_ACTIVE': r'CFS_CUT_UNLOAD',
           'LOAD_FILAMENT': r'G1 E', 'UNLOAD_FILAMENT': r'G1 E',
           'RESUME': r'CFS_CHANGE_RETRY|_RESUME_LOAD|_RESUME_GO'}

    def test_order(self):
        for cfg in CONFIGS:
            text = (ROOT / 'config' / cfg).read_text()
            for macro, use in self.HOT.items():
                body = re.search(r'^\[gcode_macro %s\]\n(.*?)(?=^\[)' % macro,
                                 text, re.M | re.S).group(1)
                lines = [l.strip() for l in body.splitlines()]
                first = [i for i, l in enumerate(lines)
                         if re.match(use, l)][0]
                checks = [i for i, l in enumerate(lines)
                          if l == 'MOTOR_CHECK_E']
                heats = [i for i, l in enumerate(lines)
                         if l.startswith('_HEAT_FAST')]
                where = "%s %s" % (cfg, macro)
                self.assertLess(heats[0], checks[0], where)
                self.assertLess(checks[0], first, where)
                self.assertLess(lines.index('MOTOR_CHECK_E EARLY=1'),
                                heats[0], where)


if __name__ == "__main__":
    unittest.main()
