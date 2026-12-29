"""host/klipperscreen/cfs_print_map.py: the slot choice made before a print
starts from KlipperScreen (Creality Hi with the CFS)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "host",
                                "klipperscreen"))
import cfs_print_map as pm  # noqa: E402


def rec(colour, kind="PLA", loaded=True):
    return {"loaded": loaded, "type": kind, "color": colour}


# the Hi's slots on 27 Nov: A terracotta, B yellow, C slate, D brown
SLOTS = {"A": rec("C2643F"), "B": rec("FFC107"), "C": rec("6E747A"),
         "D": rec("6D4C41"), "E": rec("", "", False)}


class FileFilaments(unittest.TestCase):
    def test_orca_four_colours(self):
        meta = {"filament_colors": ["#1A1A1A", "#D9C7A7", "#6E747A",
                                    "#C2643F"],
                "filament_type": '["PLA", "PLA", "PLA", "PLA"]',
                "filament_weights": [0.6, 217.58, 0.44, 2.74]}
        fils = pm.file_filaments(meta)
        self.assertEqual([f["tool"] for f in fils], [0, 1, 2, 3])
        self.assertEqual(fils[1], {"tool": 1, "colour": "D9C7A7",
                                   "type": "PLA"})

    def test_unused_filament_left_out(self):
        meta = {"filament_colors": ["#000000", "#FFFFFF"],
                "filament_type": "PLA;PETG", "filament_weights": [0, 12.0]}
        self.assertEqual(pm.file_filaments(meta),
                         [{"tool": 1, "colour": "FFFFFF", "type": "PETG"}])

    def test_single_colour(self):
        meta = {"filament_colors": ["#F2754E"], "filament_type": "PLA",
                "filament_weights": [45.91]}
        self.assertEqual(pm.file_filaments(meta),
                         [{"tool": 0, "colour": "F2754E", "type": "PLA"}])

    def test_no_details(self):
        self.assertEqual(pm.file_filaments({}),
                         [{"tool": 0, "colour": "", "type": ""}])


class Guess(unittest.TestCase):
    def test_nearest_colour_per_filament(self):
        fils = [{"tool": 0, "colour": "6E747A", "type": "PLA"},
                {"tool": 1, "colour": "C2643F", "type": "PLA"}]
        self.assertEqual(pm.guess_tool_map(fils, SLOTS), {0: "C", 1: "A"})

    def test_single_colour_picks_closest(self):
        fils = [{"tool": 0, "colour": "FDD835", "type": "PLA"}]
        self.assertEqual(pm.guess_tool_map(fils, SLOTS), {0: "B"})

    def test_material_beats_colour(self):
        slots = dict(SLOTS, D=rec("FFC107", "PETG"))
        fils = [{"tool": 0, "colour": "FFC107", "type": "PETG"}]
        self.assertEqual(pm.guess_tool_map(fils, slots), {0: "D"})

    def test_explicit_wins(self):
        fils = [{"tool": 0, "colour": "FDD835", "type": "PLA"}]
        self.assertEqual(pm.guess_tool_map(fils, SLOTS, True, {"T0": "D"}),
                         {0: "D"})

    def test_no_cfs_uses_spool(self):
        fils = [{"tool": 0, "colour": "", "type": ""}]
        self.assertEqual(pm.guess_tool_map(fils, SLOTS, False), {0: "E"})


class Choose(unittest.TestCase):
    def test_tap_changes_one(self):
        self.assertEqual(pm.choose({0: "A", 1: "B"}, 1, "D", {}),
                         {0: "A", 1: "D"})

    def test_spool_takes_all_and_back(self):
        m = pm.choose({0: "A", 1: "B"}, 0, "E", {})
        self.assertEqual(m, {0: "E", 1: "E"})
        m = pm.choose(m, 1, "C", {0: "A", 1: "B"})
        self.assertEqual(m, {0: "A", 1: "C"})


class Problems(unittest.TestCase):
    def test_empty_and_wrong_material(self):
        slots = dict(SLOTS, B=rec("FFC107", "PLA", False),
                     C=rec("6E747A", "PETG"))
        fils = [{"tool": 0, "colour": "", "type": "PLA"},
                {"tool": 1, "colour": "", "type": "PLA"}]
        out = pm.problems(fils, {0: "B", 1: "C"}, slots)
        self.assertIn("empty", out[0])
        self.assertIn("PETG", out[1])
        self.assertEqual(pm.problems(fils, {0: "A", 1: "D"}, slots), {})


class Script(unittest.TestCase):
    def test_script(self):
        self.assertEqual(
            pm.tool_map_script("sub/a\"b.gcode", {1: "D", 0: "A"}),
            'CFS_TOOL_MAP RESET=1 FILE="sub/ab.gcode" T0=A T1=D')


class Hook(unittest.TestCase):
    def test_only_cfs_printers(self):
        class P:
            def __init__(self, s):
                self.s = s

            def get_config_section_list(self):
                return self.s
        self.assertTrue(pm.printer_has_cfs(P(["k2_cfs", "hark_cfs_slots"])))
        self.assertFalse(pm.printer_has_cfs(P(["extruder"])))

    def test_no_page_when_the_cfs_is_off(self):
        class P:
            def __init__(self, fitted):
                self.fitted = fitted

            def get_config_section_list(self):
                return ["k2_cfs", "hark_cfs_slots"]

            def get_config_section(self, name):
                return {} if self.fitted is None else {
                    "cfs_fitted": self.fitted}
        self.assertFalse(pm.printer_has_cfs(P("False")))
        self.assertTrue(pm.printer_has_cfs(P("auto")))
        self.assertTrue(pm.printer_has_cfs(P(None)))


if __name__ == "__main__":
    unittest.main()
