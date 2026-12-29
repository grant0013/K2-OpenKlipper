# PA_SOURCE: prints use the slot's own pressure advance or the sliced file's
import importlib
import json
import pathlib
import sys
import tempfile
import types
import unittest

ROOT = pathlib.Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "klippy"))
fc = importlib.import_module("extras.hark_flow_cal")

LINE = "SET_PRESSURE_ADVANCE ADVANCE=0.062; Override pressure advance value"
CONFIGS = [p for p in (ROOT / "config" / n for n in (
    "mainline_stage2.cfg", "mainline_stage2_k2plus.cfg",
    "mainline_stage2_hi.cfg")) if p.exists()
    and "[gcode_macro PA_USE_PRINTER]" in p.read_text()]


class Error(Exception):
    pass


class Cmd:
    error = Error

    def __init__(self, **params):
        self.params, self.said = params, []

    def get(self, name, default=None):
        return self.params.get(name, default)

    def get_int(self, name, default=None, **kw):
        return int(self.params.get(name, default))

    def respond_info(self, msg):
        self.said.append(msg)


class Config:
    def __init__(self, printer):
        self.printer = printer

    def get_printer(self):
        return self.printer

    def get(self, name, default=None):
        return default

    getfloat = getint = getfloatlist = getboolean = (
        lambda self, name, default=None, **kw: default)


class SourceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.boot()

    def boot(self):
        self.ran, self.info, handlers = [], [], {}
        gcode = types.SimpleNamespace(
            register_command=lambda *a, **k: None,
            respond_info=self.info.append, run_script=self.ran.append)
        self.cfs = {'active_slot': 'D', 'feed_slot': None}
        self.slots = {'D': {'pressure_advance': .0715},
                      'C': {'pressure_advance': .0742},
                      'A': {'pressure_advance': 0.},
                      'E': {'pressure_advance': .08}}
        vsd = types.SimpleNamespace(gcode=gcode)
        objs = {'gcode': gcode, 'virtual_sdcard': vsd,
                'k2_cfs': types.SimpleNamespace(
                    get_status=lambda t: self.cfs),
                'hark_cfs_slots': types.SimpleNamespace(slots=self.slots)}
        self.objects = objs
        printer = types.SimpleNamespace(
            lookup_object=lambda n, d=None: objs.get(n, d),
            get_reactor=lambda: types.SimpleNamespace(monotonic=lambda: 1.),
            get_start_args=lambda: {
                'config_file': self.dir + '/printer.cfg'},
            register_event_handler=handlers.__setitem__)
        self.printer = printer
        self.cal = fc.HarkFlowCal(Config(printer))
        handlers['klippy:ready']()
        self.file = vsd.gcode

    def source(self, use=None, **kw):
        cmd = Cmd(**dict(kw, **({'USE': use} if use else {})))
        self.cal.cmd_PA_SOURCE(cmd)
        return cmd.said[0]

    def new_print(self):
        self.cal.cmd_PA_HOLD_MEASURED(Cmd())

    def pa_after(self, line=LINE, live=.0715):
        """The pressure advance in force after this line of the file."""
        self.ran.clear()
        self.file.run_script(line)
        for sent in self.ran:
            parsed = fc.file_pa_line(sent)
            if parsed:
                live = parsed[0]
        return live

    def test_nothing_changes_until_it_is_chosen(self):
        self.new_print()
        self.assertEqual(self.cal.get_status(0)['pa_source'], 'auto')
        self.assertEqual(self.pa_after(), .062)
        self.cal.cmd_PA_HOLD_MEASURED(Cmd(SLOT='D'))
        self.assertEqual(self.pa_after(), .0715)

    def test_printer_keeps_each_colours_own_without_a_new_test(self):
        # 23 Dec 2026: lids whose colours were measured the print before ran
        # at the profile's 0.062
        self.source('PRINTER')
        self.new_print()
        self.assertEqual(self.pa_after(), .0715)
        self.cfs['active_slot'] = 'C'
        self.assertEqual(self.pa_after(live=.0742), .0742)
        self.cfs['active_slot'] = 'D'
        self.assertEqual(self.pa_after(), .0715)

    def test_printer_with_nothing_saved_uses_the_file(self):
        self.source('PRINTER')
        self.cfs['active_slot'] = 'A'
        self.assertEqual(self.pa_after(live=.05), .062)

    def test_printer_covers_the_rear_spool(self):
        self.source('PRINTER')
        self.cfs['active_slot'] = None
        self.assertEqual(self.pa_after(live=.08), .08)

    def test_slicer_wins_even_after_a_test(self):
        self.source('SLICER')
        self.new_print()
        self.cal.cmd_PA_HOLD_MEASURED(Cmd(SLOT='D'))
        self.assertEqual(self.pa_after(), .062)

    def test_kept_over_a_restart_with_the_other_switches(self):
        self.cal.cmd_PA_CAL_AUTO(Cmd(ENABLE=1))
        self.source('printer')
        self.boot()
        status = self.cal.get_status(0)
        self.assertEqual((status['pa_source'], status['pa_auto']),
                         ('printer', 1))
        self.cal.cmd_PA_CAL_AUTO(Cmd(ENABLE=0))
        self.boot()
        self.assertEqual(self.cal.get_status(0)['pa_source'], 'printer')
        self.source('AUTO')
        self.boot()
        self.assertEqual(self.cal.get_status(0)['pa_source'], 'auto')

    def test_a_bad_saved_value_is_ignored(self):
        pathlib.Path(self.cal.state_path).write_text(
            json.dumps({'pa_source': ['x'], 'auto': 1}))
        self.boot()
        self.assertEqual(self.cal.get_status(0)['pa_source'], 'auto')
        self.assertEqual(self.cal.get_status(0)['auto'], 1)

    def test_one_print_can_choose(self):
        self.source('PRINTER')
        self.new_print()
        self.assertIn('this print', self.source('SLICER', PRINT=1))
        self.assertEqual(self.pa_after(), .062)
        self.new_print()
        self.assertEqual(self.pa_after(), .0715)
        self.source('SLICER')
        self.new_print()
        self.source('AUTO', PRINT=1)
        self.assertEqual(self.cal.get_status(0)['pa_source'], 'auto')

    def test_a_pa_test_file_runs_as_sliced_and_the_next_print_does_not(self):
        self.source('PRINTER')
        self.new_print()
        self.pa_after("SET_PRESSURE_ADVANCE ADVANCE=0.01")
        for value in (.02, .03, .02):
            self.assertEqual(self.pa_after(
                "SET_PRESSURE_ADVANCE ADVANCE=%.2f" % value), value)
        self.new_print()
        self.assertEqual(self.pa_after(), .0715)

    def test_smooth_time_in_the_file_still_counts(self):
        self.source('PRINTER')
        self.pa_after("SET_PRESSURE_ADVANCE ADVANCE=0.05 SMOOTH_TIME=0.03")
        self.assertTrue(any('SMOOTH_TIME=0.03' in s for s in self.ran))

    def test_a_wrong_word_is_refused_and_changes_nothing(self):
        self.source('PRINTER')
        with self.assertRaises(Error):
            self.source('ORCA')
        self.assertEqual(self.cal.get_status(0)['pa_source'], 'printer')
        self.assertIn("printer's own", self.source())


class ConfigTest(unittest.TestCase):
    def test_start_print_and_the_buttons(self):
        self.assertTrue(CONFIGS)
        for path in CONFIGS:
            cfg = path.read_text()
            start = cfg[cfg.index("[gcode_macro START_PRINT]"):]
            hold = start.index("    PA_HOLD_MEASURED\n")
            once = start.index("PA_SOURCE USE={params.PA_SOURCE} PRINT=1")
            self.assertLess(hold, once, path.name)
            self.assertLess(once, start.index("_PA_AUTO SLOT="), path.name)
            for name in ("PRINTER", "SLICER"):
                self.assertIn("[gcode_macro PA_USE_%s]" % name, cfg)
                self.assertIn("    PA_SOURCE USE=%s\n" % name, cfg)


if __name__ == "__main__":
    unittest.main()
