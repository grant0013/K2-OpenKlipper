import importlib.util
import pathlib
import random
import unittest

# The module imports nothing from Klipper at the top level
PATH = pathlib.Path(__file__).parents[1] / "klippy" / "extras" / \
    "hark_flow_cal.py"
spec = importlib.util.spec_from_file_location("hark_flow_cal", PATH)
fc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fc)

# Gauge force per flow step from the chute ramps on Grant's K2, CR-PETG
# slot B (tools/flow/flow_test.py, 11-03)
RAMP_250 = [(6, 108190), (8, 132574), (10, 158018), (12, 187019),
            (14, 228334), (16, 266898), (18, 298770), (20, 335376),
            (22, 367265)]
RAMP_260 = [(6, 68316), (8, 91175), (10, 118781), (12, 149620),
            (14, 184729), (16, 223721), (18, 262963), (20, 300705),
            (22, 333976)]
RAMP_250_3S = [(6, 93806), (8, 118382), (10, 147518), (12, 175206),
               (14, 210173), (16, 259539), (18, 290065), (20, 335929)]


# The first automatic run (FLOW_CAL_STATIC 11-03): the rest level was read
# 0.6 s after the prime, so every force is understated; the module now
# relaxes 3 s first. Kept as the "slowly steepening, no clean knee" case.
AUTO_RUN_1 = [(8, 117829), (10, 145003), (12, 168514), (14, 204682),
              (16, 234911), (18, 272316), (20, 313170), (22, 353247),
              (24, 391882)]

KNEE = 4.   # module default knee_percent


def from8(ramp):
    """The ramp as the module runs it by default: from 8 mm^3/s."""
    return [p for p in ramp if p[0] >= 8]


# Third and fourth automatic runs (3 s steps, first step 2 s longer, rest
# relaxed; run 4 also takes the rest drift out): every step on the line,
# the bend from 16, stopped past 7%
AUTO_RUN_3 = [(8, 122673), (10, 151964), (12, 184795), (14, 218258),
              (16, 255212), (18, 297402)]
AUTO_RUN_4 = [(8, 122518), (10, 155378), (12, 187618), (14, 222508),
              (16, 260403), (18, 303149), (20, 342601)]
# Fifth run: the 8-10 step came in low, so a two-point line made 12 read
# +5.0% and the ramp stopped at 12 with a cap of 8.5. Three points are
# needed before anything is judged.
AUTO_RUN_5 = [(8, 124846), (10, 152935), (12, 190112)]
# Sixth run: a gentle bend, 3.6 / 4.3 / 4.8% at 14 / 16 / 18
AUTO_RUN_6 = [(8, 110208), (10, 144887), (12, 179792), (14, 222324),
              (16, 259973), (18, 297826)]

MARGIN = 3.  # module default

# Elegoo PETG slot A, 250 C, 11-09. The first paused 3 s after 18 and carried
# on; the second ran straight through to the failure at 30-34.
PAUSED_RUN = [(8, 137409), (10, 168890), (12, 198297), (14, 230272),
              (16, 265555), (18, 301300), (20, 303259), (22, 326736),
              (24, 351053), (27, 373320), (30, 401727), (34, 446038),
              (38, 470676), (40, 462383)]
UNBROKEN_RUN = [(8, 133959), (10, 163136), (12, 195811), (14, 229616),
                (16, 258300), (18, 302778), (20, 339523), (22, 370327),
                (24, 412492), (27, 449846), (30, 461868), (34, 400327)]


class PickCapTest(unittest.TestCase):
    def test_auto_runs_agree_within_half_a_step(self):
        # Reading the crossing between steps keeps two runs on the same
        # filament together; at whole steps they were a step apart
        cap3, knee3, rows = fc.pick_cap(AUTO_RUN_3, KNEE, MARGIN)
        cap4, knee4, rows = fc.pick_cap(AUTO_RUN_4, KNEE, MARGIN)
        cap6, knee6, rows = fc.pick_cap(AUTO_RUN_6, KNEE, MARGIN)
        self.assertEqual((cap3, cap4, cap6), (13.0, 13.5, 12.0))
        self.assertAlmostEqual(knee3, 16.2, delta=0.15)
        self.assertAlmostEqual(knee4, 16.6, delta=0.15)
        self.assertAlmostEqual(knee6, 15.2, delta=0.15)

    def test_live_ramp_does_not_stop_on_its_newest_step(self):
        # While the ramp runs the newest step cannot confirm itself
        cap, knee, rows = fc.pick_cap(AUTO_RUN_6[:5], KNEE, MARGIN,
                                      final=False)
        self.assertIsNone(knee)
        cap, knee, rows = fc.pick_cap(AUTO_RUN_6[:5], KNEE, MARGIN,
                                      final=True)
        self.assertIsNotNone(knee)

    def test_manual_ramps_bend_earlier(self):
        # 4 s steps with a dwell between them read the high flows higher,
        # so the crossing lands lower: still PETG in the low teens
        for ramp in (RAMP_250, RAMP_260, RAMP_250_3S):
            cap, knee, rows = fc.pick_cap(from8(ramp), KNEE, MARGIN)
            self.assertTrue(13. <= knee <= 15., knee)
            self.assertTrue(10. <= cap <= 12., cap)

    def test_three_points_are_not_judged_yet(self):
        cap, knee, rows = fc.pick_cap(AUTO_RUN_5, KNEE, MARGIN)
        self.assertIsNone(knee)
        self.assertIsNone(cap)
        self.assertEqual([ex for f, v, ex in rows], [0., 0., 0.])

    def test_one_step_over_the_line_waits_for_the_next(self):
        base = [(8, 100), (10, 130), (12, 160), (14, 190)]
        # 16 reads high alone, 18 is back on the line: no knee
        cap, knee, rows = fc.pick_cap(base + [(16, 240), (18, 250)], KNEE, 1.)
        self.assertIsNone(knee)
        # 16 high and 18 higher: knee between 14 and 16
        cap, knee, rows = fc.pick_cap(base + [(16, 240), (18, 300)], KNEE, 1.)
        self.assertTrue(14. < knee < 16., knee)
        # The ramp ends on the first high step: taken as the knee
        cap, knee, rows = fc.pick_cap(base + [(16, 240)], KNEE, 1.)
        self.assertTrue(14. < knee < 16., knee)

    def test_biased_auto_run_still_caps_low(self):
        cap, knee, rows = fc.pick_cap(AUTO_RUN_1, KNEE, MARGIN)
        self.assertLessEqual(cap, 14.)

    def test_forces_follow_a_drifting_rest(self):
        levels = [(8, 10., -1000.), (10, 20., -1100.), (12, 30., -1200.)]
        # Rest drifts -100 over 0..40 s: at t=20 it is -50 lower
        pts = fc.HarkFlowCal._forces(levels, [(0., 0.), (40., -100.)])
        self.assertEqual([round(v) for f, v in pts], [975, 1050, 1125])
        # One reading only: flat rest
        pts = fc.HarkFlowCal._forces(levels, [(0., 0.)])
        self.assertEqual([round(v) for f, v in pts], [1000, 1100, 1200])
        # Flat beyond the last reading, and a failed reading is skipped
        pts = fc.HarkFlowCal._forces(levels, [(0., 0.), (15., -60.),
                                              (16., None)])
        self.assertEqual([round(v) for f, v in pts], [960, 1040, 1140])

    def test_excess_is_relative_to_the_earlier_low_flow_line(self):
        rows = fc.excess_percent(from8(RAMP_250), 12.)
        by_flow = {f: ex for f, v, ex in rows}
        self.assertEqual(by_flow[8], 0.)
        self.assertEqual(by_flow[10], 0.)
        self.assertLess(abs(by_flow[12]), 3.)
        self.assertGreater(by_flow[16], 10.)
        self.assertGreater(by_flow[22], by_flow[16])

    def test_straight_ramp_has_no_knee(self):
        points = [(f, 10000 + 12000 * f) for f in (6, 8, 10, 12, 14, 16)]
        cap, knee, rows = fc.pick_cap(points)
        self.assertIsNone(cap)
        self.assertIsNone(knee)

    def test_crossing_is_placed_between_the_steps(self):
        # 10 sits on the line (0%), 12 is 100% over: 5% is crossed at 10.1
        points = [(6, 100), (8, 130), (10, 160), (12, 380)]
        cap, knee, rows = fc.pick_cap(points, 5., margin=1.)
        self.assertEqual(knee, 10.1)
        self.assertEqual(cap, 9.0)
        cap, knee, rows = fc.pick_cap(points, 5., margin=8., min_cap=4.)
        self.assertEqual(cap, 4.0)

    def test_two_points_cannot_be_judged(self):
        # Nothing to fit a line through yet: no knee, no cap
        points = [(6, 100), (8, 1000)]
        cap, knee, rows = fc.pick_cap(points)
        self.assertIsNone(knee)
        self.assertIsNone(cap)

    def test_fourth_point_is_judged_against_the_first_three(self):
        points = [(6, 100), (8, 130), (10, 160), (12, 500)]
        cap, knee, rows = fc.pick_cap(points, 5., margin=1.)
        # 10 reads 0 (unjudged), 12 reads +163%: crossing just past 10
        self.assertEqual(knee, 10.06)
        self.assertEqual(cap, 9.0)

    def test_ramp_goes_to_40_by_default(self):
        src = PATH.read_text()
        self.assertIn("34., 38., 40.", src)

    def test_noisy_baseline_needs_a_bigger_bend(self):
        # 10 sits 3% off the line of 8-12: 5% over at 16 isn't a knee
        pts = [(8, 100.), (10, 137.), (12, 160.), (14, 193.), (16, 226.),
               (18, 259.)]
        self.assertGreater(fc.baseline_scatter(pts, 12.), 3.)
        cap, knee, rows = fc.pick_cap(pts, 4., 3., 12.)
        self.assertIsNone(knee)

    def test_force_falling_under_the_line_is_a_limit(self):
        # Paused after 18, it read low from there on and was called "no
        # limit up to 40". Leaving the line downwards is not unlimited.
        cap, knee, rows = fc.pick_cap(PAUSED_RUN, KNEE, MARGIN)
        self.assertEqual(knee, 18.0)
        self.assertEqual(cap, 15.0)

    def test_unbroken_ramp_finds_the_bend(self):
        # The same filament run straight through: on a curve past 20
        cap, knee, rows = fc.pick_cap(UNBROKEN_RUN[:6], KNEE, MARGIN,
                                      final=True)
        self.assertGreater(knee, 16.)
        self.assertLess(knee, 18.)
        self.assertEqual(cap, 14.5)

    def test_one_low_step_is_not_a_limit(self):
        pts = [(f, 10000. + 1000. * f) for f in (8, 10, 12, 14, 16, 18, 20)]
        pts[4] = (16, pts[4][1] * .92)
        cap, knee, rows = fc.pick_cap(pts, KNEE, MARGIN, final=False)
        self.assertIsNone(knee)

    def test_ramp_never_resumes_after_a_rest(self):
        # In a pause the melt softens and everything after it reads low
        src = PATH.read_text()
        self.assertEqual(src.count("self._rest_level(toolhead, state, relax)"),
                         2)
        self.assertNotIn("retest", src)

    def test_force_loss_between_steps(self):
        self.assertTrue(fc.force_released([(20, 1000.), (22, 880.)]))
        self.assertFalse(fc.force_released([(20, 1000.), (22, 1100.)]))
        self.assertFalse(fc.force_released([(20, 1000.), (22, 950.)]))
        # A lower flow than the step before is not a loss
        self.assertFalse(fc.force_released([(20, 1000.), (8, 300.)]))

    def test_force_loss_within_a_step(self):
        steady = [1000.] * 30
        self.assertFalse(fc.step_released(steady, 0.))
        falling = [1000.] * 15 + [800.] * 15
        self.assertTrue(fc.step_released(falling, 0.))
        rising = [800.] * 15 + [1000.] * 15
        self.assertFalse(fc.step_released(rising, 0.))
        self.assertFalse(fc.step_released([1000.] * 5, 0.))

    def test_median(self):
        self.assertEqual(fc.median([3, 1, 2]), 2)
        self.assertEqual(fc.median([4, 1, 3, 2]), 2.5)
        self.assertIsNone(fc.median([]))


class Clock:
    """Reactor whose pauses move the time on, as if nothing else ran. Print
    time and reactor time are the same here."""
    def __init__(self):
        self.now = 100.
        self.on_pause = None

    def monotonic(self):
        return self.now

    def pause(self, until):
        self.now = max(self.now, until)
        self.on_pause()
        return self.now


class Toolhead:
    """The print time rules of klippy/toolhead.py that matter here: with the
    queue run dry, get_last_move_time() is BUFFER_TIME_START from now."""
    BUFFER_TIME_START = 0.250

    def __init__(self, clock, extruder):
        self.clock, self.extruder = clock, extruder
        self.print_time = 0.
        self.pos = [0., 0., 10., 0.]
        self.steps = []         # (start, end, speed) of each step

    def get_last_move_time(self):
        self.print_time = max(self.print_time,
                              self.clock.now + self.BUFFER_TIME_START)
        return self.print_time

    def move(self, pos, speed):
        start = self.get_last_move_time()
        # speeds up and slows down at the same rate: distance / speed, plus
        # one ramp's worth of time
        took = (pos[3] - self.pos[3]) / speed + speed / self.extruder.accel
        self.pos = list(pos)
        self.print_time = start + took
        self.steps.append((start, self.print_time, speed))

    def wait_moves(self):
        while self.print_time >= self.clock.now:
            self.clock.pause(self.clock.now + 0.1)

    def get_position(self):
        return list(self.pos)

    def set_position(self, pos):
        self.pos = list(pos)

    def get_extruder(self):
        return self.extruder


class Extruder:
    filament_diameter = 1.75
    can_extrude = True
    accel = 2000.

    def get_heater(self):
        return self

    def get_status(self, eventtime):
        return {"target": 260.}

    def set_extrude_only_accel_limit(self, accel):
        old, self.accel = self.accel, accel
        return old


class Gauge:
    """Streams a reading every 2 ms, 60 ms late. The force follows the flow
    with a short lag and falls away once the filament stops."""
    def __init__(self, clock, toolhead, noise):
        self.clock, self.toolhead = clock, toolhead
        self.random = random.Random(53)
        self.noise, self.sent, self.force = noise, clock.now, 0.
        self.client = None

    def get_load_cell(self):
        return self

    def add_client(self, client):
        self.client = client

    def send(self):
        data = []
        while self.sent + 0.002 <= self.clock.now - 0.06:
            self.sent += 0.002
            speed = next((v for start, end, v in self.toolhead.steps
                          if start <= self.sent < end), 0.)
            target = 30000. * speed + (50000. if speed else 0.)
            self.force += (target - self.force) * 0.02
            data.append((self.sent, self.force * (
                1. + self.random.uniform(-self.noise, self.noise))))
        if data and self.client is not None:
            self.client({"data": data})


class Cmd:
    def __init__(self):
        self.said = []

    def get(self, name, default=None):
        return default

    def get_float(self, name, default=None, **kw):
        return default

    def get_int(self, name, default=None, **kw):
        return default

    def respond_info(self, msg):
        self.said.append(msg)

    def error(self, msg):
        return RuntimeError(msg)


class StepWindowTest(unittest.TestCase):
    """The whole ramp against a gauge: each window ends with its step."""
    def run_ramp(self, noise):
        clock = Clock()
        extruder = Extruder()
        toolhead = Toolhead(clock, extruder)
        gauge = Gauge(clock, toolhead, noise)
        clock.on_pause = gauge.send
        cal = fc.HarkFlowCal.__new__(fc.HarkFlowCal)
        cal.reactor = clock
        cal.printer = type("P", (), {
            "lookup_object": lambda self, name, default=None: {
                "toolhead": toolhead, "pa_pressure_log": gauge}[name]})()
        cal.flows = (8., 10., 12., 14., 16.)
        cal.step_time, cal.first_step_extra = 3., 2.
        cal.settle, cal.relax = 0.9, 3.
        cal.knee_pct, cal.margin = KNEE, MARGIN
        cal.fit_max, cal.min_cap, cal.release_pct = 12., 4., 10.
        cal.wet_wobble, cal.e_accel = 8., 2000.
        cal.windows = []
        cal._save_windows = lambda windows, points: \
            cal.windows.extend(windows)
        cmd = Cmd()
        cal.cmd_FLOW_CAL_RUN(cmd)
        return cal, toolhead, cmd

    def test_steady_filament_is_not_called_damp(self):
        # Issue 53: the end was read after wait_moves(), so the last 13% of
        # every window was the force falling away after the step
        cal, toolhead, cmd = self.run_ramp(noise=0.01)
        self.assertLess(cal.last["wobble"], 4.)
        self.assertEqual(cal.last["damp"], 0)
        self.assertNotIn("damp", cmd.said[-1])

    def test_no_reading_after_the_filament_stopped(self):
        cal, toolhead, cmd = self.run_ramp(noise=0.)
        self.assertEqual(len(cal.windows), 5)
        for flow, window in cal.windows:
            self.assertGreater(min(window), 0.99 * max(window), flow)

    def test_the_window_still_covers_the_rest_of_the_step(self):
        # 3 s less the 0.9 s settle and 0.05 s at the end, every 2 ms
        cal, toolhead, cmd = self.run_ramp(noise=0.)
        for flow, window in cal.windows:
            self.assertAlmostEqual(len(window) * 0.002, 2.05, delta=0.03)

    def test_unsteady_filament_is_still_called_damp(self):
        cal, toolhead, cmd = self.run_ramp(noise=0.3)
        self.assertEqual(cal.last["damp"], 1)
        self.assertIn("may be damp", cmd.said[-1])


if __name__ == "__main__":
    unittest.main()
