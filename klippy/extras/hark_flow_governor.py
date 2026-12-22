# Flow governor: read the extruder servo's torque current during a print and
# hold the print's volumetric flow under what the feed path can deliver.
#
# Why (K2, 3 Dec 2026, Elegoo PETG at 250 C fed from a dryer through a long
# PTFE tube): the tube's drag used up the extruder's torque, the drive gear
# let go above 12-14 mm^3/s and every fast section came out starved (patchy
# layers, a bitty top). Nothing stopped the print or slowed it. The servo's
# q-axis current showed it plainly:
#
#                       at rest   6 mm^3/s   12        20
#   free feed            0.13 A    0.37 A    0.50 A    0.75 A   clean
#   dragging tube        0.40 A    0.66 A    0.78 A    slipping from 12-14
#
# The current rises in a line with flow (about 0.031 A per mm^3/s for that
# PETG) from a rest level that is the drag of the feed path, and in those
# purge-chute runs the gear slipped at about 0.8 A whatever the cause.
#
# A real print reads higher than the chute at the same flow, because the
# nozzle is pressing a line onto the layer below. The first watched print
# (3 Dec 2026, free feed, good part, 3542 readings) sat on
# 0.27 A + 0.039 A per mm^3/s: 0.39 A at 3, 0.66 A at 11 and 0.81 A at its
# 13 mm^3/s cap, with a tenth of the readings there over 0.93 A and the
# highest 1.05 A. Steady moves and changing ones read the same, so it is
# real force and not acceleration. Its rest current stayed at 0.07 A
# (a tenth of the readings over 0.2 A, never 8 in a row). So the 0.8 A
# from the chute is not a limit for printing, and the two rules use
# separate numbers:
#
#   * rest current over rest_limit: the feed path drags. Say so once, and
#     lower the cap to where the chute line would reach drag_iq. This is
#     the rule with a measured bad case behind it (the tube: 0.40 A).
#   * over iq_limit while printing: the flow being printed is too much for
#     the feed right now. Lower the print's max flow (SET_MAX_FLOW, the
#     same per-print cap hark_flow_cal sets) to step_down of it. iq_limit
#     is set over anything the healthy print showed (no 6-reading median
#     reached 1.0 A); no real print has slipped while watched yet, so it
#     is a first guess.
#   * a cap of our own and the current back under iq_recover while printing
#     near that cap: raise it a step at a time, never past the cap the
#     print started with.
#
# mode: off, watch (measure, log and say what it would do; the default) or
# act. FLOW_GOVERNOR MODE= switches it and the choice is kept in
# hark_flow_governor.json next to the config. Each print's samples are
# written to <log_dir>/flowgov_<time>.csv (print_time, flow, toolhead speed,
# iq, cap) so the thresholds can be checked against real prints.
#
#   FLOW_GOVERNOR [MODE=off|watch|act] [IQ_LIMIT=] [IQ_RECOVER=] [REST_LIMIT=]
#                 [DRAG_IQ=]
#
# GovernorCore holds the decisions and knows nothing of Klipper, so logs can
# be replayed through it (tools/flow/flow_governor_replay.py).
#
# Copyright (C) 2026  Hark Tech
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import collections
import json
import logging
import math
import os
import time

from .hark_file_writer import lookup_writer

MODES = ('off', 'watch', 'act')
# Commanded filament speed under this (mm/s) counts as not extruding
REST_SPEED = 0.02
# k2_motor_proto.GET_IQ (kept here so the core imports on its own)
GET_IQ = 0x08


def median(values):
    vals = sorted(values)
    n = len(vals)
    if not n:
        return None
    mid = n // 2
    return vals[mid] if n % 2 else .5 * (vals[mid - 1] + vals[mid])


def half_floor(value):
    return math.floor(value * 2.) / 2.


class GovernorCore:
    """The decisions. Feed it samples, get back a list of events:
    {'action': 'lower' | 'raise' | 'warn', 'cap': mm^3/s or 0, 'why': text}.
    cap 0 means our cap is lifted (the print's own cap, if any, remains)."""

    def __init__(self, iq_limit=1.00, iq_recover=0.80, rest_limit=0.30,
                 drag_iq=0.78, slope=0.031, min_cap=6., window=6,
                 rest_window=8, step_down=0.90, step_up=1.10, hold_time=5.,
                 recover_time=30., min_flow=2., release_flow=24.,
                 max_sample_flow=30.):
        self.iq_limit = iq_limit
        self.iq_recover = iq_recover
        self.rest_limit = rest_limit
        self.drag_iq = drag_iq
        self.max_sample_flow = max_sample_flow
        self.slope = slope
        self.min_cap = min_cap
        self.window = window
        self.rest_window = rest_window
        self.step_down = step_down
        self.step_up = step_up
        self.hold_time = hold_time
        self.recover_time = recover_time
        self.min_flow = min_flow
        self.release_flow = release_flow
        self.start_print(0.)

    def start_print(self, base):
        self.base = base or 0.      # the print's own cap, 0 = none
        self.cap = None             # ours, None = none
        self.work = collections.deque(maxlen=self.window)
        self.rest = collections.deque(maxlen=self.rest_window)
        self.last_change = None
        self.drag_warned = False
        self.rest_iq = None
        self.work_iq = None
        self.work_flow = None

    def effective(self):
        caps = [c for c in (self.base, self.cap) if c]
        return min(caps) if caps else 0.

    def sample(self, now, flow, moving, iq):
        """flow: commanded mm^3/s (negative on a retract); moving: the
        toolhead is travelling in XY; iq: the servo's current, A."""
        if iq is None:
            return []
        load = abs(iq)
        if moving and flow >= self.min_flow:
            if flow > self.max_sample_flow:
                return []       # an unretract during a wipe, not printing
            if self.cap is not None and flow > self.cap * 1.05:
                # Faster than our cap allows: a move queued before it took
                # hold, or watch mode (the cap was never applied). Either
                # way it says nothing about printing under the cap.
                return []
            self.work.append((flow, load))
        elif abs(flow) < REST_SPEED * 2.405:
            self.rest.append(load)
        else:
            return []
        if len(self.rest) == self.rest_window:
            self.rest_iq = median(self.rest)
        if len(self.work) == self.window:
            self.work_iq = median(l for f, l in self.work)
            self.work_flow = median(f for f, l in self.work)
        events = []
        held = (self.last_change is not None
                and now - self.last_change < self.hold_time)
        cur = self.effective()
        # Feed drag, read with the extruder stopped
        if (self.rest_iq is not None and self.rest_iq >= self.rest_limit
                and not held):
            room = (self.drag_iq - self.rest_iq) / self.slope
            want = max(self.min_cap, half_floor(room))
            why = ("feed drag: %.2f A with the extruder stopped (free is "
                   "about 0.15 A), room for about %.1f mm^3/s"
                   % (self.rest_iq, max(0., room)))
            if not cur or want < cur * 0.9:
                self._set(now, want)
                self.drag_warned = True
                events.append({'action': 'lower', 'cap': want, 'why': why})
                return events
            if not self.drag_warned:
                self.drag_warned = True
                events.append({'action': 'warn', 'cap': cur, 'why': why})
        if len(self.work) < self.window:
            return events
        # Working too hard at the flow being printed
        if self.work_iq >= self.iq_limit and not held:
            ref = min(self.work_flow, cur) if cur else self.work_flow
            want = max(self.min_cap, half_floor(self.step_down * ref))
            if not cur or want < cur:
                self._set(now, want)
                events.append({
                    'action': 'lower', 'cap': want,
                    'why': "extruder at %.2f A printing %.1f mm^3/s (limit "
                           "%.2f A)" % (self.work_iq, self.work_flow,
                                        self.iq_limit)})
            return events
        # Easy again near our own cap: give some back
        if (self.cap is not None
                and now - self.last_change >= self.recover_time
                and self.work_iq <= self.iq_recover
                and self.work_flow >= 0.8 * self.cap
                and not (self.rest_iq is not None
                         and self.rest_iq >= self.rest_limit)):
            want = half_floor(self.cap * self.step_up + 0.5)
            ceiling = self.base or self.release_flow
            if want >= ceiling:
                self.cap = None
                self.last_change = now
                self.work.clear()
                events.append({
                    'action': 'raise', 'cap': 0.,
                    'why': "extruder at %.2f A near the cap: cap lifted"
                           % (self.work_iq,)})
            else:
                self._set(now, want)
                events.append({
                    'action': 'raise', 'cap': want,
                    'why': "extruder at %.2f A near the cap"
                           % (self.work_iq,)})
        return events

    def _set(self, now, cap):
        self.cap = cap
        self.last_change = now
        # Judge the new cap on samples taken under it
        self.work.clear()


class HarkFlowGovernor:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.writer = lookup_writer(self.printer)
        self.reactor = self.printer.get_reactor()
        self.gcode = self.printer.lookup_object('gcode')
        self.poll_interval = config.getfloat('poll_interval', 0.5,
                                             minval=0.2, maxval=5.)
        self.start_grace = config.getfloat('start_grace', 20., minval=0.)
        # A file without layer numbers: this long after its first
        # extrusion before we start reading
        self.no_layer_delay = config.getfloat('no_layer_delay', 180.,
                                              minval=0.)
        self.motor = config.get('motor', 'e')
        self.max_rows = config.getint('max_rows', 60000, minval=0)
        self.core = GovernorCore(
            iq_limit=config.getfloat('iq_limit', 1.00, above=0.),
            iq_recover=config.getfloat('iq_recover', 0.80, above=0.),
            rest_limit=config.getfloat('rest_limit', 0.30, above=0.),
            drag_iq=config.getfloat('drag_iq', 0.78, above=0.),
            slope=config.getfloat('slope', 0.031, above=0.),
            min_cap=config.getfloat('min_cap', 6., above=0.),
            window=config.getint('window', 6, minval=2),
            rest_window=config.getint('rest_window', 8, minval=2),
            step_down=config.getfloat('step_down', 0.90, above=0.,
                                      below=1.),
            step_up=config.getfloat('step_up', 1.10, above=1.),
            hold_time=config.getfloat('hold_time', 5., minval=0.),
            recover_time=config.getfloat('recover_time', 30., minval=0.),
            min_flow=config.getfloat('min_flow', 2., above=0.),
            release_flow=config.getfloat('release_flow', 24., above=0.),
            max_sample_flow=config.getfloat('max_sample_flow', 30.,
                                            above=0.))
        if self.core.iq_recover >= self.core.iq_limit:
            raise config.error("iq_recover must be below iq_limit")
        if self.core.rest_limit >= self.core.drag_iq:
            raise config.error("rest_limit must be below drag_iq")
        cfg_mode = config.getchoice('mode', {m: m for m in MODES}, 'watch')
        config_file = self.printer.get_start_args().get('config_file', '')
        cfg_dir = os.path.dirname(config_file)
        self.state_path = os.path.join(cfg_dir, 'hark_flow_governor.json')
        self.log_dir = config.get('log_dir', None)
        self.mode = self._load_mode() or cfg_mode
        self.print_stats = self.printer.load_object(config, 'print_stats')
        self.printer.load_object(config, 'motion_report')
        self.bus = self.safety = self.extruder = self.toolhead = None
        self.mcu = None
        self.was_printing = False
        self.watch_from = 0.
        self.applied = None         # the max flow we last set, None = none
        self.rows = []
        self.dropped = 0
        self.samples = self.misses = 0
        self.last_iq = self.last_flow = None
        self.events = []
        self.print_started = None
        self.printer.register_event_handler('klippy:ready', self._ready)
        self.gcode.register_command(
            'FLOW_GOVERNOR', self.cmd_FLOW_GOVERNOR,
            desc="Flow governor: MODE=off|watch|act, or no parameters for "
                 "its state")

    # --- set-up ---
    def _ready(self):
        self.bus = self.printer.lookup_object('k2_motor_bus', None)
        self.safety = self.printer.lookup_object('hark_safety', None)
        self.toolhead = self.printer.lookup_object('toolhead')
        self.mcu = self.printer.lookup_object('mcu')
        if self.bus is None:
            logging.info("hark_flow_governor: no k2_motor_bus, idle")
            return
        self.reactor.register_timer(self._poll,
                                    self.reactor.monotonic() + 5.)

    def _load_mode(self):
        try:
            with open(self.state_path) as f:
                mode = json.load(f).get('mode')
        except (OSError, ValueError, AttributeError):
            return None
        return mode if mode in MODES else None

    def _save_mode(self):
        tmp = self.state_path + '.tmp'
        with open(tmp, 'w') as f:
            json.dump({'mode': self.mode}, f)
        os.replace(tmp, self.state_path)

    # --- sampling ---
    @staticmethod
    def _trapq_velocity(trapq, print_time):
        """Commanded speed along a trapq at print_time and the X part of its
        direction (the sign of an extruder move), or (0, 0) between moves."""
        import chelper
        ffi_main, ffi_lib = chelper.get_ffi()
        data = ffi_main.new('struct pull_move[1]')
        if not ffi_lib.trapq_extract_old(trapq, data, 1, 0., print_time):
            return 0., 0.
        move = data[0]
        rel = print_time - move.print_time
        if rel < 0. or rel > move.move_t:
            return 0., 0.
        return move.start_v + move.accel * rel, move.x_r

    def _quiet(self, eventtime):
        """The motor bus is free for a read of ours."""
        if not getattr(self.bus, 'motors_ready', False):
            return False
        if self.motor not in self.bus.motor_names():
            return False
        if self.safety is not None and self.safety.bus_quiet(eventtime):
            return False        # homing or stall homing: hands off
        return self.bus._bus_quiet(eventtime)

    def _poll(self, eventtime):
        try:
            return self._poll_once(eventtime)
        except Exception:
            logging.exception("hark_flow_governor: poll failed")
            return self.reactor.monotonic() + 5.

    def _poll_once(self, eventtime):
        stats = self.print_stats.get_status(eventtime)
        state = stats.get('state')
        printing = state == 'printing'
        if printing and not self.was_printing:
            if self.print_started is None:
                self._start_print(eventtime)
            self.watch_from = eventtime + self.start_grace
        if (not printing and state != 'paused'
                and self.print_started is not None):
            self._end_print()
        self.was_printing = printing
        if (self.mode == 'off' or not printing
                or eventtime < self.watch_from
                or not self._under_way(stats)):
            return eventtime + (self.poll_interval if printing else 2.)
        extruder = self.toolhead.get_extruder()
        if (not hasattr(extruder, 'max_flow')
                or not self._quiet(eventtime)):
            return eventtime + self.poll_interval
        # A cap set by someone else since ours (the print start's flow
        # test, a macro, the user) becomes the print's own cap
        if self.applied is None or abs(extruder.max_flow
                                       - self.applied) > 0.01:
            if extruder.max_flow != self.core.base or self.applied is not None:
                self.core.base = extruder.max_flow
                self.core.cap = None
                self.applied = None
        iq = self.bus.read_value(self.motor, GET_IQ)
        now = self.reactor.monotonic()
        # The read came back a moment ago; the move then is near enough
        print_time = self.mcu.estimated_print_time(now) - 0.005
        e_speed, e_dir = self._trapq_velocity(extruder.get_trapq(),
                                              print_time)
        xy_speed, _ = self._trapq_velocity(self.toolhead.get_trapq(),
                                           print_time)
        flow = e_speed * (1. if e_dir >= 0. else -1.) * extruder.filament_area
        self.samples += 1
        if iq is None:
            self.misses += 1
        else:
            self.last_iq, self.last_flow = iq, flow
        cap = extruder.max_flow
        if self.max_rows and len(self.rows) >= self.max_rows:
            self.dropped += 1
        else:
            self.rows.append((print_time, flow, xy_speed, iq, cap))
        for event in self.core.sample(now, flow, xy_speed > 1., iq):
            self._handle(event, extruder)
        return now + self.poll_interval

    def _under_way(self, stats):
        """Past the print start's homing, probing and purge: the bus
        and the nozzle MCU are left alone until the first layer."""
        layer = (stats.get('info') or {}).get('current_layer')
        if layer is None:
            return stats.get('print_duration', 0.) > self.no_layer_delay
        return layer >= 1

    def _handle(self, event, extruder):
        act = self.mode == 'act'
        event = dict(event, acted=act, time=time.strftime('%H:%M:%S'))
        self.events.append(event)
        del self.events[:-20]
        if event['action'] == 'warn':
            text = "Flow governor: %s" % (event['why'],)
        else:
            target = (self.core.effective() if event['action'] == 'raise'
                      else event['cap'])
            verb = "lowered" if event['action'] == 'lower' else "raised"
            what = (("%s max flow to %.1f mm^3/s" % (verb, target))
                    if target else "lifted its cap")
            if act:
                extruder.max_flow = target
                self.applied = target
                text = "Flow governor: %s (%s)" % (what, event['why'])
            else:
                # Watching only: the core keeps its own idea of the cap so
                # the log shows what it would have done next
                text = ("Flow governor (watching, nothing changed): would "
                        "have %s (%s)" % (what, event['why']))
        logging.info("hark_flow_governor: %s", text)
        self.gcode.respond_info(text)

    # --- print start and end ---
    def _start_print(self, eventtime):
        extruder = self.toolhead.get_extruder()
        self.core.start_print(getattr(extruder, 'max_flow', 0.))
        self.applied = None
        self.rows = []
        self.dropped = 0
        self.samples = self.misses = 0
        self.events = []
        self.print_started = time.strftime('%Y%m%d_%H%M%S')

    def _end_print(self):
        stamp, self.print_started = self.print_started, None
        rows, self.rows = self.rows, []
        self.applied = None
        if not rows:
            return
        try:
            path = self._write_log(stamp, rows)
            logging.info("hark_flow_governor: %d samples (%d missed reads,"
                         " %d dropped) -> %s", len(rows), self.misses,
                         self.dropped, path)
        except OSError:
            # Only the folder is made here; the writer logs its own errors
            logging.exception("hark_flow_governor: log not written")

    def _log_dir(self):
        if self.log_dir:
            return os.path.expanduser(self.log_dir)
        config_file = self.printer.get_start_args().get('config_file', '')
        return os.path.join(os.path.dirname(config_file), 'pa_logs')

    def _write_log(self, stamp, rows):
        log_dir = self._log_dir()
        os.makedirs(log_dir, exist_ok=True)
        path = os.path.join(log_dir, 'flowgov_%s.csv' % (stamp,))
        # A long print has 50,000 rows: 2.5 s of klippy when done here
        self.writer.write(path, lambda: self._log_pieces(rows))
        return path

    def _log_pieces(self, rows):
        # On the writer's thread. The short sleeps leave the processor to
        # the end of the print, which is running meanwhile
        yield "print_time,flow,xy_speed,iq,max_flow\n"
        for i in range(0, len(rows), 250):
            yield ''.join("%.3f,%.3f,%.1f,%s,%.1f\n" % (
                print_time, flow, xy_speed,
                '' if iq is None else "%.4f" % iq, cap)
                for print_time, flow, xy_speed, iq, cap in rows[i:i+250])
            time.sleep(.005)

    # --- gcode and status ---
    def cmd_FLOW_GOVERNOR(self, gcmd):
        mode = gcmd.get('MODE', None)
        core = self.core
        iq_limit = gcmd.get_float('IQ_LIMIT', core.iq_limit, above=0.)
        iq_recover = gcmd.get_float('IQ_RECOVER', core.iq_recover, above=0.)
        if iq_recover >= iq_limit:
            raise gcmd.error("IQ_RECOVER must be below IQ_LIMIT")
        core.iq_limit, core.iq_recover = iq_limit, iq_recover
        rest_limit = gcmd.get_float('REST_LIMIT', core.rest_limit, above=0.)
        drag_iq = gcmd.get_float('DRAG_IQ', core.drag_iq, above=0.)
        if rest_limit >= drag_iq:
            raise gcmd.error("REST_LIMIT must be below DRAG_IQ")
        core.rest_limit, core.drag_iq = rest_limit, drag_iq
        if mode is not None:
            mode = mode.lower()
            if mode not in MODES:
                raise gcmd.error("MODE must be off, watch or act")
            if mode != self.mode:
                self.mode = mode
                try:
                    self._save_mode()
                except OSError as e:
                    raise gcmd.error("Could not save the mode: %s" % (e,))
        def amps(value):
            return "-" if value is None else "%.2f A" % (value,)
        lines = [
            "Flow governor: %s" % ({
                'off': "OFF", 'watch': "WATCHING (changes nothing)",
                'act': "ACTING (lowers the print's max flow when the "
                       "extruder struggles)"}[self.mode],),
            "limits: lower above %.2f A, raise below %.2f A, feed drag "
            "above %.2f A at rest (room worked out to %.2f A)" % (
                core.iq_limit, core.iq_recover, core.rest_limit,
                core.drag_iq),
            "now: printing %s at %s, at rest %s, %d samples (%d missed)" % (
                amps(core.work_iq),
                "-" if core.work_flow is None
                else "%.1f mm^3/s" % (core.work_flow,),
                amps(core.rest_iq), self.samples, self.misses),
            "cap: %s" % (("%.1f mm^3/s" % core.effective())
                         if core.effective() else "none",)]
        for event in self.events[-5:]:
            lines.append("%s %s%s: %s" % (
                event['time'], event['action'],
                "" if event['acted'] else " (not applied)", event['why']))
        gcmd.respond_info("\n".join(lines))

    def get_status(self, eventtime):
        core = self.core
        return {'mode': self.mode,
                'iq': self.last_iq, 'flow': self.last_flow,
                'work_iq': core.work_iq, 'work_flow': core.work_flow,
                'rest_iq': core.rest_iq,
                'cap': core.cap or 0., 'base_cap': core.base,
                'samples': self.samples, 'misses': self.misses,
                'events': list(self.events[-5:])}


def load_config(config):
    return HarkFlowGovernor(config)
