"""pa_tester without scipy (20 Dec 2026): the bounded search must find the
same pressure advance as the original coordinate descent, with far fewer
cost evaluations, and the calculation must leave Klipper's CPU core."""
import math
import os
import pathlib
import random
import sys
import unittest

ROOT = pathlib.Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "klippy"))
sys.path.insert(0, str(ROOT / "klippy" / "extras"))

try:
    import numpy
except ImportError:
    numpy = None

if numpy is not None:
    import pa_tester


def window(np, rng, tau, noise, drift, n=160, length=0.5, step=1.0):
    """One smoothed force window as _prepare_window_data builds it."""
    t = np.linspace(0., length, n)
    data = (2.0 - step * np.exp(-t / tau) + drift * t
            + rng.normal(0., noise, n))
    p = pa_tester.StepResponseTest.WEIGHT_POWER
    gamma = pa_tester.StepResponseTest.WEIGHT_ALPHA ** (1. / p) - 1.
    sqrt_w = (gamma / (1. + gamma * t / t[-1])) ** (-0.5 * p)
    return (t, data, sqrt_w, float(np.max(data) - np.min(data)))


@unittest.skipIf(numpy is None, "numpy not installed")
class SearchMatchesDescentTest(unittest.TestCase):
    def fit(self, how, wds, cands, fit_drift=True):
        st = pa_tester.StepResponseTest(None, numpy)
        st.FALLBACK_SEARCH = how
        cost = st._make_cost(wds, fit_drift=fit_drift)
        return st._run_fit(cost, sum(len(w[0]) for w in wds), cands), cost

    def test_same_tau_phase1_and_phase2(self):
        rng = numpy.random.default_rng(1220)
        st = pa_tester.StepResponseTest(None, numpy)
        worst = 0.
        for case in range(24):
            tau = rng.uniform(0.02, 0.12)
            noise = rng.choice([0.0, 0.005, 0.02, 0.05])
            drift = rng.choice([0.0, 0.05, -0.1])
            phase2 = case % 2 == 1
            wds = [window(numpy, rng, tau, noise, drift)
                   for _ in range(4 if phase2 else 1)]
            cands = st._build_c_candidates(
                1. / (tau if phase2 else wds[0][0][-1]), full=phase2)
            old, cost = self.fit('descent', wds, cands, not phase2)
            new, _ = self.fit('bounded', wds, cands, not phase2)
            # never a worse fit than the old search
            self.assertLessEqual(cost(1. / new.tau),
                                 cost(1. / old.tau) * (1 + 1e-9) + 1e-15,
                                 (case, old.tau, new.tau))
            rel = abs(new.tau - old.tau) / old.tau
            worst = max(worst, rel)
            # pressure advance is printed to 3 decimals: far inside that
            self.assertLess(rel, 1e-3, (case, tau, old.tau, new.tau))
            self.assertLess(new.n_evals * 10, old.n_evals,
                            (new.n_evals, old.n_evals))
        self.assertLess(worst, 1e-3)

    def test_recovers_the_true_tau(self):
        rng = numpy.random.default_rng(7)
        for tau in (0.03, 0.064, 0.1):
            wds = [window(numpy, rng, tau, 0.0, 0.0)]
            st = pa_tester.StepResponseTest(None, numpy)
            new, _ = self.fit('bounded', wds,
                              st._build_c_candidates(1. / wds[0][0][-1]))
            self.assertAlmostEqual(new.tau, tau, delta=tau * 1e-3)


@unittest.skipIf(numpy is None, "numpy not installed")
class BoundedSearchTest(unittest.TestCase):
    def test_minimum_inside_and_at_the_edges(self):
        for m in (0.15, 3.0, 15.6, 400., 990.):
            x, f, n = pa_tester.bounded_search(
                lambda c: (math.log(c) - math.log(m)) ** 2, 0.1, 1000.)
            self.assertAlmostEqual(x, m, delta=m * 1e-5)
            self.assertLess(n, 120)

    def test_stays_inside_the_bounds(self):
        seen = []
        def f(c):
            seen.append(c)
            return 1e12 if c <= 0.1 or c >= 1000. else -c
        x, _, _ = pa_tester.bounded_search(f, 0.1, 1000.)
        self.assertTrue(all(0.1 < c < 1000. for c in seen))
        self.assertGreater(x, 990.)


@unittest.skipIf(numpy is None, "numpy not installed")
class OffKlipperCoreTest(unittest.TestCase):
    @unittest.skipUnless(hasattr(os, "sched_setaffinity"), "Linux only")
    def test_moves_to_the_other_cores(self):
        pid = os.fork()
        if pid == 0:
            code = 1
            try:
                os.sched_setaffinity(0, {0})
                pa_tester._calc_off_klipper_core()
                n = os.cpu_count() or 1
                want = set(range(1, n)) if n > 1 else {0}
                code = 0 if os.sched_getaffinity(0) == want else 2
            finally:
                os._exit(code)
        _, status = os.waitpid(pid, 0)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0)

    def test_harmless_without_affinity(self):
        # macOS has no sched_setaffinity: must just carry on
        pid = os.fork()
        if pid == 0:
            try:
                pa_tester._calc_off_klipper_core()
                os._exit(0)
            except Exception:
                os._exit(3)
        _, status = os.waitpid(pid, 0)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0)


if __name__ == "__main__":
    unittest.main()
