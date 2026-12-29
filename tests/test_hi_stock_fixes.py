"""Fixes from the stock 1.1.0.79 recording of 19 Dec 2026: pause cooling,
purge fan, ACCEL_TO_DECEL, and the flow watch's on/off."""
import pathlib
import re
import types
import unittest

import jinja2

ROOT = pathlib.Path(__file__).parents[1]
CFG = ROOT / "config" / "mainline_stage2_hi.cfg"


class MacroError(Exception):
    pass


def raise_error(msg):
    raise MacroError(msg)


def section(name):
    return re.search(r"^\[gcode_macro %s\]\n(.*?)(?=^\[)" % re.escape(name),
                     CFG.read_text(), re.S | re.M).group(1)


def render(name, printer, **params):
    body = section(name).split("gcode:\n", 1)[1].splitlines()
    src = "\n".join(l.strip() for l in body if l.strip())
    out = jinja2.Environment('{%', '%}', '{', '}').from_string(src).render(
        printer=printer, params={k: str(v) for k, v in params.items()},
        action_raise_error=raise_error)
    return [l.strip() for l in out.splitlines()
            if l.strip() and not l.strip().startswith('#')]


def printer(target=220., temp=None, paused=False, cooled=0, saved=220.,
            fan=1., state='printing'):
    return {
        'pause_resume': {'is_paused': paused},
        'print_stats': {'state': state},
        'fan': {'speed': fan},
        'extruder': {'target': target, 'can_extrude': True,
                     'temperature': target if temp is None else temp},
        'heater_bed': {'target': 60., 'temperature': 60.},
        'gcode_move': {'position': types.SimpleNamespace(z=10.)},
        'toolhead': {'homed_axes': 'xyz',
                     'axis_maximum': types.SimpleNamespace(z=300.)},
        'k2_cfs': {'fitted': False, 'change_pending': False},
        'filament_switch_sensor filament_sensor': {
            'enabled': True, 'filament_detected': True},
        'hark_cfs_slots': {'slots': {'E': {'type': 'PLA'}}},
        'gcode_macro PAUSE': {'extruder_target': saved, 'bed_target': 60.,
                              'pause_temp': 140, 'cooled': cooled},
        'gcode_macro RESUME': {'purge_length': 30},
        'gcode_macro _HI_RUNOUT': {'tail_length': 30, 'hand_load': 0},
        'gcode_macro _HI_FILAMENT': {'flex': ['TPU'], 'flex_speed': 60},
        'gcode_macro HI_PURGE': {'x': -18.5, 'y': 130, 'cool_fan': 0.5,
                                 'cool_time': 3.5},
    }


class PauseTest(unittest.TestCase):
    def test_cools_after_parking_and_keeps_the_print_target(self):
        out = render('PAUSE', printer(target=240.))
        self.assertIn('SET_GCODE_VARIABLE MACRO=PAUSE VARIABLE=extruder_target'
                      ' VALUE=240.0', out)
        self.assertEqual(out[-1], 'M104 S140.0')
        self.assertLess(out.index('G1 X-5 Y130 F12000'),
                        out.index('M104 S140.0'))

    def test_never_heats_a_cold_or_cooler_nozzle(self):
        for target in (0., 120.):
            out = render('PAUSE', printer(target=target))
            self.assertFalse([l for l in out if l.startswith('M104')])

    def test_runout_keeps_heat_for_the_tail_then_cools(self):
        self.assertFalse([l for l in render('PAUSE', printer(), COOL=0)
                          if l.startswith('M104')])
        out = render('_HI_RUNOUT', printer())
        self.assertLess(out.index('PAUSE COOL=0'),
                        out.index('HI_PURGE LENGTH=30.0 HEATER_OFF=0'))
        self.assertLess(out.index('HI_PURGE LENGTH=30.0 HEATER_OFF=0'),
                        out.index('M104 S140.0'))


class ResumeTest(unittest.TestCase):
    def test_reheats_to_the_print_temperature_before_purging(self):
        out = render('RESUME', printer(target=140., paused=True, cooled=1))
        self.assertLess(out.index('M104 S220.0'), out.index(
            'TEMPERATURE_WAIT SENSOR=extruder MINIMUM=218.0'))
        self.assertLess(out.index(
            'TEMPERATURE_WAIT SENSOR=extruder MINIMUM=218.0'),
            out.index('HI_PURGE LENGTH=30.0 HEATER_OFF=0 COOL=1'))
        self.assertEqual(out[-1], 'RESUME_BASE')

    def test_a_temperature_set_by_hand_while_paused_wins(self):
        out = render('RESUME', printer(target=235., temp=150., paused=True,
                                       cooled=1))
        self.assertIn('TEMPERATURE_WAIT SENSOR=extruder MINIMUM=233.0', out)
        self.assertFalse([l for l in out if l.startswith('M104')])

    def test_still_reheats_after_the_idle_timeout(self):
        out = render('RESUME', printer(target=0., temp=40., paused=True))
        self.assertIn('M104 S220.0', out)


class FlowStopPurgeTest(unittest.TestCase):
    """62 mm on RESUME after a stop for lost flow, once."""
    def purge(self, stopped, **params):
        p = printer(paused=True)
        p['gcode_macro RESUME'].update(flow_purge_length=62,
                                       flow_stopped=stopped)
        return [l for l in render('RESUME', p, **params)
                if l.startswith('HI_PURGE')]

    def test_more_only_after_a_flow_stop(self):
        self.assertIn('LENGTH=62.0', self.purge(1)[0])
        self.assertIn('LENGTH=30.0', self.purge(0)[0])
        self.assertIn('LENGTH=5.0', self.purge(1, PURGE=5)[0])

    def test_set_by_the_stop_and_cleared_by_the_next_pause(self):
        self.assertIn('MACRO=RESUME VARIABLE=flow_stopped VALUE=1',
                      section('_HI_FLOW_STOPPED'))
        self.assertIn('SET_GCODE_VARIABLE MACRO=RESUME VARIABLE=flow_stopped'
                      ' VALUE=0', render('PAUSE', printer()))
        self.assertIn('variable_flow_purge_length: 62', section('RESUME'))


class PurgeFanTest(unittest.TestCase):
    def test_cool_blows_before_the_wipe_and_puts_the_fan_back(self):
        out = render('HI_PURGE', printer(fan=0.8), LENGTH=30, COOL=1,
                     HEATER_OFF=0)
        self.assertEqual(out[out.index('M400'):], [
            'M400', 'M106.1 S128', 'G4 P3500', 'HI_WIPE', 'M106.1 S204',
            'RESTORE_GCODE_STATE NAME=hi_purge'])

    def test_print_start_purge_leaves_the_fan_alone(self):
        self.assertFalse([l for l in render('HI_PURGE', printer())
                          if l.startswith('M106')])

    def test_load_asks_for_it(self):
        self.assertIn("HEATER_OFF=0 COOL=1", section('LOAD_FILAMENT'))


class WatchSwitchTest(unittest.TestCase):
    def test_on_after_start_off_at_the_end(self):
        self.assertIn('FLOW_WATCH ENABLE=1', section('START_PRINT'))
        self.assertIn('FLOW_WATCH ENABLE=0', section('END_PRINT'))


class AccelToDecelTest(unittest.TestCase):
    """Runs the real SET_VELOCITY_LIMIT handler from toolhead.py."""
    def test_ratio_back_at_the_end_of_the_print(self):
        self.assertIn('MINIMUM_CRUISE_RATIO={printer.configfile',
                      section('END_PRINT'))

    def run_cmd(self, start=(300., 12000., 8., 0.), **params):
        src = (ROOT / "klippy" / "toolhead.py").read_text()
        body = src[src.index("    def cmd_SET_VELOCITY_LIMIT(self"):
                   src.index("    def cmd_M204(self")]
        ns = {}
        exec("class H:\n" + body, ns)
        state = list(start)

        class TH:
            def get_max_velocity(self):
                return state[0], state[1]

            def set_max_velocities(self, *new):
                for i, v in enumerate(new):
                    if v is not None:
                        state[i] = v
                return tuple(state)

        class Cmd:
            def get_float(self, name, default=None, **kw):
                return float(params[name]) if name in params else default

            def respond_info(self, msg, log=True):
                pass
        h = ns['H']()
        h.toolhead = TH()
        h.printer = types.SimpleNamespace(
            set_rollover_info=lambda *a: None)
        h.cmd_SET_VELOCITY_LIMIT(Cmd())
        return state

    def test_old_name_alone(self):
        self.assertEqual(self.run_cmd(ACCEL_TO_DECEL=3000)[3], .75)

    def test_uses_the_accel_on_the_same_line(self):
        self.assertEqual(self.run_cmd(ACCEL=6000, ACCEL_TO_DECEL=3000)[3], .5)

    def test_new_name_wins_and_other_lines_leave_it(self):
        self.assertEqual(self.run_cmd(ACCEL_TO_DECEL=3000,
                                      MINIMUM_CRUISE_RATIO=.2)[3], .2)
        self.assertEqual(self.run_cmd((300., 12000., 8., .75),
                                      ACCEL=5000)[3], .75)

    def test_never_negative(self):
        self.assertEqual(self.run_cmd(ACCEL=2000, ACCEL_TO_DECEL=9000)[3], 0.)


if __name__ == '__main__':
    unittest.main()
