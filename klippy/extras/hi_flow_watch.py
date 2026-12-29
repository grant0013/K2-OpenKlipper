# Watch that plastic really comes out of the nozzle during a print, from the
# Creality Hi's nozzle strain gauge.
#
# While plastic is pushed through the nozzle the gauge reads higher the faster
# the extruder turns (on two recorded stock prints of 19 Dec 2026, PLA and PETG,
# 2000-10000 counts per mm/s of filament, the reading following the flow within
# about 0.05 s). With a blocked feed, stripped filament or an empty nozzle the
# extruder still turns but that link should disappear. This module takes a
# short gauge reading a few times a second, compares it with the extruder
# moves Klipper made in the same moment and fits counts per mm/s over the last
# minute or so. Slow drift (heat, build-up) is fitted too, so only the link
# between flow and force counts.
#
# A tangled spool on 25 Dec 2026 showed how a stopped feed reads: from about
# 9000 down to 1500 within a minute, then 0-200 for three hours. Good prints
# dip as low for a minute or two (43 h of them, 20-24 Dec), so the reading
# alone can not stop a print quickly without false stops.
#
# A second, quicker look (25 Dec 2026): the force hardly moves for about 17 s
# although the extruder's own changes of speed should have swung it several
# times as far. Stock's firmware also takes a flat force over 50 readings for
# an empty nozzle; here it is measured against this print's own response. On
# the two recorded prints the swing never fell below 37 % of what the moves
# ask for (31000 windows), flat_share is 25 %.
#
# Either one sets off the action:
#   report   message and log only
#   pause    pause on the reading alone
#   check    pause, push filament through at the chute and measure its force
#            standing still (hark_flow_cal: 77000-195000 at 8 mm3/s on every
#            filament so far): the print carries on by itself when it flows
#            and stays paused, with an error message, when it does not
#
# FLOW_WATCH ENABLE=1|0    start / stop watching (START_PRINT, END_PRINT)
# FLOW_WATCH               show the state
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import collections, logging, math

BUF_LEN = 64
ODD_FORCE = 300000.      # least distance from the usual force to be odd
WINDOW_TIME = 0.056     # the MCU fills 64 samples in 50 ms


def fit_response(rows):
    """Least squares of force on flow, with a constant and a straight drift.

    rows: (time, flow mm/s, force counts). Returns (counts per mm/s, spread
    of the flow); None for the first when the flow hardly changed."""
    n = len(rows)
    if n < 3:
        return None, 0.
    mt = sum(r[0] for r in rows) / n
    mx = sum(r[1] for r in rows) / n
    my = sum(r[2] for r in rows) / n
    stt = sxx = stx = sty = sxy = 0.
    for t, x, y in rows:
        t, x, y = t - mt, x - mx, y - my
        stt += t * t
        sxx += x * x
        stx += t * x
        sty += t * y
        sxy += x * y
    spread = math.sqrt(sxx / n)
    det = sxx * stt - stx * stx
    if stt <= 0. or det <= 1e-9 * sxx * stt or sxx <= 0.:
        return None, spread
    return (sxy * stt - sty * stx) / det, spread


def swing(values):
    """Standard deviation."""
    n = len(values)
    mean = sum(values) / n
    return math.sqrt(sum((v - mean) ** 2 for v in values) / n)


def steady_but_for_a_few(flows, few, least):
    """True when the flow hardly changes once the few readings furthest from
    the usual one are left out: a verdict would rest on those few alone."""
    middle = sorted(flows)[len(flows) // 2]
    kept = sorted(flows, key=lambda f: abs(f - middle))[:len(flows) - few]
    return swing(kept) < least


def mean_flow(moves, start, end):
    """Mean filament speed (mm/s, retracts negative) between two print
    times. moves: (print_time, move_t, start_v, accel, direction)."""
    dist = 0.
    for pt, move_t, start_v, accel, direction in moves:
        a, b = max(start, pt), min(end, pt + move_t)
        if b > a:
            v = start_v + accel * ((a + b) * .5 - pt)
            dist += v * (b - a) * direction
    return dist / (end - start)


class HiFlowWatch:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.gcode = self.printer.lookup_object('gcode')
        # Start of one reading to the start of the next. Slower is not safer:
        # on the recorded prints of 19 Dec 2026 0.4 s gave no false alarm in
        # 4 hours, 0.8 s gave three (tune_watch.py)
        self.interval = config.getfloat('interval', 0.4, minval=0.2,
                                        maxval=5.)
        # Readings in one fit, and how far the flow must vary inside it
        self.readings = config.getint('readings', 160, minval=40, maxval=1000)
        self.min_flow_spread = config.getfloat('min_flow_spread', 0.4,
                                               above=0.)
        # Counts per mm/s below which the plastic is taken as not coming
        # out: this share of the print's own usual response (filaments differ
        # five times over), kept between min_response and max_limit. And how
        # long it must stay there
        self.usual_share = config.getfloat('usual_share', 0.25, minval=0.,
                                           maxval=0.9)
        self.min_response = config.getfloat('min_response', 600., above=0.)
        self.max_limit = config.getfloat('max_limit', 2000.,
                                         minval=self.min_response)
        self.hold_time = config.getfloat('hold_time', 45., minval=0.)
        # The quick look: readings in it (0 = off), the share of the expected
        # swing that counts as flat, and how many windows in a row must be
        # flat. Noise only adds to the swing: it can hide a stop from this
        # look, not make one up
        self.flat_readings = config.getint('flat_readings', 43, minval=0,
                                           maxval=self.readings)
        self.flat_share = config.getfloat('flat_share', 0.25, above=0.,
                                          maxval=0.3)
        self.flat_windows = config.getint('flat_windows', 3, minval=1)
        self.action = config.getchoice(
            'action', {'report': 'report', 'pause': 'pause',
                       'check': 'check'}, 'report')
        # The check: flow it is judged at (mm3/s), the share of the force
        # measured at this print's start it must reach (no start test: the
        # force itself), and the least time between two checks
        self.check_flow = config.getfloat('check_flow', 8., above=0.)
        self.check_share = config.getfloat('check_share', 0.4, above=0.,
                                           below=1.)
        self.check_force = config.getfloat('check_force', 30000., above=0.)
        self.check_every = config.getfloat('check_every', 300., minval=0.)
        self.prtouch = self.sampler = self.mcu = self.dtrapq = None
        self.enabled = False
        self.timer = None
        self.usual = collections.deque(maxlen=360)
        self.start_force = None
        self.checked_at = None
        self.checking = False
        self.checks = 0
        self._clear()
        self.alarms = 0
        self.odd = 0
        self.errors = 0
        self.printer.register_event_handler('klippy:ready', self._ready)
        self.gcode.register_command('FLOW_WATCH', self.cmd_FLOW_WATCH,
                                    desc="Watch extrusion by nozzle force")

    def _clear(self):
        self.rows = collections.deque(maxlen=self.readings)
        self.response = None
        self.spread = 0.
        self.low_since = None
        self.alarmed = False
        self.flat_run = 0
        self.flat = None
        self.odd_run = 0
        self.since_fit = self.good_fits = 0
        self.lowest = None
        self.logged_at = 0.

    def _ready(self):
        self.prtouch = self.printer.lookup_object('prtouch_mainline', None)
        if self.prtouch is not None:
            self.sampler = self.prtouch.sampler
            self.mcu = self.prtouch.pres_mcu
        motion = self.printer.lookup_object('motion_report', None)
        if motion is not None:
            self.dtrapq = motion.dtrapqs.get('extruder')

    # --- one reading ----------------------------------------------------
    def _gauge_free(self, eventtime):
        """Only while the print itself runs, and never while a probe, a
        pressure advance measurement or anything else uses the gauge."""
        stats = self.printer.lookup_object('print_stats')
        if stats.get_status(eventtime)['state'] != 'printing':
            return False
        if self.printer.lookup_object('pause_resume').get_status(
                eventtime)['is_paused']:
            return False
        return not self._gauge_taken()

    def _gauge_taken(self):
        if (getattr(self.prtouch, '_probe_active', False)
                or getattr(getattr(self.prtouch, 'endstop', None),
                           '_probe_active', False)):
            return True
        log = self.printer.lookup_object('pa_pressure_log', None)
        return log is not None and log.timer is not None

    def _read_samples(self):
        from .prtouch_open import zip as _zip
        c64 = self.mcu.clock32_to_clock64
        out, idx = [], 0
        while idx < BUF_LEN:
            resp = self.sampler.proto.read.send(
                [self.prtouch.pres_oid, 0, 0, idx, BUF_LEN - idx])
            n = resp.get('len', 0) if isinstance(resp, dict) else 0
            if not n:
                break
            _, vals = _zip.unzip_data(resp.get('datas', b''), signed=True)
            _, ticks = _zip.unzip_data(resp.get('ticks', b''), signed=False)
            for i, (tick, val) in enumerate(zip(ticks, vals)):
                # Empty slots have no tick; the first sample reads offset
                if tick and idx + i:
                    out.append((self.mcu.clock_to_print_time(
                        c64(tick & 0xffffffff)), val))
            idx += n
        return out

    def _take_reading(self):
        cfg = self.prtouch.cfg
        # A step in flow looks like a touch to the gauge's own trigger and
        # would freeze its buffer, so lift those limits out of reach
        self.sampler.start_streaming(min_hold=50000, max_hold=100000,
                                     add_hold=cfg.add_hold)
        samples = []
        try:
            self.reactor.pause(self.reactor.monotonic() + WINDOW_TIME)
            if not self._gauge_taken():
                samples = self._read_samples()
        finally:
            # A probe that started meanwhile owns the stream now
            if not self._gauge_taken():
                self.sampler.stop_streaming()
        if len(samples) < BUF_LEN // 2:
            return None
        start, end = samples[0][0], samples[-1][0]
        if end - start < .5 * BUF_LEN * .00078125:
            return None
        moves, _ = self.dtrapq.extract_trapq(start - .05, end + .05)
        flow = mean_flow([(m.print_time, m.move_t, m.start_v, m.accel, m.x_r)
                          for m in moves], start, end)
        return start, flow, sum(s[1] for s in samples) / float(len(samples))

    # --- judging --------------------------------------------------------
    def limit(self):
        if len(self.usual) < 5:
            return self.min_response
        usual = sorted(self.usual)[len(self.usual) // 2]
        return min(self.max_limit,
                   max(self.min_response, self.usual_share * usual))

    def _is_flat(self):
        """The force stands still although the flow changes a lot. Needs the
        print's own usual response, so not in its first minutes."""
        n = self.flat_readings
        if not n or len(self.rows) < n or len(self.usual) < 5:
            return False
        rows = [self.rows[i] for i in range(-n, 0)]
        flow = swing([r[1] for r in rows])
        if (flow < self.min_flow_spread or steady_but_for_a_few(
                [r[1] for r in rows], n // 20, self.min_flow_spread)):
            return False
        expected = flow * sorted(self.usual)[len(self.usual) // 2]
        seen = swing([r[2] for r in rows])
        self.flat = (seen, expected)
        return seen <= self.flat_share * expected

    def _is_odd(self, force):
        """A reading far outside the print's own range: the gauge now and
        then returns nonsense (25 Dec 2026: -201000 and 453000 among 915000
        to 1113000, and those two set off a false alarm). The third in a row
        counts: then the force really has moved."""
        if len(self.rows) < 40:
            return False
        seen = sorted(r[2] for r in self.rows)
        n = len(seen)
        room = max(ODD_FORCE, 2. * (seen[n * 95 // 100] - seen[n * 5 // 100]))
        if abs(force - seen[n // 2]) <= room:
            self.odd_run = 0
            return False
        if self.odd_run >= 2:
            return False
        self.odd_run += 1
        self.odd += 1
        return True

    def add_reading(self, when, flow, force):
        """Returns True when the alarm goes off."""
        if self._is_odd(force):
            return False
        self.rows.append((when, flow, force))
        self.flat_run = self.flat_run + 1 if self._is_flat() else 0
        if self.flat_run >= self.flat_windows and not self.alarmed:
            self.alarmed = True
            self.alarms += 1
            return True
        self.since_fit += 1
        if len(self.rows) < self.readings or self.since_fit < 5:
            return False
        self.since_fit = 0
        response, self.spread = fit_response(self.rows)
        if (response is None or self.spread < self.min_flow_spread
                or steady_but_for_a_few([r[1] for r in self.rows],
                                        len(self.rows) // 20,
                                        self.min_flow_spread)):
            # Steady flow says nothing either way, and a stray reading or two
            # in it does not change that (26 Dec 2026: a minute of first
            # layer outline at 0.9 mm/s with one reading of 16 read as -2006)
            self.response = None
            self.low_since = None
            return False
        self.response = response
        if self.lowest is None or response < self.lowest:
            self.lowest = response
        if response >= self.limit():
            # About an hour of the print's good readings, one every 10 s
            self.good_fits += 1
            if self.good_fits % 5 == 1:
                self.usual.append(response)
            self.low_since = None
            if not self.flat_run:
                self.alarmed = False
            return False
        if self.low_since is None:
            self.low_since = when
        if self.alarmed or when - self.low_since < self.hold_time:
            return False
        self.alarmed = True
        self.alarms += 1
        return True

    def _poll(self, eventtime):
        if not self.enabled:
            return self.reactor.NEVER
        try:
            if not self._gauge_free(eventtime):
                # Paused: start afresh, the purge on resume changes the force
                if self.rows:
                    self._clear()
                return eventtime + 1.
            reading = self._take_reading()
            self.errors = 0
        except Exception:
            # Never let the watch stop a print
            logging.exception("hi_flow_watch: reading failed")
            self.errors += 1
            if self.errors >= 5:
                self.enabled = False
                self.gcode.respond_info("Flow watch switched off: the nozzle"
                                        " gauge could not be read")
                return self.reactor.NEVER
            return self.reactor.monotonic() + 2.
        if reading is not None:
            alarm = self.add_reading(*reading)
            if reading[0] - self.logged_at > 60. and self.rows:
                self.logged_at = reading[0]
                recent = [r[2] for r in self.rows][-max(
                    2, self.flat_readings):]
                logging.info("hi_flow_watch: response %s counts per mm/s, flow"
                             " spread %.2f, %d readings, force %.0f swing %.0f,"
                             " %d odd left out",
                             "%.0f" % self.response
                             if self.response is not None else "-",
                             self.spread, len(self.rows),
                             sum(recent) / len(recent), swing(recent),
                             self.odd)
            if alarm:
                self._alarm()
        return max(self.reactor.monotonic() + .1, eventtime + self.interval)

    def _reason(self):
        if self.flat_run >= self.flat_windows and self.flat:
            return ("Nozzle force stands still (swing %.0f, the moves ask for"
                    " %.0f): plastic may not be coming out." % self.flat)
        return ("Nozzle force no longer follows the extruder (%.0f counts per"
                " mm/s, expected above %.0f): plastic may not be coming out."
                % (self.response, self.limit()))

    def _log_rows(self):
        """The readings behind an alarm, to learn from real ones."""
        rows = list(self.rows)
        if rows:
            logging.info("hi_flow_watch: readings (s:flow:force) %s", " ".join(
                "%.1f:%.2f:%.0f" % (t - rows[-1][0], x, y)
                for t, x, y in rows))

    def _alarm(self):
        msg = self._reason()
        if self.action == 'check':
            now = self.reactor.monotonic()
            if (self.checked_at is not None
                    and now - self.checked_at < self.check_every):
                # Checked a moment ago: look again when the time is up
                self.alarmed = False
                self.alarms -= 1
                return
            self.checked_at = now
            self._log_rows()
            # Not an error yet, so no "!!" (that would sound the buzzer)
            logging.warning("hi_flow_watch: %s Checking", msg)
            self.gcode.respond_info("Flow watch: %s Pausing for a moment to"
                                    " check at the chute" % (msg,))
            self.reactor.register_callback(self._check)
            return
        self._log_rows()
        if self.action == 'pause':
            msg += " Print paused: check the filament and the nozzle"
        else:
            msg += " Please check the print"
        logging.warning("hi_flow_watch: %s", msg)
        self.gcode.respond_raw("!! " + msg)
        if self.action == 'pause':
            # Its own callback: PAUSE waits for the G-code queue
            self.reactor.register_callback(self._pause)

    def _pause(self, eventtime):
        if self._gauge_free(self.reactor.monotonic()):
            pause = self.printer.lookup_object('pause_resume')
            pause.send_pause_command()
            self.gcode.run_script("PAUSE")

    # --- the check at the chute -----------------------------------------
    def _force_at_check_flow(self):
        """Force of the last standing flow test at check_flow, or None."""
        cal = self.printer.lookup_object('hark_flow_cal', None)
        last = getattr(cal, 'last', None) or {}
        for flow, force in last.get('points') or ():
            if abs(flow - self.check_flow) < .01:
                return force
        return None

    def _last_stamp(self):
        cal = self.printer.lookup_object('hark_flow_cal', None)
        return (getattr(cal, 'last', None) or {}).get('stamp')

    def _still_paused(self):
        """Cancelled or resumed by hand meanwhile: the check is over."""
        now = self.reactor.monotonic()
        return (self.printer.lookup_object('pause_resume').get_status(
                    now)['is_paused']
                and self.printer.lookup_object('print_stats').get_status(
                    now)['state'] == 'paused')

    def needed_force(self):
        if self.start_force:
            return self.start_force * self.check_share
        return self.check_force

    def _check(self, eventtime):
        if self.checking or not self._gauge_free(self.reactor.monotonic()):
            return
        self.checking = True
        try:
            self._run_check()
        except Exception as e:
            # Whatever went wrong, the print waits for someone to look
            logging.exception("hi_flow_watch: check failed")
            if self._still_paused():
                self._stay_paused("the check itself failed (%s)"
                                  % (str(e).split('\n')[0],))
        finally:
            self.checking = False

    def _run_check(self):
        self.checks += 1
        self.printer.lookup_object('pause_resume').send_pause_command()
        # The nozzle stays hot: it is needed at once
        self.gcode.run_script("PAUSE COOL=0")
        if not self._still_paused():
            return
        before = self._last_stamp()
        self.gcode.run_script("_HI_FLOW_CHECK FLOW=%g" % (self.check_flow,))
        if not self._still_paused():
            return
        force = (self._force_at_check_flow()
                 if self._last_stamp() != before else None)
        need = self.needed_force()
        logging.info("hi_flow_watch: check at the chute: force %s, needs %.0f"
                     " (start of print %s)", force, need, self.start_force)
        if force is None or force < need:
            self._stay_paused("force %s at %g mm3/s, expected at least %.0f"
                              % ("not measured" if force is None
                                 else "%.0f" % force, self.check_flow, need))
            return
        self.gcode.respond_info(
            "Flow watch: filament flows (force %.0f, needs %.0f), carrying on"
            % (force, need))
        self.gcode.run_script("RESUME PURGE=5")
        self.checked_at = self.reactor.monotonic()

    def _stay_paused(self, why):
        logging.warning("hi_flow_watch: no flow: %s", why)
        self.gcode.respond_raw(
            "!! Filament is not coming out: print paused. Check for a tangled"
            " spool, chewed filament or a blocked nozzle, then RESUME (%s)"
            % (why,))
        self.gcode.run_script("_HI_FLOW_STOPPED")

    # --- commands -------------------------------------------------------
    def cmd_FLOW_WATCH(self, gcmd):
        enable = gcmd.get_int('ENABLE', None, minval=0, maxval=1)
        if enable is None:
            gcmd.respond_info(
                "Flow watch %s (%s only): response %s counts per mm/s (limit"
                " %.0f), lowest %s, flow spread %.2f, %d of %d readings,"
                " %d alarm(s)" % (
                    "on" if self.enabled else "off", self.action,
                    "-" if self.response is None else "%.0f" % self.response,
                    self.limit(),
                    "-" if self.lowest is None else "%.0f" % self.lowest,
                    self.spread, len(self.rows), self.readings, self.alarms))
            return
        if not enable:
            if self.enabled and self.lowest is not None:
                gcmd.respond_info("Flow watch: lowest response this print"
                                  " %.0f counts per mm/s, %d alarm(s)"
                                  % (self.lowest, self.alarms))
            self.enabled = False
            return
        if self.sampler is None or self.dtrapq is None:
            gcmd.respond_info("Flow watch needs prtouch_mainline: not started")
            return
        self._clear()
        self.usual.clear()
        self.alarms = self.errors = self.checks = 0
        self.checked_at = None
        self.start_force = self._start_test()
        self.enabled = True
        if self.timer is None:
            self.timer = self.reactor.register_timer(self._poll)
        self.reactor.update_timer(self.timer, self.reactor.monotonic() + 1.)

    def _start_test(self):
        """Force of the flow test this print start ran, if it ran one."""
        stamp = self._last_stamp()
        if stamp is None:
            return None
        now = self.printer.lookup_object('toolhead').get_last_move_time()
        return self._force_at_check_flow() if now - stamp < 600. else None

    def get_status(self, eventtime):
        return {'enabled': self.enabled, 'action': self.action,
                'response': self.response, 'lowest': self.lowest,
                'flow_spread': round(self.spread, 3),
                'readings': len(self.rows), 'alarms': self.alarms,
                'limit': round(self.limit()), 'checks': self.checks,
                'checking': self.checking}


def load_config(config):
    return HiFlowWatch(config)
