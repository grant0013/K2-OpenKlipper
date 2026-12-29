# Max volumetric flow from the nozzle strain gauge, nozzle still over the
# chute: step the flow up, read the steady gauge force at each step and stop
# where the force leaves the straight line of the low flows. Up to that knee
# the hotend melts what the extruder pushes; past it pressure climbs faster
# than flow and inner walls come out with gaps (K2 CR-PETG 250 C: +8% at 14,
# +12% at 16 mm^3/s, 11-03). The cap is the last flow still on the line
# less a margin (from the third print of a filament on: the middle of its last
# readings less a smaller one), and APPLY=1 sets it for the print (SET_MAX_FLOW; START_PRINT
# and END_PRINT clear it).
#
# The ramp is one continuous run and is never picked up again after it stops:
# in a 3 s pause the melt softens, and the steps after it read 10-25% low
# (Elegoo PETG 250 C 11-09: 303k at 20 after a pause, 339k without one). Force
# falling away under the line is a limit as well as force going over it, and
# a sudden loss of force, within a step or from one step to the next, stops
# the ramp at once: the filament has stopped being pushed through (the idea
# is FlowTune's, github.com/MisterSheikh/klipper-flowtune).
#
#   FLOW_CAL_RUN [FLOWS=6,8,...] [STEP_TIME=2] [KNEE=8] [MARGIN=1] [APPLY=0]
#   FLOW_CAL_AUTO ENABLE=0|1   max flow at every print start
#   PA_CAL_AUTO ENABLE=0|1     pressure advance after it, saved to the slot
#
# Needs the feed armed and the nozzle at print temperature (the
# FLOW_CAL_STATIC / _FLOW_AUTO macros do that part).
#
# Copyright (C) 2026  Hark Tech
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import json
import logging
import math
import os
import time


def median(values):
    values = sorted(values)
    n = len(values)
    if not n:
        return None
    mid = n // 2
    if n % 2:
        return values[mid]
    return 0.5 * (values[mid - 1] + values[mid])


def line_fit(points):
    """Least-squares a + b*x through (x, y) points (2 or more)."""
    n = len(points)
    mx = sum(x for x, y in points) / n
    my = sum(y for x, y in points) / n
    den = sum((x - mx) ** 2 for x, y in points)
    b = (sum((x - mx) * (y - my) for x, y in points) / den) if den else 0.
    return my - b * mx, b


MIN_FIT_POINTS = 3
# Scatter of the low flows around their line, times this, is the smallest
# excess that counts: a noisy baseline can't call a knee at knee_percent
NOISE_FACTOR = 2.


def excess_percent(points, fit_max):
    """Each point's force above the line through the EARLIER points at or
    below fit_max, in percent: [(flow, force, excess%)]. A point with fewer
    than MIN_FIT_POINTS earlier points to fit reads 0: a two-point line
    called 12 a knee at +5.0% on a run whose 8-10 step came in a little low
    (11-03 run 5)."""
    out = []
    for i, (f, v) in enumerate(points):
        low = [p for p in points[:i] if p[0] <= fit_max]
        if len(low) < MIN_FIT_POINTS:
            out.append((f, v, 0.))
            continue
        a, b = line_fit(low)
        trend = a + b * f
        out.append((f, v, (100. * (v - trend) / trend) if trend else 0.))
    return out


def baseline_scatter(points, fit_max):
    """Largest distance of a low-flow step from their line, in percent."""
    low = [p for p in points if p[0] <= fit_max]
    if len(low) < MIN_FIT_POINTS:
        return 0.
    a, b = line_fit(low)
    return max((abs(v - (a + b * f)) / (a + b * f) * 100.
                for f, v in low if a + b * f), default=0.)


def force_released(points, release_pct=10.):
    """The newest step pushed more but the force fell by release_pct."""
    if len(points) < 2:
        return False
    (f0, v0), (f1, v1) = points[-2:]
    return f1 > f0 and v0 > 0. and 100. * (v0 - v1) / v0 >= release_pct


def step_released(window, rest, release_pct=10.):
    """The force fell by release_pct from the start of a step to its end."""
    third = len(window) // 3
    if third < 3:
        return False
    first = abs(median(window[:third]) - rest)
    last = abs(median(window[-third:]) - rest)
    return first > 0. and 100. * (first - last) / first >= release_pct


def cap_from_knee(knee, margin, min_cap):
    return max(min_cap, math.floor((knee - margin) * 2.) / 2.)


def pick_cap(points, knee_pct=4., margin=3., fit_max=12., min_cap=4.,
             final=True):
    """From [(flow, force)] in ramp order: (cap, knee_flow, rows).

    knee_flow is where the force passes knee_pct above the low-flow line,
    placed between the two steps either side of the crossing (the bend is
    gradual, and reading it at whole steps moved the answer a step between
    two runs on the same filament, 11-03); None when the ramp never left its
    line. Force falling under the line by as much counts too, with the limit
    at the last step still on it: the filament is no longer being pushed
    through as commanded, which is no reason to call the hotend unlimited.
    cap is knee_flow less margin, down to the half, or None without a knee
    (no limit found in the ramp). A single step over the line is not a
    knee until the step after it is over as well, so one noisy step does
    not stop the ramp; with final=True (the ramp is over) a last step over
    the line counts on its own."""
    rows = excess_percent(points, fit_max)

    def needed(i):
        # Each step is judged against the scatter of the steps before it
        return max(knee_pct,
                   NOISE_FACTOR * baseline_scatter(points[:i], fit_max))

    knee = None
    prev = None
    for i, (f, v, ex) in enumerate(rows):
        need = needed(i)
        sign = 1. if ex > 0. else -1.
        if abs(ex) > need and prev is not None:
            confirmed = ((final and i + 1 >= len(rows))
                         or (i + 1 < len(rows)
                             and sign * rows[i + 1][2] > needed(i + 1)))
            if not confirmed:
                prev = (f, ex)
                continue
            pf, pex = prev
            if sign < 0.:
                knee = float(pf)
            elif ex > pex:
                knee = pf + (f - pf) * (need - pex) / (ex - pex)
            else:
                knee = float(f)
            knee = max(float(pf), min(float(f), knee))
            break
        prev = (f, ex)
    if knee is None:
        return None, None, rows
    return cap_from_knee(knee, margin, min_cap), round(knee, 2), rows


def usual_knee(knees):
    """Middle of the readings (the lower of two), None = no limit found."""
    order = sorted(knees, key=lambda k: math.inf if k is None else k)
    return order[(len(order) - 1) // 2] if order else None


def settled_knee(knees, at_least=3, drop=1.5):
    """(knee, True) from a filament's readings, newest last, or
    (newest, False) when that one has to stand alone: too few readings, or
    the newest well under the usual, which is a part-blocked nozzle, damp
    filament or another reel until later readings say otherwise."""
    now = knees[-1]
    if len(knees) < at_least:
        return now, False
    usual = usual_knee(knees)
    if now is not None and (usual is None or usual - now > drop):
        return now, False
    return usual, True


def file_pa_line(line):
    """(value, SMOOTH_TIME word or None) for a SET_PRESSURE_ADVANCE line
    that gives ADVANCE; None for every other line. SMOOTH_TIME is not what
    the print start test measures, so it stays."""
    words = line.split(';', 1)[0].split()
    if not words or words[0].upper() != 'SET_PRESSURE_ADVANCE':
        return None
    advance = None
    smooth = []
    for word in words[1:]:
        key, _, value = word.partition('=')
        if key.upper() == 'ADVANCE':
            try:
                advance = float(value)
            except ValueError:
                return None
        elif key.upper() == 'SMOOTH_TIME':
            smooth.append(word)
    if advance is None:
        return None
    return advance, smooth[0] if smooth else None


PA_SOURCES = {'PRINTER': 'printer', 'MEASURED': 'printer',
              'SLICER': 'slicer', 'FILE': 'slicer', 'AUTO': None}


class _FileLines:
    """Stands in for virtual_sdcard's gcode object, so the lines of the file
    being printed can be told apart from what macros send."""
    def __init__(self, delegate, owner):
        self._delegate = delegate
        self._owner = owner

    def __getattr__(self, name):
        return getattr(self._delegate, name)

    def run_script(self, script):
        line = self._owner.file_line(script)
        if line is None:
            return None
        return self._delegate.run_script(line)


class HarkFlowCal:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.gcode = self.printer.lookup_object('gcode')
        # From 8: the first auto run (11-03) read 6 low because the prime's
        # pressure had not relaxed, and a 2 s step is short for 6 mm^3/s
        self.flows = config.getfloatlist(
            'flows', (8., 10., 12., 14., 16., 18., 20., 22., 24., 27., 30.,
                      34., 38., 40.))
        # 3 s: with 2 s steps the pressure at 16+ mm^3/s was still climbing
        # when the step ended, so the ramp bent two steps late (11-03)
        self.step_time = config.getfloat('step_time', 3., minval=0.8,
                                         maxval=10.)
        # The first step starts from no pressure at all: give it this much
        # longer before its window opens (the second run read 8 at 60% of
        # its line)
        self.first_step_extra = config.getfloat('first_step_extra', 2.,
                                                minval=0.)
        # Gauge window: from settle after the step starts to just before it
        # ends
        self.settle = config.getfloat('settle', 0.9, minval=0.2)
        # Pause before the rest level is read (the prime that comes first
        # leaves pressure in the nozzle), and again after the ramp
        self.relax = config.getfloat('relax', 3., minval=0.6)
        # Where the force leaves the line by this much, between steps. The
        # steps under 14 scatter about 1% around their line; CR-PETG at
        # 250 C bends gently (14: 1-4%, 16: 3-4%, 18: 5-7%) and 4% put
        # three runs within 12-13.5 after the margin (11-03)
        self.knee_pct = config.getfloat('knee_percent', 4., above=0.)
        # Under the knee (mm^3/s): walls print with PA bursts and corners
        # above their steady flow, and K2 CR-PETG at 250 C printed gaps in
        # inner walls at 16 while its ramps pass 5% at 16.8-17.3 (11-03)
        self.margin = config.getfloat('margin', 3., minval=0.)
        # One reading of the same filament lands anywhere within about 1.5
        # of its usual (19 ramps of one PETG, 19-22 Dec 2026: 13.2-16.0; the
        # middle of five 14.1-14.9), so margin has to cover the reading too.
        # With history_min readings of the slot's filament at this
        # temperature the middle of the last history_size is used, less
        # history_margin. history_size 0 = each print's own reading only
        self.history_size = config.getint('history_size', 5, minval=0,
                                          maxval=25)
        self.history_min = config.getint('history_min', 3, minval=2)
        self.history_margin = config.getfloat('history_margin', 1.5,
                                              minval=0.)
        # A reading this far under the usual one counts on its own
        self.history_drop = config.getfloat('history_drop', 1.5, above=0.)
        self.fit_max = config.getfloat('fit_max_flow', 12., above=0.)
        self.min_cap = config.getfloat('min_cap', 4., above=0.)
        # A force loss this big, flow going up, stops the ramp at once
        self.release_pct = config.getfloat('release_percent', 10., above=0.)
        # Extruder acceleration for the steps (mm/s^2 of filament)
        self.e_accel = config.getfloat('extrude_accel', 2000., above=0.)
        self.last = {}
        # This print's max flow per CFS slot (None = no limit found), and the
        # slots already tested in it: each colour has its own
        self.print_caps = {}
        self.print_tested = []
        # The print-start switches, kept across restarts in
        # hark_flow_cal.json next to the config; None until one is used, so
        # START_PRINT falls back to the macro's variable_on_print_start
        config_file = self.printer.get_start_args().get('config_file', '')
        self.state_path = config.get(
            'state_path',
            os.path.join(os.path.dirname(config_file)
                         or '/mnt/UDISK/printer_data_mainline/config',
                         'hark_flow_cal.json'))
        self.switches = self._load_switches()
        self.history_path = os.path.join(os.path.dirname(self.state_path),
                                         'hark_flow_history.json')
        self.history = self._load_history()
        # Set once this print's PA has been measured and saved: the sliced
        # file's own PA is then ignored (file 0454, 11-09, set 0.05 straight
        # after START_PRINT and undid the test). None = the file decides
        self.hold_slot = None
        self.file_pa = {}
        # PA_SOURCE: whose pressure advance a print uses. 'printer' = the
        # slot's own, 'slicer' = the file's, None (auto) = the slot's only in
        # a print that measured or confirmed it. The saved switch, unless
        # START_PRINT PA_SOURCE= chose for this print
        self.print_source = None
        self.pa_free = False
        self.printer.register_event_handler('klippy:ready', self._ready)
        self.gcode.register_command(
            'PA_HOLD_MEASURED', self.cmd_PA_HOLD_MEASURED,
            desc="Ignore the file's pressure advance this print: SLOT=A-D, "
                 "no SLOT to stop")
        self.gcode.register_command(
            'PA_SOURCE', self.cmd_PA_SOURCE,
            desc="Whose pressure advance prints use: USE=PRINTER, SLICER or "
                 "AUTO; PRINT=1 for this print only")
        self.gcode.register_command(
            'FLOW_CAL_RUN', self.cmd_FLOW_CAL_RUN,
            desc="Step the flow up at the chute and find the melt limit")
        self.gcode.register_command(
            'FLOW_CAP_SLOT', self.cmd_FLOW_CAP_SLOT,
            desc="Use the max flow measured for a slot in this print: "
                 "SLOT=A-D, TESTED=1 marks it tested, RESET=1 forgets all")
        self.gcode.register_command(
            'FLOW_CAL_AUTO', self.cmd_FLOW_CAL_AUTO,
            desc="Max flow test at every print start: ENABLE=1 or 0")
        self.gcode.register_command(
            'PA_CAL_AUTO', self.cmd_PA_CAL_AUTO,
            desc="Pressure advance test at every print start: ENABLE=1 or 0")

    def _ready(self):
        v_sd = self.printer.lookup_object('virtual_sdcard', None)
        if v_sd is not None:
            v_sd.gcode = _FileLines(v_sd.gcode, self)

    def cmd_PA_HOLD_MEASURED(self, gcmd):
        slot = gcmd.get('SLOT', None)
        self.hold_slot = slot.upper() if slot else None
        self.file_pa = {}
        self.pa_free = False
        if slot is None:
            # A new print
            self.print_source = None

    def pa_source(self):
        """'printer', 'slicer' or None (auto) for the print running now."""
        if self.print_source is not None:
            return PA_SOURCES[self.print_source]
        return self.switches.get('pa_source')

    def cmd_PA_SOURCE(self, gcmd):
        use = gcmd.get('USE', None)
        once = gcmd.get_int('PRINT', 0, minval=0, maxval=1)
        if use is not None:
            use = use.strip().upper()
            if use not in PA_SOURCES:
                raise gcmd.error("PA_SOURCE: USE=%s is not known, use PRINTER,"
                                 " SLICER or AUTO" % (use,))
            if once:
                self.print_source = use
            else:
                self._save_switch(gcmd, 'pa_source', PA_SOURCES[use])
        gcmd.respond_info("Pressure advance%s: %s" % (
            " for this print" if self.print_source is not None else "",
            {'printer': "the printer's own value for each slot; the sliced "
                        "file's is ignored (a slot with none saved uses the "
                        "file's)",
             'slicer': "the sliced file's value (a file that sets none uses "
                       "the slot's)",
             None: "the slot's value when the print measured it, else the "
                   "sliced file's"}[self.pa_source()]))

    def _current_slot(self):
        cfs = self.printer.lookup_object('k2_cfs', None)
        if cfs is None:
            return self.hold_slot
        status = cfs.get_status(self.reactor.monotonic())
        return (status.get('active_slot') or status.get('feed_slot')
                or self.hold_slot)

    def _slot_pa(self, slot):
        slots = self.printer.lookup_object('hark_cfs_slots', None)
        if slots is None:
            return 0.
        return slots.slots.get(slot, {}).get('pressure_advance') or 0.

    def file_line(self, line):
        """The line to run for this line of the printing file, None for
        none. The slot's own PA replaces the file's while the file sets one
        fixed value per slot, so after a colour change the new slot's saved
        PA is set, not the old slot's kept. A slot with no PA saved keeps
        the file's, and a file whose value changes within a slot is a PA
        test or adaptive PA, which must run as sliced."""
        source = self.pa_source()
        if (self.pa_free or source == 'slicer'
                or (self.hold_slot is None and source is None)):
            return line
        parsed = file_pa_line(line)
        if parsed is None:
            return line
        value, smooth = parsed
        # No CFS slot in use = the rear spool, slot E
        slot = self._current_slot() or 'E'
        pa = self._slot_pa(slot)
        if pa <= 0.:
            return line
        seen = self.file_pa.get(slot)
        if seen is not None and abs(seen - value) > 1e-6:
            self.hold_slot = None
            self.file_pa = {}
            self.pa_free = True
            self.gcode.respond_info(
                "This file changes pressure advance as it prints (a PA test "
                "or adaptive PA), so its own values are used from here")
            return line
        if seen is None:
            self.file_pa[slot] = value
            self.gcode.respond_info(
                "Slot %s: keeping pressure advance %.4f, ignoring the "
                "slicer's %.4f (PA_SOURCE USE=SLICER to use the slicer's)"
                % (slot, pa, value))
        return "SET_PRESSURE_ADVANCE ADVANCE=%.4f%s" % (
            pa, (" " + smooth) if smooth else "")

    def _load_switches(self):
        try:
            with open(self.state_path) as f:
                data = json.load(f)
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        switches = {k: int(data[k]) for k in ('auto', 'pa_auto')
                    if data.get(k) in (0, 1)}
        if data.get('pa_source') in ('printer', 'slicer'):
            switches['pa_source'] = data['pa_source']
        return switches

    def _load_history(self):
        try:
            with open(self.history_path) as f:
                data = json.load(f)
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        # {slot: {'filament': [...], 'knees': [...]}}
        res = {}
        for slot, rec in data.items():
            if (isinstance(rec, dict) and isinstance(rec.get('knees'), list)
                    and all(k is None or (type(k) in (int, float) and k > 0.)
                            for k in rec['knees'])):
                res[slot] = {'filament': rec.get('filament'),
                             'knees': rec['knees']}
        return res

    def _filament(self, slot, temperature):
        """What the readings belong to: another filament, colour or
        temperature in the slot starts again."""
        slots = self.printer.lookup_object('hark_cfs_slots', None)
        rec = slots.slots.get(slot) if slots is not None and slot else None
        if not rec:
            return None
        return [str(rec.get(k) or '') for k in (
            'filament', 'type', 'brand', 'name', 'color')] + [
                int(round(temperature))]

    def _add_reading(self, slot, filament, knee):
        rec = self.history.get(slot)
        if rec is None or rec['filament'] != filament:
            rec = {'filament': filament, 'knees': []}
        knees = (rec['knees'] + [knee])[-self.history_size:]
        self.history[slot] = {'filament': filament, 'knees': knees}
        from . import hark_file_writer
        hark_file_writer.lookup_writer(self.printer).write(
            self.history_path, json.dumps(self.history))
        return knees

    def _set_switch(self, gcmd, key):
        on = gcmd.get_int('ENABLE', 1, minval=0, maxval=1)
        self._save_switch(gcmd, key, on)
        return on

    def _save_switch(self, gcmd, key, value):
        switches = dict(self.switches)
        switches[key] = value
        try:
            tmp = self.state_path + '.tmp'
            with open(tmp, 'w') as f:
                json.dump(switches, f)
            os.replace(tmp, self.state_path)
        except OSError as e:
            raise gcmd.error("Could not save the setting: %s" % (e,))
        self.switches = switches

    def cmd_FLOW_CAP_SLOT(self, gcmd):
        if gcmd.get_int('RESET', 0, minval=0, maxval=1):
            self.print_caps = {}
            self.print_tested = []
            return
        slot = gcmd.get('SLOT').upper()
        if gcmd.get_int('TESTED', 0, minval=0, maxval=1):
            if slot not in self.print_tested:
                self.print_tested = self.print_tested + [slot]
            return
        if not self.print_caps:
            return
        if slot in self.print_caps:
            cap = self.print_caps[slot]
        else:
            # Its test failed: the lowest of the others is the safe one
            cap = min((c for c in self.print_caps.values() if c is not None),
                      default=None)
        self.gcode.run_script_from_command("SET_MAX_FLOW FLOW=%.1f"
                                           % (cap or 0.,))

    def cmd_FLOW_CAL_AUTO(self, gcmd):
        on = self._set_switch(gcmd, 'auto')
        gcmd.respond_info("Max flow test at print start: %s"
                          % ("ON" if on else "OFF"))

    def cmd_PA_CAL_AUTO(self, gcmd):
        on = self._set_switch(gcmd, 'pa_auto')
        gcmd.respond_info("Pressure advance test at print start: %s%s"
                          % ("ON" if on else "OFF",
                             " (each result is saved over the slot's "
                             "pressure advance)" if on else ""))

    def get_status(self, eventtime):
        return {'last': dict(self.last),
                'print_caps': dict(self.print_caps),
                'print_tested': list(self.print_tested),
                'auto': self.switches.get('auto'),
                'pa_auto': self.switches.get('pa_auto'),
                'pa_source': self.pa_source() or 'auto'}

    # --- gauge samples ---
    def _collector(self):
        state = {'samples': [], 'on': True}

        def on_data(msg):
            if not state['on']:
                return False
            data = msg.get('data')
            if data:
                state['samples'].extend(data)
            return True
        return state, on_data

    def _wait_samples(self, state, until, timeout=1.5):
        deadline = self.reactor.monotonic() + timeout
        while self.reactor.monotonic() < deadline:
            if state['samples'] and state['samples'][-1][0] >= until:
                return True
            self.reactor.pause(self.reactor.monotonic() + 0.05)
        return False

    @staticmethod
    def _window(samples, start, end):
        return [v for t, v in samples if start <= t < end]

    def _rest_level(self, toolhead, state, relax):
        """(print time, median gauge level) over the last 0.6 s of a relax
        pause."""
        toolhead.wait_moves()
        self.reactor.pause(self.reactor.monotonic() + relax)
        end = toolhead.get_last_move_time()
        self._wait_samples(state, end - 0.1)
        level = median(self._window(state['samples'], end - 0.7, end - 0.05))
        logging.info("hark_flow_cal: rest t=%.2f level=%s", end, level)
        return end, level

    @staticmethod
    def _forces(levels, rests):
        """Force per step: the step's gauge level less the rest level, the
        rest taken as drifting linearly between the readings in `rests`
        [(print time, level)] and flat beyond the last one (the hot gauge
        moved 2-5% of a step's force over a ramp, 11-03)."""
        rests = [(t, r) for t, r in rests if r is not None]
        out = []
        for flow, t, level in levels:
            r = rests[0][1]
            for (t0, r0), (t1, r1) in zip(rests, rests[1:]):
                if t <= t0:
                    break
                r = r1 if t >= t1 or t1 <= t0 else \
                    r0 + (r1 - r0) * (t - t0) / (t1 - t0)
            out.append((flow, abs(level - r)))
        return out

    def _save_windows(self, windows, points):
        """The raw gauge readings of every step, one file per ramp
        (flowcal_<time>.csv beside the PA logs), so a ramp can be checked
        against what the gauge really did."""
        try:
            config_file = self.printer.get_start_args().get('config_file', '')
            log_dir = os.path.join(os.path.dirname(config_file), 'pa_logs')
            os.makedirs(log_dir, exist_ok=True)
            path = os.path.join(
                log_dir, time.strftime('flowcal_%Y%m%d_%H%M%S.csv'))
            force = dict(points)
            with open(path, 'w') as f:
                f.write('flow,force,index,reading\n')
                for flow, window in windows:
                    for i, v in enumerate(window):
                        f.write('%g,%.0f,%d,%.0f\n' % (
                            flow, force.get(flow, 0.), i, v))
        except Exception:
            logging.exception("hark_flow_cal: raw step readings not saved")

    def cmd_FLOW_CAL_RUN(self, gcmd):
        flows_param = gcmd.get('FLOWS', None)
        try:
            flows = ([float(f) for f in flows_param.split(',')] if flows_param
                     else list(self.flows))
        except ValueError:
            raise gcmd.error("FLOWS must be numbers separated by commas,"
                             " e.g. FLOWS=6,8,10")
        if not flows or min(flows) <= 0.:
            raise gcmd.error("FLOWS must all be above 0")
        step_time = gcmd.get_float('STEP_TIME', self.step_time, minval=0.8,
                                   maxval=10.)
        knee_pct = gcmd.get_float('KNEE', self.knee_pct, above=0.)
        margin = gcmd.get_float('MARGIN', self.margin, minval=0.)
        settle = gcmd.get_float('SETTLE', self.settle, minval=0.2)
        relax = gcmd.get_float('RELAX', self.relax, minval=0.6)
        apply = gcmd.get_int('APPLY', 0, minval=0, maxval=1)
        if settle >= step_time - 0.2:
            raise gcmd.error("SETTLE must leave at least 0.2 s of the step")
        gauge = self.printer.lookup_object('pa_pressure_log', None)
        if gauge is None:
            raise gcmd.error("FLOW_CAL_RUN needs [pa_pressure_log]")
        toolhead = self.printer.lookup_object('toolhead')
        extruder = toolhead.get_extruder()
        if not extruder.get_heater().can_extrude:
            raise gcmd.error("Nozzle too cold for FLOW_CAL_RUN")
        area = math.pi * (extruder.filament_diameter * .5) ** 2
        tpos = toolhead.get_position()
        X, Y, Z = tpos[:3]
        E = tpos[3]
        state, on_data = self._collector()
        gauge.get_load_cell().add_client(on_data)
        prev_accel = extruder.set_extrude_only_accel_limit(self.e_accel)
        points = []
        levels = []             # (flow, window mid print time, level)
        windows = []            # (flow, gauge window) per step read
        rests = []              # (print time, level) rest readings
        measured = []           # flows read so far
        cap = knee = released = None
        rows = []
        stopped_early = False

        def measure(flow, extra):
            """One step. Returns the gauge window, or None without one."""
            nonlocal E
            velocity = flow / area
            start = toolhead.get_last_move_time()
            E += velocity * (step_time + extra)
            toolhead.move([X, Y, Z, E], velocity)
            toolhead.wait_moves()
            end = toolhead.get_last_move_time()
            self._wait_samples(state, end)
            window = self._window(state['samples'],
                                  start + settle + extra, end - 0.05)
            level = median(window)
            if level is None:
                gcmd.respond_info("Flow %.0f: no gauge samples in the "
                                  "window, skipped" % (flow,))
                return None
            levels.append((flow, 0.5 * (start + settle + extra + end), level))
            windows.append((flow, window))
            third = max(1, len(window) // 3)
            logging.info("hark_flow_cal: step %g t=%.2f level=%.0f "
                         "first=%.0f last=%.0f n=%d", flow, start, level,
                         median(window[:third]), median(window[-third:]),
                         len(window))
            if flow not in measured:
                measured.append(flow)
            return window

        try:
            # Rest level once the prime's pressure has relaxed
            rests.append(self._rest_level(toolhead, state, relax))
            if rests[0][1] is None:
                raise gcmd.error("No gauge samples: is the strain gauge "
                                 "streaming?")
            # One continuous ramp, up to a confirmed knee (two steps off the
            # line), a loss of force, or the top of the flows
            ramp_cap = ramp_knee = None
            for idx, flow in enumerate(flows):
                window = measure(flow,
                                 self.first_step_extra if idx == 0 else 0.)
                if window is None:
                    continue
                points = self._forces(levels, rests)
                if (force_released(points, self.release_pct)
                        or step_released(window, rests[-1][1],
                                         self.release_pct)):
                    released = flow
                    break
                ramp_cap, ramp_knee, rows = pick_cap(
                    points, knee_pct, margin, self.fit_max, self.min_cap,
                    final=False)
                if ramp_knee is not None:
                    break
            stopped_early = flow != flows[-1]
            # Rest again: the hot gauge drifts, and the forces are taken
            # against a rest that moves linearly between the two readings.
            rests.append(self._rest_level(toolhead, state, relax))
            points = self._forces(levels, rests)
            cap, knee, rows = pick_cap(points, knee_pct, margin, self.fit_max,
                                       self.min_cap, final=True)
            if released is not None:
                below = [f for f in measured if f < released]
                knee = below[-1] if below else released
                cap = cap_from_knee(knee, margin, self.min_cap)
            elif knee is None and ramp_knee is not None:
                # The ramp has stopped and can't be resumed: keep what it saw
                cap, knee = ramp_cap, ramp_knee
        finally:
            state['on'] = False
            extruder.set_extrude_only_accel_limit(prev_accel)
            toolhead.wait_moves()
            toolhead.set_position(tpos)
        temperature = round(extruder.get_heater().get_status(
            self.reactor.monotonic()).get('target', 0.))
        # A run with settings of its own is a test, not one of the readings.
        # Nor is a loss of force: that is a fault, and counts by itself
        own = any(gcmd.get(k, None) is not None for k in (
            'FLOWS', 'STEP_TIME', 'KNEE', 'MARGIN', 'SETTLE', 'RELAX'))
        knees, usual, settled = [], None, False
        # The macros name the slot: in a colour change the box can still
        # report the one before
        slot = (gcmd.get('SLOT', None) or self._current_slot() or '').upper()
        filament = self._filament(slot, temperature)
        if (self.history_size and filament and not own and released is None
                and len(points) >= MIN_FIT_POINTS):
            knees = self._add_reading(slot, filament, knee)
            usual, settled = settled_knee(knees, self.history_min,
                                          self.history_drop)
            if settled:
                cap = (None if usual is None else cap_from_knee(
                    usual, self.history_margin, self.min_cap))
        rest = rests[0][1] if rests else None
        rest_end = rests[-1][1] if len(rests) > 1 else None
        stamp = round(toolhead.get_last_move_time(), 1)
        lines = ["flow  force   above the %g-and-under line" % (self.fit_max,)]
        for f, v, ex in rows:
            lines.append("%4.0f  %7.0f  %+5.1f%%" % (f, v, ex))
        top = points[-1][0] if points else 0.
        if released is not None:
            verdict = ("force dropped at %.0f mm^3/s (the filament stopped "
                       "being pushed through); max flow %.1f mm^3/s "
                       "(%g under %g)" % (released, cap, margin, knee))
        elif knee is None:
            verdict = ("no melt limit found up to %.0f mm^3/s (the ramp "
                       "stayed within %.0f%% of a straight line), so at "
                       "least that much, no cap needed" % (top, knee_pct))
        else:
            verdict = ("force leaves the line by %g%% at %.1f mm^3/s; "
                       "max flow %.1f mm^3/s (%g under)" % (
                           knee_pct, knee, cap, margin))
        if settled:
            verdict = "%s this time; slot %s's last %d readings: %s" % (
                "no melt limit found up to %.0f mm^3/s" % (top,)
                if knee is None else "force leaves the line by %g%% at %.1f "
                "mm^3/s" % (knee_pct, knee), slot, len(knees),
                "no cap needed" if cap is None else
                "usually %.1f; max flow %.1f mm^3/s (%g under)"
                % (usual, cap, self.history_margin))
        elif len(knees) >= self.history_min:
            verdict += (". That is well under this filament's usual%s, so it "
                        "counts by itself: check for a part-blocked nozzle "
                        "or damp filament" % (
                            "" if usual_knee(knees) is None
                            else " %.1f" % (usual_knee(knees),)))
        self.last = {'cap': cap, 'knee': knee, 'knee_percent': knee_pct,
                     'released': released,
                     'at_least': top if cap is None else None,
                     'points': [(f, round(v)) for f, v in points],
                     'excess': [round(ex, 1) for f, v, ex in rows],
                     'rest': rest, 'rest_end': rest_end, 'applied': 0,
                     'stamp': stamp, 'temperature': temperature,
                     'readings': list(knees), 'settled': int(settled)}
        drift = ""
        if rest is not None and rest_end is not None and points:
            drift = "\nrest level moved %+.0f over the ramp (%.0f%% of the" \
                    " last step's force; the forces above allow for it)" % (
                        rest_end - rest,
                        100. * abs(rest_end - rest) / max(1., points[-1][1]))
        self._save_windows(windows, points)
        gcmd.respond_info("Flow calibration: %s\n%s%s%s" % (
            verdict, "\n".join(lines),
            "\n(stopped early at the knee)" if stopped_early else "", drift))
        if apply and (cap is not None or len(points) >= MIN_FIT_POINTS):
            # No limit found: take off the cap of the colour before
            self.gcode.run_script_from_command("SET_MAX_FLOW FLOW=%.1f"
                                               % (cap or 0.,))
            self.last['applied'] = int(cap is not None)
            if slot:
                self.print_caps[slot] = cap
                if slot not in self.print_tested:
                    self.print_tested = self.print_tested + [slot]
        logging.info("hark_flow_cal: %s points=%s", verdict, points)


def load_config(config):
    return HarkFlowCal(config)
