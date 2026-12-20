# Upstream Klipper ports: stall (latency) reports, garbage collection on
# idle, status changes worked out once for all clients, log rollover, batched
# ADC samples and axis twist compensation. Real reactor, no printer.
import gc
import importlib
import logging
import os
import pathlib
import struct
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).parents[1] / "klippy"))
chelper = importlib.import_module("chelper")
reactor_mod = importlib.import_module("reactor")
webhooks = importlib.import_module("webhooks")
queuelogger = importlib.import_module("queuelogger")
mcu_mod = importlib.import_module("mcu")
gcol = importlib.import_module("extras.garbage_collection")
twist = importlib.import_module("extras.axis_twist_compensation")
manual_probe = importlib.import_module("extras.manual_probe")

# The C helper is only built for the printer and Linux
FFI = (None, types.SimpleNamespace(get_monotonic=time.monotonic,
                                   set_thread_name=lambda name: 0))


class ReactorTest(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(chelper, 'get_ffi', lambda: FFI)
        patch.start()
        self.addCleanup(patch.stop)
        self.reactors = [r() for r in (
            reactor_mod.SelectReactor, reactor_mod.PollReactor,
            reactor_mod.Reactor)]
        self.reactor = self.reactors[-1]
        for r in self.reactors:
            self.addCleanup(r.finalize)

    def run_for(self, reactor, seconds):
        def stop(eventtime):
            reactor.end()
            return reactor.NEVER
        timer = reactor.register_timer(stop, reactor.monotonic() + seconds)
        reactor.run()
        reactor.unregister_timer(timer)


class LatencyTest(ReactorTest):
    def slow_callback(self, eventtime):
        time.sleep(.08)

    def test_slow_callback_is_reported_by_name(self):
        for reactor in self.reactors:
            seen = []
            reactor.set_latency_notifier(
                .05, lambda e, pe, cbs: seen.append((e - pe, cbs)))
            reactor.register_callback(self.slow_callback,
                                      reactor.monotonic() + .02)
            self.run_for(reactor, .2)
            self.assertEqual(len(seen), 1, reactor)
            self.assertGreaterEqual(seen[0][0], .08)
            self.assertIn('LatencyTest.slow_callback (test_upstream_stall',
                          ' '.join(gcol.get_function_owner(cb)
                                   for cb in seen[0][1]))

    def test_stall_after_a_pause_names_the_callback(self):
        # A command that waited and then held up the reactor
        seen = []
        self.reactor.set_latency_notifier(
            .05, lambda e, pe, cbs: seen.append(cbs))

        def command(eventtime):
            self.reactor.pause(self.reactor.monotonic() + .02)
            time.sleep(.08)
        self.reactor.register_callback(command)
        self.run_for(self.reactor, .2)
        self.assertEqual(len(seen), 1)
        self.assertIn(command, seen[0])

    def test_idle_and_short_work_are_not_reported(self):
        seen = []
        self.reactor.set_latency_notifier(.05, lambda *a: seen.append(a))
        self.reactor.register_timer(lambda e: e + .01, self.reactor.NOW)
        self.run_for(self.reactor, .1)
        # Nothing to do for longer than the limit
        self.run_for(self.reactor, .15)
        self.assertEqual(seen, [])

    def test_reports_start_after_klippy_ready(self):
        # Start-up work (config, connect) is expected to take long
        events = {}
        printer = types.SimpleNamespace(
            get_reactor=lambda: self.reactor,
            lookup_object=lambda name: types.SimpleNamespace(
                describe_commands=lambda loop_start: []),
            register_event_handler=lambda n, f: events.setdefault(
                n, []).append(f))
        was_enabled = gc.isenabled()
        self.addCleanup(gc.enable if was_enabled else gc.disable)
        gcol.load_config(types.SimpleNamespace(get_printer=lambda: printer))
        with mock.patch.object(gcol.gc, 'freeze'), \
                self.assertLogs(level='WARNING') as log:
            logging.warning("start")
            self.reactor.register_callback(self.slow_callback)
            self.run_for(self.reactor, .15)
            self.assertEqual(len(log.output), 1)
            for fn in events["klippy:ready"]:
                fn()
            self.run_for(self.reactor, .02)
            self.reactor.register_callback(self.slow_callback)
            self.run_for(self.reactor, .15)
        self.assertEqual(len(log.output), 2)
        self.assertRegex(log.output[1], r"Reactor \d+\.\d{3} busy for 0\.\d+ "
                         r"with:\n- '.*slow_callback \(test_upstream_stall")


class GarbageCollectionTest(ReactorTest):
    def test_collects_on_idle_only(self):
        events = {}
        printer = types.SimpleNamespace(
            get_reactor=lambda: self.reactor,
            lookup_object=lambda name: types.SimpleNamespace(
                describe_commands=lambda loop_start: []),
            register_event_handler=lambda n, f: events.setdefault(
                n, []).append(f))
        self.addCleanup(gc.enable if gc.isenabled() else gc.disable)
        gcol.load_config(types.SimpleNamespace(get_printer=lambda: printer))
        self.assertFalse(gc.isenabled())
        runs = []

        def note(phase, info):
            if phase == 'start':
                runs.append(info['generation'])
        gc.callbacks.append(note)
        self.addCleanup(gc.callbacks.remove, note)
        keep = []

        def work(eventtime):
            keep.append([[] for i in range(2000)])
            self.assertEqual(runs, [])
        self.reactor.register_callback(work)
        self.run_for(self.reactor, .05)
        self.assertTrue(runs)
        with self.assertLogs(level='INFO') as log:
            for fn in events["klippy:analyze_shutdown"]:
                fn("msg", {})
        self.assertIn("Reactor garbage collection", log.output[0])


class Client:
    def __init__(self):
        self.status, self.sent, self.closed = {}, [], False

    def is_closed(self):
        return self.closed

    def send(self, msg):
        self.sent.append(msg['params']['status'])
        for name, fields in msg['params']['status'].items():
            self.status.setdefault(name, {}).update(fields)


class Request:
    error = ValueError

    def __init__(self, client, objects):
        self.client, self.objects, self.reply = client, objects, None

    def get_dict(self, name, default=None):
        return self.objects if name == 'objects' else {'method': 'update'}

    def get_client_connection(self):
        return self.client

    def send(self, data):
        self.reply = data['status']


class StatusTest(ReactorTest):
    def setUp(self):
        super().setUp()
        self.objects = {}
        self.calls = []
        self.objects['webhooks'] = types.SimpleNamespace(
            register_endpoint=lambda *a: None)
        self.helper = webhooks.QueryStatusHelper(types.SimpleNamespace(
            lookup_object=lambda n, d=None: self.objects.get(n, d),
            get_reactor=lambda: self.reactor))

    def add(self, name, **status):
        box = types.SimpleNamespace(status=status)

        def get_status(eventtime):
            self.calls.append(name)
            return dict(box.status)
        box.get_status = get_status
        self.objects[name] = box
        return box

    def subscribe(self, client, objects):
        req = Request(client, objects)
        self.reactor.register_callback(
            lambda e: self.helper._handle_subscribe(req))
        # Answered at the next refresh
        self.run_for(self.reactor, webhooks.SUBSCRIPTION_REFRESH_TIME + .05)
        return req.reply

    def tick(self):
        del self.calls[:]
        self.helper._do_query(self.reactor.monotonic())

    def test_each_client_gets_the_changes_it_asked_for(self):
        fan = self.add('fan', speed=0., rpm=None)
        self.add('toolhead', position=[0, 0, 0])
        everything, speed, other = Client(), Client(), Client()
        self.assertEqual(
            self.subscribe(everything, {'fan': None, 'toolhead': None}),
            {'fan': {'speed': 0., 'rpm': None},
             'toolhead': {'position': [0, 0, 0]}})
        self.assertEqual(self.subscribe(speed, {'fan': ['speed', 'nope']}),
                         {'fan': {'speed': 0., 'nope': None}})
        self.subscribe(other, {'toolhead': ['position'], 'missing': None})
        for c in (everything, speed, other):
            del c.sent[:]
        self.tick()
        self.assertEqual(everything.sent + speed.sent + other.sent, [])
        fan.status = {'speed': .5, 'rpm': 1200}
        self.tick()
        self.assertEqual(sorted(self.calls), ['fan', 'toolhead'])
        self.assertEqual(everything.sent, [{'fan': {'speed': .5,
                                                    'rpm': 1200}}])
        self.assertEqual(speed.sent, [{'fan': {'speed': .5}}])
        self.assertEqual(other.sent, [])
        fan.status = {'speed': .5, 'rpm': 1300}
        self.tick()
        self.assertEqual(everything.sent[1:], [{'fan': {'rpm': 1300}}])
        self.assertEqual(speed.sent[1:], [])

    def test_field_that_goes_away_is_sent_as_none(self):
        box = self.add('cfs', slot='A', error='jam')
        client = Client()
        self.subscribe(client, {'cfs': None})
        box.status = {'slot': 'A'}
        self.tick()
        self.assertEqual(client.sent, [{'cfs': {'error': None}}])

    def test_closed_client_is_dropped(self):
        self.add('fan', speed=0.)
        client = Client()
        self.subscribe(client, {'fan': None})
        client.closed = True
        self.tick()
        self.assertEqual(self.helper.clients, {})


class RolloverTest(unittest.TestCase):
    def test_no_repeated_header_when_the_time_does_not_advance(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'klippy.log')
            with mock.patch.object(queuelogger.threading, 'Thread'):
                ql = queuelogger.QueueListener(path)
            ql.set_rollover_info('versions', "Version: test")
            base = logging.handlers.TimedRotatingFileHandler
            with mock.patch.object(base, 'doRollover'):
                ql.doRollover()
            ql.flush()
            with open(path) as f:
                self.assertEqual(f.read(), "")

            def advance(handler):
                handler.rolloverAt += 86400
            with mock.patch.object(base, 'doRollover', advance):
                ql.doRollover()
            ql.flush()
            with open(path) as f:
                text = f.read()
            ql.close()
        self.assertIn("Version: test", text)
        self.assertEqual(text.count("Log rollover at"), 1)


class BatchedADCTest(unittest.TestCase):
    def test_every_sample_with_its_own_time(self):
        adc = mcu_mod.MCU_adc.__new__(mcu_mod.MCU_adc)
        adc._mcu = types.SimpleNamespace(clock32_to_clock64=lambda c: c,
                                         clock_to_print_time=lambda c: c / 100.)
        adc._unpack_from = struct.Struct('<H').unpack_from
        adc._inv_max_adc = 1. / 1000.
        adc._report_clock = 10
        got = []
        adc._callback = got.extend
        adc._handle_analog_in_state(
            {'next_clock': 1000, 'values': struct.pack('<3H', 100, 200, 300)})
        self.assertEqual([t for t, v in got], [9.7, 9.8, 9.9])
        for (t, v), want in zip(got, (.1, .2, .3)):
            self.assertAlmostEqual(v, want)
        self.assertEqual(adc._last_state, got[-1])


class AxisTwistTest(unittest.TestCase):
    def test_uses_the_bed_position_of_the_probe(self):
        comp = twist.AxisTwistCompensation.__new__(
            twist.AxisTwistCompensation)
        comp.z_compensations, comp.zy_compensations = [0., 1.], []
        comp.compensation_start_x, comp.compensation_end_x = 0., 100.
        # Probe 20 mm to the right of the nozzle
        pos = [manual_probe.ProbeResult(50., 10., 2., 30., 10., 5.)]
        comp._update_z_compensation_value(pos)
        self.assertAlmostEqual(pos[0].bed_z, 2.5)
        self.assertEqual(pos[0].test_x, 30.)

    def calibrate(self, axis, **points):
        cal = twist.Calibrater.__new__(twist.Calibrater)
        cal.compensation = types.SimpleNamespace(
            clear_compensations=lambda axis: None)
        cal.probe = types.SimpleNamespace(
            get_offsets=lambda *a: (0., 0., 0.),
            get_probe_params=lambda *a: {'lift_speed': 5.})
        cal.printer = types.SimpleNamespace(
            lookup_object=lambda *a: None)
        cal.x_start_point = cal.x_end_point = (None, None)
        cal.y_start_point = cal.y_end_point = (None, None)
        for name, value in points.items():
            setattr(cal, name, value)
        starts = []
        cal._calibration = lambda probe, nozzle, i: starts.append(nozzle)
        gcmd = types.SimpleNamespace(
            error=ValueError, get=lambda n, d=None: axis,
            get_int=lambda n, d=None, **k: d,
            get_float=lambda n, d=None, **k: d)
        with mock.patch.object(twist.manual_probe, 'verify_no_manual_probe'):
            cal.cmd_AXIS_TWIST_COMPENSATION_CALIBRATE(gcmd)
        return starts[0]

    def test_zero_is_a_valid_calibration_point(self):
        points = self.calibrate('X', x_start_point=(0., 0.),
                                x_end_point=(100., 0.))
        self.assertEqual(points[0][:2], (0., 0.))
        points = self.calibrate('Y', y_start_point=(0., 0.),
                                y_end_point=(0., 100.))
        self.assertEqual(points[-1][:2], (0., 100.))

    def test_missing_point_is_still_an_error(self):
        with self.assertRaises(ValueError):
            self.calibrate('X', x_start_point=(0., 0.))


if __name__ == "__main__":
    unittest.main()
