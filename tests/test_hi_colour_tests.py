#!/usr/bin/env python3
"""The Hi's max flow and pressure advance tests: the spool holder's at every
print start, and each CFS colour's at the first change to it."""
import sys
import pathlib
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from test_hi_spool_filament_macros import render, section


class ChangeMacro(unittest.TestCase):
    def run_macro(self, tested=(), measured=(), auto=1, pa_auto=1,
                  on_change=1, kind='PETG', state='printing', temp=250.):
        out = render('_CFS_CHANGE_PURGED', {
            'gcode_macro _PA_AUTO': {'on_change': on_change,
                                     'measured': list(measured)},
            'gcode_macro _FLOW_AUTO': {'on_print_start': 0},
            'hark_flow_cal': {'auto': auto, 'pa_auto': pa_auto,
                              'print_tested': list(tested)},
            'hark_cfs_slots': {'slots': {'C': {'type': kind}}},
            'print_stats': {'state': state},
            'extruder': {'temperature': temp}}, SLOT='C', OLD='B', TEMP=250)
        return out

    def test_first_change_measures_both(self):
        self.assertEqual(self.run_macro(), [
            'FLOW_CAP_SLOT SLOT=C TESTED=1', 'M104 S250.0',
            '_FLOW_AUTO SLOT=C KEEP_FEED=1',
            '_PA_AUTO SLOT=C KEEP_FEED=1 HOLD=1', 'FLOW_CAP_SLOT SLOT=C'])

    def test_each_switch_on_its_own(self):
        out = self.run_macro(auto=0)
        self.assertNotIn('_FLOW_AUTO SLOT=C KEEP_FEED=1', out)
        self.assertIn('_PA_AUTO SLOT=C KEEP_FEED=1 HOLD=1', out)
        out = self.run_macro(pa_auto=0)
        self.assertIn('_FLOW_AUTO SLOT=C KEEP_FEED=1', out)
        self.assertNotIn('_PA_AUTO SLOT=C KEEP_FEED=1 HOLD=1', out)

    def test_otherwise_only_its_own_settings(self):
        for kw in ({'tested': ['C']}, {'kind': 'TPU 95A'}, {'on_change': 0},
                   {'auto': 0, 'pa_auto': 0}, {'state': 'paused'},
                   {'auto': 0, 'measured': ['C']}):
            self.assertEqual(self.run_macro(**kw), [
                'CFS_SLOT_APPLY SLOT=C', 'FLOW_CAP_SLOT SLOT=C'], kw)

    def test_waits_for_the_print_temperature(self):
        self.assertIn('TEMPERATURE_WAIT SENSOR=extruder MAXIMUM=252.0',
                      self.run_macro(temp=265.))


class SpoolFlow(unittest.TestCase):
    def run_macro(self, auto=1, kind='PETG', filament=True):
        return render('_HI_SPOOL_FLOW', {
            'gcode_macro _FLOW_AUTO': {'on_print_start': 0},
            'hark_flow_cal': {'auto': auto},
            'hark_cfs_slots': {'slots': {'E': {'type': kind}}},
            'filament_switch_sensor filament_sensor': {
                'filament_detected': filament},
            'extruder': {'target': 250}})

    def test_runs_lifted_and_settled(self):
        self.assertEqual(self.run_macro(), [
            'G90', 'G1 Z6 F600', 'M109 S250', '_FLOW_AUTO SLOT=E'])

    def test_off_soft_or_empty_does_nothing(self):
        for kw in ({'auto': 0}, {'kind': 'TPU'}, {'filament': False}):
            self.assertEqual(self.run_macro(**kw), [], kw)

    def test_wiring(self):
        start = section('START_PRINT')
        self.assertLess(start.index('FLOW_CAP_SLOT RESET=1'),
                        start.index('_FLOW_AUTO SLOT={slot}'))
        self.assertIn('FLOW_CAL_RUN SLOT={slot} APPLY=',
                      section('_FLOW_STATIC_TEST'))


if __name__ == '__main__':
    unittest.main()
