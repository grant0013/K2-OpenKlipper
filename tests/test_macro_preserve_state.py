"""preserve_gcode_state: a macro that fails part way puts G90/G91, M82/M83
and the speed factor back. Run through Klipper's own G-code dispatch and
gcode_move, not stand-ins for them.

Feature and the original tests by carmanspb (k2-unlocked-klipper 21a7ea47)."""
import configparser
import importlib
import logging
import pathlib
import re
import sys
import types
import unittest

ROOT = pathlib.Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "klippy"))
gcode_mod = importlib.import_module("gcode")
configfile = importlib.import_module("configfile")
macro_mod = importlib.import_module("extras.gcode_macro")
move_mod = importlib.import_module("extras.gcode_move")


class FakePrinter:
    command_error = gcode_mod.CommandError
    config_error = configfile.error

    def __init__(self):
        self.objects, self.shutdown = {}, None

    def get_start_args(self):
        return {}

    def get_reactor(self):
        return types.SimpleNamespace(
            mutex=lambda: None, monotonic=lambda: 0.,
            get_loop_start=lambda: 0., NEVER=1e9)

    def register_event_handler(self, *a):
        pass

    def send_event(self, *a):
        pass

    def lookup_object(self, name, default=None):
        return self.objects.get(name, default)

    def load_object(self, config, name):
        return self.objects[name]

    def add_object(self, name, obj):
        self.objects[name] = obj

    def invoke_shutdown(self, msg):
        self.shutdown = msg


class PreserveStateTest(unittest.TestCase):
    def setUp(self):
        p = self.p = FakePrinter()
        self.gcode = p.objects['gcode'] = gcode_mod.GCodeDispatch(p)
        self.parser = configparser.RawConfigParser()
        self.parser.add_section('gcode_macro')
        wrap = self.wrap = lambda name: configfile.ConfigWrapper(
            p, self.parser, {}, name)
        p.objects['gcode_macro'] = macro_mod.PrinterGCodeMacro(
            wrap('gcode_macro'))
        self.move = move_mod.GCodeMove(wrap('gcode_macro'))
        self.moves = []
        self.move.move_with_transform = (
            lambda pos, speed: self.moves.append(list(pos)))
        self.move.position_with_transform = lambda: [0., 0., 0., 0.]
        self.move.is_printer_ready = True

        def fail(gcmd):
            raise gcmd.error("nozzle too cold")
        self.gcode.register_command('FAIL', fail)
        self.gcode.gcode_handlers = self.gcode.ready_gcode_handlers
        self.gcode.run_script_from_command("G90\nM82\nM220 S75")
        self.before = self.state()
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)

    def state(self):
        m = self.move
        return m.absolute_coord, m.absolute_extrude, round(m.speed_factor, 6)

    def macro(self, body, preserve=True):
        name = 'gcode_macro TEST_MACRO'
        self.parser.add_section(name)
        self.parser.set(name, 'gcode', body)
        if preserve:
            self.parser.set(name, 'preserve_gcode_state', 'True')
        return macro_mod.GCodeMacro(self.wrap(name))

    def run_failing(self):
        with self.assertRaisesRegex(Exception, 'nozzle too cold'):
            self.gcode.run_script_from_command('TEST_MACRO')

    def test_put_back_after_an_error_without_moving(self):
        self.macro('G91\nM83\nM220 S100\nFAIL')
        self.run_failing()
        self.assertEqual(self.state(), self.before)
        self.assertEqual(self.moves, [])
        self.assertIsNone(self.p.shutdown)

    def test_put_back_after_success(self):
        self.macro('G91\nM83')
        self.gcode.run_script_from_command('TEST_MACRO')
        self.assertEqual(self.state(), self.before)

    def test_other_macros_work_as_before(self):
        self.macro('G91\nM83\nFAIL', preserve=False)
        self.run_failing()
        self.assertEqual(self.state()[:2], (False, False))
        self.assertEqual(self.move.saved_states, {})

    def test_works_with_the_macros_own_save_and_restore(self):
        self.macro('SAVE_GCODE_STATE NAME=x\nG91\nG1 E5\nRESTORE_GCODE_STATE'
                   ' NAME=x')
        self.gcode.run_script_from_command('TEST_MACRO')
        self.assertEqual(self.state(), self.before)
        self.assertEqual(len(self.moves), 1)

    def test_a_failed_restore_stops_the_printer_and_keeps_the_error(self):
        self.gcode.register_command('RESTORE_GCODE_STATE', None)

        def broken(gcmd):
            raise gcmd.error("restore failed")
        self.gcode.register_command('RESTORE_GCODE_STATE', broken)
        self.macro('G91\nFAIL')
        self.run_failing()
        self.assertIn('Could not restore', self.p.shutdown)


class HiConfigTest(unittest.TestCase):
    def test_only_the_self_contained_macros_use_it(self):
        # START_PRINT, PAUSE and RESUME change the state on purpose
        text = (ROOT / "config" / "mainline_stage2_hi.cfg").read_text()
        used = [s.split(']')[0] for s in re.split(
            r'(?m)^\[gcode_macro ', text)[1:] if re.search(
            r'(?m)^preserve_gcode_state: True$', s)]
        self.assertEqual(used, ['HI_PURGE', 'HI_PA_CAL', '_HI_DIRTY_WIPE',
                                '_HI_DIRTY_NOZZLE'])


if __name__ == '__main__':
    unittest.main()
