#!/usr/bin/env python3
"""A motor bus message must never wait in the kernel for its last bit: on the
K2 that sleeps 20-30 ms and stops the whole of klippy (#24)."""
import importlib
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).parents[1] / "klippy"))
BUS = importlib.import_module("extras.k2_motor_bus")
proto = BUS.proto


class Lock:
    def __enter__(self):
        pass

    def __exit__(self, *a):
        pass


class Reactor:
    def __init__(self):
        self.now = 100.
        self.pauses = 0

    def monotonic(self):
        return self.now

    def pause(self, waketime):
        self.pauses += 1
        self.now = max(self.now, waketime)
        return self.now


class Serial:
    """Answers each frame `delay` seconds after it was written."""
    timeout = 0

    def __init__(self, reactor, reply, delay):
        self.reactor, self.reply, self.delay = reactor, reply, delay
        self.due = None
        self.written = []

    def reset_input_buffer(self):
        self.due = None

    def write(self, frame):
        self.written.append(frame)
        self.due = self.reactor.now + self.delay

    def flush(self):
        raise AssertionError("flush() blocks klippy")

    def read(self, n):
        if self.due is None or self.reactor.now < self.due:
            return b''
        self.due = None
        return self.reply


class NoDrain(unittest.TestCase):
    def bus(self, reply, delay):
        bus = BUS.K2MotorBus.__new__(BUS.K2MotorBus)
        bus.reactor = Reactor()
        bus.reply_check = 'strict'
        bus._xfer_lock = Lock()
        bus._reject_logged = 0.
        bus.bus_errors = {k: 0 for k in ('retries', 'read_failures', 'crc',
                                         'addr', 'func', 'len')}
        bus.ser = Serial(bus.reactor, reply, delay)
        return bus

    def test_reply_is_waited_for_with_the_reactor_running(self):
        reply = proto.build_frame(0x81, [0x00, 0x0c] + [0] * 9)
        bus = self.bus(reply, .012)
        frame, resp = bus.xfer(0x81, BUS.STATUS)
        self.assertEqual(resp, reply)
        self.assertEqual(bus.ser.written, [frame])
        self.assertGreater(bus.reactor.pauses, 0)

    def test_no_answer_still_ends_at_the_timeout(self):
        bus = self.bus(b'', 0.)
        start = bus.reactor.now
        self.assertEqual(bus.xfer(0x81, BUS.STATUS, timeout=.1)[1], b'')
        # A read request is sent twice
        self.assertEqual(len(bus.ser.written), 2)
        self.assertAlmostEqual(bus.reactor.now - start, .2, places=2)


class ExtruderQuery(unittest.TestCase):
    def test_a_slow_answer_is_not_asked_for_again(self):
        # A normal Klipper query repeats itself after 10 ms; the bridge may
        # take 50, and the motor then got the same frame several times
        calls = []

        class Mcu:
            def alloc_command_queue(self):
                return 'q'

            def lookup_query_command(self, *a, **kw):
                calls.append(kw)

        bus = BUS.K2MotorBus.__new__(BUS.K2MotorBus)
        bus.e_mcu, bus.e_oid = Mcu(), 5
        bus._build_config()
        self.assertTrue(calls[0]['is_async'])


if __name__ == "__main__":
    unittest.main()
