"""CANCEL_PRINT part way through the Hi's START_PRINT (issue 44): whichever
line it stops at, END_PRINT parks without touching anything and the next
start never works with a wrong Z zero."""
import unittest

import test_hi_dirty_nozzle as dirty
import test_hi_import_1215 as base

WARM = 'SET_GCODE_VARIABLE MACRO=START_PRINT VARIABLE=warm_ready VALUE=1'


class Stop(Exception):
    pass


class Run(dirty.Run):
    """Also keeps macro variables and what is homed, and can be cancelled
    before any line."""

    def __init__(self, test, stop=None, **kw):
        super().__init__(test, **kw)
        self.stop, self.count = stop, 0
        self.off = 0.
        self.p['hark_flow_cal'] = {}
        self.p['k2_cfs'] = dict(fitted=False, active_slot=None)
        self.p['configfile']['settings'].update(
            extruder=dict(min_extrude_temp=170., pressure_advance=.06),
            printer=dict(max_velocity=500., max_accel=12000.,
                         square_corner_velocity=5.,
                         minimum_cruise_ratio=.5))

    def cmd(self, line):
        if self.count == self.stop:
            self.stop = None
            raise Stop()
        self.count += 1
        word = line.split()[0]
        if word == "SET_GCODE_VARIABLE":
            args = dict(a.split("=", 1) for a in line.split()[1:])
            self.p['gcode_macro ' + args['MACRO']][args['VARIABLE']] = \
                args['VALUE'].strip("\"'")
        if line == "SET_KINEMATIC_POSITION CLEAR=Z":
            self.log.append(line)
            self.p['toolhead']['homed_axes'] = 'xy'
            return
        super().cmd(line)

    def cancel(self):
        self.rel = False
        self.p['print_stats']['state'] = 'cancelled'
        self.p['toolhead']['position'] = {
            k.lower(): v for k, v in self.pos.items()}
        self.p['gcode_move'].update(position=self.p['toolhead']['position'])
        self.p['extruder'].update(temperature=200., can_extrude=True)
        self.moves, self.log = [], []
        self.cmd("END_PRINT")


class CancelStartTest(base.HiMacroTest):
    def z_from(self, run):
        return run.p['gcode_macro _HI_HOME_Z_MODE']['z_from']

    def test_every_line_of_the_nozzle_clean(self):
        whole = Run(self)
        whole.cmd("NOZZLE_CLEAR MATERIAL=PETG")
        self.assertGreater(whole.count, 60)
        forgotten = 0
        for n in range(1, whole.count + 1):
            run = Run(self, stop=n)
            try:
                run.cmd("NOZZLE_CLEAR MATERIAL=PETG")
            except Stop:
                pass
            run.stop = None
            run.cancel()
            kept = 'z' in run.p['toolhead']['homed_axes']
            forgotten += not kept
            # Z is only kept while its zero is still the one from the home
            if kept:
                self.assertEqual((run.off, self.z_from(run)), (0., 'bed'), n)
            self.assertEqual(WARM in run.log, kept, n)
            # lifted clear before it travels
            for old, new, off in run.moves:
                self.assertGreater(min(old["Z"], new["Z"]) + off, 40., n)
            self.assertEqual((run.pos["X"], run.pos["Y"]), (130., 260.))
        self.assertGreater(forgotten, 40)

    def end(self, homed, x=130., state='cancelled', hot=True):
        run = Run(self)
        run.p['toolhead']['homed_axes'] = homed
        run.pos.update(X=x)
        run.cancel() if state == 'cancelled' else None
        return run.log

    def test_unhomed_axes_are_not_moved(self):
        for homed, lift, park in (('', 0, 0), ('xy', 0, 0), ('xyz', 1, 1)):
            log = self.end(homed)
            self.assertEqual(sum(l.startswith('G1 Z') for l in log), lift)
            self.assertEqual(log.count('G1 X130 Y260 F12000'), park)
            self.assertEqual(WARM in log, homed == 'xyz')
            self.assertIn('M140 S0', log)
            self.assertNotIn('SET_KINEMATIC_POSITION CLEAR=Z', log)

    def test_the_strand_is_wiped_off_at_the_chute(self):
        log = self.end('xyz', x=-18.5)
        lift = next(i for i, l in enumerate(log) if l.startswith('G1 Z'))
        self.assertLess(log.index('HI_WIPE'), lift)
        self.assertNotIn('HI_WIPE', self.end('xyz', x=100.))

    def test_a_normal_end_is_as_before(self):
        run = Run(self)
        run.p['print_stats']['state'] = 'printing'
        run.p['gcode_move'].update(position=dict(x=1., y=1., z=50.))
        run.p['extruder'].update(can_extrude=True)
        out = self.render('gcode_macro END_PRINT', run.p)
        i = out.index('M400')
        self.assertEqual(out[i:i + 7], [
            'M400', 'M83', 'G1 E-2 F2400', 'G91', 'G1 Z50.0 F1200', 'G90',
            'G1 X130 Y260 F12000'])
        self.assertIn(WARM, out)
        self.assertNotIn('HI_WIPE', out)


if __name__ == '__main__':
    unittest.main()
