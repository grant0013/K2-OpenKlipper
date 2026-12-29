#!/usr/bin/env python3
"""FlowModel in pa_tester: pressure advance that depends on the flow, from
both directions of one step test."""
import math
import random
import types
import unittest

import test_pa_joint_fit as joint

np = joint.np
AREA = math.pi * .875 ** 2


def simulate(pt, power, store, slow=2., high=10., reps=30, noise=.02, seed=1):
    """A test run on a nozzle whose steady pressure is flow^power."""
    rnd = random.Random(seed)
    ramp, step = .038, .0005
    speeds = [(1.5, high)]
    for i in range(reps):
        speeds.append((.5 + .1 * ((2 * i * .618034) % 1.), slow))
        speeds.append((.5 + .1 * (((2 * i + 1) * .618034) % 1.), high))
    speeds += [(.5, (slow + high) / 2), (.5, slow)]
    moves, t, v = [], 1., 0.
    for dur, flow in speeds:
        speed = flow / AREA
        moves.append(pt.MoveData(t, ramp, v, (speed - v) / ramp))
        moves.append(pt.MoveData(t + ramp, dur, speed, 0.))
        t, v = t + ramp + dur, speed
    full = high ** power
    samples, i, p, clock = [], 0, 1e-6, 1.
    next_burst = burst_end = 1.
    while clock < t:
        while i + 1 < len(moves) and clock >= moves[i+1].print_time:
            i += 1
        m = moves[i]
        flow = AREA * (m.start_v + m.accel * (clock - m.print_time))
        for _ in range(5):
            p = max(p + step / 5 * (flow - p ** (1. / power)) / store, 1e-6)
        if clock >= next_burst:
            burst_end = clock + .0045
            next_burst = burst_end + (
                .007 if rnd.random() < .8 else rnd.uniform(.02, .045))
        if clock < burst_end:
            samples.append((clock, 9e5 + 1e5 * (
                p / full + rnd.gauss(0., noise) + .02 * math.sin(clock * .7))))
        clock += step
    return samples, moves


@unittest.skipIf(np is None, "needs numpy")
class FlowModelTest(unittest.TestCase):
    def setUp(self):
        self.pt = joint.load_pa_tester()

    def run_test(self, samples, moves, model=True, wall=10.):
        pt = self.pt
        test = pt.StepResponseTest(joint.Printer(), np)
        test.fit_all_steps = True
        test.flow_model = pt.FlowModel(np, wall, .6) if model else None
        extruder = types.SimpleNamespace(
            set_extrude_only_accel_limit=lambda accel: accel)
        collector = types.SimpleNamespace(
            extruder=extruder, collect=lambda cb: (samples, moves))
        extruder_test = types.SimpleNamespace(
            segment_time=types.SimpleNamespace(get=lambda gcmd: .5),
            gen_test=lambda *a, **k: [], get_accel_limit=lambda *a: 1.)
        gcmd = joint.Gcmd()
        pa = test.run(gcmd, extruder_test, collector,
                      {'filament_diameter': 1.75, 'smooth_time': .038},
                      pt.TriangularWindowFilter(np, .01), 0)
        return pa, test, gcmd

    def test_finds_it_for_the_wall_flow(self):
        for power, store, seed in ((.6, .24, 1), (.75, .16, 2), (1., .07, 3)):
            pa, test, gcmd = self.run_test(
                *simulate(self.pt, power, store, seed=seed))
            want = store * (10. ** power - .6 ** power) / 9.4
            got = test.last_flow_model
            self.assertAlmostEqual(got['pressure_advance'], want,
                                   delta=.08 * want, msg=power)
            self.assertIn("by flow", "".join(gcmd.said))
            self.assertIs(test.get_status(0.)['last_flow_model'], got)

    def test_same_answer_whatever_flow_was_tested(self):
        # The plain mean moves with the test's high flow, this must not
        res, mean = [], []
        for high, seed in ((10., 4), (16., 5)):
            pa, test, _ = self.run_test(
                *simulate(self.pt, .6, .24, high=high, seed=seed))
            mean.append(pa)
            res.append(test.last_flow_model['pressure_advance'])
        self.assertLess(mean[1], .92 * mean[0])
        self.assertAlmostEqual(res[0], res[1], delta=.08 * res[0])

    def test_faster_walls_need_less(self):
        _, test, _ = self.run_test(*simulate(self.pt, .6, .24))
        r, model = test.last_flow_model, test.flow_model
        pas = [model.pa(r['power'], r['store'], q) for q in (4, 8, 12, 16)]
        self.assertEqual(pas, sorted(pas, reverse=True))

    def test_does_not_change_the_measured_value(self):
        data = simulate(self.pt, .6, .24)
        self.assertEqual(self.run_test(*data)[0],
                         self.run_test(*data, model=False)[0])

    def test_a_failure_keeps_the_measured_value(self):
        self.pt.FlowModel.fit = lambda self, groups: 1 / 0
        pa, test, gcmd = self.run_test(*simulate(self.pt, .6, .24))
        self.assertGreater(pa, 0.)
        self.assertIsNone(test.last_flow_model)
        self.assertNotIn('last_flow_model', test.get_status(0.))
        self.assertIn("no clear result", "".join(gcmd.said))

    def test_noise_gives_no_result_rather_than_a_wrong_one(self):
        for seed in range(6):
            try:
                _, test, _ = self.run_test(*simulate(
                    self.pt, .6, .24, reps=10, noise=.6, seed=seed))
            except joint.CommandError:
                continue
            r = test.last_flow_model
            want = .24 * (10. ** .6 - .6 ** .6) / 9.4
            if r is not None:
                self.assertLess(abs(r['pressure_advance'] - want), .4 * want)


if __name__ == "__main__":
    unittest.main()
