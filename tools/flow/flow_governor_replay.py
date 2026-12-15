#!/usr/bin/env python3
# Replay a staircase log (<name>_motor.csv + <name>_marks.csv from
# MOTOR_LOG_START / PA_LOG_MARK) or a governor log (flowgov_*.csv) through
# the flow governor's decisions.
#   flow_governor_replay.py [--hz 2] <name or flowgov csv> [...]
import csv, importlib.util, os, sys
here = os.path.dirname(os.path.abspath(__file__))
for cand in (os.path.join(here, 'hark_flow_governor.py'),
             os.path.join(here, '..', '..', 'klippy', 'extras', 'hark_flow_governor.py')):
    if os.path.exists(cand):
        spec = importlib.util.spec_from_file_location('hfg', cand)
        hfg = importlib.util.module_from_spec(spec); spec.loader.exec_module(hfg)
        break
def staircase(name, hz):
    marks = [(float(r['print_time']), float(r['label'].lstrip('f'))) for r in csv.DictReader(open(name + '_marks.csv'))]
    rows = [r for r in csv.DictReader(open(name + '_motor.csv')) if r['iq']]
    out, last = [], None
    for r in rows:
        t = float(r['print_time'])
        if last is not None and t - last < 1. / hz - 0.01:
            continue
        last = t
        flow = 0.
        for i, (mt, f) in enumerate(marks):
            end = marks[i + 1][0] - 0.45 if i + 1 < len(marks) else mt + 3.0
            if mt <= t < end:
                flow = f
        out.append((t, flow, flow > 0., float(r['iq'])))
    return out
def govlog(path):
    return [(float(r['print_time']), float(r['flow']), float(r['xy_speed']) > 1., float(r['iq']))
            for r in csv.DictReader(open(path)) if r['iq']]
args = sys.argv[1:]; hz = 2.
if args and args[0] == '--hz':
    hz = float(args[1]); args = args[2:]
for name in args:
    samples = govlog(name) if name.endswith('.csv') else staircase(name, hz)
    core = hfg.GovernorCore()
    print("%s: %d samples" % (os.path.basename(name), len(samples)))
    n = 0
    for t, flow, moving, iq in samples:
        for ev in core.sample(t, flow, moving, iq):
            n += 1
            print("   t+%5.1f s  at %4.1f mm^3/s: %-5s cap %-5s %s" % (t - samples[0][0], flow, ev['action'], ("%.1f" % ev['cap']) if ev['cap'] else "none", ev['why']))
    if not n:
        print("   no action (printing %s A, rest %s A)" % (core.work_iq and round(core.work_iq, 2), core.rest_iq and round(core.rest_iq, 2)))
