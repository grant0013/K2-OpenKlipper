"""Code and macros brought in from the maintainer's K2 (15 Dec 2026):
exclude_object restarts the move timing after a skipped block, k2_motor_bus
releases a stall flag left from an earlier homing, and the merged macros
(PA at print start, end-of-print unload, stall homing, the purge choice).
Macros are rendered from the real K2 and K2 Plus configs with a fake
printer (they need jinja2, as on the K2; skipped without it)."""
import ast
import configparser
import importlib
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "klippy"))
exclude_mod = importlib.import_module("extras.exclude_object")
bus_mod = importlib.import_module("extras.k2_motor_bus")

try:
    import jinja2
except ImportError:
    jinja2 = None

CONFIGS = ('mainline_stage2.cfg', 'mainline_stage2_k2plus.cfg')


# --- exclude_object ----------------------------------------------------------

class Toolhead:
    def __init__(self):
        self.flushes = 0

    def flush_step_generation(self):
        self.flushes += 1


class ExcludeFlushTest(unittest.TestCase):
    def test_entering_an_excluded_object_flushes_the_step_generation(self):
        ex = exclude_mod.ExcludeObject.__new__(exclude_mod.ExcludeObject)
        ex.toolhead = Toolhead()
        ex.in_excluded_region = False
        ignored = []
        ex._ignore_move = lambda pos, speed: ignored.append(pos)
        ex._move_into_excluded_region([1., 2., 3., 4.], 100.)
        self.assertTrue(ex.in_excluded_region)
        self.assertEqual(ex.toolhead.flushes, 1)
        self.assertEqual(ignored, [[1., 2., 3., 4.]])


# --- k2_motor_bus stall release --------------------------------------------

class GCmd:
    def __init__(self):
        self.info = []

    def respond_info(self, msg):
        self.info.append(msg)

    def error(self, msg):
        return RuntimeError(msg)


def make_bus(release_after):
    """release_after: 'mode' = the flag clears on leaving homing mode,
    'reboot' = only after a controller reboot, None = never."""
    bus = bus_mod.K2MotorBus.__new__(bus_mod.K2MotorBus)
    bus.calls = []
    state = {'stalled': True, 'stage': None}

    def set_stall_mode(mode):
        bus.calls.append(('mode', mode))
        if release_after == 'mode':
            state['stalled'] = False
    bus.set_stall_mode = set_stall_mode
    bus._pause = lambda delay: bus.calls.append(('pause', delay))
    bus.clear_faults = lambda name: bus.calls.append(('clear', name))
    bus.query_protection = lambda name: {'stalled': state['stalled']}
    bus.motor_addr = lambda name: {'x': 129, 'y': 130}[name]

    def xfer(addr, payload, timeout=0.2, **kw):
        bus.calls.append(('xfer', addr, tuple(payload)))
        if release_after == 'reboot':
            state['stalled'] = False
    bus.xfer = xfer
    bus.wake_motors = lambda: bus.calls.append(('wake',))
    return bus


class StallReleaseTest(unittest.TestCase):
    def test_leaving_homing_mode_releases_it(self):
        bus, gcmd = make_bus('mode'), GCmd()
        bus._release_stall(gcmd, ['x'])
        self.assertIn(('mode', 2), bus.calls)
        self.assertIn(('clear', 'x'), bus.calls)
        self.assertFalse([c for c in bus.calls if c[0] == 'xfer'])
        self.assertIn('released', gcmd.info[-1])

    def test_reboots_the_controller_when_still_stuck(self):
        bus, gcmd = make_bus('reboot'), GCmd()
        bus._release_stall(gcmd, ['y'])
        self.assertIn(('xfer', 130, bus_mod.REBOOT), bus.calls)
        self.assertIn(('wake',), bus.calls)
        self.assertIn('released', gcmd.info[-1])

    def test_stops_homing_when_it_will_not_release(self):
        bus, gcmd = make_bus(None), GCmd()
        with self.assertRaises(RuntimeError) as err:
            bus._release_stall(gcmd, ['x', 'y'])
        self.assertIn('X, Y', str(err.exception))
        self.assertIn('power cycle', str(err.exception))

    def test_stalled_lists_only_stalled_motors(self):
        self.assertEqual(bus_mod.K2MotorBus._stalled(
            {'y': {'stalled': True}, 'x': {'stalled': False}, 'e': None}),
            ['y'])


# --- macros ------------------------------------------------------------------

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

    def printer(self, cfg, state='standby', homed='xyz', **extra):
        p = {}
        for sec, values in self.sections[cfg].items():
            if sec.startswith('gcode_macro '):
                p[sec] = variables(values)
        p['print_stats'] = {'state': state}
        p['toolhead'] = {'homed_axes': homed, 'position': {'z': 10.},
                         'axis_maximum': {'z': 300.},
                         'estimated_print_time': 1000.}
        p['k2_motor_bus'] = {'motors_ready': True}
        p['extruder'] = {'target': 0., 'can_extrude': True}
        p['heater_bed'] = {'target': 0.}
        p['heaters'] = {'available_heaters': ['heater_bed', 'extruder']}
        p['idle_timeout'] = {'state': 'Idle', 'idle_timeout': 1800.}
        p['configfile'] = {'settings': {}}
        p.update(extra)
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

    # Stall homing: the flag is put back in normal mode even if G28 fails
    def test_stall_homing_runs_through_run_safe(self):
        for cfg in CONFIGS:
            out = self.render(cfg, 'homing_override',
                              self.printer(cfg, homed=''))
            for axis in ('X', 'Y'):
                self.assertIn('RUN_SAFE RUN=_HOME_STALL_AXIS '
                              'FINALLY=_HOME_STALL_END AXIS=%s' % axis,
                              out, cfg)
            end = self.render(cfg, 'gcode_macro _HOME_STALL_END',
                              self.printer(cfg))
            self.assertEqual(end, ['MOTOR_STALL_MODE DATA=2'], cfg)

    # End-of-print unload (k2_cfs end_print_unload, off by default)
    def end_print(self, cfg, unload, state='printing'):
        cfs = {'end_print_unload': unload, 'active_slot': 'A'}
        return self.render(cfg, 'gcode_macro END_PRINT',
                           self.printer(cfg, state=state, k2_cfs=cfs))

    def test_end_print_unload_keeps_the_nozzle_hot(self):
        for cfg in CONFIGS:
            out = self.end_print(cfg, True)
            self.assertNotIn('TURN_OFF_HEATERS', out, cfg)
            self.assertIn('SET_HEATER_TEMPERATURE HEATER=heater_bed '
                          'TARGET=0', out, cfg)
            self.assertNotIn('SET_HEATER_TEMPERATURE HEATER=extruder '
                             'TARGET=0', out, cfg)
            self.assertIn('UPDATE_DELAYED_GCODE ID=_CFS_END_UNLOAD '
                          'DURATION=2', out, cfg)
            self.assertIn('REEL_FLOW END=1', out, cfg)

    def test_end_print_without_unload_is_unchanged(self):
        for cfg in CONFIGS:
            for unload, state in ((False, 'printing'), (True, 'cancelled')):
                out = self.end_print(cfg, unload, state)
                self.assertIn('TURN_OFF_HEATERS', out, cfg)
                self.assertFalse([l for l in out if '_CFS_END_UNLOAD' in l],
                                 cfg)

    # The purge: Creality's line unless 'kamp' is set
    def test_purge_defaults_to_the_stock_line(self):
        for cfg in CONFIGS:
            v = variables(self.sections[cfg]['gcode_macro START_PRINT'])
            self.assertEqual(v['purge_style'], 'stock', cfg)
        k2 = variables(self.sections[CONFIGS[0]]['gcode_macro _KAMP_Settings'])
        plus = variables(self.sections[CONFIGS[1]]['gcode_macro _KAMP_Settings'])
        self.assertEqual((k2['bed_max_x'], k2['bed_max_y']), (255, 255))
        self.assertEqual((plus['bed_max_x'], plus['bed_max_y']), (345, 345))

    # PA at print start: the saved switch (PA_CAL_AUTO) runs it every print;
    # without it, _PA_AUTO on_print_start only when the slot changes
    def pa_decision(self, cfg, switch, on_print_start, active, slot='A',
                    external=False):
        gcode = self.sections[cfg]['gcode_macro START_PRINT']['gcode']
        start = gcode.index('{% set pa_auto =')
        end = gcode.index('%}', start) + 2
        snippet = (gcode[start:end] + '\n{"RUN" if pa_auto else "SKIP"}')
        tpl = self.env.from_string(snippet)
        printer = {'hark_flow_cal': {'pa_auto': switch},
                   'gcode_macro _PA_AUTO': {'on_print_start': on_print_start},
                   'k2_cfs': {'active_slot': active}}
        return tpl.render(printer=printer, slot=slot,
                          external=external).strip()

    def test_pa_at_print_start(self):
        for cfg in CONFIGS:
            self.assertEqual(self.pa_decision(cfg, 1, 0, 'A'), 'RUN', cfg)
            self.assertEqual(self.pa_decision(cfg, 0, 1, 'B'), 'SKIP', cfg)
            self.assertEqual(self.pa_decision(cfg, None, 1, 'B'), 'RUN', cfg)
            self.assertEqual(self.pa_decision(cfg, None, 1, 'A'), 'SKIP', cfg)
            self.assertEqual(self.pa_decision(cfg, None, 1, 'B',
                                              external=True), 'SKIP', cfg)
            self.assertEqual(self.pa_decision(cfg, None, 0, 'B'), 'SKIP', cfg)

    def test_new_modules_are_off_in_the_shipped_configs(self):
        for cfg in CONFIGS:
            for mod in ('hark_afc', 'hark_flow_governor', 'hark_gcwatch',
                        'hark_shaper_check', 'hark_pa_cam'):
                self.assertNotIn(mod, self.sections[cfg], cfg)


if __name__ == '__main__':
    unittest.main()
