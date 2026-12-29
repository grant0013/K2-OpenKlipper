"""Flow watch: force against extruder moves (synthetic readings)."""
import collections
import importlib
import pathlib
import random
import sys
import types
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).parents[1] / "klippy"))
mod = importlib.import_module("extras.hi_flow_watch")


def make(action='report', **over):
    w = mod.HiFlowWatch.__new__(mod.HiFlowWatch)
    w.readings, w.min_flow_spread, w.min_response = 160, .4, 1500.
    w.hold_time, w.action, w.interval = 30., action, .4
    w.alarms = w.errors = w.checks = w.odd = 0
    w.usual_share, w.max_limit = .25, 2000.
    w.usual, w.start_force = collections.deque(maxlen=360), None
    w.checked_at, w.checking = None, False
    w.check_flow, w.check_share = 8., .4
    w.check_force, w.check_every = 30000., 300.
    w.flat_readings, w.flat_share, w.flat_windows = 0, .25, 3
    w.enabled = True
    for k, v in over.items():
        setattr(w, k, v)
    w._clear()
    return w


def feed(w, n, gain, seed=1, flow=None, t0=0., drift=60.):
    rnd = random.Random(seed)
    hits = []
    for i in range(n):
        t = t0 + i * .4
        f = rnd.choice((.5, 1.5, 2.5, 4.)) if flow is None else flow
        force = 1e6 + drift * t + gain * f + rnd.gauss(0., 6000.)
        if w.add_reading(t, f, force):
            hits.append(t)
    return hits


class JudgeTest(unittest.TestCase):
    def test_normal_extrusion_never_alarms(self):
        for seed in range(20):
            self.assertEqual(feed(make(), 1500, 7000., seed), [])

    def test_drift_alone_is_not_extrusion(self):
        w = make()
        self.assertEqual(len(feed(w, 600, 0., drift=100.)), 1)

    def test_feed_stops_mid_print_alarms_once(self):
        w = make()
        self.assertEqual(feed(w, 500, 7000.), [])
        hits = feed(w, 500, 0., 2, t0=200.)
        self.assertEqual(len(hits), 1)
        self.assertLess(hits[0] - 200., 120.)
        self.assertEqual(w.alarms, 1)

    def test_steady_flow_gives_no_verdict(self):
        w = make()
        self.assertEqual(feed(w, 800, 0., flow=2.5), [])
        self.assertIsNone(w.response)


class FlowTest(unittest.TestCase):
    def test_mean_flow_counts_ramps_retracts_and_gaps(self):
        moves = [(0., 1., 0., 4., 1.), (1., .5, 4., 0., -1.)]
        self.assertAlmostEqual(mod.mean_flow(moves, 0., 1.), 2.)
        self.assertAlmostEqual(mod.mean_flow(moves, 0., 2.), 0.)
        self.assertAlmostEqual(mod.mean_flow(moves, 3., 4.), 0.)


class FakeReactor:
    NEVER = 1e99

    def __init__(self):
        self.now = 0.
        self.callbacks = []

    def monotonic(self):
        return self.now

    def pause(self, t):
        self.now = t

    def register_callback(self, cb):
        self.callbacks.append(cb)


class SharingTest(unittest.TestCase):
    def rig(self, state='printing', paused=False, probing=False, log=None):
        w = make()
        calls = []
        w.reactor = FakeReactor()
        w.sampler = types.SimpleNamespace(
            start_streaming=lambda **k: calls.append('start'),
            stop_streaming=lambda **k: calls.append('stop'))
        w.prtouch = types.SimpleNamespace(
            _probe_active=probing, pres_oid=1,
            cfg=types.SimpleNamespace(add_hold=1))
        obj = {'print_stats': {'state': state},
               'pause_resume': {'is_paused': paused}}
        objs = {k: types.SimpleNamespace(get_status=lambda t, v=v: v)
                for k, v in obj.items()}
        objs['pa_pressure_log'] = types.SimpleNamespace(timer=log)
        w.printer = types.SimpleNamespace(
            lookup_object=lambda n, d=None: objs.get(n, d))
        w.gcode = types.SimpleNamespace(respond_info=calls.append,
                                        respond_raw=calls.append)
        return w, calls

    def test_leaves_the_gauge_alone_when_not_its_turn(self):
        for kw in ({'state': 'standby'}, {'paused': True},
                   {'probing': True}, {'log': object()}):
            w, calls = self.rig(**kw)
            w._poll(0.)
            self.assertEqual(calls, [], kw)

    def test_does_not_stop_a_probe_that_started_meanwhile(self):
        w, calls = self.rig()
        pause = w.reactor.pause

        def probe_starts(t):
            pause(t)
            w.prtouch._probe_active = True
        w.reactor.pause = probe_starts
        w._poll(0.)
        self.assertEqual(calls, ['start'])

    def test_a_dead_gauge_switches_the_watch_off_not_the_print(self):
        w, calls = self.rig()

        def broken(**k):
            raise RuntimeError("no answer")
        w.sampler.start_streaming = broken
        import logging
        logging.disable(logging.CRITICAL)
        try:
            for _ in range(5):
                w._poll(0.)
        finally:
            logging.disable(logging.NOTSET)
        self.assertFalse(w.enabled)
        self.assertEqual(len(calls), 1)

    def test_readings_keep_their_pace(self):
        # Interval runs from start to start, with a breath after a slow read
        w, calls = self.rig()
        w.logged_at = 0.
        w._take_reading = lambda: None
        self.assertAlmostEqual(w._poll(0.), .4)
        w.reactor.now = 2.
        self.assertAlmostEqual(w._poll(0.), 2.1)

    def test_report_never_pauses(self):
        w, calls = self.rig()
        w.response = 100.
        w._alarm()
        self.assertEqual(len(calls), 1)
        self.assertEqual(w.reactor.callbacks, [])


class LimitTest(unittest.TestCase):
    def test_limit_follows_the_filament(self):
        w = make(min_response=600.)
        self.assertEqual(w.limit(), 600.)
        for usual, limit in ((9000., 2000.), (4000., 1000.), (2000., 600.)):
            w.usual.clear()
            w.usual.extend([usual] * 9 + [-9000.])
            self.assertEqual(w.limit(), limit)

    def test_a_stiff_filament_is_caught_and_a_soft_one_left_alone(self):
        w = make(min_response=600.)
        self.assertEqual(feed(w, 500, 9000.), [])
        self.assertEqual(len(feed(w, 500, 1000., 2, t0=200.)), 1)
        self.assertEqual(feed(make(min_response=600.), 1500, 2300.), [])

    def test_low_readings_do_not_pull_the_limit_down(self):
        w = make(min_response=600.)
        feed(w, 500, 9000.)
        feed(w, 3000, 0., 2, t0=200.)
        self.assertEqual(w.limit(), 2000.)


class FlatTest(unittest.TestCase):
    '''The quick look: force stands still while the flow changes.'''

    def ready(self, gain=9000., **over):
        w = make(flat_readings=43, **over)
        self.assertEqual(feed(w, 1000, gain), [])
        return w

    def test_a_stopped_feed_is_found_in_under_half_a_minute(self):
        w = self.ready()
        rnd = random.Random(3)
        hits = [i * .4 for i in range(300) if w.add_reading(
            400. + i * .4, rnd.choice((.5, 1.5, 2.5, 4.)),
            # Gauge noise with the extruder still, recorded: 100-1800
            1.02e6 + rnd.gauss(0., 1500.))]
        self.assertEqual(len(hits), 1)
        self.assertLess(hits[0], 25.)
        self.assertIn("stands still", w._reason())

    def test_normal_prints_never_look_flat(self):
        for seed in range(10):
            for gain in (5000., 7000., 10000.):
                self.assertEqual(
                    feed(make(flat_readings=43), 1500, gain, seed), [])

    def test_steady_flow_and_soft_filament_give_no_verdict(self):
        w = self.ready()
        self.assertEqual(feed(w, 300, 9000., flow=2.5, t0=400.), [])
        w = make(flat_readings=43, min_response=600.)
        feed(w, 1000, 2300.)
        self.assertEqual(w.alarms, 0)

    def test_nothing_before_the_usual_response_is_known(self):
        w = make(flat_readings=43)
        self.assertEqual(feed(w, 100, 0.), [])

    def test_the_readings_are_logged_with_an_alarm(self):
        w = self.ready()
        w.gcode = types.SimpleNamespace(respond_raw=lambda m: None)
        with self.assertLogs(level='INFO') as logs:
            w._alarm()
        self.assertTrue(any('readings (s:flow:force)' in m
                            for m in logs.output))


class OddReadingTest(unittest.TestCase):
    def rows(self, name='data_hi_flow_false_alarm.txt'):
        path = pathlib.Path(__file__).with_name(name)
        return [tuple(map(float, l.split()))
                for l in path.read_text().splitlines() if l[0] != '#']

    def test_the_false_alarm_of_25_december_reads_as_normal(self):
        rows = self.rows()
        self.assertLess(mod.fit_response(rows)[0], 0.)
        w = make()
        self.assertFalse(any([w.add_reading(*r) for r in rows]))
        self.assertEqual(w.odd, 2)
        self.assertGreater(mod.fit_response(w.rows)[0], 5000.)

    def test_an_outline_at_one_speed_gives_no_verdict(self):
        # 26 Dec 2026: one stray reading of 16 mm/s among 0.9 mm/s
        rows = self.rows('data_hi_flow_false_alarm_outline.txt')
        response, spread = mod.fit_response(rows)
        self.assertLess(response, 0.)
        self.assertGreater(spread, 1.)
        w = make(hold_time=0., flat_readings=43)
        w.usual.extend([9000.] * 5)
        self.assertFalse(any([w.add_reading(*r) for r in rows]))
        self.assertIsNone(w.response)

    def test_a_force_that_really_moved_gets_in(self):
        w = make()
        for i in range(60):
            w.add_reading(i * .4, 3., 1.0e6)
        for i in range(60, 66):
            w.add_reading(i * .4, 3., 2.0e6)
        self.assertEqual(w.odd, 2)
        self.assertEqual(sum(r[2] > 1.5e6 for r in w.rows), 4)


class CheckTest(unittest.TestCase):
    '''action check: pause, measure at the chute, carry on or stay.'''

    def rig(self, force, start=77000., fail=None, cancel_at=None,
            measured=True):
        w = make(action='check')
        w.response, w.start_force = 100., start
        w.reactor = FakeReactor()
        w.reactor.now = 1000.
        w.prtouch = types.SimpleNamespace(_probe_active=False)
        st = {'state': 'printing', 'paused': False}
        out, scripts = [], []
        cal = types.SimpleNamespace(last={'stamp': 1., 'points': [(8., 77000)]})

        def pause():
            st['state'] = 'paused'

        def run(script):
            scripts.append(script)
            if cancel_at and script.startswith(cancel_at):
                st.update(state='cancelled', paused=False)
            elif script.startswith('PAUSE'):
                st['paused'] = True
            elif script.startswith('RESUME'):
                st.update(state='printing', paused=False)
            elif script.startswith('_HI_FLOW_CHECK'):
                if fail:
                    raise RuntimeError(fail)
                if measured:
                    cal.last = {'stamp': 2., 'points': [(4., force * .6),
                                                        (8., force)]}
        objs = {
            'print_stats': types.SimpleNamespace(
                get_status=lambda t: {'state': st['state']}),
            'pause_resume': types.SimpleNamespace(
                get_status=lambda t: {'is_paused': st['paused']},
                send_pause_command=pause),
            'hark_flow_cal': cal}
        w.printer = types.SimpleNamespace(
            lookup_object=lambda n, d=None: objs.get(n, d))
        w.gcode = types.SimpleNamespace(
            respond_info=lambda m: out.append('// ' + m),
            respond_raw=out.append, run_script=run)
        return w, st, out, scripts

    def go(self, w):
        import logging
        logging.disable(logging.CRITICAL)
        try:
            w._alarm()
            for cb in w.reactor.callbacks:
                cb(0.)
            w.reactor.callbacks = []
        finally:
            logging.disable(logging.NOTSET)

    def errors(self, out):
        return [m for m in out if m.startswith('!!')]

    def test_flowing_carries_on_without_an_error(self):
        w, st, out, scripts = self.rig(70000.)
        self.go(w)
        self.assertEqual(scripts, ['PAUSE COOL=0', '_HI_FLOW_CHECK FLOW=8',
                                   'RESUME PURGE=5'])
        self.assertEqual((st['state'], self.errors(out)), ('printing', []))

    def test_no_flow_stays_paused_with_an_error(self):
        for force, start in ((900., 77000.), (25000., 77000.), (900., None)):
            w, st, out, scripts = self.rig(force, start)
            self.go(w)
            self.assertEqual(scripts[-1], '_HI_FLOW_STOPPED')
            self.assertEqual(st['state'], 'paused')
            self.assertEqual(len(self.errors(out)), 1)

    def test_an_old_measurement_is_not_taken_for_a_new_one(self):
        w, st, out, scripts = self.rig(77000., measured=False)
        self.go(w)
        self.assertEqual(scripts[-1], '_HI_FLOW_STOPPED')
        self.assertEqual(st['state'], 'paused')

    def test_a_failed_check_stays_paused(self):
        w, st, out, scripts = self.rig(0., fail="Nozzle too cold")
        self.go(w)
        self.assertEqual((st['state'], scripts[-1]),
                         ('paused', '_HI_FLOW_STOPPED'))
        self.assertIn("Nozzle too cold", self.errors(out)[0])
        self.assertFalse(w.checking)

    def test_a_cancel_meanwhile_is_left_alone(self):
        for at in ('PAUSE', '_HI_FLOW_CHECK'):
            w, st, out, scripts = self.rig(900., cancel_at=at)
            self.go(w)
            self.assertEqual((st['state'], scripts[-1][:len(at)]),
                             ('cancelled', at))
            self.assertEqual(self.errors(out), [])

    def test_not_again_within_check_every(self):
        w, st, out, scripts = self.rig(70000.)
        self.go(w)
        w.reactor.now += 200.
        self.go(w)
        self.assertEqual(len(scripts), 3)
        self.assertFalse(w.alarmed)
        w.reactor.now += 101.
        self.go(w)
        self.assertEqual(len(scripts), 6)


if __name__ == '__main__':
    unittest.main()
