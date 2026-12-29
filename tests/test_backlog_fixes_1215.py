"""Fixes promised on GitHub on 15 Dec 2026:
#7  G28 waits for the start-up motor wake (MOTOR_WAIT_READY)
#14 the mesh reaches its first point at first_move_z, then lowers
#15 the first-layer Z comp console line shows the values you set
#16 a G28 outside a print counts as a warm start
#17 light auto-off counts from the last real activity
#19 optional hold after a completed print (END_PRINT hold_time)
Macros are rendered from the real K2 and K2 Plus configs with a fake
printer (they need jinja2, as on the K2; skipped without it)."""
import ast
import configparser
import importlib
import pathlib
import re
import sys
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "klippy"))
bus_mod = importlib.import_module("extras.k2_motor_bus")
probe_mod = importlib.import_module("extras.probe")

try:
    import jinja2
except ImportError:
    jinja2 = None

CONFIGS = ('mainline_stage2.cfg', 'mainline_stage2_k2plus.cfg')


# --- #7 MOTOR_WAIT_READY ---------------------------------------------------

class WakeReactor:
    def __init__(self, bus, ready_at):
        self.now, self.bus, self.ready_at = 100., bus, ready_at

    def monotonic(self):
        return self.now

    def pause(self, when):
        self.now = when
        if self.ready_at is not None and self.now >= self.ready_at:
            self.bus.motors_ready = True
            self.bus.waking = False


class GCmd:
    def __init__(self, **params):
        self.params, self.info = params, []

    def get_float(self, name, default=None, **kw):
        return float(self.params.get(name, default))

    def get(self, name, default=None):
        return self.params.get(name, default)

    def respond_info(self, msg):
        self.info.append(msg)

    def error(self, msg):
        return RuntimeError(msg)


def make_bus(waking, ready_at):
    bus = bus_mod.K2MotorBus.__new__(bus_mod.K2MotorBus)
    bus.motors_ready, bus.waking = False, waking
    bus.reactor = WakeReactor(bus, ready_at)
    return bus


class MotorWaitReadyTest(unittest.TestCase):
    def test_waits_for_the_start_up_wake(self):
        bus = make_bus(waking=True, ready_at=109.9)
        gcmd = GCmd()
        bus.cmd_MOTOR_WAIT_READY(gcmd)
        self.assertTrue(bus.motors_ready)
        self.assertGreaterEqual(bus.reactor.now, 109.9)
        self.assertIn('Waiting', gcmd.info[0])

    def test_no_wait_when_ready(self):
        bus = make_bus(waking=False, ready_at=None)
        bus.motors_ready = True
        bus.cmd_MOTOR_WAIT_READY(GCmd())
        self.assertEqual(bus.reactor.now, 100.)

    def test_fails_at_once_when_no_wake_is_running(self):
        bus = make_bus(waking=False, ready_at=None)
        with self.assertRaisesRegex(RuntimeError, 'did not wake up'):
            bus.cmd_MOTOR_WAIT_READY(GCmd())
        self.assertEqual(bus.reactor.now, 100.)

    def test_fails_after_the_timeout(self):
        bus = make_bus(waking=True, ready_at=None)
        with self.assertRaisesRegex(RuntimeError, 'did not wake up'):
            bus.cmd_MOTOR_WAIT_READY(GCmd(TIMEOUT=5))
        self.assertAlmostEqual(bus.reactor.now, 105.)

    def test_ready_handler_marks_the_wake_as_running(self):
        bus = bus_mod.K2MotorBus.__new__(bus_mod.K2MotorBus)
        bus.init_motors, bus.waking = True, False
        calls = []

        class R:
            def register_callback(self, cb):
                calls.append(cb)
        bus.reactor = R()
        bus._handle_ready()
        self.assertTrue(bus.waking)
        bus.cfs_detect, bus.temp_poll_interval = False, 0
        bus.wake_motors = lambda: True
        calls[0](0.)
        self.assertFalse(bus.waking)


# --- #14 first_move_z ------------------------------------------------------

class FakeConfig:
    def __init__(self, **values):
        self.values = values

    def get_printer(self):
        return self.printer

    def get_name(self):
        return 'bed_mesh'

    def get(self, name, default=None):
        return self.values.get(name, default)

    def getfloat(self, name, default=None, **kw):
        return float(self.values.get(name, default))

    def getlists(self, *a, **kw):
        return []


class MoveLog:
    def __init__(self):
        self.moves = []

    def manual_move(self, coord, speed):
        self.moves.append((list(coord), speed))

    def get_last_move_time(self):
        return 0.


def run_mesh(first_move_z):
    toolhead, log = MoveLog(), []

    class Session:
        def run_probe(self, gcmd):
            log.append(('probe', toolhead.moves[-1]))

        def pull_probed_results(self):
            return []

        def end_probe_session(self):
            pass

    class Probe:
        def get_probe_params(self, gcmd):
            return {'lift_speed': 5.}

        def get_offsets(self, gcmd):
            return (0., 0., 0.)

        def start_probe_session(self, gcmd):
            return Session()

    class Printer:
        def lookup_object(self, name, default=None):
            return {'toolhead': toolhead, 'probe': Probe(),
                    'gcode': mock.Mock()}.get(name, default)

    cfg = FakeConfig(horizontal_move_z=1, speed=150,
                     **({'first_move_z': first_move_z}
                        if first_move_z is not None else {}))
    cfg.printer = Printer()
    helper = probe_mod.ProbePointsHelper(cfg, lambda res: None,
                                         [(10., 10.), (50., 10.)])
    probe_mod.manual_probe.verify_no_manual_probe = lambda p: None
    helper.start_probe(GCmd())
    return toolhead.moves


class FirstMoveZTest(unittest.TestCase):
    def test_first_point_is_reached_at_first_move_z(self):
        moves = run_mesh(5)
        self.assertEqual(moves[0], ([None, None, 5.], 150.))
        self.assertEqual(moves[1], ([10., 10.], 150.))
        self.assertEqual(moves[2], ([None, None, 1.], 5.))
        # later points travel at horizontal_move_z as before
        self.assertEqual(moves[3], ([None, None, 1.], 5.))
        self.assertEqual(moves[4], ([50., 10.], 150.))

    def test_off_by_default(self):
        moves = run_mesh(None)
        self.assertEqual(moves[0], ([None, None, 1.], 150.))
        self.assertEqual(moves[1], ([10., 10.], 150.))
        self.assertEqual(moves[2], ([None, None, 1.], 5.))

    def test_mesh_config_sets_it(self):
        for name in CONFIGS:
            text = (ROOT / 'config' / name).read_text()
            section = text.split('\n[bed_mesh]\n', 1)[1].split('\n[', 1)[0]
            self.assertIn('\nfirst_move_z: 5\n', section, name)


# --- macros, rendered from the real configs --------------------------------

class MacroError(Exception):
    pass


def load_sections(name):
    cp = configparser.RawConfigParser(strict=False,
                                      inline_comment_prefixes=(';', '#'))
    cp.read(str(ROOT / 'config' / name))
    return {sec: dict(cp.items(sec)) for sec in cp.sections()}


def variables(section):
    return {k[len('variable_'):]: ast.literal_eval(v)
            for k, v in section.items() if k.startswith('variable_')}


@unittest.skipIf(jinja2 is None, "jinja2 not installed")
class MacroTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sections = {n: load_sections(n) for n in CONFIGS}
        cls.env = jinja2.Environment('{%', '%}', '{', '}',
                                     undefined=jinja2.ChainableUndefined)

    def printer(self, cfg, state='standby', homed='xyz', bed_target=0.,
                ext_target=0., idle_state='Idle', chamber=0., now=1000.):
        p = {}
        for sec, values in self.sections[cfg].items():
            if sec.startswith('gcode_macro '):
                p[sec] = variables(values)
        p['print_stats'] = {'state': state}
        p['toolhead'] = {'homed_axes': homed, 'position': {'z': 10.},
                         'axis_maximum': {'z': 300.},
                         'estimated_print_time': now}
        p['k2_motor_bus'] = {'motors_ready': True}
        p['extruder'] = {'target': ext_target, 'can_extrude': True}
        p['heater_bed'] = {'target': bed_target}
        p['idle_timeout'] = {'state': idle_state, 'idle_timeout': 1800.}
        if 'heater_generic chamber_heater' in self.sections[cfg]:
            p['heater_generic chamber_heater'] = {'target': chamber}
        if 'hark_chamber' in self.sections[cfg]:
            p['hark_chamber'] = {'requested': chamber}
        p['configfile'] = {'settings': {}}
        return p

    def render(self, cfg, section, printer, **params):
        def fail(msg):
            raise MacroError(msg)
        tpl = self.env.from_string(self.sections[cfg][section]['gcode'])
        text = tpl.render(printer=printer, action_raise_error=fail,
                          action_respond_info=lambda m: '',
                          params={k.upper(): str(v)
                                  for k, v in params.items()})
        return [l.strip() for l in text.splitlines()
                if l.strip() and not l.strip().startswith('#')]

    # #7 and #16: homing_override
    def test_g28_waits_for_the_motors(self):
        for cfg in CONFIGS:
            p = self.printer(cfg, homed='')
            p['k2_motor_bus'] = {'motors_ready': False}
            out = self.render(cfg, 'homing_override', p)
            self.assertIn('MOTOR_WAIT_READY', out, cfg)
            self.assertLess(out.index('MOTOR_WAIT_READY'),
                            next(i for i, l in enumerate(out)
                                 if l.startswith(('G28', 'RUN_SAFE'))), cfg)

    def test_g28_outside_a_print_marks_warm(self):
        warm = 'SET_GCODE_VARIABLE MACRO=START_PRINT VARIABLE=warm_ready VALUE=1'
        for cfg in CONFIGS:
            out = self.render(cfg, 'homing_override',
                              self.printer(cfg, homed=''))
            self.assertEqual(out[-1], warm, cfg)
            # inside a print (START_PRINT, the mesh retry): no
            out = self.render(cfg, 'homing_override',
                              self.printer(cfg, state='printing'))
            self.assertNotIn(warm, out, cfg)
            # X/Y only: Z was not measured
            out = self.render(cfg, 'homing_override',
                              self.printer(cfg), X=0)
            self.assertNotIn(warm, out, cfg)

    # #17: light auto-off
    def light(self, cfg, off_after=600, last_active=900., **kw):
        p = self.printer(cfg, **kw)
        p['gcode_macro _LIGHT_IDLE'].update(off_after=off_after,
                                            last_active=last_active)
        return self.render(cfg, 'delayed_gcode _LIGHT_AUTO_OFF', p)

    def test_light_stays_on_while_in_use(self):
        for cfg in CONFIGS:
            for kw in ({'bed_target': 90.}, {'ext_target': 140.},
                       {'idle_state': 'Printing'}, {'state': 'paused'}):
                out = self.light(cfg, **kw)
                self.assertNotIn('SET_PIN PIN=chamber_led VALUE=0', out,
                                 (cfg, kw))
                self.assertIn('SET_GCODE_VARIABLE MACRO=_LIGHT_IDLE '
                              'VARIABLE=last_active VALUE=1000.0', out)
                self.assertIn('UPDATE_DELAYED_GCODE ID=_LIGHT_AUTO_OFF '
                              'DURATION=60', out)

    def test_chamber_heater_keeps_the_light_on(self):
        out = self.light('mainline_stage2_k2plus.cfg', chamber=55.)
        self.assertNotIn('SET_PIN PIN=chamber_led VALUE=0', out)

    def test_light_counts_from_the_last_activity(self):
        for cfg in CONFIGS:
            # in use until 900, now 1000: 500 s of the 600 left
            self.assertEqual(self.light(cfg), [
                'UPDATE_DELAYED_GCODE ID=_LIGHT_AUTO_OFF DURATION=500'])
            self.assertEqual(self.light(cfg, last_active=400.), [
                'SET_PIN PIN=chamber_led VALUE=0'])

    def test_light_left_alone_when_auto_off_is_off(self):
        for cfg in CONFIGS:
            self.assertEqual(self.light(cfg, off_after=0), [])

    # #59: light on for loads and unloads
    def test_light_on_only_when_off_then_the_countdown(self):
        for cfg in CONFIGS:
            for value, want in ((0., ['SET_PIN PIN=chamber_led VALUE=1',
                                      '_LIGHT_IDLE']),
                                (.4, ['_LIGHT_IDLE']), (1., ['_LIGHT_IDLE'])):
                p = self.printer(cfg)
                p['output_pin chamber_led'] = {'value': value}
                self.assertEqual(
                    self.render(cfg, 'gcode_macro _LIGHT_ON', p), want)

    def test_every_load_and_unload_lights_the_chamber_first(self):
        for cfg in CONFIGS:
            text = (ROOT / 'config' / cfg).read_text()
            for name in ('CFS_LOAD_SLOT', 'CFS_UNLOAD_ACTIVE',
                         'LOAD_FILAMENT', 'UNLOAD_FILAMENT'):
                body = text.split('[gcode_macro %s]\n' % name)[1]
                body = body.split('\n[')[0]
                self.assertEqual(body.count('_LIGHT_ON\n'), 1, (cfg, name))
                self.assertLess(body.index('_LIGHT_ON'),
                                body.index('KZ_ALIGN_BOTTOM'), (cfg, name))

    # #19: END_PRINT hold
    def end_print(self, cfg, hold=900, state='printing', chamber=0.,
                  idle=600.):
        p = self.printer(cfg, state=state, bed_target=90., chamber=chamber)
        p['idle_timeout']['idle_timeout'] = idle
        p['gcode_macro END_PRINT']['hold_time'] = hold
        p['gcode_macro _CHAMBER_FAN'] = dict(
            p.get('gcode_macro _CHAMBER_FAN', {}), end_vent=60)
        return self.render(cfg, 'gcode_macro END_PRINT', p)

    def test_hold_after_a_completed_print(self):
        for cfg in CONFIGS:
            out = self.end_print(cfg)
            self.assertLess(out.index('TURN_OFF_HEATERS'),
                            out.index('M140 S90.0'), cfg)
            self.assertIn('SET_IDLE_TIMEOUT TIMEOUT=1020', out)
            self.assertIn('_END_HOLD_BEGIN S=900', out)
            self.assertIn('_CHAMBER_VENT', out)
            self.assertIn('SET_GCODE_VARIABLE MACRO=_END_HOLD '
                          'VARIABLE=saved_idle VALUE=600.0', out)
            # an idle timeout already long enough is left alone
            out = self.end_print(cfg, idle=3600.)
            self.assertFalse([l for l in out if 'IDLE_TIMEOUT' in l
                              or 'saved_idle' in l], cfg)

    def test_hold_keeps_the_chamber_heater_and_skips_the_vent(self):
        out = self.end_print('mainline_stage2_k2plus.cfg', chamber=55.)
        self.assertIn('CHAMBER_HEAT TARGET=55.0', out)
        self.assertNotIn('_CHAMBER_VENT', out)

    def test_no_hold_after_a_cancel_or_when_off(self):
        for cfg in CONFIGS:
            for out in (self.end_print(cfg, state='cancelled'),
                        self.end_print(cfg, hold=0)):
                self.assertNotIn('M140 S90.0', out, cfg)
                self.assertFalse([l for l in out if '_END_HOLD_BEGIN' in l])

    def hold_end(self, cfg, bed=90., held_chamber=0., ends=1000., **kw):
        p = self.printer(cfg, bed_target=bed, **kw)
        p['heater_bed']['temperature'] = 89.94
        p['gcode_macro _END_HOLD'].update(
            ends=ends,
            saved_idle=1800., held_bed=90., held_chamber=held_chamber)
        return self.render(cfg, 'gcode_macro _END_HOLD', p)

    def test_hold_records_what_it_holds(self):
        out = self.end_print('mainline_stage2_k2plus.cfg', chamber=55.)
        for name, value in (('held_bed', '90.0'), ('held_chamber', '55.0')):
            self.assertIn('SET_GCODE_VARIABLE MACRO=_END_HOLD VARIABLE=%s '
                          'VALUE=%s' % (name, value), out)

    def test_hold_end(self):
        for cfg in CONFIGS:
            out = self.hold_end(cfg)
            self.assertIn('M140 S0', out)
            self.assertIn('_END_HOLD_CLEAR', out)
            # a new print started meanwhile: heaters left alone
            out = self.hold_end(cfg, state='printing')
            self.assertNotIn('M140 S0', out)
            self.assertIn('_END_HOLD_CLEAR', out)

    def test_hold_end_leaves_a_new_bed_temperature_alone(self):
        for cfg in CONFIGS:
            out = self.hold_end(cfg, bed=60.)
            self.assertNotIn('M140 S0', out)
            self.assertNotIn('CHAMBER_HEAT TARGET=0', out)
            self.assertIn('_END_HOLD_CLEAR', out)

    def test_hold_end_and_the_chamber_heater(self):
        cfg = 'mainline_stage2_k2plus.cfg'
        off = 'CHAMBER_HEAT TARGET=0'
        self.assertIn(off, self.hold_end(cfg, chamber=55., held_chamber=55.))
        # bed switched off by hand, chamber still held: it goes off too
        self.assertIn(off, self.hold_end(cfg, bed=0., chamber=55.,
                                         held_chamber=55.))
        # bed or chamber given another temperature: the chamber stays on
        self.assertNotIn(off, self.hold_end(cfg, bed=60., chamber=55.,
                                            held_chamber=55.))
        self.assertNotIn(off, self.hold_end(cfg, chamber=45.,
                                            held_chamber=55.))

    def test_hold_counts_down_once_a_minute(self):
        for cfg in CONFIGS:
            self.assertEqual(self.hold_end(cfg, ends=1840.), [
                'RESPOND MSG="Reprint hold: 14 min left, bed 89.9C '
                '(target 90C)"',
                'UPDATE_DELAYED_GCODE ID=_END_HOLD_OFF DURATION=60'])
            # the last part of a minute
            out = self.hold_end(cfg, ends=1025.)
            self.assertIn('1 min left', out[0])
            self.assertIn('DURATION=25.0', out[1])
            # the bed was set to something else: quiet, hold still running
            self.assertEqual(self.hold_end(cfg, ends=1840., bed=60.), [
                'UPDATE_DELAYED_GCODE ID=_END_HOLD_OFF DURATION=60'])

    def test_a_new_print_ends_the_hold_at_the_next_check(self):
        for cfg in CONFIGS:
            for state in ('printing', 'paused'):
                self.assertEqual(self.hold_end(cfg, ends=1840., state=state),
                                 ['RESPOND MSG="Reprint hold ended: a new '
                                  'print started"', '_END_HOLD_CLEAR'])

    def test_a_cancelled_hold_does_nothing_when_its_timer_was_waiting(self):
        for cfg in CONFIGS:
            self.assertEqual(self.hold_end(cfg, ends=0.), [])

    def test_end_hold_cancel(self):
        for cfg in CONFIGS:
            p = self.printer(cfg, bed_target=90.)
            self.assertEqual(
                self.render(cfg, 'gcode_macro END_HOLD_CANCEL', p), [])
            p['gcode_macro _END_HOLD'].update(ends=1500., saved_idle=600.)
            out = self.render(cfg, 'gcode_macro END_HOLD_CANCEL', p)
            self.assertEqual(out[0], '_END_HOLD_CLEAR')
            self.assertEqual(
                self.render(cfg, 'gcode_macro _END_HOLD_CLEAR', p), [
                    'UPDATE_DELAYED_GCODE ID=_END_HOLD_OFF DURATION=0',
                    'SET_GCODE_VARIABLE MACRO=_END_HOLD VARIABLE=ends VALUE=0',
                    'SET_IDLE_TIMEOUT TIMEOUT=600.0',
                    'SET_GCODE_VARIABLE MACRO=_END_HOLD '
                    'VARIABLE=saved_idle VALUE=0'])

    def test_hold_begin(self):
        for cfg in CONFIGS:
            self.assertEqual(
                self.render(cfg, 'gcode_macro _END_HOLD_BEGIN',
                            self.printer(cfg), s=900), [
                    'SET_GCODE_VARIABLE MACRO=_END_HOLD VARIABLE=ends '
                    'VALUE=1900.0',
                    'UPDATE_DELAYED_GCODE ID=_END_HOLD_OFF DURATION=60'])

    # #15: the Z comp console line
    def z_comp(self, **sp):
        cfg = 'mainline_stage2_k2plus.cfg'
        body = self.sections[cfg]['gcode_macro START_PRINT']['gcode']
        start = body.index('{% set sp = printer["gcode_macro START_PRINT"] %}')
        end = body.index('SET_GCODE_OFFSET Z={0 - hot_comp}')
        p = self.printer(cfg)
        p['gcode_macro START_PRINT'].update(sp)
        tpl = self.env.from_string(
            '{% set material = "ABS" %}{% set extruder_temp = 260 %}'
            + body[start:end])
        text = tpl.render(printer=p, action_raise_error=None)
        return [l.strip() for l in text.splitlines()
                if l.strip() and not l.strip().startswith('#')]

    def test_console_shows_the_values_you_set(self):
        out = self.z_comp(hot_z_comp=-0.05, hot_z_material={'ABS': -0.010},
                          hot_z_quad=5.1e-6, hot_z_tap_temp=140,
                          hot_z_rate=0, z_offset=0)
        self.assertEqual(out[0], 'RESPOND MSG="First-layer Z comp -0.060 for '
                         'ABS (hot_z_comp -0.050, ABS -0.010); +0.0134 mm '
                         'with the temperature term"')
        self.assertTrue(out[1].startswith('HARK_LOG MSG="First-layer Z comp '
                                          '0.0134 mm: -0.05 -0.010 (ABS) + '))

    def test_no_temperature_note_without_a_temperature_term(self):
        out = self.z_comp(hot_z_comp=0.04, hot_z_material={'ABS': -0.01},
                          hot_z_quad=0, hot_z_rate=0, z_offset=0)
        self.assertEqual(out[0], 'RESPOND MSG="First-layer Z comp +0.030 for '
                         'ABS (hot_z_comp +0.040, ABS -0.010)"')


if __name__ == '__main__':
    unittest.main()
