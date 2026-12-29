# Plain G0/G1 lines skip the general G-code parser. Whatever the line looks
# like, the command handler must be given exactly the same thing.
import itertools
import pathlib
import random
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).parents[1] / "klippy"))
import gcode

PLAIN = [
    'G1', 'G0', 'G1 ', 'G1 X1', 'G0 X-1.5 Y+2 E.5 F1200', 'G1 X1 Y2 Z3 E4 F5',
    'G1  X1   X2', 'G1 X1 X2 X3', '  G1 X1 Y2  ', 'G1 X1 ; comment',
    'G1 X1;Y2', 'G1 X1 Y2 ;X3 ; G28', 'G1 X1.', 'G1 X-', 'G1 X1-2',
    'G1 X1 Y2\r', 'G1 E-.8 F2100', 'G1 F9000',
]
GENERAL = [
    'g1 x1 y2', 'G1 x1 Y2', 'g1 X1', 'N10 G1 X1 Y2', 'N10 G1 X1*71',
    'N10G1X1Y2*71', 'G1 X1*33', 'G1 X1 *33', 'G1X1Y2', 'G1 X1Y2', 'G1\tX1',
    'G1 X1\tY2', 'G1 X 1', 'G1 X 1 Y 2', 'G1 X', 'G 1 X1', 'G01 X1', 'G1.0 X1',
    'G10', 'G11 X1', 'G100 X1', 'G1 X1e2', 'G1 X=1', 'G1 A1', 'G1 X1 I2 J3',
    'G1 X1 S1', 'G1 X1 (Y2)', 'G1 X\u0661', 'G1 X1\u00a0Y2', 'G1 X1\x0bY2',
    'G1 X1,Y2', 'G1 "X1"', 'G1 XY1', 'G1 X1 # Y2', 'G1 X1 Y{2}', 'G2 X1 Y2 I3',
    'G28 X Y', 'M117 G1 X1', 'SET_PIN PIN=x VALUE=1', '', ' ', ';', '; G1 X1',
    'N5', 'N5 ; G1 X1', '*', 'G', '1', 'G1G1 X1', 'G1 G1 X1', 'G1 N1 X1',
    'T0', 'G1 X1 T0', '\u00df1 X1', 'G1 X1 \u0131',
]


def parse(lines, fast):
    """What the handlers are given, in order, for these lines."""
    seen = []
    def handler(gcmd):
        params = gcmd.get_command_parameters()
        seen.append((gcmd.get_command(), gcmd.get_commandline(),
                     list(params.items()), gcmd.get_raw_command_parameters()))
    dispatch = gcode.GCodeDispatch(mock.Mock(**{
        'get_start_args.return_value': {},
        'get_reactor.return_value.monotonic.return_value': 0.,
        'get_reactor.return_value.get_loop_start.return_value': 0.}))
    dispatch.gcode_handlers = {}
    dispatch.cmd_default = handler
    dispatch.respond_info = dispatch.respond_raw = mock.Mock()
    match = gcode._FAST_MOVE_MATCH if fast else (lambda line: None)
    with mock.patch.object(gcode, '_FAST_MOVE_MATCH', match):
        dispatch._process_commands(lines, need_ack=False)
    return seen


class FastMoveTest(unittest.TestCase):
    def check(self, lines):
        fast, general = parse(lines, True), parse(lines, False)
        self.assertEqual(len(fast), len(lines))
        for line, f, g in zip(lines, fast, general):
            self.assertEqual(f, g, "line %r" % (line,))

    def test_lines_parse_the_same(self):
        self.check(PLAIN + GENERAL)

    def test_which_lines_take_the_short_way(self):
        def is_fast(line):
            line = line.strip().partition(';')[0]
            return gcode._FAST_MOVE_MATCH(line) is not None
        self.assertEqual([l for l in PLAIN if not is_fast(l)], [])
        self.assertEqual([l for l in GENERAL if is_fast(l)], [])

    def test_random_lines_parse_the_same(self):
        rnd = random.Random(1)
        words = ['G1', 'G0', 'g1', 'G01', 'N12', 'n3', 'X', 'Y2', 'x3.5',
                 'Z-.4', 'E+1', 'F1200', 'E', '1', '-', '.', '*12', ';', 'S1',
                 'T1', 'M204', 'X1Y2', '=', '\t']
        seps = ['', ' ', ' ', ' ', '  ', '\t']
        lines = [''.join(w + rnd.choice(seps) for w in
                         rnd.choices(words, k=rnd.randrange(1, 8)))
                 for _ in range(20000)]
        # and lines that start as a move, so that plenty take the short way
        lines += [rnd.choice(['G1 ', 'G0 ', 'N7 G1 ']) + ' '.join(
            rnd.choice('XYZEFxS') + rnd.choice(['1', '-2.5', '.3', '+4', ''])
            for _ in range(rnd.randrange(0, 6))) for _ in range(20000)]
        self.check(lines)

    def test_every_short_ending(self):
        self.check(['G1 X1' + ''.join(t) for t in
                    itertools.product(' \tXx1.-*;N', repeat=4)])


if __name__ == '__main__':
    unittest.main()
