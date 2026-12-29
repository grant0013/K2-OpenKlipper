"""pa_tester remote_compute_url (20 Dec 2026): the compute server gives the
same fits as the printer, and every failure falls back to the printer's own
sum with a note in the report."""
import os
import pathlib
import shutil
import sys
import tempfile
import threading
import unittest

ROOT = pathlib.Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "klippy"))
sys.path.insert(0, str(ROOT / "klippy" / "extras"))
sys.path.insert(0, str(ROOT / "tools" / "compute-server"))
sys.path.insert(0, str(ROOT / "tests"))

try:
    import numpy
    import scipy  # noqa: F401  (the server needs it)
except ImportError:
    numpy = None

if numpy is not None:
    import pa_tester
    import server as compute_server
    from test_pa_fast_search import window

TOKEN = "test-key-0123456789abcdef"


@unittest.skipIf(numpy is None, "numpy/scipy not installed")
class RemoteComputeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        shutil.copy(ROOT / "klippy" / "extras" / "pa_tester.py",
                    os.path.join(cls.dir,
                                 "pa_tester-%s.py" % pa_tester.CODE_HASH))
        shutil.copy(ROOT / "klippy" / "mathutil.py", cls.dir)
        cls.srv = compute_server.make_server("127.0.0.1", 0, cls.dir, TOKEN)
        cls.url = "http://127.0.0.1:%d" % cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        shutil.rmtree(cls.dir)

    def groups(self):
        rng = numpy.random.default_rng(20)
        out = {}
        idx = 0
        for v, tau in ((0.83, 0.07), (4.16, 0.06)):
            ws = []
            for _ in range(4):
                t, d, _, _ = window(numpy, rng, tau, 0.01, 0.02)
                ws.append(pa_tester.WindowData(
                    velocity=v, times=t + idx, data=d, accel=1000.,
                    idx=idx))
                idx += 1
            out[pa_tester.velocity_key(v)] = ws
        return out

    def run_both(self, url=None, token=TOKEN, timeout=10.):
        st = pa_tester.StepResponseTest(None, numpy)
        st.MAX_FIT_MSE_PHASE1 = 0.01
        st.remote_url, st.remote_token, st.remote_timeout = url, token, timeout
        filt = pa_tester.TriangularWindowFilter(numpy, 0.01)
        g = self.groups()
        f1, l1 = st._phase_remote_or_local(1, (g, 1, filt))
        self.assertTrue(all(f.status == "ok" for _, f in f1), f1)
        taus, _ = st._aggregate_taus(f1)
        drift = st._build_drift_values(8, f1)
        f2, l2 = st._phase_remote_or_local(2, (g, taus, drift, filt))
        return f1, l1, f2, l2

    def test_server_matches_the_printer(self):
        lf1, ll1, lf2, _ = self.run_both(url=None)
        rf1, rl1, rf2, rl2 = self.run_both(url=self.url)
        self.assertIn("Computed on", rl1[-1])
        self.assertIn("Computed on", rl2[-1])
        self.assertEqual(len(lf1), len(rf1))
        for (lv, lf), (rv, rf) in zip(lf1 + lf2, rf1 + rf2):
            self.assertEqual(lv, rv)
            self.assertEqual(lf.status, rf.status)
            if lf.tau is not None:
                self.assertAlmostEqual(lf.tau, rf.tau, delta=lf.tau * 1e-4)
        # phase 2 used the drift values from phase 1 the same way
        self.assertEqual([len(f.solutions or []) for _, f in lf2],
                         [len(f.solutions or []) for _, f in rf2])

    def check_fallback(self, note, **kw):
        lf1, _, lf2, _ = self.run_both(url=None)
        f1, l1, f2, l2 = self.run_both(**kw)
        self.assertIn("computed on the printer", l1[-1])
        self.assertIn(note, l1[-1])
        for (_, a), (_, b) in zip(lf1 + lf2, f1 + f2):
            self.assertEqual(a.tau, b.tau)

    def test_wrong_key_falls_back(self):
        self.check_fallback("403", url=self.url, token="wrong-key-000000000")

    def test_unknown_code_version_falls_back(self):
        old = pa_tester.CODE_HASH
        pa_tester.CODE_HASH = "0000000000000000"
        try:
            self.check_fallback("409", url=self.url)
        finally:
            pa_tester.CODE_HASH = old

    def test_no_server_falls_back(self):
        self.check_fallback("not used", url="http://127.0.0.1:9",
                            timeout=2.)

    def test_health(self):
        import json
        import urllib.request
        h = json.loads(urllib.request.urlopen(self.url + "/health",
                                              timeout=5).read())
        self.assertIn(pa_tester.CODE_HASH, h["pa_tester_versions"])


if __name__ == "__main__":
    unittest.main()
