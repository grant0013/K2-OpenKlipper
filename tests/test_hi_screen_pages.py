# Every page and every button of the Hi's touchscreen: what each one sends,
# and that the printer knows what it is sent. Needs Pillow.
import os
import re
import sys
import time
import unittest
from unittest import mock

sys.argv = sys.argv[:1]
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, '..', 'harkscreen'))
try:
    import harkscreen_hi as hi
except ImportError as e:
    raise unittest.SkipTest(str(e))
import hi_screen_states as states  # noqa: E402
import test_hi_screen_faults as faults  # noqa: E402

state, job, wait = states.state, states.job, faults.wait
SENSOR = faults.SENSOR
ROOT = os.path.join(HERE, "..")


class PageTest(unittest.TestCase):
    """Taps are played by hand; what would be sent is kept in self.sent."""
    def setUp(self):
        self.fb = hi.hs.FB
        self.s = states.make(hi)
        self.sent, self.done = [], []
        self.s.run = self.run_script
        self.s.wifi.scan = lambda: self.sent.append("wifi scan")
        self.s.wifi.connect = lambda *a: self.sent.append(("join",) + a[:2])
        for name in ("post", "start", "delete", "jog", "z_step", "z_save",
                     "back_to_stock", "start_pref"):
            setattr(self.s, name, lambda *a, n=name: self.sent.append(
                (n,) + a))
        patch = mock.patch.object(hi.hs, "set_brightness")
        patch.start()
        self.addCleanup(patch.stop)

    def tearDown(self):
        hi.hs.FB = self.fb

    def run_script(self, script, done=None, timeout=0, job=None):
        self.sent.append(script)
        self.done.append(done)

    def open(self, page, sub=None, st=None, err=None):
        self.s.page, self.s.sub = page, sub
        return self.again(state() if st is None else st, err)

    def again(self, st=None, err=None):
        self.last = state() if st is None else st
        self.s.frame(self.last, err)
        return [a for _, a in self.s.buttons]

    def press(self, *words, st=None):
        """Tap the one button whose action has all these words, and Yes when
        it asks."""
        self.again(st if st is not None else self.last)
        found = [a for _, a in self.s.buttons
                 if all(w in str(a) for w in words)]
        self.assertEqual(len(set(map(str, found))), 1, (words, found))
        self.s.act(found[0])
        if self.s.confirm:
            self.s.act(("confirm_yes",))

    # --- a new spool ---
    def test_a_new_spool_from_type_to_saved(self):
        self.open("filament")
        self.press("types:E:0")
        self.press("brands:E:PETG:")
        self.press("prof:E:PETG:Creality")
        self.press("draft", "'f4'")
        self.assertEqual(self.sent, [])
        # nothing to save before a colour is picked
        self.assertFalse([a for a in self.again() if a[0] == "spool_save"])
        self.press("pick", "1E88E5")
        self.assertEqual(self.sent, [])
        self.press("spool_save")
        self.assertEqual(self.sent, ["CFS_SLOT_SET SLOT=E FILAMENT=f4 "
                                     "COLOR=1E88E5"])
        self.assertEqual(self.done, ["Saved: Creality Hyper PETG, blue"])
        self.assertEqual((self.s.page, self.s.sub), ("filament", None))
        self.assertIsNone(self.s.draft)
        # and it leads the list next time
        self.assertEqual(self.s.recent_spools()[0][0]["id"], "f4")
        self.assertEqual(self.s.recent_spools()[0][1], "1E88E5")

    def test_a_spool_used_before_brings_its_colour(self):
        self.open("filament", "recent:E:0")
        self.press("draft", "f13", "FFFFFF")
        self.press("spool_save")
        self.assertEqual(self.sent, ["CFS_SLOT_SET SLOT=E FILAMENT=f13 "
                                     "COLOR=FFFFFF"])

    def test_leaving_halfway_changes_nothing(self):
        self.open("filament", "prof:E:PETG:Creality:0")
        self.press("draft", "'f1'")
        self.press("pick", "E53935")
        self.s.act(("page", "status"))
        self.open("filament", "set:E:0")
        self.press("('colour', 'E')")
        # another colour now is only another colour
        self.press("pick", "FFFFFF")
        self.press("spool_save")
        self.assertEqual(self.sent, ["CFS_SLOT_SET SLOT=E COLOR=FFFFFF"])

    def test_back_from_the_colours_is_one_step(self):
        self.open("filament", "prof:E:PETG:Creality:1")
        self.s.act(("draft", "E", "f1", ""))
        self.again()
        self.s.act(self.s.buttons[5][1])           # after the five pages
        self.assertEqual(self.s.sub, "prof:E:PETG:Creality:1")

    def test_every_profile_can_be_reached(self):
        found, todo, been = set(), [("types:E:0")], set()
        while todo:
            sub = todo.pop()
            if sub in been:
                continue
            been.add(sub)
            for a in self.open("filament", sub):
                if a[0] == "sub" and a[1].split(":")[0] in (
                        "types", "brands", "prof"):
                    todo.append(a[1])
                elif a[0] == "draft":
                    found.add(a[2])
        self.assertEqual(found, {f["id"] for f in states.LIBRARY})

    def test_the_spool_is_not_changed_under_a_running_print(self):
        for sub in (None, "set:E:0", "set:E:1", "measure:E"):
            acts = self.open("filament", sub, job())
            self.assertFalse([a for a in acts if a[0] in ("edit", "colour",
                                                          "quick")
                              or a[0] == "sub" and "types" in a[1]
                              or "CFS_SLOT" in str(a)], sub)
        # a pause is when a new spool goes on
        self.assertIn(("sub", "types:E:0"), self.open(
            "filament", None, job("paused")))

    def test_without_a_spool_load_asks_for_one(self):
        st = state(hark_cfs_slots={"slots": {"E": {"loaded": False}}})
        acts = self.open("filament", None, st)
        self.assertNotIn("'LOAD_FILAMENT", str(acts))
        self.assertIn(("sub", "types:E:0"), acts)

    # --- its settings ---
    def set_value(self, sub, key, taps, step=None):
        self.open("filament", sub)
        spec = self.s.slot_spec("E", key, states.SPOOL, state())
        self.press("'id': 'E%s'" % key)
        self.assertEqual(self.s.edit["title"], spec["title"])
        if step:
            self.s.act(("edit_step", step))
        for t in taps:
            self.s.act(("edit_by", t))
        self.s.act(("edit_save",))
        self.assertIsNone(self.s.edit)
        return self.sent[-1] if self.sent else None

    def test_every_setting_of_a_spool(self):
        for sub, key, taps, step, want in (
                ("set:E:0", "nozzle_first", [1], 5, "NOZZLE_FIRST=260"),
                ("set:E:0", "nozzle_temp", [1, 1], 5, "NOZZLE=260"),
                ("set:E:0", "bed_temp", [-1], 10, "BED=60"),
                ("set:E:0", "pressure_advance", [1], .001, "PA=0.0753"),
                ("set:E:0", "flow_ratio", [-1], .01, "FLOW=0.96"),
                ("set:E:0", "max_flow", [1], 5, "MAX_FLOW=15"),
                ("set:E:1", "fan_min", [1], None, "FAN_MIN=20"),
                ("set:E:1", "fan_max", [1], 10, "FAN_MAX=90"),
                ("set:E:1", "retract_length", [1], .1, "RETRACT=0.6"),
                ("set:E:1", "retract_speed", [-1], 5, "RETRACT_SPEED=35")):
            self.assertEqual(self.set_value(sub, key, taps, step),
                             "CFS_SLOT_SET SLOT=E " + want)
        self.assertEqual(len(self.sent), 10)
        self.assertTrue(all(self.done))
        self.assertIn("measures PA again", self.done[1])

    def test_values_stop_at_their_ends(self):
        self.assertEqual(self.set_value("set:E:0", "nozzle_temp", [1] * 20,
                                        10), "CFS_SLOT_SET SLOT=E NOZZLE=300")
        self.assertEqual(self.set_value("set:E:0", "nozzle_temp", [-1] * 20,
                                        10), "CFS_SLOT_SET SLOT=E NOZZLE=170")
        # below the lowest is "as in the file", which 0 says
        self.assertEqual(self.set_value("set:E:1", "retract_length",
                                        [-1] * 9, .1),
                         "CFS_SLOT_SET SLOT=E RETRACT=0")
        self.assertIn("as in the file", self.done[-1])

    def test_nothing_is_sent_before_save_nor_after_cancel(self):
        self.open("filament", "set:E:0")
        self.press("'id': 'Ebed_temp'")
        self.s.act(("edit_by", 1))
        self.assertIn(("edit_save",), self.again())
        self.s.act(("edit_no",))
        self.assertEqual(self.sent, [])
        self.press("'id': 'Ebed_temp'")
        self.assertNotIn(("edit_save",), self.again())   # nothing changed
        self.s.act(("edit_save",))
        self.assertEqual(self.sent, [])

    def test_an_open_value_goes_when_the_print_starts_or_ends(self):
        self.s.settle(job())
        self.open("status", "tune", job())
        self.press("'id': 'speed'")
        self.s.settle(state())
        self.assertIsNone(self.s.edit)
        self.s.act(("edit", self.s.live_spec("fan", state())))
        self.s.settle(state(), time.time() + 61)
        self.assertIsNone(self.s.edit)

    def test_reset_puts_every_value_back_by_name(self):
        self.open("filament", "set:E:1")
        self.press("FILAMENT=f1")
        want = "CFS_SLOT_SET SLOT=E FILAMENT=f1 COLOR=101010"
        self.assertTrue(self.sent[0].startswith(want), self.sent)
        for word in ("NOZZLE=240", "BED=70", "PA=0.04", "FLOW=0", "FAN_MAX=0",
                     "RETRACT=0", "RETRACT_SPEED=0", "MAX_FLOW=0",
                     "NOZZLE_FIRST=0", "FAN_MIN=0"):
            self.assertIn(word, self.sent[0].split())

    def test_mark_empty(self):
        self.open("filament", "set:E:1")
        self.press("CFS_SLOT_CLEAR")
        self.assertEqual(self.sent, ["CFS_SLOT_CLEAR SLOT=E"])
        self.assertEqual((self.s.page, self.s.sub), ("filament", None))

    # --- measuring ---
    def test_measure_pa_and_max_flow_from_one_page(self):
        self.open("filament", "measure:E")
        self.press("PA_CAL_STATIC")
        self.press("FLOW_CAL_STATIC")
        self.assertEqual(self.sent, ["PA_CAL_STATIC SLOT=E SAVE=1",
                                     "FLOW_CAL_STATIC SLOT=E"])
        self.s.flow_of = [814.9, "E", "f1", "101010"]
        self.press("MAX_FLOW=15.0")
        self.assertEqual(self.sent[-1], "CFS_SLOT_SET SLOT=E MAX_FLOW=15.0")

    def test_a_flow_result_of_another_spool_is_not_offered(self):
        for mine in ([None] * 4, [814.9, "E", "f2", "101010"],
                     [814.9, "E", "f1", "FFFFFF"], [1., "E", "f1", "101010"]):
            self.s.flow_of = mine
            self.assertNotIn("MAX_FLOW=", str(self.open("filament",
                                                        "measure:E")))

    def test_not_measured_without_filament_nor_with_a_flexible_one(self):
        for st in (state(**{SENSOR: {"filament_detected": False}}),
                   state(hark_cfs_slots={"slots": {"E": dict(
                       states.SPOOL, type="TPU")}})):
            self.assertNotIn("CAL_STATIC", str(self.open(
                "filament", "measure:E", st)))

    def test_print_tests(self):
        self.open("filament", "calib:E")
        self.press("CALIBRATE_FLOW")
        self.press("CALIBRATE_RETRACTION")
        self.assertEqual(self.sent, ["CALIBRATE_FLOW SLOT=E",
                                     "CALIBRATE_RETRACTION SLOT=E"])

    def test_the_best_pad_is_saved(self):
        st = state(hark_calib={"pending": {"kind": "flow", "slot": "E",
                                           "values": [.96, .98]}})
        self.open("status", None, st)
        self.press("VALUE=0.98")
        self.press("CALIB_SKIP")
        self.assertEqual(self.sent, ["CALIB_SET KIND=flow SLOT=E VALUE=0.98",
                                     "CALIB_SKIP"])

    def test_what_a_measurement_came_to(self):
        def said(what, **kw):
            st = state(**kw)
            return self.s.result(mock.Mock(query=lambda: st), what)[:2]
        last = "gcode_macro _PA_STATIC_SAVE"
        self.assertEqual(said("pa"), ("Measured and saved: PA 0.0743", "ok"))
        self.assertEqual(said("pa", **{last: {"last": {
            "slot": "E", "saved": 0, "reason": "implausible"}}}),
            ("PA not saved: looks wrong", "warn"))
        self.assertEqual(said("flow"), (
            "Measured: max flow 15.0 mm\u00b3/s", "ok"))
        self.assertIn("No limit", said("flow", hark_flow_cal={"last": {
            "cap": None, "at_least": 22.}})[0])
        self.assertEqual(said("flow", hark_flow_cal={"last": {}})[1], "warn")
        self.assertEqual(said("load")[0], "Black CR-PETG is loaded")

    def test_whose_max_flow_test_it_was(self):
        data = hi.Data(self.s)
        data.follow_flow(state())              # there before: whose?
        data.follow_flow(state())
        self.assertEqual(self.s.flow_of, [None] * 4)
        new = state(hark_flow_cal={"last": {"cap": 12., "stamp": 900.}})
        data.follow_flow(new)
        self.assertEqual(self.s.flow_of, [900., "E", "f1", "101010"])
        self.assertEqual(self.s.flow_result(new, "E")["cap"], 12.)

    # --- while printing ---
    def test_every_value_of_tune(self):
        for key, taps, step, want in (
                ("speed", [1], 10, "M220 S110"),
                ("flow", [-1], 2, "M221 S95"),
                ("nozzle", [-1], 5, "M104 S245"),
                ("bed", [1], 5, "M140 S75"),
                ("fan", [1], 10, "M106.1 S127"),
                ("pa", [1], .001, "SET_PRESSURE_ADVANCE ADVANCE=0.0753")):
            self.open("status", "tune", job())
            self.press("'id': '%s'" % key)
            self.s.act(("edit_step", step))
            for t in taps:
                self.s.act(("edit_by", t))
            self.s.act(("edit_save",))
            self.assertEqual(self.sent[-1], want)
        self.press("PIN=LED")
        self.assertEqual(self.sent[-1], "SET_PIN PIN=LED VALUE=0")

    def test_the_nozzle_cannot_be_set_too_cold_to_print(self):
        self.s.act(("edit", self.s.live_spec("nozzle", job())))
        self.s.act(("edit_step", 10))
        for _ in range(40):
            self.s.act(("edit_by", -1))
        self.assertEqual(self.s.edit["value"], 170)

    def test_a_paused_nozzle_is_left_to_resume(self):
        acts = str(self.open("status", "tune", job("paused", hot=140.)))
        self.assertNotIn("'id': 'nozzle'", acts)
        self.assertIn("'id': 'speed'", acts)

    def test_skip_a_part(self):
        self.s.objects = states.PARTS
        self.open("status", "skip", job())
        self.assertNotIn("EXCLUDE_OBJECT", str(self.again(job())))
        # the one that is skipped already cannot be picked
        self.assertNotIn(("part", "Bracket_left_id_1_copy_0"),
                         self.again(job()))
        self.s.act(("part", "Bracket_left_id_4_copy_0"))
        self.press("EXCLUDE_OBJECT")
        self.assertEqual(self.sent, [
            "EXCLUDE_OBJECT NAME=Bracket_left_id_4_copy_0"])

    def test_no_skipping_the_only_part(self):
        self.s.objects = {"objects": states.PARTS["objects"][:1]}
        self.s.part = "Bracket_left_id_0_copy_0"
        self.assertNotIn("EXCLUDE", str(self.open("status", "skip", job())))

    def test_resume_waits_for_filament_but_not_for_a_switch_that_is_off(self):
        resume = ("gcode", "RESUME", None)
        run = {"gcode_macro _HI_RUNOUT": {"hand_load": 1}}
        for sw, there in (({"filament_detected": False}, False),
                          ({"filament_detected": False, "enabled": True},
                           False),
                          ({"filament_detected": False, "enabled": False},
                           True), ({"filament_detected": True}, True)):
            self.assertEqual(resume in self.open("status", None, job(
                "paused", **{SENSOR: sw}, **run)), there, sw)

    # --- control and bed ---
    def test_control(self):
        self.open("control")
        for words, want in (
                (("'G28'",), "G28"), (("NOZZLE_CLEAR",),
                                      "NOZZLE_CLEAR MATERIAL=PETG\nG28 Z"),
                (("HI_PURGE",), "_CFS_SAFE_Z\nG90\nG1 X-18.5 Y130 F12000\n"
                 "M109 S250\nHI_PURGE LENGTH=30 COOL=1"),
                (("M84",), "M84"), (("TURN_OFF",), "TURN_OFF_HEATERS")):
            self.press(*words)
            self.assertEqual(self.sent[-1], want)

    def test_purging_homes_first_and_needs_filament(self):
        act, ok = self.s.purge_action(state(toolhead=states.COLD))
        self.assertTrue(ok and act[2][1].startswith("G28 X Y\nG90\n"))
        self.assertFalse(self.s.purge_action(state(**{
            SENSOR: {"filament_detected": False}}))[1])
        self.assertFalse(self.s.purge_action(state(hark_cfs_slots={}))[1])

    def test_bed(self):
        for homed, first in ((state(), ""), (state(toolhead=states.COLD),
                                             "G28\n")):
            self.open("control", "bed", homed)
            for word, want in (
                    ("BED_MESH", "BED_MESH_CALIBRATE PROBE_SPEED=3"),
                    ("Z_TILT", "Z_TILT_ADJUST PROBE_SPEED=3\n"
                     "G28 Z FORCE=1"),
                    ("Z measured", "G28 Z FORCE=1")):
                # each asks whether the bed is clear
                self.assertTrue([a for a in self.again(homed) if word in
                                 str(a) and a[0] == "confirm"])
                self.press(word)
                self.assertEqual(self.sent[-1], first + want)
        self.press("'id': 'z'")
        self.s.act(("edit_by", -1))
        self.s.act(("edit_save",))
        self.assertEqual(self.sent[-1][:3], ("start_pref", "z_offset", -.04))

    def test_heat_and_fan(self):
        self.open("control", "heat")
        self.press("'id': 'nozzle'")
        self.s.act(("edit_by", 1))            # from off to the spool's own
        self.s.act(("edit_save",))
        self.assertEqual(self.sent[-1], "M104 S250")
        self.press("'id': 'bed'")
        self.s.act(("edit_by", 1))
        self.s.act(("edit_save",))
        self.assertEqual(self.sent[-1], "M140 S70")
        self.open("control", "fan")
        self.press("M106.1 S191")
        self.press("PIN=LED")
        self.assertEqual(self.sent[-2:], ["M106.1 S191",
                                          "SET_PIN PIN=LED VALUE=0"])

    # --- files ---
    def test_a_file_is_deleted_after_asking_and_never_the_running_one(self):
        acts = self.open("files", states.LONG)
        self.assertNotIn(("delete", states.LONG), acts)
        self.press("'delete'")
        self.assertEqual(self.sent, [("delete", states.LONG)])
        self.assertNotIn("'delete'", str(self.open("files", states.LONG,
                                                   job())))

    def test_the_wrong_filament_is_pointed_out(self):
        for kind, wrong in (("PLA", True), ("PETG", False),
                            ("PETG-CF", False), ("", False)):
            st = state(hark_cfs_slots={"slots": {"E": dict(
                states.SPOOL, type=kind)}})
            acts = self.open("files", states.LONG, st)
            self.assertEqual(("goto", "filament", "types:E:0") in acts, wrong,
                             kind)
            ask = [a[1] for a in acts if a[0] == "confirm"
                   and a[2][0] == "start"][0]
            self.assertEqual("spool is" in ask, wrong)

    # --- setup ---
    def test_print_options(self):
        self.open("machine", "options")
        for word in ("PA_CAL_AUTO", "FLOW_CAL_AUTO", "FILAMENT_OVERRIDE"):
            self.press(word)
            self.assertEqual(self.sent[-1], word + " ENABLE=0")
        self.press("tilt")
        self.assertEqual(self.sent[-1][:3], ("start_pref", "z_tilt", 0))

    def test_screen_settings(self):
        self.open("machine", "screen")
        self.press("('brightness', 50)")
        self.press("('sleep', 1800)")
        self.assertEqual((self.s.prefs["brightness"],
                          self.s.prefs["sleep_after"]), (50, 1800))

    def test_wifi(self):
        self.open("machine", "wifi")
        self.press("wifi_scan")
        self.press("wifi_join", "BTWi-fi")               # an open network
        self.press("wifi_pick", "BT-FHC7QK")
        self.assertNotIn(("kb", "join"), self.again())
        for ch in "secret":
            self.s.act(("kb", "key", ch))
        self.s.act(("kb", "shift"))
        self.press("'key', 'A'")
        self.press("'key', 'b'")
        self.press("'signs'")
        self.press("'!'")
        self.press("'back'")
        self.press("'join'")
        self.assertIsNone(self.s.kb)
        self.assertEqual(self.sent, ["wifi scan", ("join", "BTWi-fi", ""),
                                     ("join", "BT-FHC7QK", "secretAb")])

    def test_a_long_password_keeps_its_end_in_sight(self):
        self.s.kb = {"ssid": "x", "text": "W" * 63, "shift": False,
                     "signs": False, "show": True}
        self.assertIn(("kb", "join"), self.open("machine", "wifi"))

    # --- all of it ---
    def crawl(self, st, err=None):
        """Press every button of every page that can be reached."""
        todo = [(p, None) for p, _ in hi.TABS]
        been, drawn, boxes = set(), set(), 0
        while todo:
            where = todo.pop()
            if where in been:
                continue
            been.add(where)
            fresh = {"objects": states.PARTS,
                     "flow_of": [814.9, "E", "f1", "101010"]}
            states.prepare(self.s, where[0], where[1], fresh)
            if (where[1] or "").startswith("skip"):
                self.s.part = "Bracket_left_id_4_copy_0"
            self.s.frame(st, err)
            for _, action in list(self.s.buttons):
                states.prepare(self.s, where[0], where[1], fresh)
                self.s.st = st
                self.s.act(action)
                if self.s.edit:
                    if self.s.edit["id"] not in drawn:
                        drawn.add(self.s.edit["id"])
                        self.s.frame(st, err)
                    for by in (1, -1, 1):
                        self.s.act(("edit_by", by))
                    self.s.act(("edit_save",))
                    boxes += 1
                elif self.s.confirm:
                    if self.s.confirm[0] not in drawn:
                        drawn.add(self.s.confirm[0])
                        self.s.frame(st, err)
                    self.s.act(("confirm_yes",))
                todo.append((self.s.page, self.s.sub))
        return been, boxes

    def test_every_button_works_and_the_printer_knows_every_command(self):
        with open(os.path.join(ROOT, "config",
                               "mainline_stage2_hi.cfg")) as f:
            known = set(re.findall(r"^\[gcode_macro (\S+)\]", f.read(), re.M))
        extras = os.path.join(ROOT, "klippy", "extras")
        text = ""
        for folder in (extras, os.path.join(ROOT, "klippy")):
            for name in sorted(os.listdir(folder)):
                if name.endswith(".py"):
                    with open(os.path.join(folder, name)) as f:
                        text += f.read()
        pages = set()
        for st, err in ((state(), None), (state(toolhead=states.COLD), None),
                        (job(), None), (job("paused", hot=140.), None),
                        (state(k2_cfs=states.CFS), None),
                        ({}, hi.LOST), ({}, None)):
            pages |= self.crawl(st, err)[0]
        self.assertGreater(len(pages), 60)
        # every page of the table was one of them
        subs = {(p, "file" if p == "files" and s else (s or "").split(
            ":")[0]) for p, s in pages}
        self.assertFalse(set(hi.Screen.PAGES) - subs)
        words = {line.split()[0] for s in self.sent if isinstance(s, str)
                 and s != "wifi scan" for line in s.split("\n")}
        self.assertGreater(len(words), 25)
        for word in words:
            self.assertTrue(re.fullmatch(r"[GM]\d+(\.1)?", word)
                            or word in known
                            or re.search(r"\b(cmd_)?%s\b" % word, text), word)
        # every one of them tells how it went
        quiet = [s for s, d in zip([x for x in self.sent if isinstance(
            x, str) and x != "wifi scan"], self.done) if not d]
        self.assertLessEqual(set(quiet), {"RESUME", "PAUSE"})

    def test_buttons_are_big_enough_for_a_finger_and_do_not_overlap(self):
        for name, page, sub, st, err, extra in states.PAGES:
            states.prepare(self.s, page, sub, extra)
            self.s.frame(st, err)
            rects = [(r, a) for r, a in self.s.buttons
                     if a[0] not in ("close_notice", "part")]
            for (x0, y0, x1, y1), a in rects:
                if a[0] != "kb":
                    self.assertTrue(x1 - x0 >= 38 and y1 - y0 >= 24,
                                    (name, a))
            if self.s.notice:
                continue
            for i, (p, a) in enumerate(rects):
                for q, b in rects[i + 1:]:
                    self.assertFalse(p[0] < q[2] and q[0] < p[2]
                                     and p[1] < q[3] and q[1] < p[3],
                                     (name, a, b))

    def test_every_picture_of_an_icon(self):
        for name in hi.icons.ICONS:
            m = hi.icons.mask(name, 24)
            self.assertEqual(m.size, (24, 24))
            self.assertTrue(m.getbbox(), name)
        self.assertIs(hi.icons.mask("home", 24), hi.icons.mask("home", 24))


class SendTest(unittest.TestCase):
    """The parts that talk to Moonraker, against a stand-in for it."""
    def setUp(self):
        self.fb = hi.hs.FB
        self.s = states.make(hi)
        self.mr = faults.Moonraker()
        self.s.cfg.cp.set("screen", "moonraker", self.mr.url)

    def tearDown(self):
        wait(lambda: not self.s.sent)
        self.mr.close()
        hi.hs.FB = self.fb

    def test_a_setting_tapped_twice_is_sent_once_and_confirmed(self):
        self.mr.open.clear()
        act = ("quick", "CFS_SLOT_SET SLOT=E BED=75", "Saved: bed 75")
        self.s.act(act)
        self.s.act(act)
        self.assertTrue(wait(lambda: self.mr.scripts))
        time.sleep(.1)
        self.assertEqual(len(self.mr.scripts), 1)
        self.mr.open.set()
        self.assertTrue(wait(lambda: self.s.notice[0] == "Saved: bed 75"))
        self.assertTrue(self.s.lib_stale)     # tuned values are read again

    def test_a_refused_setting_says_why(self):
        self.mr.script_error = "PA must be below 1"
        self.s.act(("quick", "CFS_SLOT_SET SLOT=E G1", "Saved"))
        self.assertTrue(wait(lambda: self.s.notice[1] == "error"))
        self.assertEqual(self.s.notice[0], "PA must be below 1")

    def test_a_setting_that_waits_its_turn_is_not_an_error(self):
        with mock.patch.object(hi.Mr, "run_gcode",
                               side_effect=TimeoutError("timed out")):
            self.s.act(("quick", "M220 S110", "Speed: 110%"))
            self.assertTrue(wait(lambda: "busy" in self.s.notice[0]))
        self.assertEqual(self.s.notice[1], "warn")

    def test_start_options_are_kept_and_sent_again_after_a_restart(self):
        self.s.act(("z_set", -.04))
        self.assertTrue(wait(lambda: "z_offset" in self.s.prefs))
        self.s.act(("tilt", False))
        self.assertTrue(wait(lambda: "z_tilt" in self.s.prefs))
        want = ["SET_GCODE_VARIABLE MACRO=START_PRINT VARIABLE=z_offset "
                "VALUE=-0.040", "SET_GCODE_VARIABLE MACRO=START_PRINT "
                "VARIABLE=z_tilt VALUE=0"]
        self.assertEqual(self.mr.scripts, [want[0].replace("-0.040", "-0.04"),
                                           want[1]])
        del self.mr.scripts[:]
        hi.Data(self.s).reapply(hi.Mr(self.mr.url))
        self.assertEqual(self.mr.scripts, want)

    def test_a_refused_option_is_not_kept(self):
        with mock.patch.object(hi.Mr, "run_gcode",
                               side_effect=RuntimeError("no")):
            self.s.act(("tilt", False))
            self.assertTrue(wait(lambda: self.s.notice))
        self.assertNotIn("z_tilt", self.s.prefs)

    def test_deleting(self):
        self.s.page, self.s.sub = "files", states.LONG
        with mock.patch.object(hi.urllib.request, "urlopen") as send:
            self.s.act(("delete", states.LONG))
            self.assertTrue(wait(lambda: self.s.notice))
        req = send.call_args[0][0]
        self.assertEqual(req.get_method(), "DELETE")
        self.assertTrue(req.full_url.endswith("/gcodes/" + states.LONG))
        self.assertIsNone(self.s.sub)
        self.assertNotIn(states.LONG, [f[0] for f in self.s.files])
        self.assertEqual(self.s.notice[0], "File deleted")

    def test_a_file_that_is_not_deleted_stays_and_says_so(self):
        with mock.patch.object(hi.urllib.request, "urlopen",
                               side_effect=OSError("gone")):
            self.s.act(("delete", states.LONG))
            self.assertTrue(wait(lambda: self.s.notice))
        self.assertIn("Not deleted", self.s.notice[0])
        self.assertIn(states.LONG, [f[0] for f in self.s.files])

    def test_the_long_filament_list_is_not_in_the_steady_poll(self):
        self.assertEqual(hi.OBJECTS["hark_cfs_slots"], ["slots"])
        self.assertNotIn("exclude_object", hi.OBJECTS)
        data, asked = hi.Data(self.s), []
        data.read_library = lambda mr: asked.append("library")
        data.read_parts = lambda mr: asked.append("parts")
        data.read_messages = lambda mr, busy: asked.append("messages")
        data.look(None, state())
        self.assertEqual(asked, [])
        self.s.page, self.s.sub = "filament", "types:E:0"
        data.look(None, state())
        data.look(None, state())
        self.assertEqual(asked, ["library"])
        self.s.page, self.s.sub = "status", "skip"
        data.look(None, job())
        self.assertEqual(asked, ["library", "parts"])
        # nor fetched in the middle of a print after a start of the screen
        self.s.sub, self.s.library, data.lib_try = None, [], 0.
        data.look(None, job())
        self.assertEqual(asked, ["library", "parts"])
        data.look(None, state())
        self.assertEqual(asked[2:], ["library"])

    def test_the_printers_own_words_while_it_works(self):
        now = time.time()
        self.mr.console = [
            {"type": "response", "time": now - 90, "message": "old"},
            {"type": "command", "time": now, "message": "LOAD_FILAMENT"},
            {"type": "response", "time": now, "message": "// Cutting\n// it"},
            {"type": "response", "time": now, "message": "B:20 /0 T0:20"}]
        data = hi.Data(self.s)
        self.s.job, self.s.job_at = ("Loading filament", "x"), now - 5
        data.read_messages(hi.Mr(self.mr.url), True)
        self.assertEqual(self.s.busy_line, "Cutting it")
        self.s.job_at = now + 60               # nothing said yet
        data.read_messages(hi.Mr(self.mr.url), True)
        self.assertEqual(self.s.busy_line, "")


if __name__ == "__main__":
    unittest.main()
