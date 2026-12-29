# Pressure Advance calibration and tuning module
#
# Copyright (C) 2026  Dmitry Butyugin <dmbutyugin@google.com>
#
# This file may be distributed under the terms of the GNU GPLv3 license.
# K2 OpenKlipper: adds the max_fit_mse, segment_jitter, max_start_gap,
# fit_all_steps and max_fit_error options for the K2's burst-sampled nozzle
# gauge, and FlowModel (pressure advance that depends on the flow).

import bisect, collections, hashlib, importlib, json, logging, math
import multiprocessing, os, time, traceback
import chelper, mathutil, queuelogger


MoveData = collections.namedtuple(
    'MoveData', ('print_time', 'move_t', 'start_v', 'accel'))

FitResult = collections.namedtuple(
    'FitResult', ('tau', 'status', 'mse', 'n_evals', 'n_fits', 'solutions'))

WindowData = collections.namedtuple(
    'WindowData', ('velocity', 'times', 'data', 'accel', 'idx', 'start'),
    defaults=(None,))  # start: only used by _fit_steps_together

JointFit = collections.namedtuple(
    'JointFit', ('tau', 'error', 'B', 'noise', 'n_steps', 'status'))

PATestVelocityResult = collections.namedtuple(
    'PATestVelocityResult', ('velocity', 'overshoot', 'ratios', 'n_overshoot'))

PATestResult = collections.namedtuple(
    'PATestResult', ('pressure_advance', 'overshoot', 'vel_results'))


PA_WARNING_LOW = 0.005  # warn if PA is below this (possible detection issue)
FORCE_EPS = 1e-5        # effective zero force signal
ACCEL_DURATION_SMOOTH_TIME_MULT = 1. # accel duration, in smooth_time units


class IntParam:
    def __init__(self, config, name, default=None, minval=None, maxval=None):
        self.name = name.upper()
        self._minval = minval
        self._maxval = maxval
        if default is None:
            self.config_value = config.getint(
                name, minval=self._minval, maxval=self._maxval)
        else:
            self.config_value = config.getint(
                name, default, minval=self._minval, maxval=self._maxval)
    def get(self, gcmd):
        return self.config_value if gcmd is None else \
                gcmd.get_int(self.name, self.config_value,
                             minval=self._minval, maxval=self._maxval)


class FloatParam:
    def __init__(self, config, name, default=None, minval=None, maxval=None,
                 above=None, below=None):
        self.name = name.upper()
        self._minval = minval
        self._maxval = maxval
        self._above = above
        self._below = below
        if default is None:
            self.config_value = config.getfloat(
                name, minval=self._minval, maxval=self._maxval,
                above=self._above, below=self._below)
        else:
            self.config_value = config.getfloat(
                name, default, minval=self._minval, maxval=self._maxval,
                above=self._above, below=self._below)
    def get(self, gcmd):
        return self.config_value if gcmd is None else \
                gcmd.get_float(self.name, self.config_value,
                               minval=self._minval, maxval=self._maxval,
                               above=self._above, below=self._below)


class PACalibrationExtruderTest:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.slow_flow = FloatParam(config, 'slow_flow', 2., above=0.)
        self.high_flow = FloatParam(config, 'high_flow', above=0.)
        self.purge_length = FloatParam(config, 'purge_length', above=0.)
        self.segment_time = FloatParam(config, 'segment_time', 0.5, above=0.)
        self.test_repetitions = IntParam(config, 'test_repetitions', 10,
                                         minval=1)
        # K2 OpenKlipper: vary each segment's length by up to segment_jitter
        # seconds so the flow steps land at different points of a sensor
        # that samples in bursts (the K2 gauge records 50 ms, then is read
        # back for about as long); 0 = equal segments as upstream
        self.segment_jitter = FloatParam(config, 'segment_jitter', 0.,
                                         minval=0., maxval=0.5)

    def _flow_to_velocity(self, flow, filament_dia):
        area = math.pi * (filament_dia / 2.) ** 2
        return flow / area

    def get_slow_velocity(self, gcmd, filament_dia):
        return self._flow_to_velocity(self.slow_flow.get(gcmd), filament_dia)

    def get_fast_velocity(self, gcmd, filament_dia):
        return self._flow_to_velocity(self.high_flow.get(gcmd), filament_dia)

    def get_accel_limit(self, gcmd, filament_dia, smooth_time):
        slow_velocity = self.get_slow_velocity(gcmd, filament_dia)
        fast_velocity = self.get_fast_velocity(gcmd, filament_dia)
        return (fast_velocity - slow_velocity) / (
                ACCEL_DURATION_SMOOTH_TIME_MULT * smooth_time)

    def gen_test(self, gcmd, filament_dia, full_purge=True,
                 test_repetitions=None, gen_force_sig_test=False):
        slow_velocity = self.get_slow_velocity(gcmd, filament_dia)
        fast_velocity = self.get_fast_velocity(gcmd, filament_dia)
        if fast_velocity <= slow_velocity:
            raise gcmd.error("high_flow must be greater than slow_flow")
        if fast_velocity < 2. * slow_velocity:
            gcmd.respond_info(
                "WARNING: high_flow is less than 2x slow_flow, PA "
                "estimation may be unreliable")
        seg_time = self.segment_time.get(gcmd)
        # This is a bit approximate - we ignore accelerations and
        # decelerations of extruder here for distance calculation
        slow_dist = slow_velocity * seg_time
        fast_dist = fast_velocity * seg_time
        reps = (test_repetitions if test_repetitions is not None
                else self.test_repetitions.get(gcmd))
        extruder_moves = []
        if full_purge:
            extruder_moves.append((self.purge_length.get(gcmd), fast_velocity))
        else:
            extruder_moves.append((fast_dist, fast_velocity))
        jitter = self.segment_jitter.get(gcmd)
        if not jitter:
            extruder_moves += [(slow_dist, slow_velocity),
                               (fast_dist, fast_velocity)] * reps
        else:
            # Golden-ratio steps spread the start phases evenly
            for i in range(reps):
                js = jitter * ((2 * i * 0.6180339887) % 1.)
                jf = jitter * (((2 * i + 1) * 0.6180339887) % 1.)
                extruder_moves.append(
                    (slow_velocity * (seg_time + js), slow_velocity))
                extruder_moves.append(
                    (fast_velocity * (seg_time + jf), fast_velocity))
        if gen_force_sig_test:
            medium_velocity = 0.5 * (slow_velocity + fast_velocity)
            medium_dist = medium_velocity * seg_time
            extruder_moves.append((medium_dist, medium_velocity))
            extruder_moves.append((slow_dist, slow_velocity))
        return extruder_moves

    def run_test(self, extruder_moves):
        toolhead = self.printer.lookup_object('toolhead')
        tpos = toolhead.get_position()
        X, Y, Z = tpos[:3]
        E = tpos[3]
        for dist, velocity in extruder_moves:
            E += dist
            toolhead.move([X, Y, Z, E], velocity)
        toolhead.wait_moves()
        toolhead.set_position(tpos)


class PACalibrationDataCollector:
    def __init__(self, printer, extruder, loadcell):
        self.printer = printer
        self.extruder = extruder
        self.loadcell = loadcell
        self.force_samples = []
        self.trapq_moves = []
        self._collecting = self._stopped = False

    def _on_loadcell_data(self, msg):
        if not self._collecting:
            self._stopped = True
            return False
        data = msg.get('data')
        if data is not None:
            self.force_samples.extend(data)
        return True

    def _collect_trapq(self, start_time, end_time):
        ffi_main, ffi_lib = chelper.get_ffi()
        all_moves = []
        query_end = end_time
        while True:
            data = ffi_main.new('struct pull_move[128]')
            count = ffi_lib.trapq_extract_old(
                self.extruder.get_trapq(), data, len(data),
                start_time, query_end)
            if not count:
                break
            for i in range(count):
                m = data[i]
                all_moves.append(MoveData(m.print_time, m.move_t,
                                          m.start_v, m.accel))
            if count < len(data):
                break
            query_end = data[count - 1].print_time
        all_moves.reverse()
        return all_moves

    def collect(self, run_test_cb):
        toolhead = self.printer.lookup_object('toolhead')
        reactor = self.printer.get_reactor()
        start_time = toolhead.get_last_move_time()
        self.force_samples = []
        self._stopped = False
        self._collecting = True
        self.loadcell.add_client(self._on_loadcell_data)
        run_test_cb()
        end_time = toolhead.get_last_move_time()
        timeout = reactor.monotonic() + 2.
        while not self._stopped:
            if reactor.monotonic() > timeout:
                break
            if self.force_samples and self.force_samples[-1][0] >= end_time:
                self._collecting = False
            reactor.pause(reactor.monotonic() + 0.05)
        self.trapq_moves = self._collect_trapq(start_time, end_time)
        return self.force_samples, self.trapq_moves


class TriangularWindowFilter:
    def __init__(self, numpy, filter_window):
        self.numpy = numpy
        self.filter_window = filter_window

    def smooth(self, times, values):
        np = self.numpy
        n = len(values)
        if n < 2:
            return values
        dt = np.mean(np.diff(times))
        half_w = 0.5 * self.filter_window
        h = max(math.ceil(half_w / dt), 1)
        if h < 2:
            return values
        frac = half_w / dt - h + 1.
        half_tri = np.arange(h, dtype=np.float64) + frac
        tri = np.concatenate([half_tri, half_tri[:-1][::-1]])
        m = len(tri)
        center = (m - 1) // 2
        conv = np.convolve(values, tri, mode='full')
        wsum = np.convolve(np.ones(n, dtype=np.float64), tri, mode='full')
        return conv[center:center + n] / wsum[center:center + n]


def detect_force_sign(all_samples, all_moves):
    # Detect force sensor polarity from how the force follows the speed over
    # every constant-velocity move (faster needs more force). The last two
    # moves alone read backwards on one K2 run (11-09) and every good window
    # was then rejected. The first move of a longer test is the purge.
    moves = [m for m in all_moves if m.accel == 0.0 and m.start_v > 0.]
    if len(moves) > 2:
        moves = moves[1:]
    samples = sorted(all_samples)
    times = [s[0] for s in samples]
    points = []
    for move in moves:
        lo = bisect.bisect_left(times, move.print_time)
        hi = bisect.bisect_left(times, move.print_time + move.move_t)
        if hi - lo >= 2:
            points.append((move.start_v,
                           sum(s[1] for s in samples[lo:hi]) / (hi - lo)))
    if len(points) < 2:
        return None
    mean_v = sum(p[0] for p in points) / len(points)
    mean_f = sum(p[1] for p in points) / len(points)
    den = sum((p[0] - mean_v) ** 2 for p in points)
    if not den:
        return None
    slope = sum((p[0] - mean_v) * (p[1] - mean_f) for p in points) / den
    change = slope * (max(p[0] for p in points) - min(p[0] for p in points))
    if change > FORCE_EPS:
        return 1
    if change < -FORCE_EPS:
        return -1
    return None


def velocity_key(v, places=4):
    return round(v, places)


def _match_samples_to_moves(moves, all_samples, move_extra_window=0.,
                            max_start_gap=0., start_time_span=0.04):
    if not all_samples:
        return []
    all_samples.sort(key=lambda s: s[0])
    sample_times = [s[0] for s in all_samples]
    half_window = 0.5 * move_extra_window
    results = []
    for idx, (move, window_accel) in enumerate(moves):
        start_time = move.print_time
        end_time = move.print_time + move.move_t
        lo = bisect.bisect_left(sample_times, start_time - half_window)
        hi = bisect.bisect_right(sample_times, end_time + half_window)
        window = all_samples[lo:hi]
        if window and max_start_gap > 0.:
            # K2 OpenKlipper: the K2 gauge samples in bursts (50 ms windows
            # with ~50 ms gaps at slow flow, ~5 ms bursts every ~10 ms at
            # fast flow). A segment whose start fell in a long gap is missing
            # the fastest part of its decay, fits badly and spoils the joint
            # fit, so leave it out: no gap longer than max_start_gap from the
            # segment start through its first start_time_span seconds.
            span_end = start_time + start_time_span
            lo0 = bisect.bisect_left(sample_times, start_time)
            hi0 = bisect.bisect_right(sample_times, span_end)
            points = [start_time] + sample_times[lo0:hi0] + [span_end]
            if max(b - a for a, b in zip(points, points[1:])) > max_start_gap:
                continue
        if window:
            results.append(WindowData(
                velocity=move.start_v + move.accel * move.move_t,
                times=[s[0] for s in window],
                data=[s[1] for s in window],
                accel=window_accel, idx=idx, start=start_time))
    return results

def drop_wild_samples(np, samples):
    # K2 OpenKlipper: the K2 gauge sometimes starts a burst with a few copies
    # of a junk value, millions of counts away from the real force. Leave out
    # what is further outside the middle 80% of the run than that is wide.
    if len(samples) < 100:
        return samples
    lo, hi = np.percentile([s[1] for s in samples], (10., 90.))
    span = hi - lo
    return [s for s in samples if lo - span <= s[1] <= hi + span]


def _smooth_windows(np, windows, filt):
    smoothed = []
    for window in windows:
        times = np.array(window.times, dtype=np.float64)
        forces = np.array(window.data, dtype=np.float64)
        s_data = filt.smooth(times, forces)
        smoothed.append(WindowData(
            velocity=window.velocity, times=times, data=s_data,
            accel=window.accel, idx=window.idx, start=window.start))
    return smoothed


def _group_windows_by_velocity(windows):
    vel_groups = {}
    for window in windows:
        vk = velocity_key(window.velocity)
        vel_groups.setdefault(vk, []).append(window)
    return vel_groups


def _calc_off_klipper_core():
    # K2 OpenKlipper (20 Dec 2026): the forked calculation inherits Klipper's
    # CPU pin. On the Hi (2 cores, Klipper alone on core 1) it then shared
    # Klipper's core while core 0 sat a third idle. Run it on the other cores,
    # at a lower priority, when there are any.
    try:
        mine = os.sched_getaffinity(0)
        others = set(range(os.cpu_count() or 1)) - set(mine)
        if others:
            os.sched_setaffinity(0, others)
        os.nice(5)
    except (AttributeError, OSError):
        pass


def bounded_search(func, lo, hi, seeds=(), n_grid=40, rtol=1e-7):
    """Minimise func(x) for lo < x < hi without scipy.

    K2 OpenKlipper (20 Dec 2026): the K2 and the Hi have no scipy, and the
    fallback (coordinate descent from 4-8 starts) took 1300-1500 cost
    evaluations per fit: 3-6.5 minutes per measurement on the Hi. This scans
    a log-spaced grid (plus the seeds), then narrows the best grid cell by
    golden section, about 70 evaluations. Returns (x, f(x), evaluations).
    """
    llo, lhi = math.log(lo), math.log(hi)
    pts = [math.exp(llo + (lhi - llo) * (i + .5) / n_grid)
           for i in range(n_grid)]
    pts = sorted(set(pts) | set(s for s in seeds if lo < s < hi))
    vals = [func(x) for x in pts]
    n_evals = len(pts)
    i = min(range(len(pts)), key=vals.__getitem__)
    best_x, best_f = pts[i], vals[i]
    a = pts[i - 1] if i > 0 else lo
    b = pts[i + 1] if i + 1 < len(pts) else hi
    invphi = (math.sqrt(5.) - 1.) / 2.
    c = b - invphi * (b - a)
    d = a + invphi * (b - a)
    fc, fd = func(c), func(d)
    n_evals += 2
    while b - a > rtol * max(abs(best_x), 1e-12):
        if fc < fd:
            b, d, fd = d, c, fc
            c = b - invphi * (b - a)
            fc = func(c)
        else:
            a, c, fc = c, d, fd
            d = a + invphi * (b - a)
            fd = func(d)
        n_evals += 1
        if n_evals > 10000:
            break
    for x, f in ((c, fc), (d, fd)):
        if f < best_f:
            best_x, best_f = x, f
    return best_x, best_f, n_evals


def _background_process_exec(printer, method, args):
    if printer is None:
        return method(*args)
    parent_conn, child_conn = multiprocessing.Pipe()
    def wrapper():
        queuelogger.clear_bg_logging()
        _calc_off_klipper_core()
        try:
            res = method(*args)
        except:
            child_conn.send((True, traceback.format_exc()))
            child_conn.close()
            return
        child_conn.send((False, res))
        child_conn.close()
    calc_proc = multiprocessing.Process(target=wrapper)
    calc_proc.daemon = True
    calc_proc.start()
    reactor = printer.get_reactor()
    gcode = printer.lookup_object("gcode")
    eventtime = last_report_time = reactor.monotonic()
    while calc_proc.is_alive() and not parent_conn.poll():
        if eventtime > last_report_time + 5.:
            last_report_time = eventtime
            gcode.respond_info("Wait for calculations..", log=False)
        eventtime = reactor.pause(eventtime + .1)
    status, recv = parent_conn.recv()
    if status:
        raise printer.command_error(
            "Error in remote calculation: %s" % (recv,))
    calc_proc.join()
    parent_conn.close()
    return recv


# --- Optional compute server (K2 OpenKlipper, 20 Dec 2026) ---
# [pa_tester] remote_compute_url: http://<box>:7130 sends the two fit phases
# to a box on the network (tools/compute-server), which runs this same file
# with scipy. The request is made from the forked calculation process, so
# Klipper never waits on the network. Any failure (no answer, timeout, wrong
# key, a different version of this file on the server) and the printer does
# the sum itself, exactly as without the option.
try:
    with open(os.path.abspath(__file__).replace('.pyc', '.py'), 'rb') as _f:
        CODE_HASH = hashlib.sha256(_f.read()).hexdigest()[:16]
except Exception:
    CODE_HASH = 'unknown'


def _enc_groups(vel_groups):
    return [[vk, [{'velocity': float(w.velocity), 'accel': float(w.accel),
                   'idx': int(w.idx), 'times': [float(t) for t in w.times],
                   'data': [float(d) for d in w.data]} for w in group]]
            for vk, group in vel_groups.items()]


def _dec_groups(np, enc):
    return {vk: [WindowData(velocity=w['velocity'], accel=w['accel'],
                            idx=w['idx'],
                            times=np.array(w['times'], dtype=np.float64),
                            data=np.array(w['data'], dtype=np.float64))
                 for w in group] for vk, group in enc}


def _opt_float(v):
    return None if v is None else float(v)


def _enc_fits(fits):
    return [[vk, {'tau': _opt_float(f.tau), 'status': f.status,
                  'mse': _opt_float(f.mse), 'n_evals': int(f.n_evals),
                  'n_fits': int(f.n_fits),
                  'solutions': None if f.solutions is None else
                  [[int(sl[0])] + [_opt_float(x) for x in sl[1:]]
                   for sl in f.solutions]}]
            for vk, f in fits]


def _dec_fits(enc):
    return [(vk, FitResult(tau=f['tau'], status=f['status'], mse=f['mse'],
                           n_evals=f['n_evals'], n_fits=f['n_fits'],
                           solutions=None if f['solutions'] is None else
                           [tuple(sl) for sl in f['solutions']]))
            for vk, f in enc]


def _remote_post(url, token, timeout, body):
    import urllib.request
    req = urllib.request.Request(
        url.rstrip('/') + '/pa_fit', data=json.dumps(body).encode(),
        headers={'Content-Type': 'application/json', 'X-Token': token or ''})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def serve_pa_fit(np, scipy, req):
    """Server side of remote_compute_url: run one fit phase."""
    test = StepResponseTest(None, np, scipy)
    test.MAX_FIT_MSE_PHASE1 = float(req['max_fit_mse'])
    groups = _dec_groups(np, req['vel_groups'])
    filt = TriangularWindowFilter(np, float(req['filter_window']))
    keyed = lambda d: {round(float(k), 4): v for k, v in d}
    if req['phase'] == 1:
        fits, lines = test._run_phase1(groups, int(req['force_sign']), filt)
    else:
        fits, lines = test._run_phase2(
            groups, keyed(req['velocity_taus']), req['drift_values'], filt)
    return {'fits': _enc_fits(fits), 'report': list(lines)}


class StepResponseTest:
    """Estimate PA by fitting A + B*exp(-C*t) + D*t to force data.

    Phase 1: fit each window of sensor data (with extruder constant
    velocity after flow change) independently to get tau=1/C estimate.

    Phase 2: jointly fit all windows per velocity, using the phase-1
    tau to determine the fit window, for a refined per-velocity tau.
    """

    FILTER_SKIP_FRACTION_AT_FRONT = 0.20  # skip this fraction of filter_window
    PHASE1_FIT_FRACTION = 0.8  # fraction of window to use for phase 1 fit
    PHASE2_TAU_MULT = 4.       # phase 2 fit window in units of phase 1 tau
    MAX_FIT_MSE_PHASE1 = 0.001 # max normalized MSE to mark a fit as 'ok'
    max_start_gap = 0.         # K2 OpenKlipper: see _match_samples_to_moves
    fit_all_steps = False      # K2 OpenKlipper: see _fit_steps_together
    max_fit_error = 0.25       # K2 OpenKlipper: with fit_all_steps
    flow_model = None          # K2 OpenKlipper: FlowModel, with fit_all_steps
    _clean_steps = None        # the steps the last joint fit used
    MAX_DRIFT_RATIO = 0.5      # max drift term value vs exponential decay
    WEIGHT_ALPHA = 10.         # relative weight of early vs. late samples
    WEIGHT_POWER = 2.          # exponent in the weighting function
    C_MIN = 0.1                # lower bound on C (gives PA_max = 1/C_MIN)
    C_MAX = 1000.              # upper bound on C (gives PA_min = 1/C_MAX)
    # Without scipy: 'bounded' (bounded_search, ~70 evaluations per fit) or
    # 'descent' (the original coordinate descent from each candidate, kept
    # for comparison: 1300-1500 evaluations per fit)
    FALLBACK_SEARCH = 'bounded'
    remote_url = None
    remote_token = None
    remote_timeout = 30.

    def __init__(self, printer, numpy, scipy=None):
        self.printer = printer
        self.numpy = numpy
        self.scipy = scipy
        self.last_measured_pressure_advance = None
        self.last_flow_model = None

    def _filter_cv_moves(self, all_moves):
        cv_moves = []
        prior_accel = 0.
        for move in all_moves:
            if move.accel == 0.0:
                cv_moves.append((move, prior_accel))
            prior_accel = move.accel
        return cv_moves

    def _prepare_window_data(self, windows, dt_limit, signal_filter,
                             drift_values=None):
        np = self.numpy
        window_data = []
        indices = []
        dt_max_global = 0.
        filter_window = signal_filter.filter_window
        skip_time = self.FILTER_SKIP_FRACTION_AT_FRONT * filter_window
        for window in windows:
            D = 0.
            if drift_values is not None:
                D = drift_values[window.idx]
                if D is None:
                    # window failed phase 1 due to fitting issues, skipping
                    continue
            times = window.times
            data = window.data
            dt = times - times[0]
            data = data - D * dt  # do not upate shared data in-place
            keep_mask = (dt >= skip_time) & (dt < dt_limit)
            dt_fit = dt[keep_mask] - skip_time
            data_fit = data[keep_mask]
            if len(dt_fit) < 3:
                continue
            data_range = np.max(data_fit) - np.min(data_fit)
            if data_range < FORCE_EPS:
                continue
            dt_max = dt_fit[-1]
            dt_max_global = max(dt_max_global, dt_max)
            p = self.WEIGHT_POWER
            gamma = self.WEIGHT_ALPHA ** (1. / p) - 1.
            sqrt_w = (gamma / (1. + gamma * dt_fit / dt_max)) ** (-0.5 * p)
            window_data.append((dt_fit, data_fit, sqrt_w, data_range))
            indices.append(window.idx)
        return window_data, indices, dt_max_global

    def _solve_wls(self, window_data, C, fit_drift=True):
        # Solve A, B (and optionally D) for model A + B*exp(-C*t) [+ D*t]
        np = self.numpy
        dt_fit, data_fit, sqrt_w, data_range = window_data
        exp_term = np.exp(-C * dt_fit)
        sw = sqrt_w
        if fit_drift:
            X = np.column_stack((sw, sw * exp_term, sw * dt_fit))
        else:
            X = np.column_stack((sw, sw * exp_term))
        yw = sw * data_fit
        XtX = np.matmul(X.T, X)
        Xty = np.matmul(X.T, yw)
        sol = np.linalg.solve(XtX, Xty)
        resid = yw - np.matmul(X, sol)
        return sol, resid

    def _make_cost(self, window_data, fit_drift=True):
        np = self.numpy
        def cost_func(C):
            if C <= self.C_MIN or C >= self.C_MAX:
                return 1e12
            try:
                total_cost = 0.
                for wd in window_data:
                    _, resid = self._solve_wls(wd, C, fit_drift)
                    data_range = wd[3]
                    total_cost += np.sum(resid ** 2) / (data_range ** 2)
                return total_cost
            except Exception:
                return 1e12
        return cost_func

    def _build_c_candidates(self, C0, full=False):
        candidates = [10., C0, 2. * C0, 10. * C0]
        if full:
            candidates += [C0 / 10., C0 / 2.]
            candidates += [1., 100.]
        distinct = set()
        for c in candidates:
            cr = round(c, 4)
            if cr > self.C_MIN and cr < self.C_MAX:
                distinct.add(cr)
        return sorted(distinct)

    def _run_fit(self, cost_func, n_total, c_candidates):
        best_params = {}
        best_cost = float('inf')
        if self.scipy is not None:
            res = self.scipy.optimize.minimize_scalar(
                    cost_func, bounds=(self.C_MIN, self.C_MAX),
                    method='bounded', options={'xatol': 1e-8})
            n_evals, n_fits = res.nfev, 1
            best_params['C'] = res.x
            best_cost = res.fun
        elif self.FALLBACK_SEARCH == 'bounded':
            c_opt, best_cost, n_evals = bounded_search(
                    cost_func, self.C_MIN, self.C_MAX, seeds=c_candidates)
            best_params['C'] = c_opt
            n_fits = 1
        else:
            adj_params = {'C'}
            iter_count = [0]
            def counted_cost(params):
                iter_count[0] += 1
                return cost_func(params['C'])
            n_fits = len(c_candidates)
            for c_start in c_candidates:
                res = mathutil.coordinate_descent(
                        adj_params, {'C': c_start}, counted_cost)
                cost = counted_cost(res)
                if cost < best_cost:
                    best_cost = cost
                    best_params = res
            n_evals = iter_count[0]
        C_opt = best_params['C']
        mse = best_cost / n_total
        tau = 1. / C_opt
        status = 'ok'
        if mse > self.MAX_FIT_MSE_PHASE1:
            status = 'high_mse'
        return FitResult(tau=tau, status=status, mse=mse,
                         n_evals=n_evals, n_fits=n_fits, solutions=None)

    def _fit_window_phase1(self, window, force_sign, signal_filter):
        dt = window.times - window.times[0]
        dt_limit = dt[-1] * self.PHASE1_FIT_FRACTION
        window_data, _, dt_max = self._prepare_window_data(
                [window], dt_limit, signal_filter)
        if not window_data:
            return FitResult(tau=None, status='too_few_after_skip',
                             mse=None, n_evals=0, n_fits=0, solutions=None)
        n_total = len(window_data[0][0])
        cost_func = self._make_cost(window_data)
        c_candidates = self._build_c_candidates(1. / dt_max, full=False)
        fit = self._run_fit(cost_func, n_total, c_candidates)
        # Validate B decay factor sign: B should oppose force_sign and accel
        sol, _ = self._solve_wls(window_data[0], 1. / fit.tau)
        if force_sign * window.accel * sol[1] > 0:
            status = 'wrong_b_sign'
        elif abs(sol[2]) * dt_limit > abs(sol[1]) * self.MAX_DRIFT_RATIO:
            status = 'high_drift'
        else:
            status = fit.status
        return FitResult(tau=fit.tau, status=status, mse=fit.mse,
                         n_evals=fit.n_evals, n_fits=fit.n_fits,
                         solutions=[(window.idx, sol[0], sol[1],
                                     1./fit.tau, sol[2])])

    def _build_report(self, phase_label, vel_fits, velocity_taus,
                      overall_tau, n_evals, n_fits):
        row_fmt = ("  %-4d %-6s %-10s %-10s %-8s %-8s %-7s %-8s %-18s")
        hdr_fmt = ("  %-4s %-6s %-10s %-10s %-8s %-8s %-7s %-8s %-18s")
        ok_count = sum(1 for _, f in vel_fits if f.status == 'ok')
        fail_count = len(vel_fits) - ok_count
        lines = []
        lines.append("--- %s Fit Results ---" % phase_label)
        lines.append(hdr_fmt % (
            'W#', 'v', 'A', 'B', 'C', 'D', 'tau', 'MSE', 'status'))
        lines.append("  " + "-" * 76)
        # Collect all rows (idx, vk, A, B, C, D, tau, MSE, status) then sort
        rows = []
        for vk, fit in vel_fits:
            tau_str = "%.4f" % fit.tau if fit.tau is not None else 'N/A'
            mse_str = "%.1e" % fit.mse if fit.mse is not None else 'N/A'
            if fit.solutions:
                for sol in fit.solutions:
                    idx, A, B, C, D = sol
                    rows.append((idx+1, "%.2f" % vk, "%.2f" % A,
                                 "%.2f" % B, "%.2f" % C,
                                 "%.2f" % D if D is not None else 'N/A',
                                 tau_str, mse_str, fit.status))
            else:
                rows.append((-1, "%.2f" % vk, 'N/A', 'N/A',
                             'N/A', 'N/A', tau_str, mse_str, fit.status))
        rows.sort(key=lambda r: r[0])
        for row in rows:
            lines.append(row_fmt % row)
        lines.append("")
        lines.append("  %s fits succeeded: %d  failed: %d  total: %d" % (
            phase_label, ok_count, fail_count, ok_count + fail_count))
        lines.append("")
        if velocity_taus:
            lines.append("  %s tau by velocity:" % phase_label)
            for v in sorted(velocity_taus.keys()):
                lines.append(
                    "    v=%.2f  mean_tau=%.6f" % (v, velocity_taus[v]))
            lines.append("")
        if overall_tau is not None:
            lines.append("  overall_tau=%.6f" % overall_tau)
            lines.append("")
        avg_evals = n_evals / n_fits if n_fits else 0
        lines.append("  Optimization func evals: %d total, %.1f avg/call" % (
            n_evals, avg_evals))
        lines.append("")
        return lines

    def _phase_remote_or_local(self, phase, args):
        # Runs in the forked calculation process
        method = self._run_phase1 if phase == 1 else self._run_phase2
        if not self.remote_url:
            return method(*args)
        if phase == 1:
            vel_groups, force_sign, signal_filter = args
            extra = {'force_sign': int(force_sign)}
        else:
            vel_groups, velocity_taus, drift_values, signal_filter = args
            extra = {'velocity_taus': [[float(k), float(v)]
                                       for k, v in velocity_taus.items()],
                     'drift_values': [_opt_float(d) for d in drift_values]}
        body = dict(extra, phase=phase, code=CODE_HASH,
                    max_fit_mse=self.MAX_FIT_MSE_PHASE1,
                    filter_window=float(signal_filter.filter_window),
                    vel_groups=_enc_groups(vel_groups))
        t0 = time.time()
        try:
            res = _remote_post(self.remote_url, self.remote_token,
                               self.remote_timeout, body)
            fits = _dec_fits(res['fits'])
            lines = list(res['report']) + [
                "  Computed on %s in %.2f s (%s)" % (
                    self.remote_url, time.time() - t0, res.get('engine'))]
            return fits, lines
        except Exception as e:
            fits, lines = method(*args)
            return fits, lines + [
                "  Compute server %s not used (%s): computed on the printer"
                % (self.remote_url, str(e)[:200])]

    def _run_phase1(self, vel_groups, force_sign, signal_filter):
        all_fits = []
        for vk, group in vel_groups.items():
            for window in group:
                fit = self._fit_window_phase1(window, force_sign, signal_filter)
                all_fits.append((vk, fit))
        velocity_taus, overall_tau = self._aggregate_taus(all_fits)
        n_evals = sum(fit.n_evals for _, fit in all_fits)
        n_fits = sum(fit.n_fits for _, fit in all_fits)
        report_lines = self._build_report(
                'Phase 1 (rough)', all_fits, velocity_taus,
                overall_tau, n_evals, n_fits)
        return all_fits, report_lines

    def _fit_velocity_phase2(self, windows, approx_tau, signal_filter,
                             drift_values):
        dt_limit = self.PHASE2_TAU_MULT * approx_tau
        window_data, indices, _ = self._prepare_window_data(
                windows, dt_limit, signal_filter, drift_values)
        if not window_data:
            return FitResult(tau=None, status='no_valid_windows',
                             mse=None, n_evals=0, n_fits=0, solutions=None)
        n_total = sum(len(wd[0]) for wd in window_data)
        cost_func = self._make_cost(window_data, fit_drift=False)
        c_candidates = self._build_c_candidates(1. / approx_tau, full=True)
        fit = self._run_fit(cost_func, n_total, c_candidates)
        # Compute per-window solutions at the optimal C
        C_opt = 1. / fit.tau
        solutions = []
        for wd, idx in zip(window_data, indices):
            sol, _ = self._solve_wls(wd, C_opt, fit_drift=False)
            solutions.append((idx, sol[0], sol[1], C_opt, drift_values[idx]))
        return FitResult(tau=fit.tau, status=fit.status, mse=fit.mse,
                         n_evals=fit.n_evals, n_fits=fit.n_fits,
                         solutions=solutions)

    def _build_drift_values(self, num_windows, vel_fits):
        drift_values = [None] * num_windows
        for vk, fit in vel_fits:
            if fit.status == 'ok' and fit.solutions:
                for sol in fit.solutions:
                    drift_values[sol[0]] = sol[4]
        return drift_values

    def _run_phase2(self, vel_groups, velocity_taus, drift_values,
                    signal_filter):
        phase2_fits = []
        for vk, group in vel_groups.items():
            fit = self._fit_velocity_phase2(
                    group, velocity_taus[vk], signal_filter, drift_values)
            phase2_fits.append((vk, fit))
        p2_velocity_taus, p2_overall_tau = self._aggregate_taus(phase2_fits)
        n_evals = sum(fit.n_evals for _, fit in phase2_fits)
        n_fits = sum(fit.n_fits for _, fit in phase2_fits)
        report_lines = self._build_report(
                'Phase 2', phase2_fits, p2_velocity_taus,
                p2_overall_tau, n_evals, n_fits)
        return phase2_fits, report_lines

    # K2 OpenKlipper: fit every step of one speed together. The K2 gauge
    # reads in bursts and covers a third of the time, so most single steps
    # miss the start of their decay and cannot be fitted on their own. Steps
    # at the same speed share the decay (tau and size); each keeps its own
    # level and drift. Steps start at different points of the burst cycle
    # (segment_jitter), so together they cover the whole decay.
    JOINT_SKIP = 0.002         # seconds left out after the flow change
    JOINT_MIN_SAMPLES = 8      # fewer in a step: leave the step out
    JOINT_MIN_STEPS = 4        # fewer steps at a speed: no result
    JOINT_TAU_RANGE = (0.004, 0.5)
    JOINT_CLIP = 5.            # drop samples this many sigmas off the fit

    def _detrend(self, dt, values):
        # Take the best level and straight line out of values (one row, or
        # one per tau). By hand: numpy.linalg.qr does not work on the K2's
        # own computer (it ends in KeyError 'info').
        np = self.numpy
        t = dt - np.mean(dt)
        values = values - np.mean(values, axis=-1, keepdims=True)
        slope = np.matmul(values, t) / max(float(np.sum(t * t)), 1e-30)
        return values - np.multiply.outer(slope, t)

    def _joint_sums(self, steps, taus):
        # Per step and tau: sums over the step's samples of x*x, x*y and y*y,
        # x = exp(-t/tau) and y = force, with the step's own level and drift
        # taken out of both. Also the sample count.
        np = self.numpy
        res = np.empty((4, len(steps), len(taus)))
        for i, (dt, data) in enumerate(steps):
            exp_terms = np.exp(-np.outer(1. / taus, dt))
            x = self._detrend(dt, exp_terms)
            y = self._detrend(dt, data)
            res[0, i] = np.sum(x * x, axis=1)
            res[1, i] = np.matmul(x, y)
            res[2, i] = np.sum(y * y)
            res[3, i] = len(dt)
        return res

    def _joint_solve(self, sums, taus):
        # Best tau for the steps in 'sums' -> (tau, B, mean squared error)
        np = self.numpy
        xx, xy, yy, n = np.sum(sums, axis=1)
        cost = yy - xy * xy / np.maximum(xx, 1e-30)
        i = int(np.argmin(cost))
        tau = taus[i]
        if 0 < i < len(taus) - 1:
            # Parabola through the three lowest points, in log(tau)
            a, b, c = cost[i-1:i+2]
            den = a - 2. * b + c
            if den > 0.:
                ratio = taus[i+1] / taus[i]
                tau = tau * ratio ** (0.5 * (a - c) / den)
        return tau, xy[i] / xx[i], cost[i] / n[i]

    def _fit_steps_together(self, windows, force_sign):
        np = self.numpy
        steps = []
        accel = 0.
        for window in windows:
            dt = np.array(window.times, dtype=np.float64) - window.start
            data = np.array(window.data, dtype=np.float64)
            keep = dt >= self.JOINT_SKIP
            if np.sum(keep) >= self.JOINT_MIN_SAMPLES:
                steps.append((dt[keep], data[keep]))
                accel = window.accel
        if len(steps) < self.JOINT_MIN_STEPS:
            return JointFit(None, None, None, None, len(steps), 'too_few_steps')
        taus = np.geomspace(self.JOINT_TAU_RANGE[0], self.JOINT_TAU_RANGE[1],
                            160)
        tau, B, mse = self._joint_solve(self._joint_sums(steps, taus), taus)
        # Once more without the samples that are far off the first fit
        resids = []
        for dt, data in steps:
            resids.append(self._detrend(dt, data - B * np.exp(-dt / tau)))
        self._clean_steps = None
        limit = self.JOINT_CLIP * 1.4826 * np.median(
            np.abs(np.concatenate(resids)))
        steps = [(dt[np.abs(e) <= limit], data[np.abs(e) <= limit])
                 for (dt, data), e in zip(steps, resids)]
        steps = [s for s in steps if len(s[0]) >= self.JOINT_MIN_SAMPLES]
        if len(steps) < self.JOINT_MIN_STEPS:
            return JointFit(None, None, None, None, len(steps), 'too_few_steps')
        self._clean_steps = steps
        sums = self._joint_sums(steps, taus)
        tau, B, mse = self._joint_solve(sums, taus)
        # How far the result moves when a step is left out (jackknife)
        n = len(steps)
        left_out = np.array([self._joint_solve(np.delete(sums, i, axis=1),
                                               taus)[0] for i in range(n)])
        error = math.sqrt((n - 1.) / n * np.sum(
            (left_out - np.mean(left_out)) ** 2))
        status = 'ok'
        if force_sign * accel * B > 0:
            status = 'wrong_b_sign'
        elif not taus[1] < tau < taus[-2]:
            status = 'out_of_range'
        elif error > self.max_fit_error * tau:
            status = 'noisy'
        return JointFit(float(tau), float(error), float(B),
                        float(math.sqrt(max(mse, 0.)) / abs(B)), n, status)

    def _fit_flow_model(self, fits, cleaned, vel_groups, area):
        # In the background process, after the two directions were fitted
        if (self.flow_model is None or len(fits) != 2
                or any(f.status != 'ok' for _, f in fits)):
            return None
        groups = []
        for (vk, _), (other, _) in zip(fits, reversed(fits)):
            accel = abs(vel_groups[vk][0].accel)
            groups.append((other * area, vk * area, abs(vk - other) / accel,
                           cleaned[vk]))
        return self.flow_model.fit(groups)

    def _run_joint_and_flow(self, vel_groups, force_sign, area):
        # Runs in a process of its own: the result has to be returned
        cleaned = {}
        fits, lines = self._run_joint(vel_groups, force_sign, cleaned)
        try:
            flow = self._fit_flow_model(fits, cleaned, vel_groups, area)
        except Exception:
            # Never lose the measured values over the extra model
            lines.append("flow model failed: %s" % traceback.format_exc())
            flow = None
        return fits, lines, flow

    def _run_joint(self, vel_groups, force_sign, cleaned=None):
        fits = []
        for vk, group in sorted(vel_groups.items()):
            fits.append((vk, self._fit_steps_together(group, force_sign)))
            if cleaned is not None:
                cleaned[vk] = self._clean_steps
        lines = ["--- Fit of all steps together ---"]
        for vk, fit in fits:
            if fit.tau is None:
                lines.append("  v=%.2f steps=%d %s" % (vk, fit.n_steps,
                                                       fit.status))
                continue
            lines.append("  v=%.2f steps=%d tau=%.4f +-%.4f B=%.5g noise=%.3f"
                         " %s" % (vk, fit.n_steps, fit.tau, fit.error, fit.B,
                                  fit.noise, fit.status))
        return fits, lines

    def _finish_joint(self, gcmd, vel_fits, filament_diameter, segment_time,
                      flow=None):
        area = math.pi * (filament_diameter / 2.) ** 2
        lines, bad = [], False
        for vk, fit in vel_fits:
            if fit.tau is None:
                lines.append("  flow=%5.2f  only %d usable steps"
                             % (vk * area, fit.n_steps))
            else:
                lines.append("  flow=%5.2f  pressure_advance=%.3f +-%.3f%s"
                             % (vk * area, fit.tau, fit.error,
                                "" if fit.status == 'ok'
                                else "  (%s)" % fit.status.replace('_', ' ')))
            bad = bad or fit.status != 'ok'
        if bad:
            raise self.printer.command_error(
                "PA calibration failed: the force readings are too noisy for"
                " a result\n%s\nMore steps help (REPS=30 with"
                " PA_CAL_STATIC). If it keeps failing, check the nozzle, the"
                " filament and the sensor." % ("\n".join(lines),))
        overall = sum(f.tau for _, f in vel_fits) / len(vel_fits)
        lines.insert(0, "PA calibration results:")
        lines.append("  overall pressure_advance=%.3f" % overall)
        self.last_flow_model = flow
        if flow is not None:
            lines.append("  by flow: pressure_advance=%.3f +-%.3f for walls at"
                         " %.1f mm^3/s (pressure goes with flow^%.2f)"
                         % (flow['pressure_advance'], flow['error'],
                            flow['wall_flow'], flow['power']))
            lines.append("  walls at " + ", ".join(
                "%d: %.3f" % (q, self.flow_model.pa(flow['power'],
                                                    flow['store'], q))
                for q in (4, 8, 12, 16, 20)))
        elif self.flow_model is not None:
            lines.append("  by flow: no clear result")
        if overall < PA_WARNING_LOW:
            lines.append("WARNING: detected PA is very low (%.3f). This may "
                         "indicate an issue with the sensor, hotend, or "
                         "filament." % overall)
        if overall > 0.5 * segment_time:
            lines.append("WARNING: detected PA (%.3f) exceeds half of "
                         "segment_time (%.1f). The exponential decay may not "
                         "have settled; increase segment_time for a more "
                         "reliable result." % (overall, segment_time))
        gcmd.respond_info("\n".join(lines))
        self.last_measured_pressure_advance = sorted(
            f.tau for _, f in vel_fits)
        return overall

    def _aggregate_taus(self, vel_fits):
        np = self.numpy
        vel_taus = {}
        for vk, fit in vel_fits:
            if fit.status == 'ok' and fit.tau is not None:
                vel_taus.setdefault(vk, []).append(fit.tau)
        agg_taus = {vk: np.mean(taus) for vk, taus in vel_taus.items()}
        overall_tau = np.mean(list(agg_taus.values())) if agg_taus else None
        return agg_taus, overall_tau

    def _respond(self, gcmd, velocity_taus, overall_tau, filament_diameter,
                 segment_time, filter_window):
        area = math.pi * (filament_diameter / 2.) ** 2
        lines = ["PA calibration results:"]
        for v in sorted(velocity_taus.keys()):
            flow = v * area
            lines.append("  flow=%5.2f  pressure_advance=%.3f" % (
                flow, velocity_taus[v]))
        if overall_tau is not None:
            lines.append("  overall pressure_advance=%.3f" % overall_tau)
            if overall_tau < PA_WARNING_LOW:
                lines.append(
                    "WARNING: detected PA is very low (%.3f). This may "
                    "indicate an issue with the sensor, hotend, or filament."
                    % overall_tau)
            if overall_tau < filter_window:
                lines.append(
                    "WARNING: detected PA (%.3f) is below filter_window "
                    "(%.4f). The signal filter may be distorting the "
                    "pressure response; try reducing filter_window."
                    % (overall_tau, filter_window))
            if overall_tau > 0.5 * segment_time:
                lines.append(
                    "WARNING: detected PA (%.3f) exceeds half of segment_time "
                    "(%.1f). The exponential decay may not have settled; "
                    "increase segment_time for a more reliable result."
                    % (overall_tau, segment_time))
        else:
            lines.append("Failed to detect Pressure Advance value.")
            lines.append("Check sensor and filament and try again.")
        gcmd.respond_info("\n".join(lines))

    def run(self, gcmd, extruder_test, data_collector, extruder_status,
            signal_filter, force_sign):
        reactor = self.printer.get_reactor()
        # Execute the extrusion test and collect force and move data
        filament_diameter = extruder_status['filament_diameter']
        segment_time = extruder_test.segment_time.get(gcmd)
        extruder_moves = extruder_test.gen_test(gcmd, filament_diameter,
                                                gen_force_sig_test=True)
        smooth_time = extruder_status['smooth_time']
        accel_limit = extruder_test.get_accel_limit(gcmd, filament_diameter,
                                                    smooth_time)
        extruder = data_collector.extruder
        old_e_accel = extruder.set_extrude_only_accel_limit(accel_limit)
        try:
            all_samples, all_moves = data_collector.collect(
                    lambda: extruder_test.run_test(extruder_moves))
        finally:
            extruder.set_extrude_only_accel_limit(old_e_accel)
        if self.fit_all_steps:
            all_samples = drop_wild_samples(self.numpy, all_samples)
        # Detect force_sign from the the last two of the extruder_moves
        if not force_sign:
            force_sign = detect_force_sign(all_samples, all_moves)
            if not force_sign:
                raise gcmd.error("Could not detect the sensor force direction. "
                                 "Check sensor and filament and try again.")
            gcmd.respond_info("Detected extrude_force_sign=%d" % force_sign)
        # Keep only constant-velocity moves skipping the first one (purge) and
        # the two last ones (force sign test), and match force samples to them
        cv_moves = self._filter_cv_moves(all_moves)[1:-2]
        if not cv_moves:
            raise self.printer.command_error("No move data captured")
        windows = _match_samples_to_moves(
                cv_moves, all_samples,
                max_start_gap=0. if self.fit_all_steps else self.max_start_gap)
        if not windows:
            raise self.printer.command_error(
                "No force samples matched to extruder moves")
        if self.fit_all_steps:
            area = math.pi * (filament_diameter / 2.) ** 2
            vel_fits, report_lines, flow = _background_process_exec(
                self.printer, self._run_joint_and_flow,
                (_group_windows_by_velocity(windows), force_sign, area))
            for line in report_lines:
                logging.info(line)
            return self._finish_joint(gcmd, vel_fits, filament_diameter,
                                      segment_time, flow)
        # Smooth force data of each window to reduce sensor noise
        smoothed_windows = _smooth_windows(self.numpy, windows, signal_filter)
        vel_groups = _group_windows_by_velocity(smoothed_windows)
        t0 = reactor.monotonic()
        # Phase 1: rough tau fit per window
        vel_fits, phase1_report_lines = _background_process_exec(
                self.printer, self._phase_remote_or_local,
                (1, (vel_groups, force_sign, signal_filter)))
        t1 = reactor.monotonic()
        for line in phase1_report_lines:
            logging.info(line)
        logging.info("Phase 1 wall time: %.3f s", t1 - t0)
        velocity_taus, _ = self._aggregate_taus(vel_fits)
        if len(velocity_taus) < len(vel_groups):
            raise self.printer.command_error(
                "PA calibration failed: force sensor data is noisy or "
                "unreliable. Check sensor connections, hotend mounting, "
                "recalibrate the sensor, and try again.")
        # K2 OpenKlipper: windows can be skipped (min_start_coverage), so
        # size by the highest window index rather than the window count
        drift_values = self._build_drift_values(
                max(w.idx for w in smoothed_windows) + 1, vel_fits)
        # Phase 2: refined joint fit per velocity group
        p2_fits, phase2_report_lines = _background_process_exec(
                self.printer, self._phase_remote_or_local,
                (2, (vel_groups, velocity_taus, drift_values, signal_filter)))
        t2 = reactor.monotonic()
        for line in phase2_report_lines:
            logging.info(line)
        logging.info("Phase 2 wall time: %.3f s", t2 - t1)
        p2_velocity_taus, p2_overall_tau = self._aggregate_taus(p2_fits)
        self._respond(gcmd, p2_velocity_taus, p2_overall_tau, filament_diameter,
                      segment_time, signal_filter.filter_window)
        if p2_velocity_taus:
            self.last_measured_pressure_advance = sorted(
                    [float(v) for v in p2_velocity_taus.values()])
        return p2_overall_tau

    def get_status(self, eventtime):
        if self.last_measured_pressure_advance is None:
            return {}
        res = {'last_measured_pressure_advance':
                    self.last_measured_pressure_advance}
        if self.last_flow_model is not None:
            res['last_flow_model'] = self.last_flow_model
        return res


class FlowModel:
    """K2 OpenKlipper: one pressure model for both directions of a step test.

    Molten plastic gets thinner the faster it flows: the pressure at a steady
    flow Q goes with Q^power, power under 1 (about 0.6 for a PETG on a K2).
    So pressure advance is not one number. It is the filament stored in the
    pressure, s*Q^power, over the flow, and a print needs it for the whole way
    from the wall's flow down to the corner's:
        pa(wall, corner) = s * (wall^power - corner^power) / (wall - corner)
    The time constants of the single steps are slopes in between, which is why
    slowing down reads higher than speeding up, and a test at a higher flow
    lower. A material factor on top of their mean only hid this.
    """
    POWERS = (0.30, 1.10)       # range searched
    PA_RANGE = (0.008, 0.25)    # slope at the high flow searched (s)
    DT = 0.001                  # simulation step (s)
    MAX_ERROR = 0.15            # largest error, as a fraction of the result

    def __init__(self, numpy, wall_flow, corner_flow):
        self.numpy = numpy
        self.wall_flow = wall_flow
        self.corner_flow = corner_flow

    def _simulate(self, start, end, ramp, length, powers, stores):
        # Pressure (as flow^power) from the end of a ramp from flow start to
        # end, for every power and store -> array (time, parameters)
        np = self.numpy
        n_ramp = max(int(math.ceil(ramp / self.DT)), 1)
        n = int(length / self.DT) + 2
        p = start ** powers
        inv = 1. / powers
        gain = self.DT / stores
        out = np.empty((n, len(powers)))
        for i in range(-n_ramp, n):
            if i >= 0:
                out[i] = p
            feed = end if i >= 0 else (
                start + (end - start) * (i + n_ramp + .5) / n_ramp)
            # Half step first: steady at a step the plain one is not
            mid = p + .5 * gain * (feed - np.maximum(p, 1e-9) ** inv)
            p = p + gain * (feed - np.maximum(mid, 1e-9) ** inv)
        return out

    def _sums(self, groups, powers, slopes):
        # Per step and parameter pair: x*x, x*y and y*y of the simulated
        # and the measured pressure without the step's own level and drift
        np = self.numpy
        high = max(g[1] for g in groups)
        stores = slopes / (powers * high ** (powers - 1.))
        res = []
        for start, end, ramp, steps in groups:
            length = max(float(np.max(dt)) for dt, _ in steps)
            sim = self._simulate(start, end, ramp, length, powers, stores)
            for dt, data in steps:
                pos = dt / self.DT
                i = pos.astype(int)
                f = (pos - i)[:, None]
                x = (sim[i] * (1. - f) + sim[i+1] * f).T
                t = dt - np.mean(dt)
                tt = max(float(np.sum(t * t)), 1e-30)
                x = x - np.mean(x, axis=1, keepdims=True)
                x = x - np.outer(np.matmul(x, t) / tt, t)
                y = data - np.mean(data)
                y = y - np.sum(y * t) / tt * t
                res.append((np.sum(x * x, axis=1), np.matmul(x, y),
                            np.sum(y * y) * np.ones(len(powers))))
        return np.array(res), stores

    def _cost(self, sums):
        # One force gain for all steps, both directions
        np = self.numpy
        xx, xy, yy = np.sum(sums, axis=0)
        return yy - xy * xy / np.maximum(xx, 1e-30)

    def pa(self, power, store, wall=None):
        wall = self.wall_flow if wall is None else wall
        low = self.corner_flow
        return store * (wall ** power - low ** power) / (wall - low)

    def fit(self, groups):
        """groups: [(flow before, flow, ramp time, [(times, forces)])], one
        per direction -> dict, or None without a result to trust."""
        np = self.numpy
        n_steps = sum(len(g[3]) for g in groups)
        if len(groups) != 2 or min(len(g[3]) for g in groups) < 4:
            return None
        powers = np.linspace(self.POWERS[0], self.POWERS[1], 9)
        slopes = np.geomspace(self.PA_RANGE[0], self.PA_RANGE[1], 18)
        dp, ds = powers[1] - powers[0], slopes[1] / slopes[0]
        for level in range(3):
            pp, ss = [a.ravel() for a in np.meshgrid(powers, slopes)]
            sums, stores = self._sums(groups, pp, ss)
            best = int(np.argmin(self._cost(sums)))
            power, slope = float(pp[best]), float(ss[best])
            if level == 2:
                break
            # Closer round the best: +-1.25 of the last spacing
            powers = np.linspace(max(power - 1.25 * dp, .2),
                                 power + 1.25 * dp, 9)
            slopes = slope * ds ** np.linspace(-1.25, 1.25, 9)
            dp, ds = powers[1] - powers[0], slopes[1] / slopes[0]
        # The lowest point between the grid's points, from a parabola through
        # the costs round the best one
        x, y = (pp - power) / dp, np.log(ss / slope) / math.log(ds)
        A = np.stack([np.ones(len(x)), x, y, x * x, x * y, y * y], axis=1)
        ATA = np.matmul(A.T, A)

        def lowest(costs):
            c = np.linalg.solve(ATA, np.matmul(A.T, costs / np.min(costs)))
            det = 4. * c[3] * c[5] - c[4] * c[4]
            if c[3] <= 0. or det <= 0.:
                return None
            px = (c[4] * c[2] - 2. * c[5] * c[1]) / det
            py = (c[4] * c[1] - 2. * c[3] * c[2]) / det
            return power + px * dp, slope * ds ** max(min(py, 50.), -50.)

        def result(costs):
            low = lowest(costs)
            if (low is None or not self.POWERS[0] < low[0] < self.POWERS[1]
                    or not self.PA_RANGE[0] < low[1] < self.PA_RANGE[1]):
                return None
            high = max(g[1] for g in groups)
            store = low[1] / (low[0] * high ** (low[0] - 1.))
            return float(low[0]), float(store), float(self.pa(low[0], store))

        best = result(self._cost(sums))
        # How far the result moves with a tenth of the steps left out
        left = [result(self._cost(sums[np.arange(n_steps) % 10 != part]))
                for part in range(min(10, n_steps))]
        if best is None or None in left:
            return None
        power, store, value = best
        left = np.array([r[2] for r in left])
        error = math.sqrt((len(left) - 1.) / len(left)
                          * float(np.sum((left - np.mean(left)) ** 2)))
        if error > self.MAX_ERROR * value:
            return None
        return {'pressure_advance': float(value), 'error': float(error),
                'power': power, 'store': store,
                'wall_flow': self.wall_flow, 'corner_flow': self.corner_flow}


class PAPosterior:
    # Tracks P(pa | test outcomes) Bayesian posterior over an adaptive PA grid
    # for a log-logistic overshoot-likelihood model

    GRID_ABS_INC = 0.0005         # min posterior grid step (absolute)
    GRID_REL_INC = 0.005          # min posterior grid step (fraction of PA)
    LIKELIHOOD_BETA = 20.         # log-logistic shape parameter (steepness)
    LIKELIHOOD_POWER = 0.5        # likelihood tempering exponent (<1 robust)
    LIKELIHOOD_FLOOR = 0.05       # irreducible misclassification probability

    def __init__(self, numpy, pa_min, pa_max):
        self.numpy = np = numpy
        self.pa_grid = self._gen_pa_grid(pa_min, pa_max)
        n = len(self.pa_grid)
        self.posterior = np.ones(n, dtype=np.float64) / n

    def _gen_pa_grid(self, pa_min, pa_max):
        # Generate adaptive grid
        current = max(pa_min, self.GRID_ABS_INC)
        points = []
        while current < pa_max:
            points.append(current)
            current += max(self.GRID_ABS_INC, current * self.GRID_REL_INC)
        return self.numpy.array(points)

    def _p_overshoot(self, pa):
        # Compute probability of measuring overshoot at a given pa value
        # for the true pa values from pa_grid using log-logistic CDF
        span = 1. - 2. * self.LIKELIHOOD_FLOOR
        ratio = (pa / self.pa_grid) ** self.LIKELIHOOD_BETA
        return self.LIKELIHOOD_FLOOR + span * ratio / (1. + ratio)

    def update(self, pa, overshoot):
        likelihood = self._p_overshoot(pa)
        if not overshoot:
            likelihood = 1. - likelihood
        self.posterior *= likelihood ** self.LIKELIHOOD_POWER
        self.posterior /= self.numpy.sum(self.posterior)

    def _cdf(self):
        cdf = self.posterior.cumsum()
        return cdf / cdf[-1]

    def median(self):
        np = self.numpy
        cdf = self._cdf()
        return self.pa_grid[np.argmin(np.abs(cdf - 0.5))]

    def ci(self, level):
        np = self.numpy
        cdf = self._cdf()
        n = len(self.pa_grid)
        half = (1. - level) / 2.
        ci_low = self.pa_grid[max(0, np.searchsorted(cdf, half) - 1)]
        ci_high = self.pa_grid[min(n - 1, np.searchsorted(cdf, 1. - half) + 1)]
        return ci_low, ci_high


class SearchOvershootTest:
    """Find optimal PA via Bayesian binary search for the overshoot threshold.

    An initial phase probes increasing PA values to find where overshoot
    begins (each outcome updating the posterior), then a refinement phase
    tests at the posterior median until the 95% CI is narrow enough.
    """

    STEADY_STATE_TAIL = 0.2          # fraction of tail for steady-state mean
    OVERSHOOT_THRESHOLD = 0.99       # integral threshold value for an overshoot
    OVERSHOOT_VOTE_FRACTION = 0.4    # fraction of windows to declare overshoot
    FORCE_SMOOTH_TIME_SETTLE = 2.0   # extra window around flow change to test
    ZERO_VEL_THRESHOLD = 0.1         # min velocity to keep an accel move
    PA_SEARCH_START = 0.05           # starting PA for overshoot search
    PA_SEARCH_MAX = 2.0              # hard upper limit for PA search
    PA_SEARCH_MAX_STEP = 0.2         # max PA increase per discovery step
    PA_CI_ABS_TOL = 0.02             # stop: max 95% CI width (absolute)
    PA_CI_REL_TOL = 0.30             # stop: max 95% CI width (fraction of est.)
    PA_MAX_TESTS = 30                # refinement test safety limit
    PA_RANGE_WARNING_FRACTION = 0.10 # PA proximity to boundary for warning
    PA_WARNING_HIGH_MARGIN = 0.2     # warn if PA within this of PA_SEARCH_MAX
    PA_CORRECTED_REL_START = 0.5     # relative corrected PA search start
    PA_CORRECTED_ABS_TOL = 0.002     # absolute corrected PA search tolerance
    PA_CORRECTED_REL_TOL = 0.001     # relative corrected PA search tolerance
    SIMULATION_SEG_TIME = 0.0001     # simulation time step (s)
    CORRECTION_MIN_FRACTION = 0.05   # min PA correction fraction to report

    def __init__(self, printer, numpy, scipy=None):
        self.printer = printer
        self.numpy = numpy
        self.scipy = scipy
        self.gcode = printer.lookup_object('gcode')
        self.last_measured_pressure_advance = None
        self.last_corrected_pressure_advance = None

    def _filter_accel_moves(self, all_moves):
        accel_moves = []
        for m in all_moves:
            if m.accel == 0.:
                continue
            end_v = m.start_v + m.accel * m.move_t
            if min(abs(m.start_v), abs(end_v)) < self.ZERO_VEL_THRESHOLD:
                continue
            accel_moves.append((m, m.accel))
        return accel_moves

    def _get_force_settle_time(self, smooth_time, signal_filter):
        return self.FORCE_SMOOTH_TIME_SETTLE * max(smooth_time,
                                                   signal_filter.filter_window)

    def _estimate_steady_state(self, forces):
        np = self.numpy
        n = len(forces)
        tail_start = int(n * (1. - self.STEADY_STATE_TAIL))
        if tail_start < 1:
            tail_start = 1
        return np.mean(forces[tail_start:])

    def _check_window_overshoot(self, detrended, accel, force_sign):
        np = self.numpy
        n = len(detrended)
        if n < 2:
            return None
        # Ignore the last half of detrending window, helps detecting strong
        # undershoot when the pressure is still settling in the tail.
        data_end = int(n * (1. - self.STEADY_STATE_TAIL * 0.5))
        data = detrended[:data_end]
        mean_abs = np.mean(np.abs(data))
        if mean_abs < FORCE_EPS:
            return None
        sign = force_sign if accel < 0 else -force_sign
        signed_mean = sign * np.mean(data)
        ratio = signed_mean / mean_abs
        return ratio < self.OVERSHOOT_THRESHOLD, ratio

    def _check_overshoot(self, votes):
        valid = [v for v in votes if v is not None]
        if not valid:
            return False, [], 0
        overshoot_votes = [v[0] for v in valid]
        ratios = [v[1] for v in valid]
        n_overshoot = sum(overshoot_votes)
        has_overshoot = (n_overshoot / len(overshoot_votes)
                         >= self.OVERSHOOT_VOTE_FRACTION)
        return has_overshoot, ratios, n_overshoot

    def _format_ratios(self, ratios):
        if not ratios:
            return 'N/A'
        sorted_ratios = sorted(ratios)
        n_show = max(1, int(len(sorted_ratios) * self.OVERSHOOT_VOTE_FRACTION))
        shown = sorted_ratios[:n_show]
        parts = ['%.4f' % r for r in shown]
        if n_show < len(sorted_ratios):
            parts.append('..')
            parts.append('%.4f' % sorted_ratios[-1])
        return '[' + ','.join(parts) + ']'

    def test_pa(self, gcmd, extruder_test, data_collector,
                extruder_status, signal_filter, pressure_advance, force_sign):
        gcmd.respond_info(
                "Test %d: pressure_advance=%.4f ..."
                % (self._test_count + 1, pressure_advance))
        filament_diameter = extruder_status['filament_diameter']
        smooth_time = extruder_status['smooth_time']
        extruder = data_collector.extruder
        self.gcode.run_script_from_command(
            "SET_PRESSURE_ADVANCE ADVANCE=%.6f" % pressure_advance)
        old_pa_flag = extruder.set_enable_pa_for_extrude_only_moves(True)
        extruder_moves = extruder_test.gen_test(
                gcmd, filament_diameter, full_purge=not self._extruder_purged)
        velocities = [v for _, v in extruder_moves]
        all_samples, all_moves = data_collector.collect(
            lambda: extruder_test.run_test(extruder_moves))
        self._extruder_purged = True
        extruder.set_enable_pa_for_extrude_only_moves(old_pa_flag)
        accel_moves = self._filter_accel_moves(all_moves)
        if not accel_moves:
            raise self.printer.command_error("No move data captured")
        match_window = 2. * self._get_force_settle_time(smooth_time,
                                                        signal_filter)
        windows = _match_samples_to_moves(
                accel_moves, all_samples, match_window)
        if not windows:
            raise self.printer.command_error(
                "No force samples matched to extruder moves")
        smoothed_windows = _smooth_windows(self.numpy, windows, signal_filter)
        vel_groups = _group_windows_by_velocity(smoothed_windows)
        vel_results = []
        detected_overshoot = False
        for vk, group in vel_groups.items():
            votes = []
            for window in group:
                steady = self._estimate_steady_state(window.data)
                detrended = window.data - steady
                votes.append(self._check_window_overshoot(
                    detrended, window.accel, force_sign))
            has_overshoot, ratios, n_overshoot = self._check_overshoot(votes)
            vel_results.append(PATestVelocityResult(
                velocity=vk, overshoot=has_overshoot,
                ratios=ratios, n_overshoot=n_overshoot))
            if has_overshoot:
                detected_overshoot = True
            logging.info(
                    "PA=%.4f vel=%.2f overshoot=%d n_overshoot=%d ratios=%s" % (
                        pressure_advance, vk, has_overshoot, n_overshoot,
                        self._format_ratios(ratios)))
        self._test_count += 1
        gcmd.respond_info("Tested pressure_advance=%.4f -> %s" % (
            pressure_advance,
            'overshoot' if detected_overshoot else 'no overshoot'))
        return PATestResult(
            pressure_advance=pressure_advance,
            overshoot=detected_overshoot,
            vel_results=vel_results)

    def _find_overshoot(self, test_cb, posterior):
        # Increase PA until overshoot is confirmed twice
        pa = self.PA_SEARCH_START
        prev_overshoot = False
        while pa <= self.PA_SEARCH_MAX:
            res = test_cb(pa)
            posterior.update(pa, res.overshoot)
            if res.overshoot and prev_overshoot:
                return
            prev_overshoot = res.overshoot
            pa = min(pa * 2., pa + self.PA_SEARCH_MAX_STEP)
        raise self.printer.command_error(
            "No overshoot detected up to pressure_advance=%.2f. "
            "Check sensor or try a higher flow rate."
            % self.PA_SEARCH_MAX)

    def _bayesian_search(self, test_cb, posterior):
        # Test at the posterior median (maximum information gain)
        # until the 95% CI is narrower than the adaptive tolerance
        pa_estimate = posterior.median()
        while self._test_count < self.PA_MAX_TESTS:
            res = test_cb(pa_estimate)
            posterior.update(pa_estimate, res.overshoot)
            pa_estimate = posterior.median()
            ci_lo, ci_hi = posterior.ci(0.95)
            tol = max(self.PA_CI_ABS_TOL, self.PA_CI_REL_TOL * pa_estimate)
            logging.info(
                    "Posterior: pa_estimate=%.4f 95%% CI=[%.4f, %.4f] tol=%.4f"
                    % (pa_estimate, ci_lo, ci_hi, tol))
            if ci_hi - ci_lo < tol:
                break
        return posterior

    def _search_optimal_pa(self, gcmd, extruder_test, data_collector,
                           extruder_status, signal_filter, force_sign,
                           pa_range=None):
        results = []
        def test_cb(pa):
            res = self.test_pa(
                gcmd, extruder_test, data_collector,
                extruder_status, signal_filter, pa, force_sign)
            results.append(res)
            return res
        # A user-supplied PA_RANGE acts as the prior support; otherwise
        # find the overshoot region first and refine it via the posterior
        if pa_range is not None:
            pa_min, pa_max = pa_range
        else:
            pa_min, pa_max = 0., self.PA_SEARCH_MAX
        posterior = PAPosterior(self.numpy, pa_min, pa_max)
        if pa_range is None:
            self._find_overshoot(test_cb, posterior)
        self._bayesian_search(test_cb, posterior)
        return posterior, results

    def _log_search_stats(self, results, optimal_pa, corrected_pa, area, ci90):
        rows = []
        for idx, res in enumerate(results):
            for vr in res.vel_results:
                rows.append((
                    idx + 1, res.pressure_advance, vr.velocity,
                    vr.overshoot, vr.n_overshoot,
                    self._format_ratios(vr.ratios)))
        rows.sort(key=lambda r: (r[1], r[2]))
        logging.info("--- PA Search Details ---")
        logging.info("  %-4s %-10s %-8s %-10s %-42s",
                      '#', 'PA', 'vel', 'overshoot', 'ratios')
        logging.info("  " + "-" * 76)
        prev_pa = None
        marked_optimal = False
        for tnum, pa, vk, is_overshoot, n_overshoot, ratio_str in rows:
            if not marked_optimal and pa >= optimal_pa:
                logging.info("  >> optimal PA ~ %.4f << " % optimal_pa)
                marked_optimal = True
            label = ('Y (v=%d)' if is_overshoot else 'N (v=%d)') % n_overshoot
            if pa != prev_pa:
                logging.info("  %-4d %-10.4f %-8.2f %-10s %-42s" % (
                    tnum, pa, vk, label, ratio_str))
                prev_pa = pa
            else:
                logging.info("  %-4s %-10s %-8.2f %-10s %-42s" % (
                    '', '', vk, label, ratio_str))
        ci_lo, ci_hi = ci90
        logging.info("  90%% CI: [%.4f, %.4f] (width %.4f)" % (ci_lo, ci_hi,
                                                               ci_hi - ci_lo))
        logging.info(
                "  Simulation-corrected PA: %.4f (raw: %.4f)" % (
                    corrected_pa, optimal_pa))

    # Simulation helpers for PA correction

    def _calc_pa(self, times, positions, extruder_pa, smooth_time):
        # Calculate PA-compensated extruder positions
        np = self.numpy
        pa_dt = extruder_pa / self.SIMULATION_SEG_TIME
        pos_diffs = np.diff(positions)
        pa_positions = positions + pa_dt * np.append(pos_diffs, pos_diffs[-1])
        pa_filter = TriangularWindowFilter(np, smooth_time)
        # Smooth velocity and not positions, since triangular filter will smooth
        # linear function incorrectly at boundaries (result is non-linear)
        return np.cumsum(np.append(
            pa_positions[0], pa_filter.smooth(times, np.diff(pa_positions))))

    def _calc_nozzle_flow(self, positions, system_pa):
        # Simulate nozzle first-order pressure response
        np = self.numpy
        dt_pa = self.SIMULATION_SEG_TIME / system_pa
        if self.scipy is not None:
            return self.scipy.signal.lfilter(
                    [dt_pa], [1., -(1. - dt_pa)], positions)
        n = len(positions)
        out = np.empty(n, dtype=np.float64)
        out[0] = last = positions[0]
        for i in range(1, n):
            last += (positions[i] - last) * dt_pa
            out[i] = last
        return out

    def _simulate_velocity_step(self, slow_vel, fast_vel, accel, smooth_time,
                                signal_filter):
        # Generate a synthetic velocity step from slow to fast velocity
        np = self.numpy
        seg_time = self.SIMULATION_SEG_TIME
        accel_time = (fast_vel - slow_vel) / accel
        settle_time = self._get_force_settle_time(smooth_time, signal_filter)
        total_duration = 2. * settle_time + accel_time
        n_samples = int(total_duration / seg_time + 0.5)
        times = np.arange(n_samples, dtype=np.float64) * seg_time
        accel_start = settle_time
        accel_end = accel_start + accel_time
        velocities = np.where(times > accel_end, fast_vel, slow_vel + np.where(
            times < accel_start, 0., accel * (times - accel_start)))
        return times, velocities

    def _simulate_force_signal(self, times, velocities, configured_pa,
                               system_pa, smooth_time, signal_filter):
        # Simulate the full PA chain and return detrended force signal
        np = self.numpy
        cmd_pos = np.cumsum(velocities) * self.SIMULATION_SEG_TIME
        smoothed_pa = self._calc_pa(times, cmd_pos, configured_pa, smooth_time)
        actual_pos = self._calc_nozzle_flow(smoothed_pa, system_pa)
        # Force in mm (without stiffness coefficient)
        force = smoothed_pa - actual_pos
        filtered_force = signal_filter.smooth(times, force)
        steady = self._estimate_steady_state(filtered_force)
        return filtered_force - steady

    def _simulate_check_overshoot(self, configured_pa, system_pa, smooth_time,
                                  signal_filter, times, velocities):
        # Simulate PA chain for a velocity step and check for overshoot
        detrended = self._simulate_force_signal(
            times, velocities, configured_pa, system_pa,
            smooth_time, signal_filter)
        # accel and force_sign values are just hardcoded conventions to
        # represent a generated acceleration direction and a maching force
        return self._check_window_overshoot(detrended, accel=1., force_sign=1.)

    def _find_corrected_pa(self, detected_pa, smooth_time, signal_filter,
                           slow_velocity, fast_velocity, accel):
        # Binary search over system_pa to find corrected PA value
        times, velocities = self._simulate_velocity_step(
            slow_velocity, fast_velocity, accel, smooth_time, signal_filter)
        def sim_test_cb(system_pa):
            res = self._simulate_check_overshoot(
                    detected_pa, system_pa, smooth_time, signal_filter,
                    times, velocities)
            if res is None:
                return False
            return res[0]
        left = detected_pa * self.PA_CORRECTED_REL_START
        right = detected_pa
        if not sim_test_cb(left) or sim_test_cb(right):
            return detected_pa
        while True:
            m = 0.5 * (left + right)
            tol = max(self.PA_CORRECTED_ABS_TOL, self.PA_CORRECTED_REL_TOL * m)
            if right - left <= tol:
                return m
            if sim_test_cb(m):
                left = m
            else:
                right = m

    def _respond(self, gcmd, optimal_pa, corrected_pa, pa_range):
        lines = ["Search complete: %d tests, pressure_advance=%.4f" % (
            self._test_count, optimal_pa)]
        if optimal_pa < PA_WARNING_LOW:
            lines.append(
                "WARNING: tuned PA is very low (%.4f). This may indicate "
                "an issue with the sensor, hotend, or filament." % optimal_pa)
        if self.PA_WARNING_HIGH_MARGIN + optimal_pa > self.PA_SEARCH_MAX:
            lines.append(
                "WARNING: tuned PA is very high (%.4f, limit=%.2f). This "
                "may indicate an issue with the sensor, hotend, or filament."
                % (optimal_pa, self.PA_SEARCH_MAX))
        if corrected_pa is not None:
            lines.append("PA correction: pressure_advance=%.4f" % corrected_pa)
            lines.append("(accounts for force data filtering)")
        if pa_range is not None:
            lo, hi = pa_range
            warn_range = 0.5 * (lo + hi) * self.PA_RANGE_WARNING_FRACTION
            if hi < self.PA_SEARCH_MAX and hi - optimal_pa <= warn_range:
                lines.append(
                    "WARNING: tuned PA is too close to PA_RANGE upper "
                    "bound (%.4f). The optimal value may be higher." % hi)
            if lo > 0 and optimal_pa - lo <= warn_range:
                lines.append(
                    "WARNING: tuned PA is too close to PA_RANGE lower "
                    "bound (%.4f). The optimal value may be lower." % lo)
        gcmd.respond_info("\n".join(lines))

    def _parse_pa_range(self, gcmd):
        raw = gcmd.get('PA_RANGE', None)
        if raw is None:
            return None
        parts = [v.strip() for v in raw.split(',')]
        if len(parts) != 2:
            raise self.printer.command_error(
                "PA_RANGE requires two comma-separated values (min,max)")
        try:
            lo, hi = float(parts[0]), float(parts[1])
        except ValueError:
            raise self.printer.command_error(
                "PA_RANGE: invalid numeric value in '%s'" % raw)
        if lo < 0:
            raise self.printer.command_error(
                "PA_RANGE: min must be non-negative")
        if hi > self.PA_SEARCH_MAX:
            raise self.printer.command_error(
                "PA_RANGE: max exceeds search limit (%.2f)"
                % self.PA_SEARCH_MAX)
        if lo >= hi:
            raise self.printer.command_error(
                "PA_RANGE: min must be less than max")
        return (lo, hi)

    def _test_force_sign(self, gcmd, extruder_test, data_collector,
                         filament_diameter):
        seg_time = extruder_test.segment_time.get(gcmd)
        extruder_moves = extruder_test.gen_test(
                gcmd, filament_diameter, full_purge=True,
                test_repetitions=0, gen_force_sig_test=True)
        all_samples, all_moves = data_collector.collect(
                lambda: extruder_test.run_test(extruder_moves))
        force_sign = detect_force_sign(all_samples, all_moves)
        self._extruder_purged = True
        if not force_sign:
            raise gcmd.error("Could not detect the sensor force direction."
                            " Check sensor and filament and try again.")
        return force_sign

    def run(self, gcmd, extruder_test, data_collector, extruder_status,
            signal_filter, force_sign):
        self.last_measured_pressure_advance = None
        self.last_corrected_pressure_advance = None
        self._extruder_purged = False
        self._test_count = 0
        filament_diameter = extruder_status['filament_diameter']
        area = math.pi * (filament_diameter / 2.) ** 2
        smooth_time = extruder_status['smooth_time']
        pa_range = self._parse_pa_range(gcmd)

        accel_limit = extruder_test.get_accel_limit(gcmd, filament_diameter,
                                                    smooth_time)
        extruder = data_collector.extruder
        old_e_accel = extruder.set_extrude_only_accel_limit(accel_limit)
        self.gcode.run_script_from_command("SET_PRESSURE_ADVANCE ADVANCE=0")

        try:
            if not force_sign:
                force_sign = self._test_force_sign(
                        gcmd, extruder_test, data_collector, filament_diameter)
                gcmd.respond_info("Detected extrude_force_sign=%d" % force_sign)
            gcmd.respond_info("Searching for optimal pressure_advance...")
            posterior, results = self._search_optimal_pa(
                gcmd, extruder_test, data_collector,
                extruder_status, signal_filter, force_sign, pa_range)
        finally:
            extruder.set_extrude_only_accel_limit(old_e_accel)

        self.gcode.run_script_from_command("SET_PRESSURE_ADVANCE ADVANCE=%.6f" %
                                           extruder_status['pressure_advance'])

        # Use the posterior median as the point estimate: it is unbiased
        # under the multiplicative likelihood model, unlike the mean
        optimal_pa = posterior.median()
        ci90 = posterior.ci(0.90)
        self.last_measured_pressure_advance = float(optimal_pa)
        slow_velocity = extruder_test.get_slow_velocity(gcmd, filament_diameter)
        fast_velocity = extruder_test.get_fast_velocity(gcmd, filament_diameter)
        corrected_pa = self._find_corrected_pa(
                optimal_pa, smooth_time, signal_filter,
                slow_velocity, fast_velocity, accel_limit)
        self._log_search_stats(results, optimal_pa, corrected_pa, area, ci90)
        if (abs(corrected_pa - optimal_pa) <
            self.CORRECTION_MIN_FRACTION * optimal_pa):
            corrected_pa = None
        self._respond(gcmd, optimal_pa, corrected_pa, pa_range)
        if corrected_pa is not None:
            self.last_corrected_pressure_advance = float(corrected_pa)
        return corrected_pa or optimal_pa

    def get_status(self, eventtime):
        status = {}
        if self.last_measured_pressure_advance is not None:
            status['last_measured_pressure_advance'] = \
                    [self.last_measured_pressure_advance]
        if self.last_corrected_pressure_advance is not None:
            status['last_corrected_pressure_advance'] = \
                    self.last_corrected_pressure_advance
        return status


class PATester:
    def __init__(self, config):
        self.printer = config.get_printer()
        try:
            self.numpy = importlib.import_module('numpy')
        except ImportError:
            raise self.printer.command_error(
                "Failed to import `numpy` module, make sure it was "
                "installed via `~/klippy-env/bin/pip install`")
        use_scipy = config.getboolean('use_scipy', False)
        try:
            self.scipy = importlib.import_module('scipy') if use_scipy else None
        except ImportError:
            raise self.printer.command_error(
                "Failed to import `scipy` module, make sure it was "
                "installed via `~/klippy-env/bin/pip install`")
        self.force_sensor = config.get('force_sensor', None)
        self.extruder = config.get('extruder', None)
        self.filter_window = FloatParam(config, 'filter_window', 0.01,
                                        above=0.0, maxval=0.04)
        self.methods = {
                'step_response': StepResponseTest(self.printer, self.numpy,
                                                  self.scipy),
                'search_overshoot': SearchOvershootTest(self.printer,
                                                        self.numpy, self.scipy),
            }
        # K2 OpenKlipper: the fit quality limit as an option (the K2 nozzle
        # gauge arrives in 50 ms windows, unlike a continuous load cell)
        self.methods['step_response'].MAX_FIT_MSE_PHASE1 = config.getfloat(
            'max_fit_mse', StepResponseTest.MAX_FIT_MSE_PHASE1, above=0.)
        # Longest sample gap allowed in a segment's first 40 ms
        # (0 = keep every window, as upstream)
        self.methods['step_response'].max_start_gap = config.getfloat(
            'max_start_gap', 0., minval=0., maxval=0.1)
        # Optional compute server for the fits (see serve_pa_fit)
        srt = self.methods['step_response']
        srt.remote_url = config.get('remote_compute_url', None) or None
        srt.remote_token = config.get('remote_compute_token', None)
        srt.remote_timeout = config.getfloat('remote_compute_timeout', 30.,
                                             minval=1., maxval=300.)
        # Fit every step of one speed together instead of one by one, and
        # refuse a result whose error is over max_fit_error (a fraction of
        # it). max_fit_mse, max_start_gap and filter_window are not used then.
        self.methods['step_response'].fit_all_steps = config.getboolean(
            'fit_all_steps', False)
        self.methods['step_response'].max_fit_error = config.getfloat(
            'max_fit_error', StepResponseTest.max_fit_error, above=0.,
            maxval=1.)
        # Also fit pressure advance as it changes with the flow, for walls
        # printed at wall_flow that slow to corner_flow in a corner (mm^3/s)
        if config.getboolean('flow_model', False):
            corner = config.getfloat('corner_flow', 0.6, above=0.)
            self.methods['step_response'].flow_model = FlowModel(
                self.numpy, config.getfloat('wall_flow', 10., above=corner),
                corner)
        self.default_method = config.getchoice(
            'method', list(self.methods.keys()), 'step_response')
        self.extruder_test = PACalibrationExtruderTest(config)
        self.force_sign = IntParam(config, 'extrude_force_sign', 0,
                                   minval=-1, maxval=1)
        self.last_pressure_advance = None
        self.last_pa_test_method_name = None
        self.gcode = self.printer.lookup_object('gcode')
        self.gcode.register_command(
                "TEST_PRESSURE_ADVANCE", self.cmd_TEST_PRESSURE_ADVANCE,
                desc=self.cmd_TEST_PRESSURE_ADVANCE_help)
        self.gcode.register_command(
                "PA_CALIBRATE", self.cmd_PA_CALIBRATE,
                desc=self.cmd_PA_CALIBRATE_help)

    def _resolve_extruder(self, gcmd):
        toolhead = self.printer.lookup_object('toolhead')
        active_extruder = toolhead.get_extruder()
        if active_extruder is None:
            raise self.printer.command_error(
                "No active extruder, the tested extruder must be activated")
        active_name = active_extruder.get_name()
        name = gcmd.get('EXTRUDER', self.extruder)
        if name is None:
            name = active_name
        elif name != active_name:
            raise self.printer.command_error(
                "Another extruder '%s' is currently active" % (active_name,))
        extruder = self.printer.lookup_object(name, None)
        if extruder is None:
            raise self.printer.command_error(
                "Extruder '%s' not found" % (name,))
        return extruder

    def _resolve_loadcell(self, gcmd):
        name = gcmd.get('FORCE_SENSOR', self.force_sensor)
        if name is None:
            name = self._auto_detect_loadcell()
        if name is None:
            raise self.printer.command_error(
                "No loadcell: configure 'force_sensor' in [pa_tester] "
                "or pass FORCE_SENSOR= to PA_CALIBRATE")
        obj = self.printer.lookup_object(name, None)
        if obj is None:
            raise self.printer.command_error(
                "Force sensor '%s' not found" % (name,))
        if hasattr(obj, 'get_load_cell'):
            loadcell = obj.get_load_cell()
        else:
            loadcell = obj
        return loadcell, name

    def _auto_detect_loadcell(self):
        lc_objects = self.printer.lookup_objects("load_cell_probe")
        lc_objects.extend(self.printer.lookup_objects("load_cell"))
        if not lc_objects:
            return None
        if len(lc_objects) > 1:
            names = ', '.join(n for n, o in lc_objects)
            raise self.printer.command_error(
                "Multiple loadcells found (%s): configure 'force_sensor' "
                "in [pa_tester] or pass FORCE_SENSOR= to PA_CALIBRATE"
                % (names,))
        return lc_objects[0][0]

    def get_status(self, eventtime):
        status = {k: v
                  for k, v in {'last_pressure_advance_test':
                                self.last_pa_test_method_name,
                               'last_pressure_advance':
                                self.last_pressure_advance}.items()
                  if v is not None}
        if self.last_pa_test_method_name is not None:
            method = self.methods.get(self.last_pa_test_method_name)
            status.update(method.get_status(eventtime))
        return status

    def _run_pa_test(self, gcmd):
        method_name = gcmd.get('METHOD', self.default_method).lower()
        method = self.methods.get(method_name)
        if method is None:
            raise self.printer.command_error(
                "Unknown method '%s' (available: %s)"
                % (method_name, ', '.join(sorted(self.methods.keys()))))
        extruder = self._resolve_extruder(gcmd)
        loadcell, _ = self._resolve_loadcell(gcmd)
        systime = self.printer.get_reactor().monotonic()
        extruder_status = extruder.get_status(systime)
        if 'smooth_time' not in extruder_status:
            raise gcmd.error("Active extruder does not have a stepper")
        if not extruder_status['can_extrude']:
            raise gcmd.error(
                "Extruder cannot extrude\n"
                "See the 'min_extrude_temp' config option for details")
        collector = PACalibrationDataCollector(self.printer, extruder, loadcell)
        signal_filter = TriangularWindowFilter(
                self.numpy, self.filter_window.get(gcmd))
        force_sign = self.force_sign.get(gcmd)
        self.last_pressure_advance = None
        self.methods['step_response'].last_flow_model = None
        pressure_advance = method.run(
                gcmd, self.extruder_test, collector, extruder_status,
                signal_filter, force_sign)
        if pressure_advance is not None:
            self.last_pressure_advance = float(pressure_advance)
        self.last_pa_test_method_name = method_name

    cmd_TEST_PRESSURE_ADVANCE_help = "Measures the optimal Pressure Advance" + \
            " for the currently loaded filament using the hotend loadcell"
    def cmd_TEST_PRESSURE_ADVANCE(self, gcmd):
        self._run_pa_test(gcmd)

    cmd_PA_CALIBRATE_help = "Calibrate Pressure Advance for the currently" + \
            " loaded filament using the hotend loadcell"
    def cmd_PA_CALIBRATE(self, gcmd):
        self._run_pa_test(gcmd)
        self._apply_pa_result(self.last_pressure_advance)

    def _apply_pa_result(self, pressure_advance):
        if pressure_advance is not None:
            self.gcode.run_script_from_command(
                "SET_PRESSURE_ADVANCE ADVANCE=%.6f" % pressure_advance)


def load_config(config):
    return PATester(config)
