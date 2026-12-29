"""Hi spool holder load / unload / purge / runout macros (14 Dec 2026).

TPU jammed on a load: LOAD_FILAMENT ignored the screen's SPEED and always
fed 60 mm at 5 mm/s at 220 C, then measured PA on it. Unload never cut.
A runout during UNLOAD paused an idle printer and PAUSE failed on Z."""
import ast
import pathlib
import re
import unittest

import jinja2

CFG = pathlib.Path(__file__).parents[1] / "config" / "mainline_stage2_hi.cfg"


def section(name):
    text = CFG.read_text()
    m = re.search(r"^\[gcode_macro %s\]\n(.*?)(?=^\[)" % re.escape(name),
                  text, re.S | re.M)
    return m.group(1)


def macro_vars(name):
    out = {}
    for line in section(name).split("gcode:\n", 1)[0].splitlines():
        m = re.match(r"variable_(\w+):\s*(.*)$", line)
        if m:
            out[m.group(1)] = ast.literal_eval(m.group(2))
    return out


class MacroError(Exception):
    pass


def raise_error(msg):
    raise MacroError(msg)


def render(name, printer, **params):
    body = section(name).split("gcode:\n", 1)[1].splitlines()
    src = "\n".join(l.strip() for l in body if l.strip())
    env = jinja2.Environment('{%', '%}', '{', '}')
    out = env.from_string(src).render(
        printer=printer, params={k: str(v) for k, v in params.items()},
        action_raise_error=raise_error)
    return [l.strip() for l in out.splitlines()
            if l.strip() and not l.strip().startswith('#')]


def printer(mat="PLA", temp=225, homed="xyz", state="standby",
            paused=False, filament=True, fitted=False):
    return {
        'gcode_macro _HI_FILAMENT': macro_vars('_HI_FILAMENT'),
        'gcode_macro _PA_AUTO': {'on_load': 1},
        'gcode_macro _HI_RUNOUT': macro_vars('_HI_RUNOUT'),
        'gcode_macro PAUSE': macro_vars('PAUSE'),
        'fan': {'speed': 0.},
        'save_variables': {'variables': {}},
        'hark_flow_cal': {'pa_auto': None},
        'hark_cfs_slots': {'slots': {'E': {'type': mat,
                                           'nozzle_temp': temp}}},
        'k2_cfs': {'fitted': fitted, 'active_slot': None},
        'configfile': {'settings': {'k2_cfs': {
            'purge_entry_x': 10., 'purge_safe_y': 261.,
            'purge_return_x': 240., 'purge_speed': 200.}}},
        'toolhead': {'homed_axes': homed, 'position': {'z': 20.},
                     'axis_maximum': {'z': 297.}},
        'gcode_move': {'position': {'z': 20.}},
        'print_stats': {'state': state},
        'pause_resume': {'is_paused': paused},
        'extruder': {'can_extrude': True, 'temperature': 225,
                     'target': 225},
        'heater_bed': {'target': 0},
        'filament_switch_sensor filament_sensor':
            {'filament_detected': filament},
    }


class LoadTest(unittest.TestCase):
    def test_tpu_feeds_at_stock_tpu_speed_and_skips_pa(self):
        out = render("LOAD_FILAMENT", printer("TPU", 230), SPEED=120)
        self.assertIn("_HEAT_FAST S=230.0", out)
        self.assertIn("G1 E60 F60", out)
        self.assertIn('HI_PURGE LENGTH=30 MATERIAL="TPU" F=60 HEATER_OFF=0'
                      ' COOL=1', out)
        self.assertFalse(any(l.startswith("_PA_AUTO") for l in out))

    def test_screen_speed_is_honoured(self):
        # KlipperScreen sends mm/min: 2 mm/s = SPEED=120
        out = render("LOAD_FILAMENT", printer("PLA", 225), SPEED=120)
        self.assertIn("G1 E60 F120.0", out)
        self.assertIn("_PA_AUTO SLOT=E", out)

    def test_speed_is_capped_and_defaults(self):
        self.assertIn("G1 E60 F360", render(
            "LOAD_FILAMENT", printer(), SPEED=1500))
        self.assertIn("G1 E60 F300.0", render("LOAD_FILAMENT", printer()))

    def test_temperature_from_slot_e_then_default(self):
        self.assertIn("_HEAT_FAST S=245.0", render(
            "LOAD_FILAMENT", printer("PETG", 245)))
        self.assertIn("_HEAT_FAST S=220.0", render(
            "LOAD_FILAMENT", printer("PLA", 0)))
        self.assertIn("_HEAT_FAST S=210.0", render(
            "LOAD_FILAMENT", printer("PLA", 225), TEMP=210))

    def test_refused_mid_print_allowed_while_paused(self):
        with self.assertRaises(MacroError):
            render("LOAD_FILAMENT", printer(state="printing"))
        out = render("LOAD_FILAMENT", printer(state="paused", paused=True))
        self.assertIn("G1 E60 F300.0", out)
        # a load during a runout pause keeps the nozzle hot for RESUME
        self.assertNotIn("M104 S0", out)
        self.assertFalse(any(l.startswith("_PA_AUTO") for l in out))


class UnloadTest(unittest.TestCase):
    def test_cuts_at_the_cutter(self):
        out = render("UNLOAD_FILAMENT", printer("PLA", 225))
        self.assertIn("SPOOL_CUT_UNLOAD CONFIRM=1 RETRACT=10 RETRACT_SPEED=6",
                      out)
        self.assertLess(out.index("_HEAT_FAST S=225.0"),
                        out.index("G1 X240.0 F12000.0"))
        self.assertLess(out.index("G1 X240.0 F12000.0"),
                        out.index("SPOOL_CUT_UNLOAD CONFIRM=1 RETRACT=10"
                                  " RETRACT_SPEED=6"))
        self.assertIn("_CFS_COOL_WIPE", out)
        self.assertNotIn("G28", out)

    def test_tpu_backs_out_slowly(self):
        out = render("UNLOAD_FILAMENT", printer("TPU", 230))
        self.assertIn(
            "SPOOL_CUT_UNLOAD CONFIRM=1 RETRACT=10 RETRACT_SPEED=1.0", out)

    def test_unhomed_homes_without_a_bed_tap(self):
        out = render("UNLOAD_FILAMENT", printer(homed=""))
        skip = ("SET_GCODE_VARIABLE MACRO=_HI_HOME_Z_MODE"
                " VARIABLE=skip_tap_once VALUE=1")
        self.assertLess(out.index(skip), out.index("G28"))

    def test_cut_0_pulls_with_the_switch_off(self):
        out = render("UNLOAD_FILAMENT", printer("PLA"), CUT=0)
        self.assertFalse(any(l.startswith("SPOOL_CUT") for l in out))
        off = out.index("SET_FILAMENT_SENSOR SENSOR=filament_sensor ENABLE=0")
        on = out.index("SET_FILAMENT_SENSOR SENSOR=filament_sensor ENABLE=1")
        self.assertLess(off, out.index("G1 E-60 F1200"))
        self.assertLess(out.index("G1 E-60 F1200"), on)

    def test_cut_0_tpu_has_no_fast_tip_forming(self):
        out = render("UNLOAD_FILAMENT", printer("TPU", 230), CUT=0)
        self.assertIn("G1 E-60 F300", out)
        self.assertNotIn("G1 E-15 F2400", out)

    def test_nothing_loaded(self):
        out = render("UNLOAD_FILAMENT", printer(filament=False))
        self.assertFalse(any(l.startswith(("G1", "M109", "SPOOL"))
                             for l in out))

    def test_refused_while_printing(self):
        with self.assertRaises(MacroError):
            render("UNLOAD_FILAMENT", printer(state="printing"))


class RunoutTest(unittest.TestCase):
    def test_idle_macro_runout_does_not_pause(self):
        self.assertEqual(render("_HI_RUNOUT", printer(state="complete")), [])
        self.assertEqual(render("_HI_RUNOUT", printer(state="standby")), [])

    def test_print_runout_pauses(self):
        out = render("_HI_RUNOUT", printer(state="printing"))
        self.assertLess(out.index("PAUSE COOL=0"),
                        out.index("HI_PURGE LENGTH=30.0 HEATER_OFF=0"))

    def test_already_paused_is_left_alone(self):
        self.assertEqual(render("_HI_RUNOUT", printer(
            state="printing", paused=True)), [])

    def test_sensor_uses_the_gated_macro(self):
        text = CFG.read_text()
        sec = re.search(r"^\[filament_switch_sensor filament_sensor\]\n"
                        r"(.*?)(?=^\[)", text, re.S | re.M).group(1)
        self.assertIn("pause_on_runout: false", sec)
        self.assertIn("_HI_RUNOUT", sec)


class PauseTest(unittest.TestCase):
    def test_unhomed_pause_does_not_move_z_or_park(self):
        out = render("PAUSE", printer(homed="", state="printing"))
        self.assertIn("PAUSE_BASE", out)
        self.assertFalse(any(l.startswith("G1 Z") or l.startswith("G1 X")
                             for l in out))

    def test_homed_pause_lifts_and_parks(self):
        out = render("PAUSE", printer(state="printing"))
        self.assertIn("G1 Z10 F1200", out)
        self.assertIn("G1 X-5 Y130 F12000", out)


class PurgeTest(unittest.TestCase):
    def test_tpu_purges_at_1_mm_s(self):
        out = render("HI_PURGE", dict(printer("TPU"), **{
            'gcode_macro HI_PURGE': macro_vars('HI_PURGE')}), LENGTH=30)
        self.assertIn("G1 E30.0 F60.0", out)

    def test_pla_purges_at_stock_speed(self):
        out = render("HI_PURGE", dict(printer("PLA"), **{
            'gcode_macro HI_PURGE': macro_vars('HI_PURGE')}), LENGTH=30)
        self.assertIn("G1 E30.0 F180.0", out)


def tool_printer(warned=(), fitted=False):
    p = printer(fitted=fitted)
    p['k2_cfs'].update({'online': fitted, 'feed_slot': None})
    p['hark_cfs_slots']['tool_map'] = {'T0': 'E', 'T1': '', 'T2': '',
                                       'T3': ''}
    p['gcode_macro _HI_TOOL'] = {'warned': list(warned)}
    return p


class ToolTest(unittest.TestCase):
    def test_t1_without_a_cfs_prints_from_the_spool(self):
        out = render("_HI_TOOL", tool_printer(), T=1)
        self.assertTrue(any("prints from the spool holder" in l
                            for l in out))
        self.assertIn('SET_GCODE_VARIABLE MACRO=_HI_TOOL VARIABLE=warned'
                      ' VALUE="[1]"', out)

    def test_said_once_per_tool(self):
        self.assertEqual(render("_HI_TOOL", tool_printer([1]), T=1), [])

    def test_t0_is_silent(self):
        self.assertEqual(render("_HI_TOOL", tool_printer(), T=0), [])


def spool_pa_printer(rec):
    p = printer()
    p['hark_cfs_slots']['slots']['E'] = rec
    return p


class SpoolProfileTest(unittest.TestCase):
    def test_a_chosen_profile_is_kept_on_a_type_mismatch(self):
        out = render("_HI_SPOOL_PA", spool_pa_printer(
            {'type': 'PETG', 'name': 'eSUN PETG',
             'filament': 'lib-esun-petg'}), MATERIAL="PLA", TEMP=220)
        self.assertFalse(any(l.startswith("CFS_SLOT_SET") for l in out))
        self.assertNotIn("_HI_SPOOL_PA_RUN", out)
        self.assertTrue(any("printing as sliced" in l for l in out))

    def test_a_bare_record_follows_the_file(self):
        out = render("_HI_SPOOL_PA", spool_pa_printer(
            {'type': 'PLA', 'name': 'Spool PLA', 'filament': ''}),
            MATERIAL="PETG", TEMP=245)
        self.assertTrue(any(l.startswith("CFS_SLOT_SET SLOT=E NAME=\"Spool"
                                         " PETG\" TYPE=PETG") for l in out))
        self.assertEqual(out[-2:], ["_HI_SPOOL_FLOW", "_HI_SPOOL_PA_RUN"])

    def test_same_type_measures_or_reuses(self):
        out = render("_HI_SPOOL_PA", spool_pa_printer(
            {'type': 'PLA', 'name': 'Elegoo PLA',
             'filament': 'lib-elegoo-pla'}), MATERIAL="PLA", TEMP=220)
        self.assertEqual(out, ["_HI_SPOOL_FLOW", "_HI_SPOOL_PA_RUN"])


if __name__ == "__main__":
    unittest.main()
