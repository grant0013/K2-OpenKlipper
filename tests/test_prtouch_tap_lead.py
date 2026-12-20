"""Issue #24: the steps of a tap are sent further ahead than other homing."""
import importlib
import itertools
import pathlib
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).parents[1] / "klippy"))
mq_mod = importlib.import_module("extras.motion_queuing")
endstop_mod = importlib.import_module("extras.prtouch_open.endstop")

START = 10.25   # the first move after an empty queue starts 0.25 s ahead


class Clock:
    """Reactor, MCU clock and completion in one; freezes once on request."""
    NOW = 0.
    NEVER = 9999999999.

    def __init__(self, freeze_at=None, freeze=0., trigger_at=None):
        self.now = 10.
        self.freeze_at, self.freeze = freeze_at, freeze
        self.trigger_at = trigger_at

    def monotonic(self):
        return self.now

    def estimated_print_time(self, eventtime):
        return eventtime

    def update_timer(self, timer, waketime):
        pass

    def test(self):
        return self.trigger_at is not None and self.now >= self.trigger_at

    def wait(self, waketime):
        self.now = max(self.now, waketime) + 1e-6
        if self.freeze_at is not None and self.now >= self.freeze_at:
            self.freeze_at, self.now = None, self.now + self.freeze


def tap(lead, end=START + 2., **clock):
    c = Clock(**clock)
    mq = mq_mod.PrinterMotionQueuing.__new__(mq_mod.PrinterMotionQueuing)
    mq.reactor = mq.mcu = c
    mq.can_pause, mq.flush_timer = True, None
    mq.kin_flush_delay = mq_mod.SDS_CHECK_TIME
    mq.drip_start_times = []
    mq._await_flush_time = lambda t: None
    mq.note_mcu_movequeue_activity = lambda t, is_step_gen=True: None
    mq.sent = []
    mq._advance_flush_time = lambda f, sg=0.: mq.sent.append((c.now, f, sg))
    mq.set_drip_time(lead)
    mq.drip_update_time(START, end, c)
    return mq


class DripLeadTest(unittest.TestCase):
    def test_default_is_unchanged(self):
        mq = tap(None)
        self.assertEqual(mq.drip_time, mq_mod.DRIP_TIME)
        self.assertAlmostEqual(mq.drip_lead, mq_mod.DRIP_TIME, places=4)

    def test_pause_at_the_start(self):
        # A 180 ms pause: late at 0.1 s, in time at 0.25 s
        self.assertLess(tap(None, freeze_at=10., freeze=.18).drip_lead, 0.)
        self.assertGreater(tap(.25, freeze_at=10., freeze=.18).drip_lead, .05)

    def test_pause_in_the_middle(self):
        self.assertLess(tap(None, freeze_at=11., freeze=.18).drip_lead, 0.)
        self.assertGreater(tap(.25, freeze_at=11., freeze=.18).drip_lead, .05)

    def test_never_further_ahead_than_asked(self):
        # One segment at most on top, however long the move is
        for now, unused, step_time in tap(.25).sent[1:-1]:
            self.assertLessEqual(
                step_time - now, .25 + mq_mod.DRIP_SEGMENT_TIME + 1e-6)

    def test_stops_sending_at_contact(self):
        mq = tap(.25, trigger_at=11.)
        self.assertLess(mq.sent[-2][2], 11. + .25 + .05 + .06)


class FakeQueue:
    def __init__(self):
        self.calls = []
        self.drip_lead = 5.

    def set_drip_time(self, lead=None):
        self.calls.append(lead)


def make_endstop(triggered=False):
    es = endstop_mod.PRTouchEndstopWrapper.__new__(
        endstop_mod.PRTouchEndstopWrapper)
    es._motion_queuing = FakeQueue()
    es._probe_active, es.hold_ratio = False, 1.
    es.cfg = types.SimpleNamespace(
        min_hold=1, max_hold=2, add_hold=3, cfg_regs=[], pres_ned_tftr=1,
        pres_ned_hftr=1, pres_ned_lftr=1, pres_dead_samples=128,
        pres_arm_checks=True, pres_release_timeout=.25, pres_tap_lead=.25)
    es.fan_cap, es.sampler, es.step = mock.Mock(), mock.Mock(), mock.Mock()
    es.step.start_capture.return_value = {'err': 0}
    es.sampler.start_streaming.return_value = [{'err': 0}]
    es.obj = mock.Mock()
    es.obj.printer.command_error = RuntimeError
    es.obj.printer.get_reactor().monotonic.side_effect = itertools.count()
    es._swap_triggered = lambda: triggered
    return es


class EndstopTest(unittest.TestCase):
    def test_only_while_the_tap_runs(self):
        es = make_endstop()
        es.probe_prepare(None)
        self.assertEqual(es._motion_queuing.calls, [.25])
        self.assertIsNone(es._motion_queuing.drip_lead)
        es.probe_finish(None)
        self.assertEqual(es._motion_queuing.calls, [.25, None])

    def test_refused_tap_leaves_the_usual_time(self):
        es = make_endstop(triggered=True)
        with self.assertRaises(RuntimeError):
            es.probe_prepare(None)
        self.assertEqual(es._motion_queuing.calls, [None])

    def test_failed_disarm_still_resets(self):
        es = make_endstop()
        es.probe_prepare(None)
        es.sampler.stop_streaming.side_effect = RuntimeError("no answer")
        with self.assertRaises(RuntimeError):
            es.probe_finish(None)
        self.assertEqual(es._motion_queuing.calls[-1], None)

    def test_shutdown_resets(self):
        es = make_endstop()
        es.probe_prepare(None)
        es._handle_shutdown()
        self.assertEqual(es._motion_queuing.calls[-1], None)

    def test_log_tells_how_much_time_was_left(self):
        es = make_endstop()
        es.probe_prepare(None)
        es._motion_queuing.drip_lead = -.012
        with self.assertLogs(level='INFO') as log:
            es.probe_finish(None)
        self.assertIn("at least -12 ms ahead (LATE)", log.output[-1])


if __name__ == '__main__':
    unittest.main()
