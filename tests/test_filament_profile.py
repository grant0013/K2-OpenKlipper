"""K2 filament profiles: files print as sliced unless the user lets the
loaded slot's record override the temperatures and part fan, and the K2
warms its chamber for ASA/ABS/PC either way."""
import ast
import pathlib
import re
import shlex
import unittest

import jinja2

ROOT = pathlib.Path(__file__).parents[1]
CFGS = ("mainline_stage2.cfg", "mainline_stage2_k2plus.cfg")


def section(cfg, name):
    text = (ROOT / "config" / cfg).read_text()
    m = re.search(r"^\[%s\]\n(.*?)(?=^\[)" % re.escape(name), text,
                  re.M | re.S)
    assert m, "%s missing from %s" % (name, cfg)
    return m.group(1)


def shipped(cfg):
    """The _FILAMENT_PROFILE variables as Klipper reads them."""
    return {m[1]: ast.literal_eval(m[2]) for m in re.finditer(
        r"^variable_(\w+): (.*)$",
        section(cfg, "gcode_macro _FILAMENT_PROFILE"), re.M)}


def render(text, **values):
    # Klipper's template environment: single-brace expressions
    env = jinja2.Environment('{%', '%}', '{', '}')
    text = "\n".join(l.strip() for l in text.splitlines())
    out = env.from_string(text).render(**values)
    return [l.strip() for l in out.splitlines()
            if l.strip() and not l.strip().startswith('#')]


def start_print(cfg, begin, end):
    body = section(cfg, "gcode_macro START_PRINT")
    return body[body.index(begin):body.index(end)]


class Slots:
    def __init__(self, **slots):
        self.slots = slots


ABS = {"name": "eSUN ABS+HS", "type": "ABS", "loaded": True,
       "bed_temp": 100, "nozzle_temp": 260, "nozzle_first": 0, "fan_max": 60}


def profile(cfg, rec=ABS, bed=95., nozzle=260., **changes):
    """START_PRINT's filament record part: the lines it runs, and the bed
    and nozzle temperatures the rest of START_PRINT goes on with."""
    out = render(
        start_print(cfg, "# K2 filament profiles (_FILAMENT_PROFILE)",
                    "# Soft filaments (_SOFT_FILAMENT)")
        + "\nUSED {bed_temp|int} {extruder_temp|int}",
        printer={"gcode_macro _FILAMENT_PROFILE": dict(shipped(cfg),
                                                       **changes)},
        hs=Slots(E=rec), slot="E", tool=0, bed_temp=bed,
        extruder_temp=nozzle)
    return out[:-1], out[-1]


def warm_up(cfg, material="ABS", **changes):
    kp = dict(shipped(cfg), **changes)
    return render(
        start_print(cfg, "# Chamber warm-up for warping materials",
                    "_CHAMBER_SOAK_END")
        + "_CHAMBER_SOAK_END\n{% endif %}",
        kp=kp, material=material,
        printer={"temperature_sensor chamber_temperature":
                 {"temperature": 30.}})


class AsSliced(unittest.TestCase):
    """GitHub #43"""
    def test_shipped_settings_print_the_file_as_sliced(self):
        for cfg in CFGS:
            lines, used = profile(cfg)
            self.assertEqual(used, "USED 95 260")
            self.assertFalse([l for l in lines if l.startswith("RESPOND")])
            # Nothing is kept for the file's own M140/M104/M106 either
            for name in ("bed", "first", "nozzle"):
                self.assertIn("SET_GCODE_VARIABLE MACRO=_FILAMENT_PROFILE "
                              "VARIABLE=%s VALUE=0.0" % name, lines)
            self.assertIn("SET_GCODE_VARIABLE MACRO=_FILAMENT_PROFILE "
                          "VARIABLE=fan_max VALUE=0", lines)

    def test_turned_on_the_record_wins_and_the_screen_is_told(self):
        for cfg in CFGS:
            lines, used = profile(cfg, enabled=1)
            self.assertEqual(used, "USED 100 260")
            warned = [shlex.split(l) for l in lines if "TYPE=error" in l]
            self.assertEqual(warned, [[
                "RESPOND", "TYPE=error", "MSG=Not printing as sliced: slot "
                "E's saved settings give bed 100C (file 95C)"]])

    def test_both_temperatures_are_named(self):
        for cfg in CFGS:
            lines, used = profile(cfg, dict(ABS, nozzle_first=265), 95., 250.,
                                  enabled=1)
            self.assertEqual(used, "USED 100 265")
            self.assertIn("give bed 100C (file 95C), nozzle 265C (file 250C)",
                          [l for l in lines if "TYPE=error" in l][0])

    def test_no_warning_when_record_and_file_agree(self):
        for cfg in CFGS:
            for rec in (dict(ABS, bed_temp=95),
                        dict(ABS, bed_temp=0, nozzle_temp=0, fan_max=0)):
                lines, used = profile(cfg, rec, enabled=1)
                self.assertEqual(used, "USED 95 260")
                self.assertFalse([l for l in lines if "TYPE=error" in l])

    def test_chamber_warm_up_has_its_own_switch(self):
        k2, plus = CFGS
        for enabled in (0, 1):
            self.assertIn("_CHAMBER_SOAK_STEP", warm_up(k2, enabled=enabled))
            self.assertEqual(
                warm_up(k2, enabled=enabled, chamber_warmup=0), [])
        self.assertEqual(warm_up(k2, "PLA"), [])
        self.assertEqual(warm_up(plus), [])
        self.assertIn("_CHAMBER_SOAK_STEP",
                      warm_up(plus, chamber_soak={"ABS": 50}))

    def test_status_command_says_what_is_on(self):
        def status(cfg, **changes):
            body = section(cfg, "gcode_macro _FILAMENT_PROFILE")
            return " ".join(render(
                body.split("gcode:\n", 1)[1],
                printer={"gcode_macro _FILAMENT_PROFILE":
                         dict(shipped(cfg), **changes)}))
        k2, plus = CFGS
        self.assertIn("off, files print as sliced", status(k2))
        self.assertIn("Chamber warm-up on", status(k2))
        self.assertIn("Chamber warm-up off", status(k2, chamber_warmup=0))
        self.assertIn("Chamber warm-up off", status(plus))
        self.assertIn("starts with the next print", status(k2, enabled=1))
        self.assertIn("K2 profile in use: bed 100",
                      status(k2, enabled=1, active=1, bed=100.))


class FilamentProfile(unittest.TestCase):
    def test_wrappers_route_through_the_profile(self):
        for cfg in CFGS:
            for cmd, base in (("M140", "M140.1"), ("M190", "M190.1"),
                              ("M104", "M104.1"), ("M109", "M109.1")):
                body = section(cfg, "gcode_macro %s" % cmd)
                self.assertIn("rename_existing: %s" % base, body)
            for cmd in ("M140", "M190"):
                self.assertIn('gcode_macro _FILAMENT_PROFILE',
                              section(cfg, "gcode_macro %s" % cmd))
            for cmd in ("M104", "M109"):
                self.assertIn("_PROFILE_NOZZLE",
                              section(cfg, "gcode_macro %s" % cmd))

    def test_overrides_only_while_printing(self):
        for cfg in CFGS:
            for name in ("gcode_macro M140", "gcode_macro M190",
                         "gcode_macro _PROFILE_NOZZLE", "gcode_macro M106"):
                self.assertIn('printer.print_stats.state in ("printing", '
                              '"paused")', section(cfg, name), name)

    def test_armed_after_start_and_cleared_at_end(self):
        for cfg in CFGS:
            sp = section(cfg, "gcode_macro START_PRINT")
            arm = sp.index("VARIABLE=active VALUE=1")
            self.assertGreater(arm, sp.index("_CREALITY_PRIME_LINE"))
            for name in ("gcode_macro END_PRINT", "gcode_macro CANCEL_PRINT"):
                self.assertIn("MACRO=_FILAMENT_PROFILE VARIABLE=active "
                              "VALUE=0", section(cfg, name))

    def test_tool_change_hands_the_nozzle_back(self):
        for cfg in CFGS:
            body = section(cfg, "gcode_macro _HARK_TOOL")
            self.assertLess(body.index("VARIABLE=multi VALUE=1"),
                            body.index("_CFS_TC SLOT="))

    def test_chamber_warmup_defaults(self):
        self.assertIn("variable_chamber_soak: {'ASA': 44, 'ABS': 50, 'PC': 50}",
                      section(CFGS[0], "gcode_macro _FILAMENT_PROFILE"))
        # The K2 Plus has a chamber heater of its own
        self.assertIn("variable_chamber_soak: {}",
                      section(CFGS[1], "gcode_macro _FILAMENT_PROFILE"))

    def test_new_macro_names_parse_as_extended_commands(self):
        # Klipper reads a name like _K2_X as the command "_K2": no letter
        # followed by a digit in a macro name
        for cfg in CFGS:
            text = (ROOT / "config" / cfg).read_text()
            for name in ("_FILAMENT_PROFILE", "_PROFILE_NOZZLE",
                         "_CHAMBER_SOAK_STEP", "_CHAMBER_SOAK_END"):
                self.assertIn("[gcode_macro %s]" % name, text)
                self.assertIsNone(re.search(r"[A-Z][0-9]", name))


if __name__ == "__main__":
    unittest.main()
