# Garbage collection optimizations
#
# Copyright (C) 2025  Branden Cash <ammmze@gmail.com>
# Copyright (C) 2016-2026  Kevin O'Connor <kevin@koconnor.net>
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import collections
import gc
import logging
from types import FunctionType, MethodType

THRESHOLD = 0.05
# Shorter ones are only kept, for the log of a shutdown
RECENT_THRESHOLD = 0.02
RECENT_COUNT = 30

def get_function_owner(cb):
    if type(cb) in (FunctionType, MethodType):
        code = cb.__code__
        fn_name = getattr(cb, "__qualname__", None) or cb.__name__
        file = code.co_filename.rpartition("/")[2]
        line = code.co_firstlineno
        return "\'%s (%s:%d)\'" % (fn_name, file, line)
    return repr(cb)

def _format_busy(eventtime, duration, cbs, commands):
    # Each callback once, in the order they first ran
    pretty_cbs = list(dict.fromkeys([get_function_owner(cb) for cb in cbs]))
    return "Reactor %.3f busy for %.3f with:\n- %s" % (
        eventtime, duration, ',\n- '.join(pretty_cbs + commands))

class GarbageCollection:
    def __init__(self, config):
        self.printer = printer = config.get_printer()
        # Perform gc on reactor idle
        self._last_gc_times = [0., 0., 0.]
        self._recent_busy = collections.deque(maxlen=RECENT_COUNT)
        reactor = printer.get_reactor()
        reactor.set_idle_notifier(self._handle_idle)
        printer.register_event_handler("klippy:analyze_shutdown",
                                       self._handle_analyze_shutdown)
        gc.disable()
        # feature check ... freeze/unfreeze is only available in python 3.7+
        can_freeze = hasattr(gc, 'freeze') and hasattr(gc, 'unfreeze')
        if can_freeze:
            printer.register_event_handler("klippy:ready", self._handle_ready)
            printer.register_event_handler("klippy:disconnect",
                                           self._handle_disconnect)
        printer.register_event_handler("klippy:ready",
                                       self._handle_ready_latency)

    def _handle_analyze_shutdown(self, msg, details):
        logging.info("Reactor garbage collection: %s", self._last_gc_times)
        # The last times something held up the reactor, and what is running now
        reactor = self.printer.get_reactor()
        eventtime = reactor.monotonic()
        loop_start = reactor.get_loop_start()
        busy = list(self._recent_busy)
        busy.append((eventtime, eventtime - loop_start,
                     reactor.get_loop_callbacks(),
                     self._describe_commands(loop_start)))
        logging.info("Recent times the reactor was busy for %.3f or more, and"
                     " now:\n%s", RECENT_THRESHOLD,
                     "\n".join([_format_busy(*b) for b in busy]))

    def _describe_commands(self, loop_start):
        gcode = self.printer.lookup_object('gcode')
        return gcode.describe_commands(loop_start)

    def _handle_latency(self, eventtime, prev_eventtime, cbs):
        busy = (eventtime, eventtime - prev_eventtime, cbs,
                self._describe_commands(prev_eventtime))
        # Not made into text unless it is logged
        self._recent_busy.append(busy)
        if busy[1] >= THRESHOLD:
            logging.warning(_format_busy(*busy))

    def _handle_idle(self, eventtime, start_busy_time):
        gi = gc.get_count()
        if gi[0] < 700:
            return False
        # Reactor is idle and gc is due - run it
        gc_level = 0
        if gi[1] >= 10:
            gc_level = 1
            if gi[2] >= 10:
                gc_level = 2
        self._last_gc_times[gc_level] = eventtime
        gc.collect(gc_level)
        return True

    def _handle_ready(self):
        logging.debug("Running full garbage collection and freezing")
        for n in range(3):
            gc.collect(n)
        gc.freeze()

    def _handle_ready_latency(self):
        reactor = self.printer.get_reactor()
        def set_latency_notifier(eventtime):
            reactor.set_latency_notifier(RECENT_THRESHOLD,
                                         self._handle_latency)
        reactor.register_callback(set_latency_notifier)

    def _handle_disconnect(self):
        logging.debug("Unfreezing garbage collection")
        gc.unfreeze()

def load_config(config):
    return GarbageCollection(config)
