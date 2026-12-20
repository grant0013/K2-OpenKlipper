# Moves too short to split skip the bed mesh splitter. What the toolhead is
# given (Z above all) must be exactly what the splitter would have given it.
import logging
import math
import pathlib
import random
import sys
import types
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).parents[1] / "klippy"))
from extras import bed_mesh


def make_mesh(rnd, size=9):
    mesh = bed_mesh.ZMesh({
        'min_x': 5., 'max_x': 255., 'min_y': 5., 'max_y': 255.,
        'x_count': size, 'y_count': size, 'mesh_x_pps': 2, 'mesh_y_pps': 2,
        'algo': 'bicubic', 'tension': .2}, 'test')
    mesh.build_mesh([[rnd.uniform(-.4, .4) for _ in range(size)]
                     for _ in range(size)])
    return mesh


class Bed(bed_mesh.BedMesh):
    """A bed mesh with the K2 settings and no printer."""
    def __init__(self, mesh, fade=True):
        config = types.SimpleNamespace(
            getfloat=lambda name, default, **kw:
                {'move_check_distance': 3.}.get(name, default))
        self.sent = []
        self.gcode = types.SimpleNamespace(error=ValueError)
        self.toolhead = types.SimpleNamespace(
            move=lambda pos, speed: self.sent.append((list(pos), speed)))
        self.splitter = bed_mesh.MoveSplitter(config, self.gcode)
        self.z_mesh, self.tool_offset = mesh, 0.
        self.log_fade_complete = False
        self.fade_start, self.fade_end = (1., 10.) if fade else (
            self.FADE_DISABLE, self.FADE_DISABLE)
        self.fade_dist = self.fade_end - self.fade_start
        self.fade_target = .07 if fade else 0.
        self.last_position = [100., 100., .2, 0.]
        self.splitter.initialize(mesh, self.fade_target)


class BedWithSplitter(Bed):
    """The same, with every move put through the splitter (as before)."""
    def move(self, newpos, speed):
        factor = self.get_z_factor(newpos[2])
        if not factor:
            return Bed.move(self, newpos, speed)
        self.splitter.build_move(self.last_position, newpos, factor)
        while not self.splitter.traverse_complete:
            self.toolhead.move(self.splitter.split(), speed)
        self.last_position[:] = newpos


class ShortMoveTest(unittest.TestCase):
    def setUp(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)

    def both(self, moves, mesh, **kw):
        new, old = Bed(mesh, **kw), BedWithSplitter(mesh, **kw)
        for pos in moves:
            new.move(list(pos), 100.)
            old.move(list(pos), 100.)
            self.assertEqual(new.last_position, old.last_position)
        # Exactly equal: not one bit of any axis may change
        self.assertEqual(new.sent, old.sent)
        return new.sent

    def test_print_like_path_is_unchanged(self):
        rnd = random.Random(2)
        for fade in (True, False):
            mesh = make_mesh(rnd)
            mesh.set_mesh_offsets([rnd.uniform(-2, 2), rnd.uniform(-2, 2)])
            x, y, z, e, moves = 100., 100., .2, 0., []
            for i in range(20000):
                # Mostly short moves, with travels and some off the mesh
                length = rnd.choice([0., .01, .4, 1., 2.9, 3., 3.1, 8., 60.])
                angle = rnd.uniform(0., 2. * math.pi)
                x = min(262., max(-2., x + length * math.cos(angle)))
                y = min(262., max(-2., y + length * math.sin(angle)))
                if rnd.random() < .05:
                    z = rnd.choice([.2, .95, 1., 1.3, 5., 9.99, 10., 11.])
                e += rnd.choice([0., .04, -.8])
                moves.append([x, y, z, e])
            sent = self.both(moves, mesh, fade=fade)
            self.assertGreater(len(sent), len(moves))

    def test_at_the_split_distance(self):
        mesh = make_mesh(random.Random(3))
        for length in (3., math.nextafter(3., 4.) if hasattr(
                math, 'nextafter') else 3.0000000000000004, 2.9999999, 3.01):
            self.both([[100. + length, 100., .2, 0.]], mesh)
            self.both([[100., 100. - length, .2, 1.]], mesh)
        self.both([[102., 102., 1.2, 0.], [101., 100., .2, 0.]], mesh)
        self.both([[100., 100., .2, 5.], [100., 100., 3.1, 5.]], mesh)

    def test_short_moves_do_skip_the_splitter(self):
        bed = Bed(make_mesh(random.Random(4)))
        bed.splitter.build_move = None
        bed.move([101., 101., .2, 1.], 100.)
        self.assertEqual(len(bed.sent), 1)
        with self.assertRaises(TypeError):
            bed.move([110., 101., .2, 1.], 100.)

    def test_a_bad_mesh_still_raises(self):
        # From the start of the move as well as its end
        for cls in (Bed, BedWithSplitter):
            mesh = make_mesh(random.Random(5))
            mesh.mesh_matrix[0][0] = None
            bed = cls(mesh)
            bed.last_position = [5., 5., .2, 0.]
            with self.assertRaises(TypeError):
                bed.move([7., 7., .2, 0.], 100.)
            self.assertEqual(bed.sent, [])


if __name__ == '__main__':
    unittest.main()
