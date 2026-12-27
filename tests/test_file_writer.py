#!/usr/bin/env python3
"""State files are written on a thread: a slow disk must not hold up klippy,
and nothing queued may be lost at a restart."""
import json
import os
import pathlib
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).parents[1] / "klippy"))
from extras import hark_cfs_slots as slots_mod           # noqa: E402
from extras import hark_file_writer as fw                # noqa: E402
from extras import hark_flow_governor as gov             # noqa: E402

REPLACE = os.replace


def slow_replace(a, b):
    time.sleep(.2)
    REPLACE(a, b)


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = os.path.join(self.dir.name, "f.json")

    def read(self, path=None):
        with open(path or self.path, encoding="utf-8") as f:
            return f.read()


class Writer(Base):
    def test_slow_disk_is_not_waited_for_and_the_newest_wins(self):
        w = fw.FileWriter()
        with mock.patch.object(fw.os, "replace", slow_replace):
            start = time.monotonic()
            for i in range(50):
                w.write(self.path, "v%d" % i)
            self.assertLess(time.monotonic() - start, .1)
            w.close()
        self.assertEqual(self.read(), "v49")

    def test_write_after_close_still_reaches_the_disk(self):
        w = fw.FileWriter()
        w.close()
        w.write(self.path, "late")
        self.assertEqual(self.read(), "late")

    def test_error_is_reported_and_the_next_write_works(self):
        w = fw.FileWriter()
        errors = []
        w.write(os.path.join(self.dir.name, "no", "f"), "x", errors.append)
        w.write(self.path, "ok")
        w.close()
        self.assertEqual(len(errors), 1)
        self.assertEqual(self.read(), "ok")

    def test_failed_content_leaves_the_old_file(self):
        w = fw.FileWriter()
        w.write(self.path, "old")
        w.close()

        def pieces():
            yield "half"
            raise ValueError("no")
        w.write(self.path, pieces)
        self.assertEqual(self.read(), "old")


class SlotStore(Base):
    def store(self):
        s = slots_mod.HarkCfsSlots.__new__(slots_mod.HarkCfsSlots)
        s.store_path = self.path
        s.writer = fw.FileWriter()
        s.revision, s.reel_flow = 4, True
        s.reel_flow_notice = False
        s.reel_flow_print = s.flow_applied = None
        s.slots = {k: dict(slots_mod.EMPTY) for k in slots_mod.SLOTS}
        s.library = {"u-%d" % i: {"id": "u-%d" % i, "name": "é %d" % i}
                     for i in range(3)}
        s.materials = []
        s.tool_map, s.tool_map_file = {}, ''
        s._library_changed()
        s._publish_lanes = lambda: None
        s.tool_slots = lambda e=None: {}
        s.cfs_fitted = lambda: True
        return s

    def test_file_loads_back_and_tool_map_keeps_the_library_text(self):
        s = self.store()
        s._save()
        text = s._library_text
        s.tool_map, s.tool_map_file = {"T0": "B"}, "x.gcode"
        s._save(slots_changed=False)
        self.assertIs(s._library_text, text)
        s.writer.close()
        data = json.loads(self.read())
        self.assertEqual(data["revision"], 5)
        self.assertEqual(data["library"], list(s.library.values()))
        self.assertEqual(data["tool_map"],
                         {"map": {"T0": "B"}, "file": "x.gcode"})
        t = self.store()
        t._load_store()
        self.assertEqual(t.library, s.library)
        self.assertEqual(t.tool_map, {"T0": "B"})

    def test_status_library_is_shared_until_it_changes(self):
        s = self.store()
        a = s.get_status(0.)["library"]
        self.assertIs(s.get_status(1.)["library"], a)
        s.library["u-1"] = dict(s.library["u-1"], name="new")
        s._library_changed()
        b = s.get_status(2.)["library"]
        self.assertNotEqual(a, b)
        self.assertEqual(b[1]["name"], "new")

    def test_slot_edit_still_shows(self):
        s = self.store()
        a = s.get_status(0.)["slots"]
        s.slots["A"]["pa"] = .05
        self.assertNotEqual(a, s.get_status(1.)["slots"])

    def test_every_library_change_is_announced(self):
        src = pathlib.Path(slots_mod.__file__).read_text(encoding="utf-8")
        lines = src.splitlines()
        for i, line in enumerate(lines):
            if ("self.library = " in line or "self.library[" in line
                    and "] = " in line or "self.library.pop" in line):
                self.assertIn("_library_changed()", lines[i + 1], line)


class GovernorLog(Base):
    def test_log_is_written_off_the_reactor(self):
        g = gov.HarkFlowGovernor.__new__(gov.HarkFlowGovernor)
        g.writer, g.log_dir = fw.FileWriter(), self.dir.name
        names = []
        real = g._log_pieces

        def pieces(rows):
            names.append(threading.current_thread().name)
            return real(rows)
        g._log_pieces = pieces
        rows = [(i * .5, 3., 100., None if i % 2 else .25, 12.)
                for i in range(1001)]
        path = g._write_log("s", rows)
        g.writer.close()
        out = self.read(path).splitlines()
        self.assertEqual(len(out), 1002)
        self.assertEqual(out[1], "0.000,3.000,100.0,0.2500,12.0")
        self.assertEqual(out[-2], "499.500,3.000,100.0,,12.0")
        self.assertEqual(names, ["hark_file_writer"])


if __name__ == "__main__":
    unittest.main()
