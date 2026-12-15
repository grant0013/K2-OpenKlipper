# Shaper health check: a two-minute shake that says whether the input shaper
# still fits the machine.
#
# Why (K2, 3 Dec 2026): walls rang although the shaper had been calibrated
# five weeks before. Measured again, Y's resonance had moved from 43.5 to
# 46.5 Hz, X had grown a second peak at 64 Hz, and the machine's damping was
# 0.057 where the shaper assumed Klipper's default 0.1. Nothing had flagged
# any of it. Re-picked by measurement (shake with the shaper ON, compare the
# vibration left over) the walls moved about 40% less.
#
# SHAPER_CHECK shakes each axis twice over a narrow band: once with the
# shaper off (where the resonance is) and once with it on (what the shaper
# leaves behind), and compares both with the baseline stored the last time
# the shaper was known good:
#
#   SHAPER_CHECK [AXIS=X|Y] [BASELINE=1]
#
#   * peak moved by peak_shift or more          -> the resonance has moved
#   * left-over vibration up by residual_warn   -> the shaper fits worse
#
# BASELINE=1 stores this run as the reference (do it right after a shaper
# calibration). The baseline remembers the shaper it was taken with, and a
# check against a different shaper says so instead of comparing. Results go
# to hark_shaper_check.json next to the config (baseline + the last runs).
#
# "Left-over vibration" is the shaped sweep's acceleration spectrum weighted
# by 1/f^4 (so it follows the nozzle's movement, which is what shows on a
# wall) and summed over the band; the figure reported is its square root
# against the baseline's, i.e. movement relative to the baseline.
#
# Copyright (C) 2026  Hark Tech
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import csv
import json
import logging
import math
import os
import time

AXES = ('x', 'y')
HISTORY = 30


def read_psd(path, axis):
    """[(freq, psd of that axis)] from a TEST_RESONANCES resonances CSV."""
    rows = []
    with open(path) as f:
        for row in csv.DictReader(f):
            try:
                rows.append((float(row['freq']), float(row['psd_' + axis])))
            except (KeyError, ValueError):
                continue
    return rows


def band(rows, lo, hi):
    return [(f, p) for f, p in rows if lo <= f <= hi]


def find_peaks(rows, min_ratio=0.3, min_gap=5.):
    """Peaks of the spectrum, strongest first: (freq, psd). The frequency is
    refined between bins with a parabola through the log of the three bins
    around the top (the bins are about 1.5 Hz apart)."""
    found = []
    for i in range(1, len(rows) - 1):
        f, p = rows[i]
        if p <= 0. or p < rows[i - 1][1] or p < rows[i + 1][1]:
            continue
        a, c = rows[i - 1][1], rows[i + 1][1]
        step = rows[i + 1][0] - f
        if a > 0. and c > 0.:
            la, lb, lc = math.log(a), math.log(p), math.log(c)
            den = la - 2. * lb + lc
            if den < 0.:
                f += 0.5 * (la - lc) / den * step
        found.append((f, p))
    found.sort(key=lambda fp: -fp[1])
    peaks = []
    for f, p in found:
        if not peaks:
            peaks.append((f, p))
        elif (p >= min_ratio * peaks[0][1]
              and all(abs(f - pf) >= min_gap for pf, pp in peaks)):
            peaks.append((f, p))
    return peaks


def movement(rows):
    """Acceleration spectrum weighted to displacement and summed."""
    return sum(p / f ** 4 for f, p in rows if f > 0.)


def analyse(unshaped, shaped, lo, hi):
    u, s = band(unshaped, lo, hi), band(shaped, lo, hi)
    if len(u) < 5 or len(s) < 5:
        return None
    peaks = find_peaks(u)
    return {'peaks': [round(f, 1) for f, p in peaks[:3]],
            'peak': round(peaks[0][0], 2) if peaks else None,
            'left': movement(s), 'raw': movement(u)}


def compare(now, base, peak_shift, residual_warn):
    """(verdict, [lines]) for one axis against its baseline."""
    lines = []
    verdict = 'ok'
    if now['peak'] and base.get('peak'):
        shift = (now['peak'] - base['peak']) / base['peak']
        lines.append("resonance %.1f Hz (baseline %.1f Hz, %+.1f%%)"
                     % (now['peak'], base['peak'], 100. * shift))
        if abs(shift) >= peak_shift:
            verdict = 'moved'
    extra = [f for f in now['peaks'][1:]
             if all(abs(f - b) >= 4. for b in base.get('peaks', []))]
    if extra:
        lines.append("new peak at %s Hz" % (", ".join("%.0f" % f
                                                      for f in extra),))
        verdict = 'moved'
    if base.get('left'):
        ratio = math.sqrt(now['left'] / base['left'])
        lines.append("left-over vibration %.0f%% of the baseline"
                     % (100. * ratio,))
        if ratio >= residual_warn:
            verdict = 'worse' if verdict == 'ok' else verdict
    if now['raw']:
        lines.append("the shaper removes %.0f%% of the movement"
                     % (100. * (1. - math.sqrt(now['left'] / now['raw'])),))
    return verdict, lines


class HarkShaperCheck:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.gcode = self.printer.lookup_object('gcode')
        self.freq_start = config.getfloat('freq_start', 30., above=0.)
        self.freq_end = config.getfloat('freq_end', 90.,
                                        above=self.freq_start)
        self.hz_per_sec = config.getfloat('hz_per_sec', 2., above=0.,
                                          maxval=4.)
        self.peak_shift = config.getfloat('peak_shift', 0.05, above=0.)
        self.residual_warn = config.getfloat('residual_warn', 1.3, above=1.)
        # Run when the axes are not homed (this printer's own way of homing
        # without touching the bed); empty = refuse and say so
        self.home_gcode = config.get('home_gcode', '')
        config_file = self.printer.get_start_args().get('config_file', '')
        self.state_path = os.path.join(os.path.dirname(config_file),
                                       'hark_shaper_check.json')
        self.state = self._load()
        self.last = {}
        self.gcode.register_command(
            'SHAPER_CHECK', self.cmd_SHAPER_CHECK,
            desc="Shake X and Y for about two minutes and compare the "
                 "input shaper with its baseline (BASELINE=1 stores one)")

    # --- state ---
    def _load(self):
        try:
            with open(self.state_path) as f:
                data = json.load(f)
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        data.setdefault('baseline', {})
        data.setdefault('history', [])
        return data

    def _save(self):
        tmp = self.state_path + '.tmp'
        with open(tmp, 'w') as f:
            json.dump(self.state, f, indent=1)
        os.replace(tmp, self.state_path)

    def _shaper(self, axis):
        """The live shaper of an axis as 'type freq damping'."""
        shaper = self.printer.lookup_object('input_shaper', None)
        if shaper is None:
            return None
        for sh in shaper.get_shapers():
            if sh.axis == axis:
                p = sh.params
                return "%s %.1f Hz damping %.3f" % (
                    p.shaper_type, p.shaper_freq, p.damping_ratio)
        return None

    # --- the test ---
    def _sweep(self, axis, shaped, tag):
        name = "shchk%s%s" % ('s' if shaped else 'u', tag)
        self.gcode.run_script_from_command(
            "TEST_RESONANCES AXIS=%s OUTPUT=resonances NAME=%s "
            "FREQ_START=%.1f FREQ_END=%.1f HZ_PER_SEC=%.2f INPUT_SHAPING=%d"
            % (axis.upper(), name, self.freq_start, self.freq_end,
               self.hz_per_sec, 1 if shaped else 0))
        path = os.path.join("/tmp", "resonances_%s_%s.csv" % (axis, name))
        try:
            return read_psd(path, axis)
        finally:
            try:
                os.remove(path)
            except OSError:
                pass

    def cmd_SHAPER_CHECK(self, gcmd):
        state = self.printer.lookup_object('print_stats').get_status(
            self.printer.get_reactor().monotonic()).get('state')
        if state in ('printing', 'paused'):
            raise gcmd.error("SHAPER_CHECK is only for when nothing is "
                             "printing")
        if self.printer.lookup_object('resonance_tester', None) is None:
            raise gcmd.error("SHAPER_CHECK needs [resonance_tester] and an "
                             "accelerometer")
        want = gcmd.get('AXIS', '').lower()
        if want and want not in AXES:
            raise gcmd.error("AXIS must be X or Y (or leave it out for "
                             "both)")
        axes = [want] if want else list(AXES)
        baseline = gcmd.get_int('BASELINE', 0, minval=0, maxval=1)
        toolhead = self.printer.lookup_object('toolhead')
        homed = toolhead.get_status(
            self.printer.get_reactor().monotonic())['homed_axes']
        if not all(a in homed for a in 'xyz'):
            if not self.home_gcode:
                raise gcmd.error("SHAPER_CHECK needs X, Y and Z homed")
            self.gcode.run_script_from_command(self.home_gcode)
        gcmd.respond_info("Shaper check: shaking %s, about %.0f s"
                          % (" and ".join(a.upper() for a in axes),
                             len(axes) * 2. * (
                                 (self.freq_end - self.freq_start)
                                 / self.hz_per_sec + 8.)))
        tag = time.strftime('%H%M%S')
        stamp = time.strftime('%Y-%m-%d %H:%M')
        result = {'date': stamp, 'axes': {}}
        lines = []
        worst = 'ok'
        for axis in axes:
            unshaped = self._sweep(axis, False, tag)
            shaped = self._sweep(axis, True, tag)
            now = analyse(unshaped, shaped, self.freq_start, self.freq_end)
            if now is None:
                raise gcmd.error("Shaper check: no data for %s (is the "
                                 "accelerometer answering?)" % axis.upper())
            now['shaper'] = self._shaper(axis)
            result['axes'][axis] = now
            base = self.state['baseline'].get(axis)
            head = "%s (%s):" % (axis.upper(), now['shaper'] or "no shaper")
            if baseline or not base:
                lines.append("%s resonance %.1f Hz%s, the shaper removes "
                             "%.0f%% of the movement" % (
                                 head, now['peak'] or 0.,
                                 (" (also %s Hz)" % ", ".join(
                                     "%.0f" % f for f in now['peaks'][1:]))
                                 if len(now['peaks']) > 1 else "",
                                 100. * (1. - math.sqrt(
                                     now['left'] / now['raw']))
                                 if now['raw'] else 0.))
                now['verdict'] = 'baseline' if baseline else 'no baseline'
                continue
            if base.get('shaper') != now['shaper']:
                lines.append("%s the shaper has changed since the baseline "
                             "(%s on %s): nothing to compare with. Run "
                             "SHAPER_CHECK BASELINE=1 once it is right."
                             % (head, base.get('shaper'),
                                base.get('date', '?')))
                now['verdict'] = 'shaper changed'
                continue
            verdict, detail = compare(now, base, self.peak_shift,
                                      self.residual_warn)
            now['verdict'] = verdict
            lines.append("%s %s. %s" % (
                head, {'ok': "OK", 'moved': "RESONANCE MOVED",
                       'worse': "SHAPER FITS WORSE"}[verdict],
                "; ".join(detail)))
            if verdict != 'ok':
                worst = verdict
        if baseline:
            for axis in axes:
                entry = dict(result['axes'][axis])
                entry['date'] = stamp
                self.state['baseline'][axis] = entry
            lines.append("Stored as the baseline.")
        elif worst != 'ok':
            lines.append("The input shaper needs calibrating again "
                         "(AXES_SHAPER_CALIBRATION, then SHAPER_CHECK "
                         "BASELINE=1).")
        elif all(a in self.state['baseline'] for a in axes):
            lines.append("The input shaper still fits.")
        else:
            lines.append("No baseline yet: SHAPER_CHECK BASELINE=1 stores "
                         "one.")
        self.last = result
        self.state['history'].append(result)
        del self.state['history'][:-HISTORY]
        try:
            self._save()
        except OSError as e:
            lines.append("(could not save the result: %s)" % (e,))
        logging.info("hark_shaper_check: %s", " | ".join(lines))
        gcmd.respond_info("Shaper check\n" + "\n".join(lines))

    def get_status(self, eventtime):
        last = self.last or (self.state['history'][-1]
                             if self.state['history'] else {})
        return {
            'last_date': last.get('date'),
            'last': dict((a, d.get('verdict'))
                         for a, d in last.get('axes', {}).items()),
            'baseline_date': dict((a, d.get('date'))
                                  for a, d in
                                  self.state['baseline'].items())}


def load_config(config):
    return HarkShaperCheck(config)
