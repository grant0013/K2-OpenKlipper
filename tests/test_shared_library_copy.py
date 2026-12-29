"""A macro that names hark_cfs_slots must not copy the filament library:
Klipper deep-copies an object's status for every macro that reads it, and on
the K2's own computer that took 0.24 s for each M106."""
import copy
import importlib.util
import json
import pathlib
import unittest

PATH = pathlib.Path(__file__).parents[1] / "klippy" / "extras" / \
    "hark_cfs_slots.py"
spec = importlib.util.spec_from_file_location("hark_cfs_slots", PATH)
hs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hs)


class Slots(hs.HarkCfsSlots):
    """Only what get_status reads."""
    def __init__(self):
        self.slots = {"A": {"name": "PETG", "bed_temp": 70}}
        self.library = {"a": {"id": "a", "name": "One"},
                        "b": {"id": "b", "name": "Two"}}
        self.materials = [{"id": "m", "name": "Generic"}]
        self.revision = 1
        self.reel_flow = self.reel_flow_print = self.flow_applied = None
        self.tool_map, self.tool_map_file = {}, None
        self.tuned = {}

    def tool_slots(self, eventtime=None):
        return {"T0": "A"}

    def map_external(self, tools):
        return False

    def cfs_fitted(self):
        return True


class SharedLibrary(unittest.TestCase):
    def setUp(self):
        self.obj = Slots()

    def test_the_library_is_not_copied_for_a_macro(self):
        status = self.obj.get_status(0.)
        seen = copy.deepcopy(status)
        self.assertIs(seen["library"], status["library"])
        self.assertIs(seen["materials"], status["materials"])

    def test_everything_else_still_is(self):
        seen = copy.deepcopy(self.obj.get_status(0.))
        seen["slots"]["A"]["bed_temp"] = 0
        self.assertEqual(self.obj.slots["A"]["bed_temp"], 70)

    def test_a_library_edit_is_still_seen_by_subscribers(self):
        # Klipper's webhooks compare with the status sent before
        before = self.obj.get_status(0.)
        self.assertEqual(before["library"],
                         self.obj.get_status(1.)["library"])
        self.obj.library["a"]["name"] = "Changed"
        after = self.obj.get_status(2.)
        self.assertNotEqual(before["library"], after["library"])
        self.assertEqual(before["library"][0]["name"], "One")

    def test_it_is_sent_as_a_plain_list(self):
        status = self.obj.get_status(0.)
        self.assertEqual(json.loads(json.dumps(status["library"])),
                         [{"id": "a", "name": "One"},
                          {"id": "b", "name": "Two"}])


if __name__ == "__main__":
    unittest.main()
