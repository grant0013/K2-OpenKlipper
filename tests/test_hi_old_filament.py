"""Loading a cool filament after a hot one on the Hi's spool holder: the old
one is flushed at its own temperature (21 Dec 2026, PLA after ASA at 220)."""
import unittest

import test_hi_import_1215 as base

ASA = dict(hi_nozzle_type='ASA', hi_nozzle_temp=270)


class OldFilamentTest(base.HiMacroTest):
    def spool(self, new='PLA', temp=220, saved=None, **kw):
        p = self.printer(**kw)
        p['k2_cfs'] = dict(fitted=False, active_slot=None)
        p['hark_cfs_slots'] = dict(slots=dict(E=dict(
            type=new, nozzle_temp=temp)))
        p['hark_flow_cal'] = dict(pa_auto=0)
        p['fan'] = dict(speed=0.)
        p['save_variables'] = dict(variables=dict(saved or {}))
        p['configfile']['settings']['k2_cfs'] = dict(
            purge_entry_x=0., purge_speed=200., purge_safe_y=250.,
            purge_return_x=100.)
        p['gcode_macro PAUSE'].update(extruder_target=220.)
        return p

    def load(self, p, **kw):
        return self.render('gcode_macro LOAD_FILAMENT', p, **kw)

    def heats(self, out):
        return [l for l in out if l.startswith('_HEAT_FAST')]

    def test_pla_after_asa_flushes_hot_then_purges_cool(self):
        for kw in ({}, {'temp': 220}):      # the screen's TEMP= too
            out = self.load(self.spool(saved=ASA), **kw)
            self.assertEqual(self.heats(out),
                             ['_HEAT_FAST S=270.0', '_HEAT_FAST S=220.0'])
            order = [out.index(l) for l in (
                '_HEAT_FAST S=270.0', 'G1 E60 F300.0', 'G1 E60 F180', 'M400',
                'M106.1 S255', '_HEAT_FAST S=220.0', 'M106.1 S0')]
            order.append(next(i for i, l in enumerate(out)
                              if l.startswith('HI_PURGE LENGTH=30')))
            order.append(out.index('_HI_NOZZLE_HAS MATERIAL="PLA" TEMP=220'))
            self.assertEqual(order, sorted(order))
            self.assertEqual(out[-1], 'M104 S0')

    def test_no_flush_when_the_new_one_is_hot_enough(self):
        for new, temp, saved in (('ASA', 270, dict(
                hi_nozzle_type='PLA', hi_nozzle_temp=220)),
                ('PLA', 220, dict(hi_nozzle_type='PLA', hi_nozzle_temp=230)),
                ('PLA', 220, {})):
            out = self.load(self.spool(new, temp, saved))
            self.assertEqual(self.heats(out), ['_HEAT_FAST S=%.1f' % temp])
            self.assertNotIn('G1 E60 F180', out)

    def test_limits(self):
        pc = dict(hi_nozzle_type='PC', hi_nozzle_temp=300)
        self.assertEqual(self.heats(self.load(self.spool(saved=pc)))[0],
                         '_HEAT_FAST S=280.0')
        out = self.load(self.spool('TPU', 230, ASA))
        self.assertEqual(self.heats(out)[0], '_HEAT_FAST S=250.0')
        self.assertIn('G1 E60 F60', out)
        # the cap never cools a filament that needs more itself
        self.assertEqual(self.heats(self.load(self.spool(
            'PC', 285, dict(hi_nozzle_temp=300)))), ['_HEAT_FAST S=285.0'])

    def test_paused_print_goes_back_to_its_own_heat(self):
        out = self.load(self.spool(saved=ASA, state='paused', paused=True),
                        temp=220)
        self.assertEqual(out[-1], 'M104 S220.0')

    def test_unload_heats_for_what_is_in_there(self):
        # slot E already set to the next filament
        for cut in (0, 1):
            out = self.render('gcode_macro UNLOAD_FILAMENT',
                              self.spool(saved=ASA), temp=220, cut=cut)
            self.assertIn('_HEAT_FAST S=270.0', out)
        out = self.render('gcode_macro UNLOAD_FILAMENT', self.spool(), cut=0)
        self.assertIn('_HEAT_FAST S=220.0', out)
        tpu = dict(hi_nozzle_type='TPU', hi_nozzle_temp=230)
        out = self.render('gcode_macro UNLOAD_FILAMENT',
                          self.spool(saved=tpu), cut=0)
        self.assertNotIn('G1 E-15 F2400', out)

    def test_the_record(self):
        def has(p, **kw):
            return self.render('gcode_macro _HI_NOZZLE_HAS', p, **kw)
        self.assertEqual(has(self.spool(saved=ASA), material='PLA', temp=220), [
            "SAVE_VARIABLE VARIABLE=hi_nozzle_type VALUE='\"PLA\"'",
            'SAVE_VARIABLE VARIABLE=hi_nozzle_temp VALUE=220'])
        # nothing written when nothing changed
        self.assertEqual(has(self.spool(saved=ASA), material='asa', temp=270), [])
        # slipped out during the load: the old one is still in the nozzle
        self.assertEqual(has(self.spool(saved=ASA, filament=False),
                             material='PLA', temp=220), [])

    def test_print_start_records_the_files_filament(self):
        g = self.sections['gcode_macro START_PRINT']['gcode']
        self.assertLess(g.index('_HI_SPOOL_PA MAT'), g.index('_HI_NOZZLE_HAS'))
        self.assertLess(g.index('_HI_NOZZLE_HAS'), g.index('LINE_PURGE FLOW'))

    def start(self, material='PLA', temp=220, saved=None, **kw):
        return self.render('gcode_macro _HI_START_PURGE', self.spool(
            saved=saved, **kw), material=material, temp=temp)

    def test_every_start_purges(self):
        for saved in ({}, dict(hi_nozzle_type='PLA', hi_nozzle_temp=220),
                      # the same type run hotter needs no hot flush
                      dict(hi_nozzle_type='PLA-CF', hi_nozzle_temp=240)):
            self.assertEqual(self.start(saved=saved), [
                'HI_PURGE LENGTH=30 MATERIAL="PLA" HEATER_OFF=0'])
        self.assertEqual(self.start(_HI_FILAMENT__start_purge=0), [])
        self.assertEqual(self.start(filament=False), [])

    def test_a_start_after_a_swap_by_hand_flushes(self):
        out = self.start(saved=ASA)
        self.assertEqual(self.heats(out),
                         ['_HEAT_FAST S=270.0', '_HEAT_FAST S=220.0'])
        self.assertLess(out.index('G1 E60 F180'),
                        out.index('_HEAT_FAST S=220.0'))
        self.assertTrue(out[-1].startswith('HI_PURGE LENGTH=30'))
        # hotter new filament: flushed at its own heat, no cooling
        out = self.start('ASA', 270, dict(
            hi_nozzle_type='PLA', hi_nozzle_temp=220))
        self.assertEqual(self.heats(out), ['_HEAT_FAST S=270.0'])
        self.assertIn('G1 E60 F180', out)
        self.assertIn('G1 E60 F60', self.start('TPU', 230, ASA))

    def test_start_purges_hot_and_before_measuring(self):
        g = self.sections['gcode_macro START_PRINT']['gcode']
        self.assertLess(g.index('_HEAT_FAST S={extruder_temp}'),
                        g.index('_HI_START_PURGE'))
        self.assertLess(g.index('_HI_START_PURGE'), g.index('_HI_SPOOL_PA MAT'))


if __name__ == '__main__':
    unittest.main()
