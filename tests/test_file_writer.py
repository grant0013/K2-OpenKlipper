#!/usr/bin/env python3
"""State files are written on a thread: a slow disk must not hold up klippy,
and nothing queued may be lost at a restart."""
import os
import pathlib
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).parents[1] / "klippy"))
from extras import hark_file_writer as fw                # noqa: E402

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


if __name__ == '__main__':
    unittest.main()
