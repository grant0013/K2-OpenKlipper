# Faults found on the Hi's touchscreen on 20 Dec 2026, one test each, against
# made-up printer states and a stand-in for Moonraker. Needs Pillow.
import http.server
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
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

state, job = states.state, states.job
SENSOR = "filament_switch_sensor filament_sensor"


class Moonraker:
    """Answers like Moonraker; scripts wait while .hold is set."""
    def __init__(self):
        outer = self
        self.status, self.scripts, self.posts = state(), [], []
        self.files, self.console = [], []
        self.fail = {}             # path -> HTTP code
        self.script_error = None
        self.open = threading.Event()
        self.open.set()

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def answer(self, code, result):
                body = json.dumps({"result": result} if code == 200 else
                                  {"error": {"message": result}}).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                path = self.path.split("?")[0]
                if path in outer.fail:
                    return self.answer(outer.fail[path], "no")
                self.answer(200, {
                    "/printer/objects/query": {"status": outer.status},
                    "/printer/info": {"state": "ready",
                                      "state_message": "Printer is ready"},
                    "/server/files/list": outer.files,
                    "/server/files/metadata": {"estimated_time": 60},
                    "/server/gcode_store": {"gcode_store": outer.console},
                }.get(path, {}))

            def do_POST(self):
                body = self.rfile.read(int(
                    self.headers.get("Content-Length") or 0))
                path = self.path.split("?")[0]
                if path != "/printer/gcode/script":
                    outer.posts.append(path)
                    return self.answer(outer.fail.get(path, 200), "refused")
                script = json.loads(body)["script"]
                outer.scripts.append(script)
                outer.open.wait(5)
                if outer.script_error and "G1" in script:
                    return self.answer(400, outer.script_error)
                self.answer(200, "ok")
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0),
                                                      Handler)
        self.server.daemon_threads = True
        self.url = "http://127.0.0.1:%d" % self.server.server_port
        threading.Thread(target=self.server.serve_forever, args=(.02,),
                         daemon=True).start()

    def close(self):
        self.open.set()
        self.server.shutdown()
        self.server.server_close()


def wait(check, secs=5.):
    end = time.time() + secs
    while time.time() < end:
        if check():
            return True
        time.sleep(.01)
    return False


class FaultTest(unittest.TestCase):
    def setUp(self):
        self.old_fb = hi.hs.FB
        self.s = states.make(hi)
        self.mr = Moonraker()
        self.s.cfg.cp.set("screen", "moonraker", self.mr.url)
        self.texts = []
        text = self.s.text

        def spy(d, xy, s, font="m", color="text", anchor="la", width=None):
            self.texts.append(s)
            # where the text really ends, against the edge of the panel
            s2 = self.s.fit(s, font, width) if width else s
            box = d.textbbox(xy, s2, font=self.s.fonts[font], anchor=anchor)
            self.widest = max(self.widest, box[2])
            return text(d, xy, s, font, color, anchor, width)
        self.widest = 0
        self.s.text = spy

    def tearDown(self):
        wait(lambda: not self.s.sent)
        self.mr.close()
        hi.hs.FB = self.old_fb

    def draw(self, page, st, sub=None, err=None):
        self.s.page, self.s.sub = page, sub
        del self.texts[:]
        self.s.frame(st, err)
        return dict((self.label(r), a) for r, a in self.s.buttons)

    def label(self, rect):
        return rect

    def actions(self, *a, **k):
        return list(self.draw(*a, **k).values())

    def gcodes(self, actions):
        out = []
        for a in actions:
            a = a[2] if a[0] == "confirm" else a
            if a[0] == "gcode":
                out.append(a[1])
        return out

    # --- commands ---
    def test_a_double_tap_on_resume_resumes_once(self):
        # After a runout the second RESUME skips the look at the purge
        self.mr.open.clear()
        self.s.act(("gcode", "RESUME", None))
        self.s.act(("gcode", "RESUME", None))
        self.assertTrue(wait(lambda: self.mr.scripts))
        time.sleep(.1)
        self.assertEqual(self.mr.scripts, ["RESUME"])
        self.assertIn("Still busy", self.s.notice[0])
        # Cancel is never held back
        self.s.act(("gcode", "CANCEL_PRINT", None))
        self.assertTrue(wait(lambda: len(self.mr.scripts) == 2))
        self.mr.open.set()
        self.assertTrue(wait(lambda: not self.s.job))
        self.s.act(("gcode", "RESUME", None))
        self.assertTrue(wait(lambda: len(self.mr.scripts) == 3))

    def test_nothing_is_queued_behind_a_load(self):
        self.mr.open.clear()
        self.s.act(("gcode", "LOAD_FILAMENT TEMP=250", "Loaded"))
        self.s.act(("gcode", "G28", "Homed"))
        self.assertTrue(wait(lambda: self.mr.scripts))
        time.sleep(.1)
        self.assertEqual(len(self.mr.scripts), 1)
        for page in ("control", "filament", "status"):
            codes = self.gcodes(self.actions(page, state()))
            self.assertFalse([c for c in codes if c != "TURN_OFF_HEATERS"])
        self.assertIn("Loading filament", self.texts)
        # ... and there is a way to stop it
        self.assertIn(("stop",), [a[2] for a in self.actions(
            "status", state()) if a[0] == "confirm"])

    def test_buttons_wait_for_what_mainsail_started(self):
        st = state(idle_timeout={"state": "Printing"})
        self.assertFalse([c for c in self.gcodes(self.actions("control", st))
                          if c != "TURN_OFF_HEATERS"])

    def test_every_z_step_counts(self):
        for _ in range(3):
            self.s.act(("z_step", -.01))
        self.assertTrue(wait(lambda: len(self.mr.scripts) == 3))

    def jog(self, axis, sign, step, at=10., error=None):
        self.mr.status = state()
        self.mr.status["toolhead"]["position"] = [280., 130., at, 0]
        self.mr.script_error = error
        self.s.step = step
        del self.mr.scripts[:]
        self.s.act(("jog", axis, sign))
        self.assertTrue(wait(lambda: not self.s.jogs))
        return self.mr.scripts

    def test_a_jog_stops_above_the_bed_and_at_the_ends(self):
        self.assertIn("G1 Z-9.00", self.jog("Z", -1, 10.)[0])
        self.assertIn("G1 Z-0.10", self.jog("Z", -1, .1, at=.5)[0])
        self.assertEqual(self.jog("Z", -1, 10., at=.5), [])
        self.assertEqual(self.jog("Z", -1, .1, at=0.), [])
        self.assertIn("G1 X5.00", self.jog("X", 1, 10.)[0])

    def test_a_second_jog_may_follow_the_first(self):
        busy = state(idle_timeout={"state": "Printing"})
        jogs = lambda: [a for a in self.actions("control", busy, "move")
                        if a[0] == "jog"]
        self.assertFalse(jogs())              # somebody else's move
        self.jog("X", -1, 1.)
        self.assertEqual(len(jogs()), 6)
        self.s.job = ("Homing", "G28")
        self.assertFalse(jogs())
        self.s.job = None

    def test_a_refused_jog_does_not_leave_relative_moves_on(self):
        sent = self.jog("X", -1, 10., error="Must home axis first")
        self.assertEqual(sent[-1], "G90")
        self.assertEqual(self.s.notice[0], "Must home axis first")

    def test_a_restart_that_fails_says_so(self):
        self.mr.fail["/printer/firmware_restart"] = 503
        self.s.act(("gcode_post", "/printer/firmware_restart"))
        self.assertTrue(wait(lambda: self.s.notice))
        self.assertEqual(self.s.notice[1], "error")

    # --- filament ---
    def test_loading_in_a_pause_uses_the_prints_temperature(self):
        # The nozzle waits at 140; the picked preset may be another filament
        st = job("paused", hot=140., **{
            "gcode_macro PAUSE": {"extruder_target": 255}})
        self.assertIn("LOAD_FILAMENT TEMP=255",
                      self.gcodes(self.actions("filament", st)))

    def test_the_chosen_preset_survives_a_klipper_restart(self):
        heat = "M104 S250\nM140 S70"         # the spool's own temperatures
        self.assertNotIn(heat, self.gcodes(self.actions(
            "control", state(hark_cfs_slots={}), "heat")))
        self.assertIn(heat, self.gcodes(self.actions("control", state(),
                                                     "heat")))

    def test_no_unload_without_filament(self):
        st = state(**{SENSOR: {"filament_detected": False}})
        for page in ("control", "filament"):
            self.assertFalse([c for c in self.gcodes(self.actions(page, st))
                              if "UNLOAD" in c])

    def test_heating_up_for_filament_is_asked_first(self):
        acts = self.actions("filament", state())
        self.assertFalse([a for a in acts if a[0] == "gcode"])
        self.assertEqual(len([c for c in self.gcodes(acts)
                              if "LOAD_FILAMENT" in c]), 2)

    def test_cleaning_homes_first_and_knows_the_filament(self):
        home = [c for c in self.gcodes(self.actions("control", state(
            toolhead=states.COLD))) if "NOZZLE_CLEAR" in c]
        self.assertEqual(home, ["G28\nNOZZLE_CLEAR MATERIAL=PETG\nG28 Z"])
        self.assertEqual(hi.job_name(home[0]), "Cleaning nozzle")
        self.assertIn("NOZZLE_CLEAR MATERIAL=PETG\nG28 Z",
                      self.gcodes(self.actions("control", state())))

    def test_starting_without_filament_is_pointed_out(self):
        st = state(**{SENSOR: {"filament_detected": False}})
        ask = [a for a in self.actions("files", st, "a.gcode")
               if a[0] == "confirm" and a[2][0] == "start"][0]
        self.assertIn("No filament", ask[1])

    # --- errors that stay, values that are old ---
    def follow(self, data, *sts):
        for st in sts:
            data.follow(st)

    def test_a_print_error_goes_with_ok_or_when_the_printer_moves_on(self):
        data = hi.Data(self.s)
        def bad(idle, msg="Move out of range"):
            return state(print_stats={"state": "error", "filename": "a",
                                      "message": msg},
                         idle_timeout={"state": idle})
        self.follow(data, bad("Printing"))
        ok = [a for a in self.actions("status", bad("Printing"))]
        self.assertTrue(self.s.print_error(bad("Ready")))
        self.follow(data, bad("Printing"), bad("Ready"))
        ok = [a for a in self.actions("status", bad("Ready"))
              if a[0] == "error_ok"][0]
        self.s.act(ok)
        self.assertIsNone(self.s.print_error(bad("Ready")))
        # another error shows again, and goes when the printer homes
        self.follow(data, bad("Ready", "Other"))
        self.assertTrue(self.s.print_error(bad("Ready", "Other")))
        self.follow(data, bad("Ready", "Other"), bad("Printing", "Other"))
        self.assertIsNone(self.s.print_error(bad("Ready", "Other")))
        # the same error in a later print is news
        self.follow(data, job(), bad("Ready", "Other"))
        self.assertTrue(self.s.print_error(bad("Ready", "Other")))

    def test_a_pause_shows_no_error_from_before_the_resume(self):
        data, now = hi.Data(self.s), time.time()
        self.mr.console = [{"type": "response", "time": now - 60,
                            "message": "!! Filament ran out"}]
        mr = hi.Mr(self.mr.url)
        self.follow(data, job())
        data.printing_at = now - 30          # resumed half a minute ago
        self.follow(data, job("paused"))
        data.check_pause(mr, job("paused"))
        self.assertIsNone(self.s.alert)
        data.alert_at, data.printing_at = 0., now - 500
        data.check_pause(mr, job("paused"))
        self.assertEqual(self.s.alert, "Filament ran out")
        # Pause pressed here: the console's old errors are not the reason
        data.alert_at, self.s.paused_here = 0., now - 5
        data.check_pause(mr, job("paused"))
        self.assertIsNone(self.s.alert)

    def run_data(self, secs=.6):
        data = hi.Data(self.s)
        self.s.cfg.cp.set("screen", "refresh", "0.2")
        data.start()
        time.sleep(secs)
        return data

    def test_a_file_list_that_fails_is_not_a_lost_printer(self):
        self.mr.fail["/server/files/list"] = 500
        self.s.page = "files"
        self.s.files, self.s.files_known = [], False
        data = self.run_data()
        data.ok_at = 0.
        time.sleep(.3)
        self.assertIsNone(data.err)
        self.draw("files", state())
        self.assertIn("Reading the print files...", self.texts)
        self.s.files_known = True
        self.draw("files", state())
        self.assertIn("No print files", self.texts)

    def test_klipper_gone_and_moonraker_gone_are_told_apart(self):
        self.mr.fail = {"/printer/objects/query": 503, "/printer/info": 503}
        self.assertEqual(self.run_data().err, hi.NO_KLIPPER)
        self.mr.fail["/printer/info"] = 200
        self.s.cfg.cp.set("screen", "moonraker", "http://127.0.0.1:9")
        self.assertEqual(self.run_data().err, hi.LOST)

    def test_restart_is_offered_only_when_it_can_work(self):
        post = ("gcode_post", "/printer/firmware_restart")
        for err, there in ((hi.LOST, False), (hi.NO_KLIPPER, False),
                           (hi.STARTING, False), (states.CONFIG, True),
                           (states.SHUTDOWN, True)):
            self.assertEqual(post in self.actions("status", {}, err=err),
                             there, err)
        self.assertIn("Starting up", self.texts + (self.actions(
            "status", {}, err=hi.STARTING) and self.texts))

    def test_no_commands_to_a_klipper_that_has_stopped(self):
        st = state(webhooks={"state": "shutdown"})
        for page, sub in (("status", None), ("control", None),
                          ("control", "move"), ("filament", None),
                          ("files", "a.gcode"), ("machine", None),
                          ("machine", "cal"), ("machine", "printer"),
                          ("machine", "options"), ("control", "bed"),
                          ("control", "heat"), ("control", "fan"),
                          ("filament", "set:E:0"), ("filament", "measure:E"),
                          ("filament", "calib:E"), ("status", "tune"),
                          ("status", "skip")):
            acts = self.actions(page, st, sub, err=states.SHUTDOWN)
            self.assertFalse(self.gcodes(acts), (page, sub))
            self.assertFalse([a for a in acts if a[0] in ("jog", "edit",
                                                          "quick", "tilt")
                              or a[0] == "confirm" and a[2][0] == "start"])

    def test_the_way_back_to_stock_stays_without_klipper(self):
        acts = self.actions("machine", {}, "printer", err=hi.LOST)
        self.assertIn(("stock",), [a[2] for a in acts if a[0] == "confirm"])
        self.assertIn("192.168.1.50:4409", self.texts)

    def test_no_made_up_temperatures(self):
        self.draw("files", {}, err=hi.LOST)
        self.assertFalse([t for t in self.texts if "0\u00b0" in t])

    def test_a_file_sent_again_is_read_again(self):
        t = hi.Thumbs(self.s)
        t.start()
        t.listed([("a.gcode", 1., 1)])
        self.assertIsNone(t.metadata("a.gcode"))
        self.assertTrue(wait(lambda: t.metadata("a.gcode")))
        t.listed([("a.gcode", 1., 1)])
        self.assertTrue(t.metadata("a.gcode"))
        t.listed([("a.gcode", 2., 1)])
        self.assertNotIn("a.gcode", t.meta)

    def test_a_failed_read_is_tried_again(self):
        self.mr.fail["/server/files/metadata"] = 404
        t = hi.Thumbs(self.s)
        t.RETRY = .1
        t.start()
        t.metadata("a.gcode")
        self.assertTrue(wait(lambda: t.failed))
        self.mr.fail.clear()
        self.assertTrue(wait(lambda: t.metadata("a.gcode")))

    def test_thumbnails_do_not_pile_up(self):
        t = hi.Thumbs(self.s)
        t.KEEP = 5
        t.start()
        for i in range(12):
            t.get("%d.gcode" % i, 40)
        self.assertTrue(wait(lambda: ("11.gcode", 40) in t.cache))
        self.assertLessEqual(len(t.cache), 5)

    def test_the_saved_z_offset_knows_the_filaments_own_height(self):
        # START_PRINT lowers PETG by 0.02 + 0.03 here
        st = job(**{"gcode_macro START_PRINT": {
            "hot_z_comp": .02, "z_offset": -.03,
            "hot_z_material": {"PETG": .03}},
            "gcode_move": {"homing_origin": [0, 0, -.08, 0]}})
        self.assertEqual(self.s.z_values(st)[3], -.03)
        self.s.thumbs.metadata = lambda name: None
        self.assertIsNone(self.s.z_values(st)[3])
        self.assertFalse([a for a in self.actions("status", st, "zadjust")
                          if a[0] == "confirm"])

    # --- time left ---
    def test_the_time_left_is_read_in_pieces_and_in_the_background(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "big.gcode")
            with open(path, "w") as f:
                for left in (120, 60, 1):
                    f.write("M73 P1 R%d\n" % left)
                    f.write("G1 X1 Y1 E1\n" * 60000)
                f.write("M73 P100 R0")       # no line end
            with open(path, "rb") as f:
                whole = [(m.start(), int(m.group(1)))
                         for m in hi.hs.Eta.MARK.finditer(f.read())]
            reads = []
            eta = hi.Eta(lambda: self.mr.url)

            class Spy:
                def __init__(self, f):
                    self.f = f

                def read(self, n=-1):
                    reads.append(n)
                    return self.f.read(n)
            with open(path, "rb") as f:
                self.assertEqual(eta._scan(Spy(f)), whole)
            self.assertTrue(all(0 < n <= 1 << 18 for n in reads))
            with mock.patch.object(hi.hs, "GCODE_DIR", d):
                slow = threading.Event()
                scan = eta._scan_local
                eta._scan_local = lambda n: (slow.wait(5), scan(n))[1]
                eta.check("big.gcode", 5)
                self.assertIsNone(eta.remaining_min("big.gcode", 10))
                slow.set()
                self.assertTrue(wait(
                    lambda: eta.remaining_min("big.gcode", 10) == 120))
                eta.check("big.gcode", 5)
                self.assertEqual(eta.remaining_min("big.gcode", 10), 120)
                eta.check("big.gcode", 6)    # sent again, sliced anew
                self.assertIsNone(eta.filename)

    # --- the panel ---
    def test_a_screen_started_while_the_panel_is_off_turns_it_on(self):
        with mock.patch.object(hi.subprocess, "call") as call:
            self.s.set_sleep(False)
            self.s.set_sleep(False)
        call.assert_called_once_with(["/usr/bin/screen.sh", "on"])

    def test_a_lasting_error_wakes_the_panel_once(self):
        z = hi.Sleeper()
        z.awake_at = 0.
        self.assertTrue(z.update(1000, 0, 600, False, False, None))
        self.assertFalse(z.update(1001, 0, 600, False, False, "broken"))
        self.assertFalse(z.update(1500, 0, 600, False, False, "broken"))
        off = [z.update(t, 0, 600, False, False, "broken")
               for t in range(1602, 5000)]
        self.assertTrue(all(off))
        self.assertFalse(z.update(5000, 0, 600, False, False, "worse"))
        self.assertFalse(z.update(9000, 0, 600, False, True, "worse"))
        self.assertFalse(z.update(99999, 0, 0, False, False, None))

    def test_a_tap_does_not_land_on_the_button_that_took_its_place(self):
        self.s.settle(job())
        self.draw("status", job())
        self.s.settle(job("paused"))
        self.draw("status", job("paused"))
        self.s.tap(*self.panel_xy(90, 210))      # where Resume now is
        self.assertFalse(self.mr.scripts)
        self.s.lock_until = 0.
        self.s.tap(*self.panel_xy(90, 210))
        self.assertTrue(wait(lambda: self.mr.scripts == ["RESUME"]))

    @staticmethod
    def panel_xy(x, y):
        return hi.FB_W - y, x

    def test_an_old_question_goes_away(self):
        ask = ("confirm", "Cancel this print?", ("gcode", "CANCEL_PRINT", ""))
        self.s.settle(job())
        self.s.act(ask)
        self.s.settle(job())
        self.assertTrue(self.s.confirm)
        self.s.settle(state())                   # the print has ended
        self.assertIsNone(self.s.confirm)
        self.s.act(ask)
        self.s.settle(state(), time.time() + 61)
        self.assertIsNone(self.s.confirm)

    def test_redraws_only_for_what_shows(self):
        data = hi.Data(self.s)
        data.publish(job(), None)
        self.s.dirty = False
        st = job(progress=.4701)
        st["extruder"]["temperature"] += .1
        st["virtual_sdcard"]["file_position"] += 999
        st["toolhead"]["position"] = [1., 2., 3., 0]
        data.publish(st, None)
        self.assertFalse(self.s.dirty)
        self.s.page, self.s.sub = "control", "move"
        data.publish(job(), None)
        self.assertTrue(self.s.dirty)
        data.publish(st, None)
        self.assertIs(data.st, st)
        # the new values are there before the draw loop is told
        kept = []
        class Told(type(self.s)):
            dirty = property(lambda s: False,
                             lambda s, v: kept.append(data.st))
        st = job(progress=.48)
        self.s.__class__, old = Told, self.s.__class__
        try:
            data.publish(st, None)
        finally:
            self.s.__class__ = old
        self.assertIs(kept[0], st)
        st = job(progress=.49)
        data.publish(st, None)
        self.assertTrue(self.s.dirty)

    # --- what fits ---
    def test_nothing_runs_off_the_panel(self):
        for name, page, sub, st, err, extra in states.PAGES:
            self.widest = 0
            states.prepare(self.s, page, sub, extra)
            self.draw(page, st, sub, err)
            self.assertLessEqual(self.widest, hi.W, name)
            for x0, y0, x1, y1 in (r for r, _ in self.s.buttons):
                self.assertTrue(0 <= x0 < x1 <= hi.W and 0 <= y0 < y1
                                <= hi.H, name)

    def test_a_files_end_stays_in_sight(self):
        self.s.alert = None
        self.draw("status", job(filename=states.NO_BREAK))
        self.assertTrue([t for t in self.texts if t.endswith("3h51m")])

    def test_a_long_error_can_be_read_and_closed(self):
        self.s.say("word " * 25, "error", 20.)
        self.draw("control", state())
        self.assertEqual(" ".join(t for t in self.texts if "word" in t)
                         .split(), ["word"] * 25)
        self.assertEqual(self.s.buttons[0][1], ("close_notice",))
        self.s.act(("close_notice",))
        self.assertIsNone(self.s.notice)

    def test_klippers_message_without_its_advice(self):
        self.assertEqual(hi.short_error(states.SHUTDOWN),
                         "MCU 'nozzle_mcu' shutdown: ADC out of range")
        self.assertEqual(hi.short_error(states.CONFIG),
                         "Option 'position_endstop' in section 'k2_z_align' "
                         "must be specified")


if __name__ == "__main__":
    unittest.main()
