"""hark_gcwatch only watches: it never freezes garbage, also with the old
freeze_interval option still in somebody's printer-overrides.cfg."""
import gc
import importlib
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).parents[1] / "klippy"))
mod = importlib.import_module("extras.hark_gcwatch")


class Reactor:
    NOW = 0.

    def __init__(self):
        self.timers = []

    def register_timer(self, cb, when):
        self.timers.append(cb)

    def monotonic(self):
        return 0.


class Printer:
    def __init__(self):
        self.reactor, self.handlers, self.commands = Reactor(), {}, {}

    def get_reactor(self):
        return self.reactor

    def register_event_handler(self, name, cb):
        self.handlers[name] = cb

    def register_command(self, name, cb, desc=None):
        self.commands[name] = cb

    def get_status(self, eventtime):
        return {'state': 'printing'}

    def lookup_object(self, name, default=None):
        return self     # both gcode and print_stats


class Config:
    def __init__(self, **options):
        self.printer, self.options = Printer(), options

    def get_printer(self):
        return self.printer

    def getfloat(self, name, default, minval=None):
        return self.options.get(name, default)


class GCWatchTest(unittest.TestCase):
    def start(self, **options):
        config = Config(**options)
        watch = mod.load_config(config)
        self.addCleanup(watch._disconnect)
        if 'klippy:ready' in config.printer.handlers:
            config.printer.handlers['klippy:ready']()
        return config.printer, watch

    def test_a_long_print_does_not_keep_garbage(self):
        class Node:
            pass
        printer, watch = self.start(log_ms=1e6, freeze_interval=30.)
        gc.collect()
        gc.disable()
        self.addCleanup(gc.enable)
        self.addCleanup(gc.unfreeze)
        before = gc.get_freeze_count()
        for _ in range(50):
            for _ in range(100):    # reference cycles, as a print makes them
                a, b = Node(), Node()
                a.other, b.other = b, a
            for timer in printer.reactor.timers:
                timer(0.)
        self.assertEqual(gc.get_freeze_count(), before)

    def test_slow_collections_are_counted_and_reported(self):
        printer, watch = self.start(log_ms=0.)
        gc.collect()
        status = watch.get_status(0.)
        self.assertGreaterEqual(status['slow'], 1)
        self.assertEqual(status['last']['gen'], 2)
        said = []
        printer.respond_info = said.append
        printer.commands['HARK_GC_STATUS'](printer)
        self.assertIn("GC: max", said[0])


if __name__ == '__main__':
    unittest.main()
