"""Shipped configs survive Klipper's comment stripping.

Klipper cuts every config line at the first '#', and at a ';' that follows
whitespace, even inside a quoted message. "(issue #23)" in an
action_raise_error stopped Klipper from starting on the K2 Plus (PR #34).
"""
import configparser
import pathlib
import re
import unittest

try:
    import jinja2
except ImportError:
    jinja2 = None

ROOT = pathlib.Path(__file__).parents[1]
CONFIGS = [ROOT / "config" / "mainline_stage2.cfg",
           ROOT / "config" / "mainline_stage2_k2plus.cfg",
           ROOT / "config" / "mainline_stage2_hi.cfg"]
if not CONFIGS[0].exists():
    # The Creality Hi's own repository leaves the K2's files out
    CONFIGS = CONFIGS[2:]
# no macros of its own
EXTRA = [ROOT / "host" / "hi" / "hostlink.cfg"]


def cut_lines(text):
    """(line number, line) where a comment starts inside a string or an
    expression, so Klipper would drop part of the code."""
    found = []
    for num, line in enumerate(text.split("\n"), 1):
        m = re.search(r"#|(?:^|\s);", line)
        if m is None:
            continue
        code = line[:m.start()]
        if (code.count('"') % 2 or code.count("{") != code.count("}")):
            found.append((num, line.strip()))
    return found


def load(text):
    """The config as klippy/configfile.py reads it."""
    cfg = configparser.RawConfigParser(
        strict=False, inline_comment_prefixes=(";", "#"))
    cfg.read_string("\n".join(l.split("#", 1)[0] for l in text.split("\n")))
    return cfg


class InlineCommentTest(unittest.TestCase):
    def test_the_scan_finds_the_reported_line(self):
        bad = '    { action_raise_error("the chute (issue #23). Use X") }'
        self.assertEqual(len(cut_lines(bad)), 1)
        self.assertEqual(len(cut_lines('    RESPOND MSG="a ; b"')), 1)
        self.assertEqual(cut_lines('    M400  # wait (#14)'), [])
        self.assertEqual(cut_lines('# "note'), [])

    def test_no_string_is_cut_short(self):
        for path in CONFIGS + EXTRA:
            with self.subTest(path.name):
                self.assertEqual(cut_lines(path.read_text()), [])

    @unittest.skipIf(jinja2 is None, "jinja2 not installed")
    def test_every_macro_template_compiles(self):
        env = jinja2.Environment("{%", "%}", "{", "}")
        for path in CONFIGS:
            cfg = load(path.read_text())
            count = 0
            for sect in cfg.sections():
                for opt, value in cfg.items(sect):
                    if opt != "gcode" and not opt.endswith("_gcode"):
                        continue
                    with self.subTest("%s [%s] %s" % (path.name, sect, opt)):
                        env.from_string(value)
                    count += 1
            self.assertGreater(count, 50)


if __name__ == "__main__":
    unittest.main()
