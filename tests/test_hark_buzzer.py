"""The buzzer: when it calls, when it stays silent, and that it ends silent."""
import importlib
import os
import pathlib
import sys
import tempfile
import types
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).parents[1] / "klippy"))
mod = importlib.import_module("extras.hark_buzzer")


class Config:
    def __init__(self, printer, values):
        self.printer, self.values = printer, values

    def get_printer(self):
        return self.printer

    def get(self, name, default=None, **kw):
        return self.values.get(name, default)
    getint = getfloat = getboolean = get


def make(**values):
    reactor = types.SimpleNamespace(now=0., NOW=0., NEVER=1e99)
    reactor.monotonic = lambda: reactor.now
    gcode = types.SimpleNamespace(
        register_output_handler=lambda cb: None,
        register_command=lambda *a, **k: None)
    printer = types.SimpleNamespace(
        get_reactor=lambda: reactor, lookup_object=lambda n, d=None: gcode,
        register_event_handler=lambda e, f: None)
    b = mod.HarkBuzzer(Config(printer, values))
    b.played = []
    b._play = lambda beeps, on, off: b.played.append((reactor.now, beeps))
    return b, reactor


def run(b, reactor, state, seconds):
    for _ in range(seconds):
        reactor.now += 1.
        if b.shut:
            b._repeat(reactor.now)
        else:
            b.judge(reactor.now, state)


def cmd(b, **params):
    b.cmd_BUZZER(types.SimpleNamespace(
        get_int=lambda n, d=None, **k: params.get(n, d),
        respond_info=lambda m: None))


class WhenTest(unittest.TestCase):
    def test_pause_by_hand_and_cancel_are_silent(self):
        b, r = make()
        for state in ('standby', 'printing', 'paused', 'printing',
                      'cancelled', 'standby'):
            run(b, r, state, 200)
        self.assertEqual(b.played, [])

    def test_pause_with_an_error_calls_until_resumed(self):
        b, r = make()
        run(b, r, 'printing', 10)
        b._output("!! Filament ran out")
        run(b, r, 'paused', 100)
        self.assertEqual([t for t, n in b.played], [11., 41., 71., 101.])
        run(b, r, 'printing', 500)
        run(b, r, 'paused', 100)        # by hand, the error is dealt with
        self.assertEqual(len(b.played), 4)

    def test_error_after_the_pause_counts_too(self):
        # The flow check pauses first and errors only when nothing comes out
        b, r = make()
        run(b, r, 'printing', 10)
        run(b, r, 'paused', 60)
        self.assertEqual(b.played, [])
        b._output("!! Filament is not coming out")
        run(b, r, 'paused', 2)
        self.assertEqual(len(b.played), 1)

    def test_slower_after_a_while(self):
        b, r = make()
        run(b, r, 'printing', 1)
        b._output("!! x")
        run(b, r, 'paused', 600)
        n = len(b.played)
        self.assertEqual(n, 20)
        run(b, r, 'paused', 1200)
        self.assertEqual(len(b.played) - n, 10)

    def test_stop_is_for_this_error_only(self):
        b, r = make()
        run(b, r, 'printing', 1)
        b._output("!! x")
        run(b, r, 'paused', 5)
        cmd(b, STOP=1)
        run(b, r, 'paused', 300)
        self.assertEqual(len(b.played), 1)
        b._output("!! RESUME: no filament at the toolhead")
        run(b, r, 'paused', 5)
        self.assertEqual(len(b.played), 2)

    def test_messages_alone_do_not_call(self):
        b, r = make()
        run(b, r, 'printing', 1)
        b._output("!! a warning")
        run(b, r, 'printing', 100)
        b._output("// info")
        self.assertEqual(b.played, [])

    def test_done_beeps_twice_error_calls(self):
        b, r = make()
        run(b, r, 'printing', 1)
        run(b, r, 'complete', 100)
        self.assertEqual([n for t, n in b.played], [2])
        run(b, r, 'printing', 1)
        run(b, r, 'error', 31)
        self.assertEqual([n for t, n in b.played], [2, 5, 5])

    def test_shutdown_calls_only_during_a_print(self):
        for state, calls in (('printing', 2), ('standby', 0)):
            b, r = make()
            run(b, r, state, 1)
            b._shutdown()
            run(b, r, state, 31)
            self.assertEqual(len(b.played), calls, state)

    def test_switched_off(self):
        b, r = make()
        cmd(b, ENABLE=0)
        run(b, r, 'printing', 1)
        run(b, r, 'complete', 2)
        self.assertEqual(b.played, [])


class SoundTest(unittest.TestCase):
    def test_writes_as_stock_and_ends_silent(self):
        with tempfile.TemporaryDirectory() as chip:
            os.mkdir(os.path.join(chip, "pwm6"))
            b, r = make(pwm_chip=chip)
            del b._play
            b._play(2, .01, .01)
            b.thread.join(5.)

            def read(n):
                with open(os.path.join(chip, "pwm6", n)) as f:
                    return f.read()
            self.assertEqual([read(n) for n in
                              ('period', 'duty_cycle', 'enable')],
                             ['250000', '125000', '0'])
            b._play(100, .2, .2)
            b._disconnect()
            self.assertFalse(b.thread.is_alive())
            self.assertEqual(read('enable'), '0')

    def test_no_buzzer_is_no_crash(self):
        import logging
        logging.disable(logging.CRITICAL)
        try:
            b, r = make(pwm_chip='/nonexistent')
            del b._play
            b._play(1, .01, .01)
            b.thread.join(5.)
            self.assertFalse(b.thread.is_alive())
        finally:
            logging.disable(logging.NOTSET)


if __name__ == '__main__':
    unittest.main()
