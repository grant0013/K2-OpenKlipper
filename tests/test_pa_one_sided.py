#!/usr/bin/env python3
"""A step test where only one direction of flow change gave a result is not
saved to the slot (#23), in _PA_STATIC_SAVE and in the blended test."""
import os
import re
import unittest

import jinja2

CONFIG = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                      "..", "config")
CONFIGS = ("mainline_stage2.cfg", "mainline_stage2_k2plus.cfg")


def macro(cfg, name):
    with open(os.path.join(CONFIG, cfg), encoding="utf-8") as f:
        text = f.read()
    body = re.search(r"^\[gcode_macro %s\]\n(.*?)(?=^\[)" % name, text,
                     re.M | re.S).group(1)
    return body.split("gcode:\n", 1)[1]


class Obj(dict):
    __getattr__ = dict.__getitem__


def save(cfg, test, steps):
    env = jinja2.Environment('{%', '%}', '{', '}')
    printer = Obj({
        "gcode_macro _PA_STATIC_SAVE": Obj(
            scale=1.0, scale_material={}, min_pa=.01, max_pa=.15,
            max_spread=.05),
        "toolhead": Obj(estimated_print_time=1.),
        "pa_tester": Obj(last_pressure_advance=sum(steps) / len(steps),
                         last_measured_pressure_advance=steps,
                         last_pressure_advance_test=test),
        "hark_cfs_slots": Obj(slots={})})
    return env.from_string(macro(cfg, "_PA_STATIC_SAVE")).render(
        printer=printer, params={"SLOT": "E"})


class OneSided(unittest.TestCase):
    def test_one_direction_is_not_saved(self):
        for cfg in CONFIGS:
            out = save(cfg, "step_response", [.078])
            self.assertNotIn("CFS_SLOT_SET", out, cfg)
            self.assertIn("'reason':'one_sided'", out, cfg)

    def test_both_directions_are_saved(self):
        for cfg in CONFIGS:
            self.assertIn("CFS_SLOT_SET SLOT=E PA=0.0700",
                          save(cfg, "step_response", [.067, .073]), cfg)

    def test_the_search_method_has_one_value_by_design(self):
        for cfg in CONFIGS:
            self.assertIn("CFS_SLOT_SET SLOT=E PA=0.0700",
                          save(cfg, "search_overshoot", [.070]), cfg)

    def test_blend_leaves_it_out(self):
        for cfg in CONFIGS:
            line = re.search(r"set step_pa = .*", macro(
                cfg, "_PA_BLEND_SAVE")).group(0)
            self.assertIn("not one_sided", line, cfg)


if __name__ == "__main__":
    unittest.main()
