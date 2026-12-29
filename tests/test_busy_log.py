# When something holds up the reactor, klippy.log must name the G-code command
# that did it, and a shutdown must list the last times it happened. Real
# reactor and G-code dispatch, no printer.
import gc
import logging
import time
import types
import unittest
from unittest import mock

import test_upstream_stall_fixes as base
import gcode
from extras import garbage_collection as gcol


class BusyLogTest(base.ReactorTest):
    def setUp(self):
        super().setUp()
        self.events, self.shutdown = {}, []
        self.printer = types.SimpleNamespace(
            get_reactor=lambda: self.reactor,
            get_start_args=lambda: {},
            lookup_object=lambda name: self.gcode,
            invoke_shutdown=self.shutdown.append,
            send_event=lambda *a: None,
            register_event_handler=lambda n, f: self.events.setdefault(
                n, []).append(f))
        self.gcode = gcode.GCodeDispatch(self.printer)
        self.gcode.is_printer_ready = True
        self.gcode.gcode_handlers = self.gcode.ready_gcode_handlers
        self.sleep = .08
        for name, fn in (
                ('SLOW', lambda gcmd: time.sleep(self.sleep)),
                ('QUICK', lambda gcmd: None), ('G1', lambda gcmd: None),
                ('G28', lambda gcmd: time.sleep(self.sleep)),
                ('WAIT', lambda gcmd: self.pause(.03)),
                ('WAIT_SLOW', self.cmd_wait_slow),
                ('FAIL', self.cmd_fail), ('CRASH', lambda gcmd: 1 / 0),
                ('MACRO', lambda gcmd: self.gcode.run_script_from_command(
                    "QUICK\nSLOW A=1\nQUICK"))):
            self.gcode.register_command(name, fn)
        self.addCleanup(gc.enable if gc.isenabled() else gc.disable)
        gcol.load_config(types.SimpleNamespace(
            get_printer=lambda: self.printer))
        for patch in (mock.patch.object(gcol.gc, 'freeze'),
                      mock.patch.object(gcol.gc, 'collect')):
            patch.start()
            self.addCleanup(patch.stop)
        for fn in self.events["klippy:ready"]:
            if fn != self.gcode._handle_ready:
                fn()
        # Let it start, so that only the test's own work is seen
        self.run_for(self.reactor, .03)

    def pause(self, seconds):
        self.reactor.pause(self.reactor.monotonic() + seconds)

    def cmd_wait_slow(self, gcmd):
        self.pause(.03)
        time.sleep(self.sleep)
        self.pause(.03)

    def cmd_fail(self, gcmd):
        time.sleep(self.sleep)
        raise self.gcode.error("no")

    def run_gcode(self, *scripts, seconds=.3):
        """Run each script in its own callback; returns the log"""
        def run(script):
            try:
                self.gcode.run_script(script)
            except (self.gcode.error, ZeroDivisionError):
                pass
        with self.assertLogs(level='INFO') as log:
            logging.info("start")
            for script in scripts:
                self.reactor.register_callback(lambda e, s=script: run(s))
            self.run_for(self.reactor, seconds)
        return [r.getMessage() for r in log.records
                if r.getMessage().startswith("Reactor")]

    def test_names_the_command(self):
        out = self.run_gcode("SLOW A=2 ; why")
        self.assertEqual(len(out), 1)
        self.assertRegex(out[0], r"^Reactor \d+\.\d+ busy for 0\.\d+ with:\n"
                         r"- '.*BusyLogTest.*\n"
                         r"- G-code 'SLOW A=2 ; why' took 0\.\d+$")

    def test_names_the_macro_it_came_from(self):
        out = self.run_gcode("MACRO X=1")
        self.assertEqual(len(out), 1)
        self.assertIn("G-code 'MACRO X=1 > SLOW A=1' took 0.0", out[0])
        self.assertIn("G-code 'MACRO X=1' took 0.0", out[0])
        self.assertNotIn("QUICK", out[0])

    def test_slowest_first_and_only_three(self):
        self.sleep = .02
        out = self.run_gcode("SLOW N=1\nSLOW N=2\nSLOW N=3\nSLOW N=4\nG28")
        self.assertEqual(out[0].count("took"), 3)

    def test_command_that_waited_first(self):
        # It resumed, held things up and waited again
        out = self.run_gcode("WAIT_SLOW")
        self.assertEqual(len(out), 1)
        self.assertIn("G-code 'WAIT_SLOW' is running", out[0])

    def test_time_spent_waiting_does_not_count(self):
        self.assertEqual(self.run_gcode("WAIT\nWAIT"), [])
        # A long wait that ends in the same pass as a slow command
        out = self.run_gcode("WAIT\nSLOW")
        self.assertEqual(len(out), 1)
        self.assertNotIn("'WAIT'", out[0])
        self.assertIn("G-code 'SLOW' took", out[0])

    def test_not_blamed_when_it_is_something_else(self):
        self.reactor.register_callback(lambda e: time.sleep(.08),
                                       self.reactor.monotonic() + .1)
        out = self.run_gcode("SLOW", "QUICK")
        self.assertEqual(len(out), 2)
        self.assertIn("SLOW", out[0])
        self.assertNotIn("G-code", out[1])

    def test_plain_moves(self):
        def slow_g1(gcmd):
            if gcmd.get_float('X') == 3.:
                time.sleep(self.sleep)
        self.gcode.gcode_handlers['G1'] = slow_g1
        out = self.run_gcode("G1 X1\nG1 X2\nG1 X3")
        self.assertIn("last G-code move 'G1 X3'", out[0])
        self.assertNotIn("took", out[0])

    def test_errors_leave_nothing_running(self):
        out = self.run_gcode("FAIL", "CRASH")
        self.assertIn("G-code 'FAIL' took", out[0])
        self.assertEqual(self.gcode.command_times.running, [])
        self.assertEqual(len(self.shutdown), 1)

    def test_overlapping_commands(self):
        # One of them outside of the mutex, and they end in the other order
        done = []

        def outside(eventtime):
            self.gcode._process_commands(["WAIT"], need_ack=False)
            done.append(list(self.gcode.command_times.running))
        self.reactor.register_callback(outside)
        self.run_gcode("QUICK\nWAIT_SLOW")
        self.assertEqual([[e[0] for e in d] for d in done], [["WAIT_SLOW"]])
        self.assertEqual(self.gcode.command_times.running, [])

    def test_shutdown_lists_recent_ones(self):
        self.sleep = .03
        # Too short for the log when they happen
        self.assertEqual(self.run_gcode("SLOW N=1"), [])
        self.assertEqual(self.run_gcode("SLOW N=2"), [])

        def shutdown(gcmd):
            for fn in self.events["klippy:analyze_shutdown"]:
                fn("msg", {})
        self.gcode.register_command('SHUTDOWN', shutdown)
        with self.assertLogs(level='INFO') as log:
            self.reactor.register_callback(
                lambda e: self.gcode.run_script("SHUTDOWN"))
            self.run_for(self.reactor, .1)
        text = [r.getMessage() for r in log.records
                if r.getMessage().startswith("Recent times")]
        self.assertEqual(len(text), 1)
        self.assertRegex(text[0], r"(?s)busy for 0\.0.*'SLOW N=1' took 0\.0"
                         r".*busy for 0\.0.*'SLOW N=2' took 0\.0"
                         r".*busy for 0\.0.*'SHUTDOWN' is running")


if __name__ == '__main__':
    unittest.main()
