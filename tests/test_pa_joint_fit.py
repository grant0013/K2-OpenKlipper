"""[pa_tester] fit_all_steps: every step of one speed fitted together.

The K2's nozzle gauge reads in bursts and covers about a third of the time.
Fitting steps one by one threw out 9 of the 10 fast steps of a K2 Plus run
(issue 23), and the result hung on the last one.
"""
import math
import pathlib
import random
import sys
import types
import unittest

try:
    import numpy as np
except ImportError:
    np = None

ROOT = pathlib.Path(__file__).parents[1]


def load_pa_tester():
    sys.path.insert(0, str(ROOT / "klippy"))
    added = []
    try:
        for name in ("chelper", "queuelogger"):
            if name not in sys.modules:
                sys.modules[name] = types.ModuleType(name)
                added.append(name)
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "pa_tester_under_test", ROOT / "klippy" / "extras" / "pa_tester.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    finally:
        for name in added:
            del sys.modules[name]
        sys.path.pop(0)
    mod._background_process_exec = lambda printer, method, args: method(*args)
    return mod


class CommandError(Exception):
    pass


class Printer:
    command_error = CommandError

    def get_reactor(self):
        return types.SimpleNamespace(monotonic=lambda: 0.)


class Gcmd:
    error = CommandError

    def __init__(self):
        self.said = []

    def respond_info(self, msg):
        self.said.append(msg)


def simulate(pt, tau, reps=10, noise=4000., wild=False, seed=1, flat=False):
    """(samples, moves) of a test run: 20 mm purge, slow/fast pairs with
    jittered lengths, the two force sign moves, read in gauge bursts."""
    rnd = random.Random(seed)
    slow, fast, acc_t = 0.8315, 4.1575, 0.06
    speeds = [(4.8, fast)]
    for i in range(reps):
        speeds.append((.5 + .1 * ((2 * i * .618034) % 1.), slow))
        speeds.append((.5 + .1 * (((2 * i + 1) * .618034) % 1.), fast))
    speeds += [(.5, (slow + fast) / 2), (.5, slow)]
    moves, t, v = [], 1., 0.
    for dur, speed in speeds:
        moves.append(pt.MoveData(t, acc_t, v, (speed - v) / acc_t))
        t += acc_t
        moves.append(pt.MoveData(t, dur, speed, 0.))
        t, v = t + dur, speed
    samples, i, force, clock = [], 0, 0., 1.
    step = 0.00078125
    burst_end, next_burst, junk = 0., 1., 0
    while clock < t:
        while i + 1 < len(moves) and clock >= moves[i+1].print_time:
            i += 1
        m = moves[i]
        speed = m.start_v + m.accel * (clock - m.print_time)
        force += (speed - force) * step / tau
        if clock >= next_burst:
            # 4.5 ms read, then mostly 7 ms away, sometimes 20 to 45 ms
            burst_end = clock + .0045
            away = .007 if rnd.random() < .8 else rnd.uniform(.02, .045)
            next_burst = burst_end + away
            junk = 4 if wild and rnd.random() < .02 else 0
        if clock < burst_end:
            value = (0. if flat else 25000. * force) + rnd.gauss(0., noise)
            value += 2000. * math.sin(clock * .7)
            if junk:
                junk -= 1
                value = -7.7e6
            samples.append((clock, value + 900000.))
        clock += step
    return samples, moves


@unittest.skipIf(np is None, "needs numpy")
class JointFitTest(unittest.TestCase):
    def setUp(self):
        self.pt = load_pa_tester()

    def run_test(self, samples, moves):
        test = self.pt.StepResponseTest(Printer(), np)
        test.fit_all_steps = True
        extruder = types.SimpleNamespace(
            set_extrude_only_accel_limit=lambda accel: accel)
        collector = types.SimpleNamespace(
            extruder=extruder, collect=lambda cb: (samples, moves))
        extruder_test = types.SimpleNamespace(
            segment_time=types.SimpleNamespace(get=lambda gcmd: .5),
            gen_test=lambda *a, **k: [], get_accel_limit=lambda *a: 1.)
        gcmd = Gcmd()
        pa = test.run(gcmd, extruder_test, collector,
                      {'filament_diameter': 1.75, 'smooth_time': .06},
                      self.pt.TriangularWindowFilter(np, .01), 0)
        return pa, test, gcmd

    def test_finds_the_pressure_advance(self):
        for tau in (.02, .045, .07, .1):
            pa, test, gcmd = self.run_test(*simulate(self.pt, tau, seed=3))
            self.assertAlmostEqual(pa, tau, delta=.1 * tau)
            self.assertEqual(len(test.last_measured_pressure_advance), 2)
            self.assertIn("+-", gcmd.said[-1])

    def test_junk_readings_do_not_move_it(self):
        pa, _, _ = self.run_test(*simulate(self.pt, .045, wild=True))
        self.assertAlmostEqual(pa, .045, delta=.0045)

    def test_junk_over_one_percent_does_not_flip_the_force_sign(self):
        samples, moves = simulate(self.pt, .07, wild=True, seed=18)
        junk = sum(1 for s in samples if s[1] < -1e6)
        self.assertGreater(junk, .01 * len(samples))
        pa, _, _ = self.run_test(samples, moves)
        self.assertAlmostEqual(pa, .07, delta=.007)

    def test_too_noisy_is_refused_with_the_numbers(self):
        with self.assertRaises(CommandError) as err:
            self.run_test(*simulate(self.pt, .045, noise=150000., seed=2))
        self.assertIn("too noisy", str(err.exception))
        self.assertIn("flow=", str(err.exception))
        self.assertIn("REPS=30", str(err.exception))

    def test_result_is_plain_numbers(self):
        # They go into Klipper's status and to the parent process
        pa, test, _ = self.run_test(*simulate(self.pt, .045))
        self.assertIs(type(pa), float)
        for value in test.last_measured_pressure_advance:
            self.assertIs(type(value), float)

    def test_too_few_steps_is_refused(self):
        with self.assertRaises(CommandError) as err:
            self.run_test(*simulate(self.pt, .045, reps=2))
        self.assertIn("usable steps", str(err.exception))


class ConfigTest(unittest.TestCase):
    def test_both_configs_fit_all_steps(self):
        for name in ("mainline_stage2.cfg", "mainline_stage2_k2plus.cfg"):
            text = (ROOT / "config" / name).read_text()
            section = text.split("\n[pa_tester]\n", 1)[1].split("\n[", 1)[0]
            self.assertIn("\nfit_all_steps: True\n", section)
            self.assertEqual(section.count("\nmax_start_gap:"), 1)


class NoQr(unittest.TestCase):
    def test_does_not_use_qr(self):
        # numpy.linalg.qr ends in KeyError 'info' on the K2's own computer
        src = (ROOT / "klippy" / "extras" / "pa_tester.py").read_text(
            encoding="utf-8")
        self.assertNotIn("linalg.qr(", src)


if __name__ == "__main__":
    unittest.main()
