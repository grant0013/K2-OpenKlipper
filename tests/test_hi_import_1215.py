"""Fixes brought over to the Creality Hi from the K2 on 15 Dec 2026.
Macros are rendered from the real Hi config with a fake printer (they need
jinja2, as on the Hi's host; skipped without it)."""
import ast
import configparser
import importlib
import pathlib
import re
import sys
import unittest

ROOT = pathlib.Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "klippy"))
bus_mod = importlib.import_module("extras.k2_motor_bus")
exclude_mod = importlib.import_module("extras.exclude_object")

try:
    import jinja2
except ImportError:
    jinja2 = None

HI_CFG = ROOT / "config" / "mainline_stage2_hi.cfg"


# --- MOTOR_WAIT_READY (GitHub #7) ------------------------------------------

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
        for wake_fails in (False, True):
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

            def wake():
                if wake_fails:
                    raise OSError("bus")
            bus.wake_motors = wake
            try:
                calls[0](0.)
            except OSError:
                pass
            self.assertFalse(bus.waking)


# --- exclude_object --------------------------------------------------------

class ExcludeFlushTest(unittest.TestCase):
    def test_entering_an_excluded_object_flushes_the_step_generation(self):
        calls = []

        class Toolhead:
            def flush_step_generation(self):
                calls.append('flush')
        ex = exclude_mod.ExcludeObject.__new__(exclude_mod.ExcludeObject)
        ex.toolhead = Toolhead()
        ex.in_excluded_region = False
        ex._ignore_move = lambda pos, speed: calls.append(pos)
        ex._move_into_excluded_region([1., 2., 3., 4.], 100.)
        self.assertTrue(ex.in_excluded_region)
        self.assertEqual(calls, ['flush', [1., 2., 3., 4.]])


# --- Hi macros -------------------------------------------------------------

class MacroError(Exception):
    pass


def load_sections():
    cp = configparser.RawConfigParser(strict=False,
                                      inline_comment_prefixes=(';', '#'))
    cp.read(str(HI_CFG))
    return {sec: dict(cp.items(sec)) for sec in cp.sections()}


def variables(section):
    return {k[len('variable_'):]: ast.literal_eval(v)
            for k, v in section.items() if k.startswith('variable_')}


@unittest.skipIf(jinja2 is None, "jinja2 not installed")
class HiMacroTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sections = load_sections()
        # the same environment as klippy/extras/gcode_macro.py
        cls.env = jinja2.Environment('{%', '%}', '{', '}')

    def printer(self, state='standby', homed='xyz', z=50., paused=False,
                filament=True, ext_temp=25., ext_target=0., **macro_vars):
        p = dict({sec: dict(variables(values))
                 for sec, values in self.sections.items()
                 if sec.startswith('gcode_macro ')})
        p['print_stats'] = dict(state=state)
        p['pause_resume'] = dict(is_paused=paused)
        p['toolhead'] = dict(homed_axes=homed, position=dict(x=1., y=1., z=z),
                            axis_maximum=dict(x=260., y=260., z=300.))
        p['gcode_move'] = dict(gcode_position=dict(x=1., y=1., z=z))
        p['extruder'] = dict(temperature=ext_temp, target=ext_target,
                            can_extrude=ext_temp > 170)
        p['heater_bed'] = dict(temperature=25., target=0.)
        p['bed_mesh'] = dict(profile_name='')
        p['fan'] = dict(speed=0.)
        p['save_variables'] = dict(variables={})
        p['filament_switch_sensor filament_sensor'] = dict(
            filament_detected=filament, enabled=True)
        p['configfile'] = dict(settings=dict(
            extruder=dict(min_extrude_temp=170.)))
        for key, value in macro_vars.items():
            macro, var = key.split('__')
            p['gcode_macro ' + macro][var] = value
        return p

    def render(self, section, printer, **params):
        def fail(msg):
            raise MacroError(msg)
        tpl = self.env.from_string(self.sections[section]['gcode'])
        text = tpl.render(printer=printer, action_raise_error=fail,
                          action_respond_info=lambda m: '',
                          action_emergency_stop=fail, rawparams='',
                          params=dict({k.upper(): str(v)
                                      for k, v in params.items()}))
        return [l.strip() for l in text.splitlines()
                if l.strip() and not l.strip().startswith('#')]

    def home(self, printer, **params):
        return self.render('homing_override', printer, **params)


class HomeTest(HiMacroTest):
    def test_g28_waits_for_the_motors_before_moving(self):
        out = self.home(self.printer(homed=''))
        first = out.index('MOTOR_WAIT_READY')
        for word in ('KZ_ALIGN', 'HI_HOME_X', 'G28 Y', 'MOTOR_STALL_MODE',
                     'G1 '):
            self.assertLess(first, next(i for i, l in enumerate(out)
                                        if l.startswith(word)), word)


def z_moves(out):
    return [l for l in out if l.startswith((
        'G1 Z', 'KZ_ALIGN', 'PRTOUCH_HOME_Z'))]


def xy_homes(out):
    return [l for l in out if l in ('HI_HOME_X', 'G28 Y')]


TAP = 'PRTOUCH_HOME_Z PROBE_SPEED=1'
Z_FROM = 'SET_GCODE_VARIABLE MACRO=_HI_HOME_Z_MODE VARIABLE=z_from VALUE='


class KeepZTest(HiMacroTest):
    """A manual G28 must not bring the nozzle down into a finished part."""

    def test_home_after_a_print_keeps_z(self):
        for state in ('complete', 'cancelled', 'error', 'standby'):
            out = self.home(self.printer(state=state))
            self.assertEqual(z_moves(out), [], state)
            self.assertEqual(xy_homes(out), ['HI_HOME_X', 'G28 Y'])

    def test_z_only_after_a_print_does_nothing(self):
        out = self.home(self.printer(state='complete'), Z='')
        self.assertEqual(z_moves(out), [])
        self.assertEqual(xy_homes(out), [])

    def test_force_measures(self):
        out = self.home(self.printer(), Z='', FORCE='=1')
        self.assertTrue(any(l.startswith(TAP) for l in out), out)
        self.assertIn(Z_FROM + '"\'bed\'"', out)

    def test_after_a_nozzle_clean_g28_z_measures(self):
        # Hark Screen and hi_clean_mesh.sh send NOZZLE_CLEAR, then G28 Z
        out = self.home(self.printer(_HI_HOME_Z_MODE__z_from='strip'), Z='')
        self.assertTrue(any(l.startswith(TAP) for l in out), out)

    def test_unhomed_g28_measures(self):
        out = self.home(self.printer(homed=''))
        self.assertIn('KZ_ALIGN_BOTTOM CONFIRM=1', out)
        self.assertTrue(any(l.startswith(TAP) for l in out), out)

    def test_never_z_while_paused(self):
        p = self.printer(state='paused', paused=True)
        for params in ({}, {'Z': ''}, {'Z': '', 'FORCE': '=1'}):
            with self.assertRaisesRegex(MacroError, 'paused'):
                self.home(p, **params)
        out = self.home(p, X='', Y='')
        self.assertEqual(xy_homes(out), ['HI_HOME_X', 'G28 Y'])
        with self.assertRaisesRegex(MacroError, 'paused'):
            self.render('gcode_macro NOZZLE_CLEAR', p)

    def test_unload_home_stays_up(self):
        # 14 Dec 2026: UNLOAD_FILAMENT homes with skip_tap when the motors
        # went off after a print, with the part maybe still on the bed
        out = self.home(self.printer(
            homed='', _HI_HOME_Z_MODE__skip_tap_once=1))
        self.assertEqual(z_moves(out), ['KZ_ALIGN_UP_SAFE CONFIRM=1',
                                        'KZ_ALIGN_BOTTOM CONFIRM=1'])
        self.assertIn(Z_FROM + '"\'switches\'"', out)

    def test_unload_refuses_before_it_arms_the_skipped_tap(self):
        # a G28 refused while paused would leave skip_tap_once set, and the
        # next home would then skip its bed tap
        p = self.printer(homed='', state='complete', paused=True)
        p['k2_cfs'] = dict(fitted=False)
        p['hark_cfs_slots'] = dict(slots={})
        p['configfile']['settings']['k2_cfs'] = {}
        with self.assertRaisesRegex(MacroError, 'UNLOAD_FILAMENT'):
            self.render('gcode_macro UNLOAD_FILAMENT', p)

    def test_print_start_homes_still_come_down(self):
        # cold: no tap, the strip clean follows
        out = self.home(self.printer(
            homed='', state='printing', _HI_HOME_Z_MODE__skip_tap_once=1))
        self.assertEqual(z_moves(out)[-1], 'G1 Z5 F1200')
        self.assertFalse(any(l.startswith(TAP) for l in out), out)
        # warm: Z homed
        out = self.home(self.printer(
            state='printing', _HI_HOME_Z_MODE__skip_tap_once=1), Z='')
        self.assertEqual(z_moves(out), ['G1 Z5 F1200'])
        # the bed tap after the clean and after the Z tilt
        out = self.home(self.printer(state='printing'), Z='', FORCE='=1')
        self.assertTrue(any(l.startswith(TAP) for l in out), out)

    def test_start_print_forces_its_measuring_homes(self):
        body = self.sections['gcode_macro START_PRINT']['gcode']
        self.assertEqual(body.count('G28 Z FORCE=1'), 2)

    def test_gcode_parser_keeps_force(self):
        # G28 is parsed letter by letter: FORCE must reach the template and
        # must not read as an axis
        gcode = importlib.import_module('gcode')
        parts = gcode.GCodeDispatch.args_r.split('G28 Z FORCE=1')
        params = {parts[i]: parts[i+1].strip()
                  for i in range(1, len(parts), 2)}
        self.assertIn('FORCE', params)
        self.assertIn('Z', params)
        self.assertFalse({'X', 'Y'} & set(params))


class WarmStartTest(HiMacroTest):
    WARM = ('SET_GCODE_VARIABLE MACRO=START_PRINT VARIABLE=warm_ready '
            'VALUE=1')

    def test_a_measured_g28_outside_a_print_counts_as_warm(self):
        self.assertIn(self.WARM, self.home(self.printer(homed='')))
        for p, params in (
                (self.printer(), {}),                       # Z kept
                (self.printer(homed=''), {'X': ''}),
                (self.printer(homed='',                     # no bed tap
                              _HI_HOME_Z_MODE__skip_tap_once=1), {}),
                (self.printer(homed='', state='printing'), {})):
            self.assertNotIn(self.WARM, self.home(p, **params))


class HeatFastTest(HiMacroTest):
    def heat(self, now, **params):
        return self.render('gcode_macro _HEAT_FAST',
                           self.printer(ext_temp=now), **params)

    def test_heating_and_cooling(self):
        self.assertEqual(self.heat(140., S=240), [
            'M104 S240.0', 'TEMPERATURE_WAIT SENSOR=extruder MINIMUM=237.0'])
        self.assertEqual(self.heat(215., S=210), [
            'M104 S210.0', 'TEMPERATURE_WAIT SENSOR=extruder MAXIMUM=213.0'])
        self.assertEqual(self.heat(240., S=0), ['M104 S0.0'])

    def test_settled_where_it_matters(self):
        start = self.sections['gcode_macro START_PRINT']['gcode']
        # 20 Dec 2026: reached, not settled, before levelling (+5 s), and the
        # seal stops at its temperature; the PA measurement still settles
        self.assertLess(start.index('_HEAT_FAST S=140'),
                        start.index('Z_TILT_ADJUST'))
        scrub = self.sections['gcode_macro _NOZZLE_CLEAR_SCRUB']['gcode']
        self.assertIn('TEMPERATURE_WAIT SENSOR=extruder MAXIMUM={seal_t + 2}', scrub)
        pa = self.sections['gcode_macro _HI_SPOOL_PA_RUN']['gcode']
        self.assertLess(pa.index('M109 S{printer.extruder.target}'),
                        pa.index('_PA_AUTO SLOT=E HOLD=1'))


class RunoutReloadTest(HiMacroTest):
    """Spool holder: after a runout RESUME loads and purges the new
    filament, waits for a look, and the next RESUME carries on."""
    FLAG = 'SET_GCODE_VARIABLE MACRO=_HI_RUNOUT VARIABLE=hand_load VALUE='

    def spool(self, **kw):
        kw.setdefault('ext_temp', 240.)
        kw.setdefault('ext_target', 240.)
        p = self.printer(**kw)
        p['k2_cfs'] = dict(fitted=False, change_pending=False,
                           active_slot=None)
        p['hark_cfs_slots'] = dict(slots=dict(E=dict(
            type='PETG', nozzle_temp=245)))
        p['hark_flow_cal'] = dict(pa_auto=None)
        p['gcode_macro PAUSE'].update(extruder_target=240., bed_target=0.)
        return p

    def paused(self, hand_load=0, **kw):
        return self.spool(state='paused', paused=True,
                          _HI_RUNOUT__hand_load=hand_load, **kw)

    def test_runout_pauses_then_clears_the_tail(self):
        out = self.render('gcode_macro _HI_RUNOUT',
                          self.spool(state='printing', filament=False))
        self.assertLess(out.index(self.FLAG + '1'), out.index('PAUSE COOL=0'))
        self.assertLess(out.index('PAUSE COOL=0'),
                        out.index('HI_PURGE LENGTH=30.0 HEATER_OFF=0'))

    def test_the_rested_nozzle_loads_at_the_print_temperature(self):
        # PAUSE left the nozzle at 140 C: that is not a print temperature
        p = self.paused(1, ext_temp=140., ext_target=140.)
        p['gcode_macro PAUSE'].update(cooled=1)
        out = self.render('gcode_macro RESUME', p)
        self.assertIn('LOAD_FILAMENT TEMP=240', out)
        self.assertEqual(self.render('gcode_macro LOAD_FILAMENT', p)[-1],
                         'M104 S240.0')

    def test_runout_outside_a_print_does_nothing(self):
        for p in (self.spool(), self.paused()):
            self.assertEqual(self.render('gcode_macro _HI_RUNOUT', p), [])

    def test_resume_without_filament_is_refused(self):
        for hand in (0, 1):
            with self.assertRaisesRegex(MacroError, 'no filament'):
                self.render('gcode_macro RESUME',
                            self.paused(hand, filament=False))
        # a switch turned off by hand does not block
        p = self.paused(filament=False)
        p['filament_switch_sensor filament_sensor']['enabled'] = False
        self.assertIn('RESUME_BASE', self.render('gcode_macro RESUME', p))

    def test_first_resume_loads_and_does_not_print(self):
        out = self.render('gcode_macro RESUME', self.paused(1))
        self.assertLess(out.index('LOAD_FILAMENT TEMP=240'),
                        out.index('_HI_RELOAD_DONE'))
        self.assertNotIn('RESUME_BASE', out)
        out = self.render('gcode_macro _HI_RELOAD_DONE', self.paused(1))
        self.assertIn(self.FLAG + '0', out)
        self.assertNotIn('RESUME_BASE', out)

    def test_next_resume_purges_and_prints(self):
        out = self.render('gcode_macro RESUME', self.paused(0))
        self.assertNotIn('LOAD_FILAMENT TEMP=240', out)
        self.assertLess(out.index('HI_PURGE LENGTH=30.0 HEATER_OFF=0 COOL=1'),
                        out.index('RESUME_BASE'))

    def test_the_check_can_be_turned_off(self):
        out = self.render('gcode_macro _HI_RELOAD_DONE', self.paused(
            1, _HI_RELOAD_DONE__check=0))
        self.assertIn('RESUME_BASE', out)

    def test_filament_that_slipped_out_keeps_the_print_paused(self):
        with self.assertRaisesRegex(MacroError, 'slipped'):
            self.render('gcode_macro _HI_RELOAD_DONE',
                        self.paused(1, filament=False))

    def test_a_load_by_hand_settles_the_runout(self):
        out = self.render('gcode_macro LOAD_FILAMENT', self.paused(1))
        self.assertIn('_HI_LOADED', out)
        # the nozzle stays at the print's temperature for RESUME
        self.assertTrue(any(l.startswith('HI_PURGE LENGTH=30') and
                            'HEATER_OFF=0' in l for l in out))
        self.assertEqual(out[-1], 'M104 S240.0')
        self.assertEqual(self.render('gcode_macro _HI_LOADED',
                                     self.paused(1)), [self.FLAG + '0'])
        self.assertEqual(self.render('gcode_macro _HI_LOADED',
                                     self.paused(1, filament=False)), [])

    def test_a_load_outside_a_print_ends_cold(self):
        p = self.spool()
        p['gcode_macro _PA_AUTO']['on_load'] = 0
        self.assertEqual(self.render('gcode_macro LOAD_FILAMENT', p)[-1],
                         'M104 S0')

    def test_a_new_print_and_the_end_of_one_forget_the_runout(self):
        for name in ('START_PRINT', 'END_PRINT'):
            self.assertIn(self.FLAG + '0',
                          self.sections['gcode_macro ' + name]['gcode'])


class TapLimitTest(HiMacroTest):
    """home_contact_max_z / MAX_CONTACT_Z against contacts read on the Hi
    (klippy.log, 11-15 Dec 2026). The K2's 1.5 would refuse good starts."""

    def test_limits_fit_the_readings_of_this_printer(self):
        bed = float(self.sections['prtouch_mainline']['home_contact_max_z'])
        for z in (1.18, 1.22, -0.57, 0.16):
            self.assertLess(z, bed)
        out = self.render('gcode_macro NOZZLE_CLEAR', self.strip_printer())
        line = next(l for l in out if l.startswith('PRTOUCH_HOME_Z'))
        strip = float(re.search(r'MAX_CONTACT_Z=([\d.]+)', line).group(1))
        for z in (0.99, 1.43, 1.68, 1.85, 2.27):
            self.assertLess(z, strip)
        self.assertGreater(3.03, strip)

    def strip_printer(self, **kw):
        p = self.printer(**kw)
        p['toolhead']['estimated_print_time'] = 100.
        return p


if __name__ == '__main__':
    unittest.main()
