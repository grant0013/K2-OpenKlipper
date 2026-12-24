# CANCEL_PRINT while START_PRINT is running (issue 44). Klipper runs a macro
# as one command, so the cancel used to wait for all of START_PRINT. Uses the
# real reactor, G-code dispatcher, macros, heater waits and virtual SD card.
import importlib
import logging
import os
import pathlib
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).parents[1] / "klippy"))
chelper = importlib.import_module("chelper")
reactor_mod = importlib.import_module("reactor")
gcode_mod = importlib.import_module("gcode")
gcode_macro = importlib.import_module("extras.gcode_macro")
heaters = importlib.import_module("extras.heaters")
pause_resume = importlib.import_module("extras.pause_resume")
probe = importlib.import_module("extras.probe")
vsd_mod = importlib.import_module("extras.virtual_sdcard")

# The C helper is only built for the printer and Linux
FFI = (None, types.SimpleNamespace(get_monotonic=time.monotonic,
                                   set_thread_name=lambda name: 0))


class FakePrintStats:
    def __init__(self):
        self.state, self.notes = 'standby', []

    def set_current_file(self, name):
        self.reset()

    def reset(self):
        self.state = 'standby'
        self.notes.append('reset')

    def _note(self, state):
        self.state = state
        self.notes.append(state)

    def note_start(self):
        self._note('printing')

    def note_pause(self):
        self._note('paused')

    def note_complete(self):
        self._note('complete')

    def note_cancel(self):
        self._note('cancelled')

    def note_error(self, msg):
        self._note('error')


class FakePrinter:
    def __init__(self, reactor):
        self.reactor, self.handlers = reactor, {}
        self.objects = {'print_stats': FakePrintStats()}

    def get_reactor(self):
        return self.reactor

    def get_start_args(self):
        return {}

    def lookup_object(self, name, default=None):
        return self.objects.get(name, default)

    def load_object(self, config, name):
        if name == 'aio_executor' and name not in self.objects:
            self.objects[name] = importlib.import_module(
                "extras.aio_executor").load_config(config)
        return self.objects[name]

    def register_event_handler(self, name, fn):
        self.handlers.setdefault(name, []).append(fn)

    def send_event(self, name, *args):
        for fn in self.handlers.get(name, []):
            fn(*args)


class Config:
    error = Exception

    def __init__(self, printer, name, **values):
        self.printer, self.name, self.values = printer, name, values

    def get_printer(self):
        return self.printer

    def get_name(self):
        return self.name

    def get(self, name, default=None):
        return self.values.get(name, default)

    def getfloat(self, name, default=None, **limits):
        return float(self.values.get(name, default))

    def get_prefix_options(self, prefix):
        return []


class CancelStartTest(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(chelper, 'get_ffi', lambda: FFI)
        patch.start()
        self.addCleanup(patch.stop)
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.reactor = reactor_mod.Reactor()
        self.printer = FakePrinter(self.reactor)
        self.disconnected = False
        self.addCleanup(self.disconnect)
        p, reactor = self.printer, self.reactor
        self.events, self.out, self.log = [], [], []
        p.command_error = gcode_mod.CommandError
        p.config_error = Exception
        p.is_shutdown = lambda: False
        send = p.send_event
        p.send_event = lambda name, *a: (self.events.append(name),
                                         send(name, *a))
        p.invoke_shutdown = lambda msg: self.fail(msg)
        self.g = g = gcode_mod.GCodeDispatch(p)
        g.is_printer_ready = True
        g.gcode_handlers = g.ready_gcode_handlers
        g.register_output_handler(self.out.append)
        p.objects['gcode'] = g
        p.objects['webhooks'] = types.SimpleNamespace(
            register_endpoint=lambda *a: None)
        p.objects['toolhead'] = types.SimpleNamespace(
            get_last_move_time=lambda: 0.,
            register_lookahead_callback=lambda cb: None)
        macros = gcode_macro.PrinterGCodeMacro(Config(p, 'gcode_macro'))
        p.objects['gcode_macro'] = macros
        self.sd = vsd_mod.VirtualSD(
            Config(p, 'virtual_sdcard', path=self.dir,
                   on_error_gcode='LOG M=on_error'))
        p.objects['virtual_sdcard'] = self.sd
        self.pr = pause_resume.PauseResume(Config(p, 'pause_resume'))
        self.pr.handle_connect()
        g.register_command('LOG', lambda gc: self.log.append(gc.get('M')))
        g.register_command('SLOW', self.cmd_slow)
        g.register_command('PYTHON', self.cmd_python)

    def disconnect(self):
        if not self.disconnected:
            self.disconnected = True
            self.printer.send_event("klippy:disconnect")
            self.reactor.finalize()

    def run_reactor(self, fn, timeout=10.):
        """Run fn in the reactor; its exception or the reactor's is raised"""
        result = []

        def call(eventtime):
            try:
                result.append((fn(), None))
            except BaseException as e:
                result.append((None, e))
            self.reactor.end()

        def stuck(eventtime):
            result.append((None, AssertionError("reactor test timed out")))
            self.reactor.end()
            return self.reactor.NEVER
        timer = self.reactor.register_timer(
            stuck, self.reactor.monotonic() + timeout)
        self.reactor.register_callback(call)
        self.reactor.run()
        self.reactor.unregister_timer(timer)
        if result[0][1] is not None:
            raise result[0][1]
        return result[0][0]

    def wait_for(self, test):
        while not test():
            self.reactor.pause(self.reactor.monotonic() + .001)

    def cmd_slow(self, gcmd):
        self.log.append('slow')
        self.reactor.pause(self.reactor.monotonic() + .05)

    def cmd_python(self, gcmd):
        # A command written in Python that runs scripts and macros itself
        self.log.append('python')
        self.reactor.pause(self.reactor.monotonic() + .05)
        try:
            self.g.run_script_from_command('LOG M=py1\nINNER\nLOG M=py2')
        finally:
            self.g.run_script_from_command('LOG M=cleanup')

    def macro(self, name, script, **options):
        m = gcode_macro.GCodeMacro(Config(
            self.printer, 'gcode_macro ' + name, gcode=script, **options))
        if 'rename_existing' in options:
            m.handle_connect()
        return m

    def run_print(self, start, cancel_on='slow', script='CANCEL_PRINT',
                  how='script'):
        self.macro('CANCEL_PRINT', 'CANCEL_BASE\nLOG M=cancelled',
                   rename_existing='CANCEL_BASE')
        self.macro('START_PRINT', start)
        with open(os.path.join(self.dir, 'a.gcode'), 'w') as f:
            f.write('START_PRINT\nLOG M=printing\n')

        def cancel(eventtime):
            if how == 'endpoint':
                self.pr._handle_cancel_request(None)
            else:
                self.g.run_script(script)
            self.log.append('answered')

        def run():
            self.g.run_script('SDCARD_PRINT_FILE FILENAME=a.gcode')
            if cancel_on:
                self.wait_for(lambda: cancel_on in self.log)
                self.reactor.register_callback(cancel)
                self.wait_for(lambda: 'answered' in self.log)
            self.wait_for(lambda: not self.sd.is_active())
        self.run_reactor(run)
        return self.log

    def check_cancelled(self):
        self.assertEqual(self.printer.objects['print_stats'].state,
                         'cancelled')
        self.assertNotIn('error', self.printer.objects['print_stats'].notes)
        self.assertIsNone(self.sd.file_path())
        self.assertFalse(self.g.start_cancel or self.g.in_start)
        self.assertFalse([l for l in self.out if l.startswith('!!')])

    def test_stops_at_the_next_line(self):
        for how in ('script', 'endpoint'):
            with self.subTest(how):
                self.disconnect()
                self.setUp()
                log = self.run_print('SLOW\nLOG M=next', how=how)
                self.assertEqual(log, ['slow', 'cancelled', 'answered'])
                self.check_cancelled()

    def test_stops_inside_a_nested_macro(self):
        self.macro('INNER', 'SLOW\nLOG M=inner')
        log = self.run_print('INNER\nLOG M=next')
        self.assertEqual(log, ['slow', 'cancelled', 'answered'])
        self.check_cancelled()

    def test_python_command_finishes_with_its_scripts(self):
        self.macro('INNER', 'LOG M=i1\nLOG M=i2')
        log = self.run_print('PYTHON\nLOG M=next', cancel_on='python')
        self.assertEqual(log, ['python', 'py1', 'i1', 'i2', 'py2', 'cleanup',
                               'cancelled', 'answered'])
        self.check_cancelled()

    def test_safe_cancel_with_more_lines(self):
        log = self.run_print('SLOW\nLOG M=next',
                             script='CANCEL_PRINT SAFE=1\nLOG M=off')
        self.assertEqual(log, ['slow', 'cancelled', 'off', 'answered'])
        self.check_cancelled()

    def test_other_scripts_wait_as_before(self):
        log = self.run_print('SLOW\nLOG M=next', script='LOG M=other')
        self.assertEqual(log[:2], ['slow', 'next'])
        self.assertEqual(sorted(log[2:]), ['answered', 'other', 'printing'])
        self.assertEqual(self.printer.objects['print_stats'].state,
                         'complete')

    def test_cancel_during_the_last_line(self):
        log = self.run_print('LOG M=first\nSLOW')
        self.assertEqual(log, ['first', 'slow', 'cancelled', 'answered'])
        self.check_cancelled()

    def test_real_errors_are_still_errors(self):
        self.g.register_command('FAIL', self.cmd_fail)
        log = self.run_print('FAIL\nLOG M=next', cancel_on=None)
        self.assertEqual(log, ['on_error'])
        self.assertEqual(self.printer.objects['print_stats'].state, 'error')
        self.assertTrue([l for l in self.out if l.startswith('!! broken')])

    def cmd_fail(self, gcmd):
        raise gcmd.error('broken')

    def test_next_print_starts_normally(self):
        self.run_print('SLOW\nLOG M=next')
        self.log.clear()

        def run():
            self.g.run_script('SDCARD_PRINT_FILE FILENAME=a.gcode')
            self.wait_for(lambda: not self.sd.is_active())
        self.run_reactor(run)
        self.assertEqual(self.log, ['slow', 'next', 'printing'])

    def heater_waits(self):
        ph = heaters.PrinterHeaters.__new__(heaters.PrinterHeaters)
        ph.printer, ph.has_started = self.printer, False
        cold = types.SimpleNamespace(
            check_busy=lambda t: self.log.append('waiting') or True,
            set_temp=lambda t: None,
            get_temp=lambda t: self.log.append('waiting') or (20., 200.))
        ph.heaters = {'extruder': cold}
        self.g.register_command('TEMPERATURE_WAIT', ph.cmd_TEMPERATURE_WAIT)
        self.g.register_command('HEAT_WAIT', lambda gc: ph.set_temperature(
            cold, 200., True))

    def test_heating_stops(self):
        for line in ('TEMPERATURE_WAIT SENSOR=extruder MINIMUM=190',
                     'HEAT_WAIT'):
            with self.subTest(line):
                self.disconnect()
                self.setUp()
                self.heater_waits()
                log = self.run_print(line + '\nLOG M=next',
                                     cancel_on='waiting')
                self.assertEqual(log[-2:], ['cancelled', 'answered'])
                self.assertNotIn('next', log)
                self.check_cancelled()

    def test_mesh_stops_between_points(self):
        h = probe.ProbePointsHelper.__new__(probe.ProbePointsHelper)
        h.printer, h.gcode, h.use_offsets = self.printer, self.g, False
        h.probe_points = [(i, i) for i in range(9)]
        h.default_horizontal_move_z, h.speed, h.first_move_z = 1., 50., 0.
        h.finalize_callback = lambda r: self.log.append('mesh done')
        self.printer.objects['toolhead'].manual_move = lambda *a: None

        def run_probe(gcmd):
            self.log.append('tap')
            self.reactor.pause(self.reactor.monotonic() + .05)
        session = types.SimpleNamespace(run_probe=run_probe,
            pull_probed_results=lambda: [], end_probe_session=lambda: None)
        self.printer.objects['probe'] = types.SimpleNamespace(
            get_probe_params=lambda gc: {'lift_speed': 5.},
            get_offsets=lambda gc: (0., 0., 0.),
            start_probe_session=lambda gc: session)
        self.g.register_command('MESH', h.start_probe)
        log = self.run_print('MESH\nLOG M=next', cancel_on='tap')
        self.assertEqual(log, ['tap', 'cancelled', 'answered'])
        # what ends the probe session after a failed tap
        self.assertIn('gcode:command_error', self.events)
        self.check_cancelled()


if __name__ == '__main__':
    unittest.main()
