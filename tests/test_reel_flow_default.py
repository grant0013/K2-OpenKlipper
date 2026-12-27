"""Files print with the flow they were sliced with unless the user turns reel
flow on (issues #43 and #52)."""
import importlib
import importlib.util
import json
import logging
import os
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).parents[1]


sys.path.insert(0, str(ROOT / "klippy"))
hs = importlib.import_module("extras.hark_cfs_slots")
calib = importlib.import_module("extras.hark_calib")
spec = importlib.util.spec_from_file_location(
    "harkscreen", ROOT / "harkscreen" / "harkscreen.py")
screen = importlib.util.module_from_spec(spec)
spec.loader.exec_module(screen)


class Gcode:
    def __init__(self):
        self.scripts, self.raw = [], []

    def register_command(self, *args, **kw):
        pass

    def run_script_from_command(self, script):
        self.scripts.append(script)

    def respond_raw(self, msg):
        self.raw.append(msg)


class Printer:
    def __init__(self):
        self.objects = {'gcode': Gcode()}

    def get_reactor(self):
        return None

    def lookup_object(self, name, default=None):
        return self.objects.get(name, default)

    def add_object(self, name, obj):
        # hark_file_writer: a closed writer writes at once, so the tests can
        # read the file back
        self.objects[name] = obj
        obj.close()

    def register_event_handler(self, *args):
        pass


class Config:
    def __init__(self, printer, folder):
        self.printer = printer
        self.values = {'creality_dir': folder,
                       'store_path': os.path.join(folder, 'slots.json')}

    def get_printer(self):
        return self.printer

    def get(self, name, default=None):
        return self.values.get(name, default)


class Cmd:
    def __init__(self, **params):
        self.params, self.said = params, []

    def get(self, name, default=None):
        return self.params.get(name, default)

    def get_int(self, name, default=None, **kw):
        return self.params.get(name, default)

    def get_float(self, name, default=None, **kw):
        return self.params.get(name, default)

    def respond_info(self, msg):
        self.said.append(msg)

    def error(self, msg):
        return RuntimeError(msg)


class Slots(hs.HarkCfsSlots):
    def _publish_lanes(self):
        pass


class ReelFlowTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        # No Creality material files here, which is logged
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        self.printer = Printer()

    def start(self):
        return Slots(Config(self.printer, self.dir))

    def saved(self):
        with open(os.path.join(self.dir, 'slots.json')) as f:
            return json.load(f)

    def store(self, **data):
        with open(os.path.join(self.dir, 'slots.json'), 'w') as f:
            json.dump(dict({'slots': {}, 'revision': 1}, **data), f)

    def test_off_on_a_new_install(self):
        slots = self.start()
        self.assertFalse(slots.reel_flow_on())
        self.assertFalse(self.saved()['settings']['reel_flow'])

    def test_off_when_the_records_are_older_than_the_setting(self):
        self.store()
        self.assertFalse(self.start().reel_flow_on())

    def test_an_on_from_an_older_version_goes_off_once(self):
        # It was saved as on whether or not anyone chose it
        self.store(settings={'reel_flow': True}, revision=7)
        slots = self.start()
        self.assertFalse(slots.reel_flow_on())
        self.assertFalse(self.saved()['settings']['reel_flow'])
        self.assertEqual(self.saved()['revision'], 7)
        slots.cmd_REEL_FLOW(Cmd(ENABLE=1))
        for _ in range(2):
            self.assertTrue(self.start().reel_flow_on())

    def test_an_off_from_an_older_version_stays_off_quietly(self):
        self.store(settings={'reel_flow': False})
        self.assertEqual(self.print_start(self.start()), [])

    def print_start(self, slots):
        path = os.path.join(self.dir, 'part.gcode')
        with open(path, 'w') as f:
            f.write('; filament_flow_ratio = 0.945\n')
        slots._print_file = lambda: path
        cmd = Cmd()
        slots._apply_reel_flow(cmd, 'A', {'loaded': True, 'flow_ratio': 0.95})
        return cmd.said

    def test_the_next_print_start_says_it_went_off(self):
        self.store(settings={'reel_flow': True})
        self.start()
        # Still to be said after a restart, then said once
        said = self.print_start(self.start())
        self.assertEqual(len(said), 1)
        self.assertIn('REEL_FLOW ENABLE=1', said[0])
        self.assertEqual(self.print_start(self.start()), [])

    def test_no_message_once_the_user_has_chosen(self):
        for on in (1, 0):
            self.store(settings={'reel_flow': True})
            self.start().cmd_REEL_FLOW(Cmd(ENABLE=on))
            said = ' '.join(self.print_start(self.start()))
            self.assertNotIn('by default', said)

    def test_turning_it_on_is_remembered(self):
        self.start().cmd_REEL_FLOW(Cmd(ENABLE=1))
        self.assertTrue(self.start().reel_flow_on())
        self.start().cmd_REEL_FLOW(Cmd(ENABLE=0))
        self.assertFalse(self.start().reel_flow_on())

    def test_a_new_install_prints_the_sliced_flow(self):
        path = os.path.join(self.dir, 'part.gcode')
        with open(path, 'w') as f:
            f.write('; filament_flow_ratio = 0.945\n')
        slots = self.start()
        slots._print_file = lambda: path
        rec = {'loaded': True, 'flow_ratio': 0.95}
        slots._apply_reel_flow(Cmd(), 'E', rec)
        self.assertEqual(self.printer.objects['gcode'].scripts, [])
        slots.cmd_REEL_FLOW(Cmd(ENABLE=1))
        slots._apply_reel_flow(Cmd(), 'E', rec)
        self.assertEqual(self.printer.objects['gcode'].scripts,
                         ['M221 S100.5'])

    def test_touchscreen_shows_what_the_printer_uses(self):
        shown = screen.Screen.reel_flow
        self.assertEqual(shown({'hark_cfs_slots': {'reel_flow': True}}), 1)
        self.assertEqual(shown({'hark_cfs_slots': {'reel_flow': False}}), 0)
        self.assertEqual(shown({}), 0)

    def test_a_flow_test_result_says_it_is_not_used(self):
        # Saved to the slot, which prints only with reel flow on
        slots = self.start()
        self.printer.objects['hark_cfs_slots'] = slots
        cal = calib.HarkCalib.__new__(calib.HarkCalib)
        cal.printer = self.printer
        cal.gcode = self.printer.objects['gcode']

        def pick(kind):
            cmd = Cmd(KIND=kind, SLOT='A', VALUE=0.97)
            cal.cmd_CALIB_SET(cmd)
            return ' '.join(cmd.said)
        self.assertIn('REEL_FLOW ENABLE=1', pick('flow'))
        self.assertNotIn('REEL_FLOW', pick('retraction'))
        slots.cmd_REEL_FLOW(Cmd(ENABLE=1))
        self.assertNotIn('REEL_FLOW', pick('flow'))


if __name__ == "__main__":
    unittest.main()
