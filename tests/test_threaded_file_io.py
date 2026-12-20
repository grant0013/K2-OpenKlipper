# Print files are read on a worker thread (upstream aio_executor), so the
# print can now wait in the middle of a read. Pausing, cancelling and
# resuming must still behave as when a read could not be interrupted.
# Uses the real reactor, worker thread and file objects; only the storage is
# made slow.
import contextlib
import importlib
import logging
import os
import pathlib
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).parents[1] / "klippy"))
chelper = importlib.import_module("chelper")
reactor_mod = importlib.import_module("reactor")
aio = importlib.import_module("extras.aio_executor")
vsd_mod = importlib.import_module("extras.virtual_sdcard")
sv_mod = importlib.import_module("extras.save_variables")
th_mod = importlib.import_module("extras.temperature_host")

# The C helper is only built for the printer and Linux
FFI = (None, types.SimpleNamespace(get_monotonic=time.monotonic,
                                   set_thread_name=lambda name: 0))


class SlowRaw:
    """A raw file on slow storage: says when it is busy with an operation"""
    def __init__(self, raw, delay):
        self._raw, self._delay = raw, delay
        self.busy = None
        self.hook = None

    def __getattr__(self, name):
        return getattr(self._raw, name)

    def _slow(self, op, fn, *args):
        res = fn(*args)
        self.busy = op if op != 'read' or res else 'eof'
        if self.hook is not None:
            self.hook(self.busy)
        time.sleep(self._delay)
        self.busy = None
        return res

    def readinto(self, buf):
        return self._slow('read', self._raw.readinto, buf)

    def close(self):
        return self._slow('close', self._raw.close)


class GCodeError(Exception):
    pass


class FakeGCode:
    error = GCodeError

    def __init__(self, reactor):
        self.mutex = reactor.mutex()
        self.lines, self.responses, self.commands = [], [], {}
        self.on_line = None

    def register_command(self, name, fn, desc=None):
        self.commands[name] = fn

    def get_mutex(self):
        return self.mutex

    def respond_raw(self, msg):
        self.responses.append(msg)

    def run_script(self, line):
        with self.mutex:
            self.lines.append(line)
            if self.on_line is not None:
                self.on_line(line)


class FakeGcmd:
    error = GCodeError

    def __init__(self, **params):
        self.params = params

    def get(self, name, default=None):
        return self.params.get(name, default)

    def respond_raw(self, msg):
        pass

    def respond_info(self, msg):
        pass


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
        self.objects = {'gcode': FakeGCode(reactor),
                        'print_stats': FakePrintStats(),
                        'gcode_macro': types.SimpleNamespace(
                            load_template=lambda *a: types.SimpleNamespace(
                                render=lambda: "ON_ERROR"))}

    def get_reactor(self):
        return self.reactor

    def get_start_args(self):
        return {}

    def lookup_object(self, name, default=None):
        return self.objects.get(name, default)

    def add_object(self, name, obj):
        self.objects[name] = obj

    def load_object(self, config, name):
        if name == 'aio_executor' and name not in self.objects:
            self.objects[name] = aio.load_config(config)
        return self.objects[name]

    def register_event_handler(self, name, fn):
        self.handlers.setdefault(name, []).append(fn)

    def send_event(self, name, *args):
        for fn in self.handlers.get(name, []):
            fn(*args)


class FakeConfig:
    error = GCodeError

    def __init__(self, printer, name='virtual_sdcard', **values):
        self.printer, self.name, self.values = printer, name, values

    def get_printer(self):
        return self.printer

    def get_name(self):
        return self.name

    def get(self, name, default=None):
        return self.values.get(name, default)


class ThreadedIOTest(unittest.TestCase):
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
        self.gcode = self.printer.objects['gcode']
        self.stats = self.printer.objects['print_stats']
        self.raws = []
        self.disconnected = False
        self.addCleanup(self.disconnect)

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


class VirtualSDTest(ThreadedIOTest):
    DELAY = .03

    def setUp(self):
        super().setUp()
        self.sd = vsd_mod.load_config(FakeConfig(self.printer, path=self.dir))
        wrap = self.sd.executor.wrap_obj

        def slow_wrap(raw):
            self.raws.append(SlowRaw(raw, self.DELAY))
            return wrap(self.raws[-1])
        self.sd.executor.wrap_obj = slow_wrap

    def write(self, lines, name='print.gcode', newline='\n'):
        with open(os.path.join(self.dir, name), 'w', encoding='utf-8',
                  newline='') as f:
            f.write(newline.join(lines) + newline)

    def start(self, name='print.gcode'):
        self.sd.cmd_SDCARD_PRINT_FILE(FakeGcmd(FILENAME=name))

    def finished(self):
        return not self.sd.is_active()

    def busy(self, op):
        return lambda: self.raws[-1].busy == op

    def last_read(self):
        # Every line has run and the read that finds the end is under way
        return len(self.gcode.lines) == 2 and self.raws[-1].busy == 'eof'

    def test_whole_file_runs_in_order(self):
        # Larger than one 8192 character read, so reads split lines
        lines = ["G1 X%d Y%d" % (i, i * 7) for i in range(2500)]
        self.write(lines)

        def run():
            self.start()
            self.wait_for(self.finished)
        self.run_reactor(run)
        self.assertEqual(self.gcode.lines, lines)
        self.assertEqual(self.stats.notes[-2:], ['printing', 'complete'])
        self.assertEqual(self.sd.file_position, self.sd.file_size)
        self.assertEqual(self.sd.file_size,
                         os.path.getsize(os.path.join(self.dir,
                                                      'print.gcode')))
        self.assertIsNone(self.sd.file_path())
        self.assertIn("Done printing file", self.gcode.responses)

    def test_other_work_runs_during_a_slow_read(self):
        self.write(["G1 X1"])
        self.DELAY = .2
        gaps, last = [], [None]

        def tick(eventtime):
            now = time.monotonic()
            if last[0] is not None:
                gaps.append(now - last[0])
            last[0] = now
            return eventtime + .005

        def run():
            self.reactor.register_timer(tick, self.reactor.NOW)
            self.start()
            self.wait_for(self.busy('read'))
            self.wait_for(self.finished)
        self.run_reactor(run)
        self.assertGreater(len(gaps), 20)
        self.assertLess(max(gaps), .15)

    def test_status_while_waiting_for_storage(self):
        self.write(["G1 X1"])
        path = os.path.join(self.dir, 'print.gcode')

        def run():
            self.start()
            self.wait_for(self.busy('read'))
            # Status handlers are not allowed to pause
            with self.reactor.assert_no_pause():
                return self.sd.get_status(self.reactor.monotonic())
        status = self.run_reactor(run)
        self.assertEqual(status['file_path'], path)
        self.assertTrue(status['is_active'])

    def test_pause_during_a_read_then_resume(self):
        lines = ["G1 X%d ;Größe" % i for i in range(1200)]
        self.write(lines)

        def run():
            self.start()
            # The second read: part of the file has run
            self.wait_for(lambda: self.gcode.lines)
            self.wait_for(self.busy('read'))
            done = len(self.gcode.lines)
            self.sd.do_pause()
            self.assertTrue(self.finished())
            self.assertEqual(self.stats.state, 'paused')
            self.assertEqual(len(self.gcode.lines), done)
            self.sd.do_resume()
            self.wait_for(self.finished)
        self.run_reactor(run)
        self.assertEqual(self.gcode.lines, lines)
        self.assertEqual(self.stats.state, 'complete')

    def test_pause_during_the_last_read_is_a_pause(self):
        self.write(["G1 X1", "G1 X2"])

        def run():
            self.start()
            self.wait_for(self.last_read)
            self.sd.do_pause()
            self.assertEqual(self.stats.state, 'paused')
            self.assertIsNotNone(self.sd.file_path())
            self.sd.do_resume()
            self.wait_for(self.finished)
        self.run_reactor(run)
        self.assertEqual(self.gcode.lines, ["G1 X1", "G1 X2"])
        self.assertEqual(self.stats.state, 'complete')

    def check_cancel(self, when):
        self.write(["G1 X1", "G1 X2"])

        def run():
            self.start()
            self.wait_for(when)
            self.sd.do_cancel()
            self.wait_for(self.finished)
        self.run_reactor(run)
        self.assertIsNone(self.sd.file_path())
        self.assertEqual((self.sd.file_position, self.sd.file_size), (0, 0))
        self.assertTrue(self.raws[-1].closed)

    def test_cancel_during_a_read(self):
        self.check_cancel(self.busy('read'))
        self.assertEqual(self.gcode.lines, [])
        self.assertEqual(self.stats.state, 'cancelled')

    def test_cancel_during_the_last_read(self):
        # Used to end in "'NoneType' object has no attribute 'close'", which
        # shuts Klipper down
        self.check_cancel(self.last_read)
        self.assertEqual(self.stats.state, 'cancelled')

    def test_cancel_while_the_finished_file_closes(self):
        # The print is already complete by then
        self.check_cancel(self.busy('close'))
        self.assertEqual(self.stats.state, 'complete')

    def test_end_of_print_is_one_step(self):
        # Nothing may see a finished print half way: no file but still active
        self.write(["G1 X1"])
        seen = []

        def look(op):
            if op == 'close':
                # On the worker thread, with the print waiting for the close
                seen.append((self.sd.is_active(), self.sd.current_file,
                             self.stats.state))

        def run():
            self.start()
            self.raws[-1].hook = look
            self.wait_for(self.finished)
            self.wait_for(lambda: seen)
        self.run_reactor(run)
        self.assertEqual(seen, [(False, None, 'complete')])

    def test_next_print_starts_while_the_last_file_closes(self):
        self.write(["G1 X1"])
        self.write(["G1 X9"], name='next.gcode')

        def run():
            self.start()
            self.wait_for(self.busy('close'))
            self.start('next.gcode')
            self.wait_for(self.finished)
        self.run_reactor(run)
        self.assertEqual(self.gcode.lines, ["G1 X1", "G1 X9"])
        self.assertEqual(self.stats.state, 'complete')

    def test_reset_during_the_last_read(self):
        self.write(["G1 X1", "G1 X2"])
        events = []
        self.printer.register_event_handler(
            "virtual_sdcard:reset_file",
            lambda: events.append(self.sd.file_path()))

        def run():
            self.start()
            del events[:]
            self.wait_for(self.last_read)
            self.sd.cmd_SDCARD_RESET_FILE(FakeGcmd())
        self.run_reactor(run)
        # exclude_object clears its list on this event
        self.assertEqual(events, [None])
        self.assertEqual(self.stats.state, 'standby')
        self.assertTrue(self.raws[-1].closed)

    def test_cancel_from_the_file(self):
        # A macro in the file that cancels the print
        self.write(["G1 X1", "CANCEL", "G1 X2"])

        def on_line(line):
            if line == "CANCEL":
                self.sd.do_cancel()
        self.gcode.on_line = on_line

        def run():
            self.start()
            self.wait_for(self.finished)
        self.run_reactor(run)
        self.assertEqual(self.gcode.lines, ["G1 X1", "CANCEL"])
        self.assertIn('cancelled', self.stats.notes)
        self.assertIsNone(self.sd.file_path())

    def test_jump_in_the_file(self):
        # SDCARD_LOOP moves the position while a line runs
        self.write(["G1 X1", "LOOP", "G1 X2"])
        jumps = []

        def on_line(line):
            if line == "LOOP" and not jumps:
                jumps.append(1)
                self.sd.set_file_position(0)
        self.gcode.on_line = on_line

        def run():
            self.start()
            self.wait_for(self.finished)
        self.run_reactor(run)
        self.assertEqual(self.gcode.lines,
                         ["G1 X1", "LOOP", "G1 X1", "LOOP", "G1 X2"])

    def test_read_error_pauses_the_print(self):
        # A USB drive pulled out
        self.write(["G1 X1"])

        def run():
            self.start()

            def gone(buf):
                raise OSError(5, "Input/output error")
            self.raws[-1].readinto = gone
            self.wait_for(self.finished)
        self.run_reactor(run)
        self.assertEqual(self.stats.state, 'paused')

    def test_shutdown_handler_does_not_wait(self):
        self.write(["G1 X1", "SHUTDOWN", "G1 X2"])
        logged = []

        def on_line(line):
            if line == "SHUTDOWN":
                # As Printer.invoke_shutdown
                with self.reactor.assert_no_pause():
                    self.printer.send_event("klippy:analyze_shutdown", "m", {})
                raise GCodeError("shutdown")
        self.gcode.on_line = on_line

        def run():
            with mock.patch.object(vsd_mod.logging, 'info',
                                   lambda *a: logged.append(a)):
                self.start()
                self.wait_for(lambda: any("Upcoming" in a[0] for a in logged))
        self.run_reactor(run)
        msg = [a for a in logged if "Upcoming" in a[0]][0]
        self.assertEqual(msg[1:], (0, repr("G1 X1\n"), 6,
                                   repr("SHUTDOWN\nG1 X2\n")))
        self.assertEqual(self.stats.state, 'error')


class ExecutorTest(ThreadedIOTest):
    def executor(self):
        config = FakeConfig(self.printer)
        return self.printer.load_object(
            config, 'aio_executor').allocate_executor("test")

    def test_result_and_exception(self):
        ex = self.executor()
        threads = []

        def work(value):
            threads.append(threading.current_thread())
            if value is None:
                raise KeyError("no value")
            return value * 2
        self.assertEqual(self.run_reactor(lambda: ex.submit(work, 21)), 42)
        with self.assertRaises(KeyError):
            self.run_reactor(lambda: ex.submit(work, None))
        self.assertNotIn(threading.current_thread(), threads)

    def test_direct_call_after_the_thread_stopped(self):
        ex = self.executor()
        self.disconnect()
        self.assertIs(ex.submit(threading.current_thread),
                      threading.current_thread())

    def test_every_thread_stops_at_disconnect(self):
        before = threading.active_count()
        for i in range(3):
            self.executor()
        self.assertEqual(threading.active_count(), before + 3)
        self.disconnect()
        self.assertEqual(threading.active_count(), before)


class SaveVariablesTest(ThreadedIOTest):
    def test_save_and_read_back(self):
        path = os.path.join(self.dir, 'vars.cfg')
        config = FakeConfig(self.printer, 'save_variables', filename=path)

        def run():
            sv = sv_mod.load_config(config)
            for name, value in (('slot', "'B'"), ('count', '3')):
                sv.cmd_SAVE_VARIABLE(FakeGcmd(VARIABLE=name, VALUE=value))
            return sv.get_status(0.), sv_mod.load_config(config).get_status(0.)
        first, second = self.run_reactor(run)
        self.assertEqual(first, {'variables': {'slot': 'B', 'count': 3}})
        self.assertEqual(second, first)

    def test_failed_save_is_a_gcode_error(self):
        path = os.path.join(self.dir, 'vars.cfg')
        config = FakeConfig(self.printer, 'save_variables', filename=path)

        def run():
            sv = sv_mod.load_config(config)
            os.remove(path)
            os.mkdir(path)
            sv.cmd_SAVE_VARIABLE(FakeGcmd(VARIABLE='a', VALUE='1'))
        with self.assertRaises(GCodeError):
            self.run_reactor(run)


class TemperatureHostTest(ThreadedIOTest):
    def test_reads_on_the_worker_thread(self):
        path = os.path.join(self.dir, 'temp')
        with open(path, 'w') as f:
            f.write("48500\n")
        config = FakeConfig(self.printer, 'temperature_host cpu',
                            sensor_path=path)

        def run():
            sensor = th_mod.Temperature_HOST(config)
            got = []
            sensor.setup_callback(lambda t, temp: got.append(temp))
            sensor.setup_minmax(0., 100.)
            sensor.mcu = None
            sensor.printer.objects['mcu'] = types.SimpleNamespace(
                estimated_print_time=lambda t: t)
            self.printer.send_event("klippy:connect")
            self.wait_for(lambda: got)
            return sensor, got
        sensor, got = self.run_reactor(run)
        self.assertEqual(got[0], 48.5)
        self.disconnect()
        self.assertTrue(sensor.file_handle.closed)


if __name__ == "__main__":
    unittest.main()
