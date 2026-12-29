"""A dirty nozzle on the Hi's Z tap is cleaned and tapped again instead of
stopping everything (23 Dec 2026, contact 4.7 mm up after a filament load).
The macros are run from the real config on a printer that only keeps track of
where the nozzle is."""
import re
import unittest

import test_hi_import_1215 as base

BED, STRIP = -.2, -1.6             # real heights


class Run:
    """Runs macros: moves, and what is called from them."""

    def __init__(self, test, temp=240, kind="PETG", target=0., contacts=()):
        self.t = test
        self.p = test.printer(z=2., ext_target=target)
        self.p['save_variables'] = dict(variables=dict(
            hi_nozzle_temp=temp, hi_nozzle_type=kind))
        self.p['toolhead'].update(estimated_print_time=100.)
        self.pos, self.off = dict(X=130., Y=130., Z=5.), 0.
        self.rel, self.moves, self.log = False, [], []

    def cmd(self, line):
        self.log.append(line)
        word, *rest = line.split()
        args = dict(a.split("=", 1) for a in rest if "=" in a)
        if word in ("G0", "G1"):
            old = dict(self.pos)
            for a in rest:
                if a[0] in "XYZ":
                    v = float(a[1:])
                    self.pos[a[0]] = v + (self.pos[a[0]] if self.rel else 0.)
            if (old["X"], old["Y"]) != (self.pos["X"], self.pos["Y"]):
                self.moves.append((old, dict(self.pos), self.off))
        elif word in ("G90", "G91"):
            self.rel = word == "G91"
        elif word == "SET_KINEMATIC_POSITION":
            self.off += self.pos["Z"] - float(args["Z"])
            self.pos["Z"] = float(args["Z"])
        elif word in ("PROBE", "PRTOUCH_HOME_Z"):
            real = STRIP if self.pos["Y"] > 255 else BED
            z = real - self.off
            self.t.assertGreaterEqual(z, -1.5, "out of reach: " + line)
            if word == "PROBE":
                self.pos["Z"] = z
            else:                  # ends at START_Z above the new zero
                self.off, self.pos["Z"] = real, 5. - z
        elif "gcode_macro " + word in self.p and word not in (
                "_CFS_COOL_WIPE", "_HEAT_FAST"):
            self.p['toolhead']['position'] = {
                k.lower(): v for k, v in self.pos.items()}
            raw = {k: v.strip('"') for k, v in args.items()}
            for sub in self.t.render("gcode_macro " + word, self.p, **raw):
                self.cmd(sub)


class DirtyNozzleTest(base.HiMacroTest):
    def heats(self, run):
        return [l for l in run.log if l.startswith(("_HEAT_FAST", "M109"))]

    def test_every_bed_tap_cleans_a_dirty_nozzle(self):
        for z_from, homed in (("bed", "xyz"), ("strip", "xyz"),
                              ("switches", "xy")):
            p = self.printer(homed=homed, _HI_HOME_Z_MODE__z_from=z_from)
            taps = [l for l in self.home(p, Z='', FORCE='1')
                    if l.startswith("PRTOUCH_HOME_Z")]
            self.assertEqual(len(taps), 1)
            self.assertIn(" ON_DIRTY=_HI_DIRTY_NOZZLE", taps[0])
            self.assertNotIn("ASSUME_Z", taps[0])     # the bed stays strict

    def test_the_macros_it_names_are_there(self):
        text = base.HI_CFG.read_text()
        names = set(re.findall(r"ON_DIRTY=(\w+)", text))
        self.assertEqual(names, {"_HI_DIRTY_NOZZLE", "_HI_DIRTY_WIPE"})
        for n in names:
            self.assertIn("gcode_macro " + n, self.sections)

    def test_strip_touch_is_forgiving(self):
        run = Run(self)
        run.cmd("NOZZLE_CLEAR MATERIAL=PETG")
        tap = next(l for l in run.log if l.startswith("PRTOUCH_HOME_Z"))
        self.assertIn("ON_DIRTY=_HI_DIRTY_WIPE ASSUME_Z=1.6", tap)

    def test_wipes_hot_then_strip_then_back_to_the_bed(self):
        run = Run(self)
        run.cmd("_HI_DIRTY_NOZZLE")
        order = [run.log.index("_HEAT_FAST S=240.0"),
                 run.log.index("_CFS_COOL_WIPE"),
                 next(i for i, l in enumerate(run.log)
                      if l.startswith("NOZZLE_CLEAR")),
                 run.log.index("G1 X130 Y130 Z30.0 F6000")]
        self.assertEqual(order, sorted(order))
        self.assertIn("_HEAT_FAST S=215.0 UP_ONLY=1", run.log)    # PETG's
        self.assertEqual(run.pos, dict(X=130., Y=130., Z=30.))
        # no home inside a home, and no second clean from the first
        self.assertFalse([l for l in run.log if l.startswith("G28")])

    def test_travels_high_over_the_bed(self):
        run = Run(self)
        run.cmd("_HI_DIRTY_NOZZLE")
        over = [m for m in run.moves
                if min(m[0]["Y"], m[1]["Y"]) < 255
                and max(m[0]["X"], m[1]["X"]) > 0]
        self.assertGreaterEqual(len(over), 3)
        for old, new, off in over:
            self.assertGreater(min(old["Z"], new["Z"]) + off, 25., (old, new))

    def test_start_print_clean_is_as_before(self):
        run = Run(self)
        run.cmd("NOZZLE_CLEAR MATERIAL=PLA")
        self.assertEqual(run.pos, dict(X=130., Y=130., Z=10.))
        self.assertIn("G1 Z10.0 F300", run.log)

    def test_wipe_from_the_strip_goes_back_there(self):
        run = Run(self)
        run.pos.update(X=97., Y=267.)
        run.cmd("_HI_DIRTY_WIPE")
        self.assertEqual(run.pos, dict(X=97., Y=267., Z=5.))

    def test_temperatures(self):
        for temp, kind, want in ((0, "", 220.), (300, "PC", 280.),
                                 (230, "TPU", 230.)):
            run = Run(self, temp, kind)
            run.cmd("_HI_DIRTY_WIPE")
            self.assertEqual(self.heats(run), ["_HEAT_FAST S=%.1f" % want])
        # the heater goes back as it was, but not so hot that it oozes
        for target, last in ((0., None), (120., "120.0"), (240., "140")):
            run = Run(self, target=target)
            run.cmd("_HI_DIRTY_NOZZLE")
            tail = "_HEAT_FAST S=%s MARGIN=2" % last
            self.assertEqual(tail in run.log, last is not None)

    def test_never_while_a_print_is_paused(self):
        for macro in ("_HI_DIRTY_NOZZLE",):
            run = Run(self)
            run.p['pause_resume']['is_paused'] = True
            with self.assertRaises(base.MacroError):
                run.cmd(macro)


if __name__ == "__main__":
    unittest.main()
