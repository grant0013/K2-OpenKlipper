"""gcode_shell_command: optional, and off in every config we ship."""
import importlib
import logging
import os
import pathlib
import re
import select
import sys
import time
import types
import unittest

ROOT = pathlib.Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "klippy"))
mod = importlib.import_module("extras.gcode_shell_command")


class Reactor:
    """Calls the registered reader like Klipper's reactor does."""
    def __init__(self):
        self.fds = {}

    def monotonic(self):
        return time.monotonic()

    def register_fd(self, fd, cb):
        self.fds[fd] = cb
        return fd

    def unregister_fd(self, fd):
        del self.fds[fd]

    def pause(self, until):
        while True:
            left = until - time.monotonic()
            if left <= 0.:
                return time.monotonic()
            for fd in select.select(list(self.fds), [], [], left)[0]:
                self.fds[fd](time.monotonic())
            time.sleep(min(.005, max(0., left)))


def make(command, timeout=5., verbose=True):
    said = []
    gcode = types.SimpleNamespace(
        register_mux_command=lambda *a, **k: None, respond_info=said.append,
        error=RuntimeError)
    reactor = Reactor()
    printer = types.SimpleNamespace(lookup_object=lambda n: gcode,
                                    get_reactor=lambda: reactor)
    config = types.SimpleNamespace(
        get_name=lambda: 'gcode_shell_command test',
        get_printer=lambda: printer, get=lambda n: command,
        getfloat=lambda n, d, above: timeout,
        getboolean=lambda n, d: verbose)
    return mod.ShellCommand(config), said, reactor


def run(cmd, **params):
    cmd.cmd_RUN_SHELL_COMMAND(params)


class ShellCommandTest(unittest.TestCase):
    def test_runs_with_parameters_and_shows_the_output(self):
        cmd, said, reactor = make("echo hello")
        run(cmd, PARAMS="'two words' x")
        self.assertIn("hello two words x\n", "".join(said))
        self.assertIn("finished", said[-1])
        self.assertEqual(reactor.fds, {})

    def test_parameters_do_not_reach_a_shell(self):
        cmd, said, _ = make("echo")
        run(cmd, PARAMS="a; echo b")
        self.assertIn("a; echo b\n", "".join(said))

    def test_stopped_at_its_timeout_even_if_it_ignores_the_polite_stop(self):
        cmd, said, _ = make(
            "%s -c 'import signal,time;"
            "signal.signal(signal.SIGTERM, signal.SIG_IGN);time.sleep(20)'"
            % sys.executable, timeout=.6)
        start = time.monotonic()
        run(cmd)
        self.assertLess(time.monotonic() - start, 3.)
        self.assertIn("timed out", said[-1])

    def test_a_missing_program_is_an_error_not_a_crash(self):
        cmd, _, _ = make("/no/such/program")
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        with self.assertRaisesRegex(RuntimeError, "Error running"):
            run(cmd)

    def test_bad_output_does_not_raise_in_the_reactor(self):
        cmd, said, _ = make("true")
        r, w = os.pipe()
        self.addCleanup(os.close, r)
        os.write(w, b"\xff ok\n")
        os.close(w)
        cmd.proc_fd = r
        cmd._process_output(0.)
        self.assertIn("ok", said[-1])
        cmd.proc_fd = 10 ** 6
        cmd._process_output(0.)


class OffByDefaultTest(unittest.TestCase):
    def test_no_shipped_config_turns_it_on(self):
        for path in (ROOT / "config").rglob("*.cfg"):
            self.assertIsNone(re.search(
                r'(?m)^\s*\[gcode_shell_command|RUN_SHELL_COMMAND',
                path.read_text(errors="replace")), path.name)

    def test_the_docs_give_the_warning(self):
        text = " ".join(
            (ROOT / "docs" / "SHELL-COMMANDS.md").read_text().split())
        self.assertIn("Anyone who can send G-code to your printer can run"
                      " every script", text)


if __name__ == '__main__':
    unittest.main()
