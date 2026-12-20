# Hark Tech: time Python garbage collection in klippy and keep it short.
#
# 11 Dec 2026: a long print died twice with "Stepper too far in past" after the host
# went quiet for ~0.5-1 s with nothing logged. A full (gen 2) collection of
# everything created since start-up is a likely cause on the Celeron host.
#
# Every collection that takes log_ms or more is logged with its generation and
# time. Status: max_ms, slow, last.
#
# It only watches. garbage_collection.py already freezes what exists at
# start-up, which is what keeps a gen 2 pass short (20-40 ms on a K2).
# Until 20 Dec 2026 freeze_interval froze again every so many seconds during a
# print. That also froze whatever was waiting to be collected at that moment,
# and it was never freed: 28 MB an hour on a K2, until Linux stopped Klipper
# after a print of 10 hours. The option is still accepted and does nothing.
#
# Copyright (C) 2026  Hark Tech
# This file may be distributed under the terms of the GNU GPLv3 license.
import gc
import logging
import time

class HarkGCWatch:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.log_ms = config.getfloat('log_ms', 20., minval=0.)
        if config.getfloat('freeze_interval', 0., minval=0.):
            logging.info("hark_gcwatch: freeze_interval is no longer used, it"
                         " made Klipper run out of memory in long prints")
        self._t0 = None
        self.max_ms = 0.
        self.slow = 0
        self.last = None
        gc.callbacks.append(self._gc_cb)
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

    def _disconnect(self):
        if gc.callbacks.count(self._gc_cb):
            gc.callbacks.remove(self._gc_cb)

    def get_status(self, eventtime):
        return {'max_ms': round(self.max_ms, 1), 'slow': self.slow,
                'last': self.last,
                'frozen_objects': gc.get_freeze_count(),
                'counts': list(gc.get_count())}

    def cmd_HARK_GC_STATUS(self, gcmd):
        s = self.get_status(None)
        gcmd.respond_info("GC: max %.1f ms, %d slow (>= %.0f ms), last %s,"
                          " frozen objects %d, counts %s"
                          % (s['max_ms'], s['slow'], self.log_ms, s['last'],
                             s['frozen_objects'], s['counts']))

def load_config(config):
    return HarkGCWatch(config)
