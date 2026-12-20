import contextlib
import importlib
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).parents[1] / "klippy"))
th_mod = importlib.import_module("toolhead")


class FakeReactor:
    NOW = 0.
    NEVER = 9999999999.

    def __init__(self):
        self.now = 100.
        self.pauses = []

    def monotonic(self):
        return self.now

    def pause(self, waketime):
        self.pauses.append(waketime)
        self.now = max(self.now, waketime)
        return self.now

    @contextlib.contextmanager
    def assert_no_pause(self):
        yield


class FakeMcu:
    # Print time runs along with the clock
    def __init__(self, reactor):
        self.reactor = reactor

    def estimated_print_time(self, eventtime):
        return eventtime - 90.


class FakeMove:
    is_kinematic_move = True
    accel_t = decel_t = 0.
    cruise_t = .002
    start_pos = (0., 0., 0., 0.)
    axes_r = (1., 0., 0., 0.)
    axes_d = (1., 0., 0., 0.)
    start_v = cruise_v = 100.
    accel = 1000.
    timing_callbacks = ()


class FakeLookahead:
    def __init__(self, moves):
        self.moves = moves

    def flush(self, lazy=False):
        moves, self.moves = self.moves, []
        return moves

    def is_empty(self):
        return not self.moves


class FakeMotionQueuing:
    def __init__(self):
        self.flushes = 0

    def flush_remaining_steps(self):
        self.flushes += 1

    def calc_step_gen_restart(self, est_print_time):
        return est_print_time + .1

    def note_mcu_movequeue_activity(self, print_time):
        pass


class FakePrinter:
    def send_event(self, *args):
        pass


def make_toolhead(move_cost, count):
    th = th_mod.ToolHead.__new__(th_mod.ToolHead)
    th.printer = FakePrinter()
    th.reactor = reactor = FakeReactor()
    th.mcu = FakeMcu(reactor)
    th.motion_queuing = FakeMotionQueuing()
    th.lookahead = FakeLookahead([FakeMove()] * count)
    th.can_pause = True
    th.buffer_time_high = 2.
    th.print_time = 0.
    th.need_check_pause = -1.
    th.last_yield_time = reactor.now
    th.special_queuing_state = "NeedPrime"
    th.check_stall_time = 0.
    th.move_queue_time = th_mod.MOVE_QUEUE_TIME
    th.trapq = None
    th.extra_axes = []
    th.queued = queued = []

    def trapq_append(tq, print_time, *args):
        reactor.now += move_cost
        queued.append(print_time)
    th.trapq_append = trapq_append
    return th


def lead(th):
    # Time left before the first move once the whole batch is queued
    return th.queued[0] - th.mcu.estimated_print_time(th.reactor.now)


class RestartTest(unittest.TestCase):
    def test_a_big_batch_on_a_slow_host_still_starts_in_time(self):
        # The K2, 20 Dec 2026: 534 tiny moves queued at once after the queue
        # ran dry, "Stepper too far in past"
        th = make_toolhead(.001, 534)
        th._process_lookahead()
        self.assertGreater(lead(th), th_mod.BUFFER_TIME_START)

    def test_a_slower_host_is_learned_from_the_first_batch(self):
        th = make_toolhead(.0025, 40)
        th._process_lookahead()
        self.assertAlmostEqual(th.move_queue_time, .0025)
        th.lookahead = FakeLookahead([FakeMove()] * 300)
        th.special_queuing_state = "NeedPrime"
        del th.queued[:]
        th.reactor.now += 10.
        th._process_lookahead()
        self.assertGreater(lead(th), th_mod.BUFFER_TIME_START)

    def test_a_fast_host_goes_back_to_the_usual_start(self):
        th = make_toolhead(.00001, 40)
        for unused in range(60):
            th.lookahead = FakeLookahead([FakeMove()] * 40)
            th._process_lookahead()
        self.assertLess(th.move_queue_time * 500 * th_mod.RESTART_MARGIN, .02)

    def test_few_moves_start_as_before(self):
        th = make_toolhead(.00001, 1)
        th._process_lookahead()
        self.assertAlmostEqual(
            lead(th), th_mod.BUFFER_TIME_START, delta=.005)
        # and a couple of moves say nothing about the speed of the host
        self.assertEqual(th.move_queue_time, th_mod.MOVE_QUEUE_TIME)

    def test_the_extra_wait_is_limited(self):
        th = make_toolhead(0., 500)
        th.move_queue_time = .5
        th._process_lookahead()
        self.assertAlmostEqual(
            lead(th), th_mod.BUFFER_TIME_START + th_mod.RESTART_MAX_EXTRA)

    def test_the_last_steps_of_the_old_moves_go_out_first(self):
        # 0.28 s of the old moves left, and the new ones take 0.5 s
        th = make_toolhead(.001, 534)
        th.print_time = 10.28
        order = []
        th.motion_queuing.flush_remaining_steps = (
            lambda: order.append((len(th.queued), th.special_queuing_state)))
        th._process_lookahead()
        # ... and while the state still says that the queue ran out: without
        # it the flush calls back and starts the rest of the new moves
        self.assertEqual(order, [(0, "NeedPrime")])
        self.assertEqual(th.special_queuing_state, "")
        self.assertGreater(lead(th), th_mod.BUFFER_TIME_START)

    def test_old_moves_with_time_to_spare_are_left_alone(self):
        th = make_toolhead(.001, 100)
        th.print_time = 12.5
        th._process_lookahead()
        self.assertEqual(th.motion_queuing.flushes, 0)
        self.assertEqual(th.queued[0], 12.5)

    def test_a_few_moves_do_not_flush(self):
        th = make_toolhead(.001, 2)
        th.print_time = 10.1
        th._process_lookahead()
        self.assertEqual(th.motion_queuing.flushes, 0)

    def test_a_running_queue_is_not_delayed(self):
        th = make_toolhead(.001, 300)
        th.special_queuing_state = ""
        th.print_time = 12.
        th._process_lookahead()
        self.assertEqual(th.queued[0], 12.)


class RemainingStepsTest(unittest.TestCase):
    def flush(self, made, needed):
        mq_mod = importlib.import_module("extras.motion_queuing")
        mq = mq_mod.PrinterMotionQueuing.__new__(mq_mod.PrinterMotionQueuing)
        mq.last_step_gen_time, mq.need_step_gen_time = made, needed
        flushes = []
        mq._advance_flush_time = flushes.append
        mq.flush_remaining_steps()
        return flushes

    def test_flushes_up_to_the_last_step(self):
        self.assertEqual(self.flush(30.7, 31.), [31.])

    def test_nothing_left_to_do(self):
        self.assertEqual(self.flush(31., 31.), [])


class YieldTest(unittest.TestCase):
    def check_pause(self, since_yield, can_pause=True):
        th = make_toolhead(0., 0)
        th.can_pause = can_pause
        th.last_yield_time = th.reactor.now - since_yield
        th._check_pause()
        return th

    def test_reading_the_first_moves_lets_other_tasks_run(self):
        th = self.check_pause(.2)
        self.assertEqual(th.reactor.pauses, [th.reactor.NOW])
        self.assertEqual(th.last_yield_time, th.reactor.now)

    def test_not_on_every_move(self):
        self.assertEqual(self.check_pause(.01).reactor.pauses, [])

    def test_not_in_batch_mode(self):
        self.assertEqual(self.check_pause(.2, False).reactor.pauses, [])


if __name__ == "__main__":
    unittest.main()
