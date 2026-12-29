import ast
import pathlib
import random
import re
import unittest

import jinja2

CONFIG = pathlib.Path(__file__).parents[1] / "config"
FILES = ("mainline_stage2_hi.cfg",)
LINE, NOZZLE = 1.5, 0.6  # half width of the 0.8 mm high line, nozzle tip


def macro(text, name):
    m = re.search(r"^\[gcode_macro %s\]\n(.*?)(?=^\[)" % name, text,
                  re.S | re.M)
    return m.group(1)


def purge(name, polygon):
    """Moves of LINE_PURGE as (x, y, z, extruding)."""
    text = (CONFIG / name).read_text()
    settings = dict((k, ast.literal_eval(v)) for k, v in re.findall(
        r"^variable_(\w+): (.+)$", macro(text, "_KAMP_Settings"), re.M))
    body = macro(text, "LINE_PURGE").split("gcode:\n", 1)[1]
    printer = dict({
        "gcode_macro _KAMP_Settings": settings,
        "toolhead": dict(max_velocity=800.),
        "configfile": dict(settings=dict(extruder=dict(
            max_extrude_cross_section=50.))),
        "firmware_retraction": {},
        "exclude_object": dict(objects=[dict(polygon=polygon)])})
    env = jinja2.Environment('{%', '%}', '{', '}')
    out = env.from_string(body).render(params=dict(), printer=printer)
    x = y = None
    z = 10.
    moves = []
    for l in out.splitlines():
        l = l.strip()
        if not re.match(r"G[01] ", l):
            continue
        c = {k: float(v) for k, v in re.findall(r"([XYZE])(-?[\d.]+)", l)}
        old = (x, y, z)
        x, y, z = c.get("X", x), c.get("Y", y), c.get("Z", z)
        moves.append((old, (x, y, z), c.get("E", 0.) > 0.))
    return moves


def crosses(line, start, end):
    """Does start-end touch the purge line (both seen from above)?"""
    (ax, ay), (bx, by) = line
    r = LINE + NOZZLE
    for i in range(2001):
        t = i / 2000.
        px = start[0] + (end[0] - start[0]) * t
        py = start[1] + (end[1] - start[1]) * t
        if ax - r < px < bx + r and ay - r < py < by + r:
            return True
    return False


def line_of(moves):
    (x0, y0, _), (x1, y1, _), _ = [m for m in moves if m[2]][-1]
    return (min(x0, x1), min(y0, y1)), (max(x0, x1), max(y0, y1))


def box(x0, y0, x1, y1):
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


class PurgeLinePathTest(unittest.TestCase):
    def test_pl139_does_not_drag_through_its_purge_line(self):
        # 20 Dec 2026: the line ran X115-145 at Y8.1, the nozzle waited at
        # X155 and the file sent it to X85.9 Y14.2 at Z0.6
        for name in FILES:
            with self.subTest(name):
                moves = purge(name, box(15., 18.1, 245., 240.))
                line = line_of(moves)
                self.assertAlmostEqual(line[0][1], 8.1)
                self.assertFalse(crosses(line, moves[-1][1][:2],
                                         (85.906, 14.17)))

    def test_any_first_move_to_a_part_is_clear(self):
        rnd = random.Random(1)
        for name in FILES:
            for _ in range(150):
                x0, y0 = rnd.uniform(16, 200), rnd.uniform(0, 200)
                x1 = rnd.uniform(x0 + 5, 250)
                y1 = rnd.uniform(y0 + 5, 250)
                moves = purge(name, box(x0, y0, x1, y1))
                line, end = line_of(moves), moves[-1][1][:2]
                goal = rnd.uniform(x0, x1), rnd.uniform(y0, y1)
                self.assertFalse(crosses(line, end, goal),
                                 (name, (x0, y0, x1, y1), end, goal))

    def test_lifts_before_it_steps_over(self):
        # past the end of the line first, up, and only then sideways
        for name in FILES:
            for poly in (box(15, 18.1, 245, 240), box(40, 2, 200, 240)):
                moves = purge(name, poly)
                line = line_of(moves)
                after = moves[[m[2] for m in moves].index(True) + 2:]
                self.assertEqual(len(after), 3)
                self.assertFalse(crosses(
                    (line[0], line[1]), after[1][0][:2], after[2][1][:2]))
                self.assertGreater(after[2][1][2], 1.)
                self.assertEqual(after[1][1][2], after[2][1][2])


if __name__ == "__main__":
    unittest.main()
