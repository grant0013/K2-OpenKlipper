"""K2 boards report a bad temperature reading but keep running: stop them."""
import importlib
import pathlib
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).parents[1] / "klippy"))
mcu = importlib.import_module("mcu")

# The text in Creality's board files: "mcu0 ADC out of range" (K2 Plus main
# board), "noz0 ADC out of range" (nozzle board) or "ADC out of range"
FAULT = {"#name": "fakeshutdown", "clock": 7,
         "static_string_id": "noz0 ADC out of range"}


def make_helper():
    helper = mcu.MCUConnectHelper.__new__(mcu.MCUConnectHelper)
    helper._name = "nozzle_mcu"
    helper._is_shutdown = False
    helper._shutdown_msg = ""
    helper._mcu = mock.Mock()
    helper._mcu.clock32_to_clock64.return_value = 42
    helper._printer = mock.Mock()
    helper._reactor = mock.Mock()
    helper._serial = mock.Mock()
    helper._restart_helper = mock.Mock()
    helper._emergency_stop_cmd = mock.Mock()
    return helper


class FakeShutdown(unittest.TestCase):
    def test_stops_the_printer_and_the_board_that_reported_it(self):
        helper = make_helper()
        helper._handle_fakeshutdown(FAULT)
        helper._printer.invoke_async_shutdown.assert_called_once_with(
            "MCU shutdown", {"reason": "ADC out of range",
                             "mcu": "nozzle_mcu",
                             "event_type": "fakeshutdown",
                             "shutdown_clock": 42})
        self.assertTrue(helper.is_shutdown())
        self.assertEqual(helper.get_shutdown_msg(), "ADC out of range")
        # The shutdown event alone skips a board marked as stopped
        helper._shutdown()
        helper._emergency_stop_cmd.send.assert_not_called()
        helper._reactor.register_async_callback.call_args[0][0](0.)
        helper._emergency_stop_cmd.send.assert_called_once_with()

    def test_the_error_names_the_heater(self):
        error_mcu = importlib.import_module("extras.error_mcu")
        for text in ("ADC out of range", "mcu0 ADC out of range",
                     "noz0 ADC out of range"):
            helper = make_helper()
            helper._handle_fakeshutdown(dict(FAULT, static_string_id=text))
            msg, details = helper._printer.invoke_async_shutdown.call_args[0]
            report = error_mcu.PrinterMCUError.__new__(
                error_mcu.PrinterMCUError)
            report.printer = mock.Mock()
            report.clarify_callbacks = {}
            report.add_clarify("ADC out of range",
                               lambda msg, details: "Sensor 'extruder'")
            report._check_mcu_shutdown(msg, details)
            shown = report.printer.update_error_msg.call_args[0][1]
            self.assertIn("MCU 'nozzle_mcu' shutdown: ADC out of range", shown)
            self.assertIn("Sensor 'extruder'", shown)
            self.assertIn("min_temp or max_temp", shown)

    def test_other_reasons_are_kept(self):
        helper = make_helper()
        helper._handle_fakeshutdown(dict(FAULT, static_string_id="Other"))
        self.assertEqual(helper.get_shutdown_msg(), "Other")

    def test_repeats_do_nothing(self):
        # The board keeps running, so it keeps sending the message
        helper = make_helper()
        for i in range(3):
            helper._handle_fakeshutdown(FAULT)
        self.assertEqual(helper._printer.invoke_async_shutdown.call_count, 1)
        self.assertEqual(
            helper._reactor.register_async_callback.call_count, 1)

    def test_registered_when_the_board_connects(self):
        helper = make_helper()
        helper.log_info = lambda: ""
        helper._mcu.is_fileoutput.return_value = False
        helper._attach = lambda: None
        helper._mcu_identify()
        handlers = {c[0][1]: c[0][0]
                    for c in helper._serial.register_response.call_args_list}
        self.assertEqual(handlers["fakeshutdown"],
                         helper._handle_fakeshutdown)
        self.assertEqual(handlers["shutdown"], helper._handle_shutdown)


if __name__ == "__main__":
    unittest.main()
