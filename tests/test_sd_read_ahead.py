# The print file is read ahead on a worker thread. It must stay just ahead of
# the print, stop whenever the print does, and never be needed by it.
import io
import os
import sys
import time
import types
import unittest
from unittest import mock

import test_threaded_file_io as base
from extras import virtual_sdcard as vsd_mod


class ReadAheadTest(base.ThreadedIOTest):
    def setUp(self):
        super().setUp()
        self.sd = vsd_mod.load_config(
            base.FakeConfig(self.printer, path=self.dir))
        self.reads, self.workers, self.opened = [], [], []
        worker = self.sd._prefetch

        def prefetch(f, stop):
            self.workers.append('running')
            worker(f, stop)
            self.workers.append(f.closed)
        self.sd._prefetch = prefetch

        def preadv(fd, bufs, pos):
            if hasattr(os, 'preadv'):
                count = os.preadv(fd, bufs, pos)
            else:
                # Some Python builds for the Mac don't have it
                data = os.pread(fd, len(bufs[0]), pos)
                count = len(data)
                bufs[0][:count] = data
            self.reads.append((self.sd.file_position, pos, count))
            return count

        def reopen(path, *args, **kwargs):
            self.opened.append(path)
            if sys.platform == 'darwin':
                path = path.replace('/proc/self/fd', '/dev/fd')
            return io.open(path, *args, **kwargs)
        for name, real, change in (
                ('os', os, {'preadv': preadv}), ('io', io, {'open': reopen})):
            fake = types.SimpleNamespace(**{
                **{k: getattr(real, k) for k in dir(real)}, **change})
            patch = mock.patch.object(vsd_mod, name, fake)
            patch.start()
            self.addCleanup(patch.stop)

    def write(self, size, name='print.gcode'):
        lines, total = [], 0
        while total < size:
            lines.append("G1 X%d ;%s" % (len(lines), 'x' * 400))
            total += len(lines[-1]) + 1
        with open(os.path.join(self.dir, name), 'w') as f:
            f.write('\n'.join(lines) + '\n')
        return lines

    def start(self):
        self.sd.cmd_SDCARD_PRINT_FILE(base.FakeGcmd(FILENAME='print.gcode'))

    def finished(self):
        return not self.sd.is_active()

    def worker_done(self):
        # It ran, ended, and closed its file
        return (self.workers and len(self.workers) % 2 == 0
                and all(self.workers[1::2]))

    def hold(self, count):
        """Let count lines run, then hold the print at the next one"""
        def on_line(line):
            if len(self.gcode.lines) > count and not self.release:
                while not self.release:
                    self.reactor.pause(self.reactor.monotonic() + .001)
        self.release = []
        self.gcode.on_line = on_line

    def ahead(self):
        return max([pos + n for at, pos, n in self.reads] or [0])

    def test_stays_a_fixed_distance_ahead(self):
        lines = self.write(3 << 20)
        self.hold(0)

        def run():
            self.start()
            self.wait_for(lambda: self.ahead() >= vsd_mod.PREFETCH_AHEAD)
            self.reactor.pause(self.reactor.monotonic() + .25)
            held = self.ahead()
            self.release.append(1)
            self.wait_for(self.finished)
            self.wait_for(self.worker_done)
            return held
        held = self.run_reactor(run)
        most = vsd_mod.PREFETCH_AHEAD + vsd_mod.PREFETCH_CHUNK
        self.assertLessEqual(held, most)
        for at, pos, count in self.reads:
            self.assertLessEqual(count, vsd_mod.PREFETCH_CHUNK)
        # and the print itself got every line
        self.assertEqual(self.gcode.lines, lines)
        self.assertEqual(self.stats.state, 'complete')
        self.assertTrue(self.opened[1].startswith('/proc/self/fd/'))

    def test_stops_with_the_print(self):
        self.write(3 << 20)
        self.hold(20)

        def run():
            self.start()
            self.wait_for(lambda: len(self.gcode.lines) > 20)
            self.release.append(1)
            self.wait_for(lambda: not self.sd.cmd_from_sd)
            self.sd.do_pause()
            self.wait_for(self.worker_done)
            reads = len(self.reads)
            self.reactor.pause(self.reactor.monotonic() + .15)
            self.assertEqual(len(self.reads), reads)
            self.assertEqual(self.stats.state, 'paused')
            # A resume starts a new one, from where the print is
            self.hold(60)
            self.sd.do_resume()
            self.wait_for(lambda: len(self.reads) > reads
                          and len(self.gcode.lines) > 60)
            self.assertGreater(self.reads[reads][1], 0)
            self.release.append(1)
            # As from the gcode mutex: not in the middle of a line
            self.wait_for(lambda: not self.sd.cmd_from_sd)
            self.sd.do_cancel()
            self.wait_for(self.worker_done)
            self.assertEqual(self.stats.state, 'cancelled')
        self.run_reactor(run)
        self.assertEqual(len(self.workers), 4)
        self.assertIsNone(self.sd.prefetch_stop)

    def test_stops_after_a_command_error(self):
        self.write(3 << 20)

        def on_line(line):
            if 'X30 ' in line:
                raise self.gcode.error("bad command")
        self.gcode.on_line = on_line

        def run():
            self.start()
            self.wait_for(self.finished)
            self.wait_for(self.worker_done)
        self.run_reactor(run)
        self.assertEqual(self.stats.state, 'error')

    def test_follows_a_jump_in_the_file(self):
        self.write(3 << 20)
        jumps = [2 << 20, 0]

        def on_line(line):
            if jumps and self.sd.file_position > 4096:
                # To the start of a line
                path = os.path.join(self.dir, 'print.gcode')
                with open(path, 'rb') as f:
                    pos = jumps.pop(0)
                    if pos:
                        f.seek(pos)
                        f.readline()
                    self.sd.set_file_position(f.tell())
                self.reactor.pause(self.reactor.monotonic() + .15)
            elif not jumps and len(self.gcode.lines) > 60:
                self.sd.must_pause_work = True
        self.gcode.on_line = on_line

        def run():
            self.start()
            self.wait_for(self.finished)
            self.wait_for(self.worker_done)
        self.run_reactor(run)
        self.assertTrue(any(pos >= 2 << 20 for at, pos, n in self.reads))
        self.assertEqual(self.stats.state, 'paused')

    def test_the_print_does_not_need_it(self):
        lines = self.write(100000)

        def broken(*args):
            raise OSError("no")
        for name in ('preadv', 'open'):
            self.gcode.lines, self.workers[:] = [], []
            if name == 'open':
                opener = vsd_mod.io.open

                def broken_open(path, *args, **kwargs):
                    if path.startswith('/proc'):
                        raise OSError("no /proc")
                    return opener(path, *args, **kwargs)
                vsd_mod.io.open = broken_open
            else:
                vsd_mod.os.preadv = broken

            def run():
                self.start()
                self.wait_for(self.finished)
            self.run_reactor(run)
            self.assertEqual(self.gcode.lines, lines)
            self.assertEqual(self.stats.state, 'complete')
            # Nothing is left running
            time.sleep(.05)
            self.assertIn(self.workers, ([], ['running', True]))


if __name__ == '__main__':
    unittest.main()
