# Hark Tech: time Python garbage collection in klippy and keep it short.
#
# 11 Dec 2026: a long print died twice with "Stepper too far in past" after the host
# went quiet for ~0.5-1 s with nothing logged. A full (gen 2) collection of
# everything created since start-up is a likely cause on the Celeron host.
#
# Watch: every collection that takes log_ms or more is logged with its
# generation and time. Status: max_ms, slow, last.
# Mitigation (freeze_interval > 0): while a print runs, gc.freeze() every
# freeze_interval seconds, so a gen 2 pass only scans what is new since the
# last freeze. When the printer is idle again it unfreezes and collects once.
#
# Copyright (C) 2026  Hark Tech
# This file may be distributed under the terms of the GNU GPLv3 license.
import gc
import logging
import time

class HarkGCWatch:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.log_ms = config.getfloat('log_ms', 20., minval=0.)
        self.freeze_interval = config.getfloat('freeze_interval', 0.,
                                               minval=0.)
        self._t0 = None
        self.max_ms = 0.
        self.slow = 0
        self.last = None
        self.freezes = 0
        self.frozen = False
        self.print_stats = None
        gc.callbacks.append(self._gc_cb)
        self.printer.register_event_handler("klippy:ready", self._ready)
        self.printer.register_event_handler("klippy:disconnect",
                                            self._disconnect)
        gcode = self.printer.lookup_object('gcode')
        gcode.register_command('HARK_GC_STATUS', self.cmd_HARK_GC_STATUS,
                               desc="Report Python garbage collection timing")

    def _gc_cb(self, phase, info):
        if phase == 'start':
            self._t0 = time.perf_counter()
            return
        if self._t0 is None:
            return
        ms = (time.perf_counter() - self._t0) * 1000.
        self._t0 = None
        if ms > self.max_ms:
            self.max_ms = ms
        if ms >= self.log_ms:
            self.slow += 1
            self.last = {'gen': info.get('generation'), 'ms': round(ms, 1),
                         'collected': info.get('collected'),
                         'uncollectable': info.get('uncollectable')}
            logging.info("hark_gcwatch: gen%s collection %.1f ms"
                         " (collected %s, frozen %s)",
                         info.get('generation'), ms, info.get('collected'),
                         gc.get_freeze_count())

    def _ready(self):
        self.print_stats = self.printer.lookup_object('print_stats', None)
        if self.freeze_interval > 0.:
            self.reactor.register_timer(self._tick, self.reactor.NOW)

    def _disconnect(self):
        if gc.callbacks.count(self._gc_cb):
            gc.callbacks.remove(self._gc_cb)

    def _printing(self, eventtime):
        if self.print_stats is None:
            return False
        state = self.print_stats.get_status(eventtime).get('state')
        return state in ('printing', 'paused')

    def _tick(self, eventtime):
        if self._printing(eventtime):
            gc.freeze()
            self.frozen = True
            self.freezes += 1
        elif self.frozen:
            # Idle again: give everything back to the collector once.
            gc.unfreeze()
            self.frozen = False
            t0 = time.perf_counter()
            gc.collect()
            logging.info("hark_gcwatch: idle unfreeze + collect %.1f ms",
                         (time.perf_counter() - t0) * 1000.)
            # Keep start-up objects out of later scans, as at start-up.
            gc.freeze()
        return eventtime + self.freeze_interval

    def get_status(self, eventtime):
        return {'max_ms': round(self.max_ms, 1), 'slow': self.slow,
                'last': self.last, 'freezes': self.freezes,
                'frozen_objects': gc.get_freeze_count(),
                'counts': list(gc.get_count())}

    def cmd_HARK_GC_STATUS(self, gcmd):
        s = self.get_status(self.reactor.monotonic())
        gcmd.respond_info("GC: max %.1f ms, %d slow (>= %.0f ms), last %s,"
                          " freezes %d, frozen objects %d, counts %s"
                          % (s['max_ms'], s['slow'], self.log_ms, s['last'],
                             s['freezes'], s['frozen_objects'], s['counts']))

def load_config(config):
    return HarkGCWatch(config)
