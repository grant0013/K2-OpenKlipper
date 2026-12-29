# The Hi's own screen (harkscreen_hi.py) with Klipper on an external host:
# what each page offers in each state. Needs Pillow.
import os
import pathlib
import sys
import unittest
from unittest import mock

sys.argv = sys.argv[:1]
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'harkscreen'))
try:
    import harkscreen_hi as hi
except ImportError as e:
    raise unittest.SkipTest(str(e))

HOST, LOCAL = "http://10.1.2.3:7126", "http://127.0.0.1:7125"


def state(**kw):
    st = {"print_stats": {"state": "standby"},
          "toolhead": {"homed_axes": "xyz", "position": [1, 2, 3, 0]},
          "extruder": {"temperature": 25, "target": 0},
          "heater_bed": {"temperature": 25, "target": 0},
          "webhooks": {"state": "ready"}, "k2_cfs": {"fitted": False},
          "gcode_macro _HI_RUNOUT": {"hand_load": 0},
          "filament_switch_sensor filament_sensor": {
              "filament_detected": True},
          "hark_cfs_slots": {"slots": {"E": {
              "name": "eSUN PETG", "type": "PETG", "nozzle_temp": 240,
              "bed_temp": 65}}}}
    st.update(kw)
    return st


PRINTING = {"state": "printing", "filename": "a_part.gcode"}
PAUSED = {"state": "paused", "filename": "a_part.gcode"}


class HiScreenTest(unittest.TestCase):
    def setUp(self):
        self.real = hi.hs.FB
        hi.hs.FB = os.devnull
        cfg = hi.hs.Config("/nonexistent/harkscreen.cfg")
        cfg.cp.set("screen", "moonraker", HOST)
        self.s = hi.Screen(cfg)
        self.s.thumbs.get = lambda *a: None
        self.s.thumbs.metadata = lambda *a: {}
        self.s.eta.remaining_min = lambda *a: 42
        self.texts = []
        text = self.s.text

        def spy(d, xy, s, *a, **k):
            self.texts.append(s)
            return text(d, xy, s, *a, **k)
        self.s.text = spy

    def tearDown(self):
        hi.hs.FB = self.real

    def page(self, page, st, sub=None, err=None):
        self.s.page, self.s.sub, self.s.confirm = page, sub, None
        del self.texts[:]
        img = self.s.frame(st, err)
        self.assertEqual(img.size, (320, 240))
        return [a for _, a in self.s.buttons if a[0] != "page"]

    def test_home_asks_only_when_it_comes_down_to_the_bed(self):
        home = ("gcode", "G28", "Homed")
        low = state(toolhead={"homed_axes": "", "position": [0, 0, 0, 0]})
        for page, sub in (("status", None), ("control", None),
                          ("control", "move")):
            self.assertIn(home, self.page(page, state(), sub))
            acts = self.page(page, low, sub)
            self.assertNotIn(home, acts)
            self.assertTrue([a for a in acts if a[0] == "confirm"
                             and a[2] == home])

    def test_back_to_stock_runs_the_installed_script_and_shows_a_refusal(self):
        import types
        for code, out, kind in ((0, "", "warn"),
                                (1, "STOPPED: the printer is printing.\n",
                                 "error")):
            said = []
            self.s.say = lambda *a: said.append(a)
            done = types.SimpleNamespace(returncode=code, stdout=out)
            with mock.patch.object(hi.subprocess, "run",
                                   return_value=done) as run, \
                    mock.patch.object(hi.threading, "Thread",
                                      lambda target, daemon:
                                      types.SimpleNamespace(start=target)):
                self.s.back_to_stock()
            script = pathlib.Path(run.call_args[0][0][1])
            self.assertEqual(script, pathlib.Path(__file__).resolve().parents[1]
                             / "hi" / "back-to-stock.sh")
            self.assertTrue(script.is_file())
            self.assertEqual(said[0][1], kind)
            self.assertIn(out.strip(), said[0][0])

    def test_nothing_harmful_is_live_while_printing(self):
        st = state(print_stats=PRINTING)
        for page, sub in (("control", None), ("control", "move"),
                          ("control", "bed"), ("machine", None),
                          ("machine", "options"), ("machine", "printer"),
                          ("filament", None), ("filament", "measure:E"),
                          ("filament", "calib:E")):
            for a in self.page(page, st, sub):
                code = str(a)
                for bad in ("G28", "M104", "TURN_OFF", "MOTOR_INIT", "M84",
                            "firmware_restart", "stock", "LOAD_FILAMENT",
                            "PA_CAL_STATIC", "FLOW_CAL_STATIC", "CALIBRATE_",
                            "BED_MESH", "Z_TILT", "HI_PURGE"):
                    self.assertNotIn(bad, code)

    def test_back_to_stock_only_with_klipper_on_the_hi(self):
        self.assertIn("G28 Z FORCE=1", str(self.page("control", state(),
                                                     "bed")))
        acts = self.page("machine", state(), "printer")
        self.assertNotIn("stock", str(acts))
        self.assertIn("10.1.2.3", self.texts)
        self.s.cfg.cp.set("screen", "moonraker", LOCAL)
        acts = self.page("machine", state(), "printer")
        self.assertIn("stock", str(acts))

    def test_runout_steps(self):
        sensor = "filament_switch_sensor filament_sensor"
        ran = {"gcode_macro _HI_RUNOUT": {"hand_load": 1}}
        self.page("status", state(print_stats=PAUSED,
                                  **{sensor: {"filament_detected": False}},
                                  **ran))
        self.assertIn("Filament ran out", self.texts)
        self.page("status", state(print_stats=PAUSED, **ran))
        self.assertIn("New filament is in", self.texts)
        self.s.alert = ("New filament loaded and purged, the print is still "
                        "paused. If fresh plastic came out ...")
        self.page("status", state(print_stats=PAUSED))
        self.assertIn("Did fresh plastic come out at the chute?",
                      " ".join(self.texts))
        self.s.alert = None
        self.page("status", state(print_stats=PAUSED))
        self.assertFalse([t for t in self.texts if "astic" in t])

    def test_alert_texts_match_the_config(self):
        with open(os.path.join(HERE, '..', 'config',
                               'mainline_stage2_hi.cfg')) as f:
            cfg = f.read()
        self.assertIn('MSG="New filament loaded and purged', cfg)
        self.assertIn("variable_hand_load:", cfg)

    def test_load_temperature(self):
        load = lambda st: [a[2][1] for a in self.page("filament", st)
                           if a[0] == "confirm"
                           and a[2][1].startswith("LOAD")]
        self.assertEqual(load(state()), ["LOAD_FILAMENT TEMP=240"])
        self.assertEqual(load(state(
            print_stats=PAUSED, extruder={"temperature": 250, "target": 250})),
            ["LOAD_FILAMENT TEMP=250"])
        self.assertEqual(load(state(print_stats=PAUSED)), ["LOAD_FILAMENT"])

    def test_every_page_draws(self):
        for st in (state(), state(print_stats=PRINTING),
                   state(print_stats=PAUSED), {}):
            for page, sub in (("status", None), ("status", "zadjust"),
                              ("files", None), ("files", "a.gcode"),
                              ("filament", None), ("control", None),
                              ("control", "move"), ("machine", None),
                              ("machine", "cal")):
                self.page(page, st, sub)
        self.page("status", {}, err=hi.LOST)
        self.assertIn("Klipper runs on the PC at 10.1.2.3", self.texts)
        self.assertEqual(self.s.buttons and [
            a for _, a in self.s.buttons if a[0] != "page"], [])

    def test_host_address(self):
        self.assertEqual(hi.external_host(HOST), "10.1.2.3")
        self.assertIsNone(hi.external_host(LOCAL))


if __name__ == '__main__':
    unittest.main()
