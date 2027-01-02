"""The shipped OrcaSlicer printer profiles match their generator and purge
each colour change once: in the chute, not again on the prime tower."""
import importlib.util
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

spec = importlib.util.spec_from_file_location(
    "make_orca_printer_profiles",
    os.path.join(ROOT, "tools", "orca", "make_orca_printer_profiles.py"))
gen = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gen)


def shipped(name):
    path = os.path.join(ROOT, "orca", name + ".json")
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def test_shipped_profiles_match_the_generator():
    for name, parent in gen.PRINTERS:
        assert shipped(name) == gen.profile(name, parent)


def test_colour_changes_are_purged_in_the_chute_only():
    for name, _ in gen.PRINTERS:
        profile = shipped(name)
        assert "next_purge VALUE={flush_length}" in (
            profile["change_filament_gcode"])
        assert profile["purge_in_prime_tower"] == "0"
