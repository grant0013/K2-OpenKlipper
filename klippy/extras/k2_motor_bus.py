# k2_motor_bus.py - direct RS485 access to the K2's closed-loop motor bus
# for MAINLINE Klipper (the Creality stack drives this bus via its closed
# serial_485/motor_control .so modules; mainline never opens ttyS5, so this
# module can own it).
#
# Protocol (reverse-engineered 2026-07-07 from strace captures, see
# our motor firmware notes):
#   frame = 0xF7 | addr | len | payload... | crc8
#     - len   = number of bytes after the len byte (payload + crc)
#     - crc8  = poly 0x07, init 0x00, unreflected, xorout 0x00, computed over
#               [len, payload...] (preamble and addr EXCLUDED — verified
#               against 10 captured frames)
#   X/Y motor MCUs = addr 0x81, 0x82 (assigned by auto_addr; E motor is on a
#   separate bus behind the nozzle MCU's transparent_send bridge, also 0x81).
#
# Known commands (from live capture of stock homing):
#   00 11 <mode>  = MOTOR_STALL_MODE (mode 1 before homing arms stall-as-
#                   endstop on PB11/PB12; mode 2 after homing = print
#                   protection). Stock homing_override sends DATA=1 pre-home,
#                   DATA=2 post-home.
#   00 0c 0b      = periodic motor status/stall query (response seen:
#                   f7 <addr> 0b 00 0c 00*8 fb). Reply byte 3 is a status
#                   latch (1 stall, 2 error, 4 warning), so a faulted motor
#                   answers 02 0c <error u32> <warning u32>; decoded in
#                   k2_motor_proto.py
#   00 14 02      = seen once post-home (MOTOR_CHECK_PROTECTION_AFTER_HOME?)
#   00 08 <n>     = get value n, float32 reply: 5 position, 6 speed, 7 id,
#                   8 iq, 0x11 controller MCU temperature (seen with n=5..8
#                   on addr 0x82 during homing)
#
# Motor wake-up (captured from stock motor_control 2026-10-24, motors in
# power-on state). Until this runs the drivers ignore every command, so the
# stall watch can't be armed and homing fails ("Endstop stepper_y still
# triggered after retract"). Stock used to do it before mainline took over.
#   ff 00 0e 01   = broadcast wake to addr 0xff (no reply); stock then waits
#                   ~2.2 s before talking to the motors
#   00 0e 02      = handshake, reply 02 0e <own addr>
#   00 0c 0b      = status / protection check (MOTOR_..._PROTECTION DATA=11)
#   00 0c 05      = clear error/warning codes (no reply), sent twice
#   00 06 02 <id> = read one parameter (float32 LE, int16 for a few); X/Y
#                   only
#   00 06 01 <id> <value> = write one parameter (RAM only), reply echoes
#                   the stored value; only with write_params_<motor> set
#   00 06 03      = commit the parameters (stock sends it after its writes;
#                   we used to call it "end of read-back"), reply 00 06 01
# During the wake stock also holds the X/Y step/dir lines (main MCU PB7-PB10,
# shared with the steppers) at PB9=0 PB10=0 PB7=1 PB8=0, then lets them go.
# The drivers sample them: with PB7 low the 0x82 motor never answers. The
# extruder driver samples its lines too (nozzle MCU PB4 dir, PB5 step): with
# its dir line high, as a print often leaves it, it ignores the wake.
# wake_pins holds all of them and afterwards restores what the steppers left.
# The extruder motor is on its own RS485 bus behind the nozzle MCU, reached
# with transparent_send (oid, frame, timeout_ms) -> transparent_response.
# It gets the same broadcast, then 0e 02, 11 02, 0c 0b and 0c 05 x2 at 0x81.
#
# The CFS also forgets its bus address at power-off. Stock auto_addr gives it
# back with a broadcast to 0xfe: 00 a0 <addr> <12-byte unique id>, which the
# CFS answers from its new address. Without it k2_cfs sees no CFS at all.
#
# Config:
#   [k2_motor_bus]
#   #serial: /dev/ttyS5
#   #baud: 230400
#   #init_motors: False      - wake the motors at klippy:ready
#   #extruder_motor_mcu:     - MCU with the extruder motor bus (nozzle_mcu)
#   #wake_delay: 2.2
#   #bus_motors: x=0x81, y=0x82
#                            - closed-loop motors on the main bus. The K2
#                              Plus adds its two Z motors: z=0x83, z1=0x84
#                              (addr = 0x81 + DIR + 2 * STEP, held by
#                              wake_pins). Stall mode only goes to x and y.
#   #extruder_addr: 0x81     - extruder controller address; a list is tried
#                              in order at wake and the first that answers
#                              is used (K2 Plus: 0x85, 0x81)
#   #wake_pins:              - main MCU pin levels held during the wake,
#                              e.g. PB9=0, PB10=0, PB7=1, PB8=0
#   #cfs_detect: True        - look for the CFS at ready and give it its
#                              address (k2_cfs sets False if cfs_fitted is)
#   #cfs_uniid:              - CFS unique id (hex, from [auto_addr]
#                              mb_addr_table_uniids), tried before the
#                              00 a1 discover; not needed
#   #cfs_addr: 1
#   #reply_check: strict     - strict: a reply must pass CRC, come from the
#                              address we asked (any for a broadcast) and,
#                              for a motor, echo our function byte; anything
#                              else (noise, a late CFS reply) is skipped and
#                              counted. Motor reads get one retry.
#                              log: count and log only, take replies as
#                              before. off: no checks.
#   #stall_mode_check: warn  - MOTOR_STALL_MODE reads the motor's echo of
#                              the mode. warn: report a missing echo; abort:
#                              raise an error (stops the homing); off.
#   #homing_fault_check: off - before MOTOR_STALL_MODE DATA=1: read X/Y
#                              protection, clear latched faults, read again.
#                              warn: report an error still latched after the
#                              clear; abort: raise an error; off: skip.
#   #temp_poll_interval: 0   - seconds between motor MCU temperature reads
#                              (00 08 11); 0 = only on MOTOR_TEMPS. Skipped
#                              while the bus is busy or the CFS is working.
#   #temp_warn: 100          - warn above this (firmware limit 115 C)
#   #write_params_x:         - parameters to set at wake on motor x (one
#   #write_params_y:           option per bus_motors name), as id=value
#                              pairs: 0x46=100, 0x56=0.085, 0xc8=16. Empty
#                              (the default) writes nothing. Each one is
#                              read first and written only when it
#                              differs, then read back; a mismatch is a
#                              warning, not a failed wake. RAM only: the
#                              motor's flash values return at power-off.
#                              Never during a stall homing. Refused at
#                              config load: 0x09 0x0a 0x19 (calibration),
#                              0x29-0x2b (motor R/L/Ke), 0x5e and 0x6e
#                              (FAL), and any ID outside the 52 stock
#                              motor_init sets. Opcode 07 (flash) is never
#                              sent.
#   Subdivision check (always): every wake reads 0xc8 (step subdivision)
#                              from each bus motor that has a
#                              [stepper_<name>] and compares it with that
#                              stepper's microsteps. A mismatch (or no
#                              reading) fails that motor's wake, so
#                              motors_ready stays False and G28 refuses:
#                              otherwise the axis moves 2x or 0.5x the
#                              commanded distance (a motor that lost a RAM
#                              0xc8 write at power-off comes back at 16).
#
# Gcode:
#   MOTOR_STALL_MODE DATA=<1|2>     - sent to both 0x81 and 0x82
#   MOTOR_BUS_SEND ADDR=<int> PAYLOAD=<hex> [CHECK=1] - raw frame (len+crc
#                                     added); CHECK=1 waits for a valid reply
#   MOTOR_WAIT_READY [TIMEOUT=30]   - wait for the start-up wake to finish
#                                     (G28 runs it); an error if the motors
#                                     are not ready after that
#   MOTOR_INIT                      - run the wake-up again (waits for
#                                     moves to finish; refused while a
#                                     print is printing or paused)
#   MOTOR_FAULTS                    - read and decode X/Y/E protection
#   MOTOR_CLEAR_FAULTS [BLOCK=1]    - read, clear, read again; BLOCK=1 raises
#                                     an error if an error is still latched
#   MOTOR_TEMPS                     - read the X/Y/E controller temperatures
#   MOTOR_E_ADDR                    - ask the extruder controller its address
#                                     (broadcast 00 0e 02); diagnostic only
#   MOTOR_CALIBRATE MOTOR=x|y [CONFIRM=1]
#                                   - electrical-offset calibration of one
#                                     X/Y motor (00 04 00). The first call
#                                     turns the motors off and explains; the
#                                     same command with CONFIRM=1 within
#                                     5 minutes runs it. Off unless
#                                     calibration: True. Never during a print.
#   #calibration: False      - allow MOTOR_CALIBRATE
#   #calibration_timeout: 60 - seconds to wait for the motor's answer
#
# Stall homing left armed: when stepper_enable:motor_off fires (a failed
# G28 calls it, so do M18/M84) while MOTOR_STALL_MODE DATA=1 is in force,
# the X/Y motors get stall mode 2 and a fault clear, and stall_armed is
# reset. Otherwise the tracking fault the failed home latched blocks every
# later home until a power cycle, and hark_safety's motor watch stays off.
#
# Reply validation, the protection, stall mode, temperature and address
# reads, the fault recovery and the electrical-offset calibration (frame
# layout, two-step confirm, motors off first): portions adapted from
# Jacob10383's K2 Plus custom firmware
# (https://github.com/Jacob10383/k2-plus-custom-firmware,
# extras/motor_control.py and extras/serial_485.py), GPLv3. See also
# k2_motor_proto.py.

import logging
import os
import struct

import mcu
from . import k2_motor_proto as proto

WAKE = (0x00, 0x0e, 0x01)
HANDSHAKE = (0x00, 0x0e, 0x02)
STATUS = (0x00, 0x0c, 0x0b)
CLEAR_ERRORS = (0x00, 0x0c, 0x05)
# Stock's commit after its parameter writes (we named it end of read-back)
PARAM_COMMIT = (0x00, proto.FUNC_SYS_PARAM, proto.PARAM_COMMIT)
END_PARAM_READ = PARAM_COMMIT
# Parameters read from each X/Y motor at wake and logged: calibration,
# stall current / position error, loop gains, LESO observer, field-weakening
# base speed, continuous current limit, tracking-error trip, microsteps
PARAM_IDS = (0x09, 0x0a, 0x19, 0x0d, 0x0e, 0x46, 0x56, 0x57, 0x59, 0x66,
             0x67, 0x74, 0x76, 0x77, 0x78, 0x79, 0x7f, 0xb4, 0xbb, 0xbc,
             0xc8)
BUS_MOTORS = (('x', 0x81), ('y', 0x82))
EXTRUDER_ADDR = 0x81
STALL_MOTORS = ('x', 'y')
WAKE_ATTEMPTS = 3
CFS_BOX_STATE = (0x00, 0xa2)
CHECK_MODES = {'strict': 'strict', 'log': 'log', 'off': 'off'}
GUARD_MODES = {'off': 'off', 'warn': 'warn', 'abort': 'abort'}
# Motor requests that only read, so a second try is harmless: protection
# status, parameter read, stall mode read. (The 0e 02 handshake has its own
# retries in the wake.)
READ_REQUESTS = ((0x0c, 0x0b), (0x06, 0x02), (0x11, 0x04))
# A CFS command this recent means a load/unload is likely still running
CFS_QUIET_TIME = 5.
# Calibration parameters read before and after MOTOR_CALIBRATE: electrical
# offset, phase order, offset error
CALIBRATION_READ_IDS = (0x09, 0x0a, 0x19)
# step_controller_param_subdivision: steps per full step the motor expects
SUBDIVISION_ID = 0xc8
# MOTOR_CALIBRATE CONFIRM=1 must follow the first call within this time
CALIBRATION_CONFIRM_WINDOW = 300.
TEMP_HYSTERESIS = 5.

def is_read_request(addr, payload):
    if addr not in proto.MOTOR_ADDRS or len(payload) < 3:
        return False
    return (payload[1] == proto.FUNC_GET
            or (payload[1], payload[2]) in READ_REQUESTS)

class K2MotorBus:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.serialport = config.get('serial', '/dev/ttyS5')
        self.baud = config.getint('baud', 230400, minval=9600)
        self.ser = None
        self.reactor = self.printer.get_reactor()
        # A reactor mutex: a caller waiting for the bus pauses its greenlet
        # instead of blocking the whole klippy thread.
        self._xfer_lock = self.reactor.mutex()
        self._e_lock = self.reactor.mutex()
        self.init_motors = config.getboolean('init_motors', False)
        self.wake_delay = config.getfloat('wake_delay', 2.2, minval=0.)
        self.bus_motors = self._parse_motors(config)
        self.stall_motors = tuple((name, addr) for name, addr
                                  in self.bus_motors if name in STALL_MOTORS)
        self.extruder_addrs = tuple(
            int(a, 0) for a in config.getlist('extruder_addr',
                                              ('0x%02x' % EXTRUDER_ADDR,)))
        self.extruder_addr = self.extruder_addrs[0]
        self.motors = {}
        self.motors_ready = not self.init_motors
        # True from klippy:ready until the start-up wake has finished, so
        # MOTOR_WAIT_READY (G28) can wait for it instead of failing (#7)
        self.waking = False
        self.cfs_addr = config.getint('cfs_addr', 1, minval=1, maxval=127)
        uniid = config.get('cfs_uniid', '').replace(' ', '')
        self.cfs_uniid = bytes.fromhex(uniid) if uniid else None
        # Look for (and address) the CFS at ready. k2_cfs turns this off
        # when cfs_fitted is False.
        self.cfs_detect = config.getboolean('cfs_detect', True)
        self.cfs_detected = None
        self.cfs_found_uniid = None
        self.reply_check = config.getchoice('reply_check', CHECK_MODES,
                                            'strict')
        self.stall_mode_check = config.getchoice('stall_mode_check',
                                                 GUARD_MODES, 'warn')
        self.homing_fault_check = config.getchoice('homing_fault_check',
                                                   GUARD_MODES, 'off')
        self.temp_poll_interval = config.getfloat('temp_poll_interval', 0.,
                                                  minval=0.)
        if 0. < self.temp_poll_interval < 5.:
            raise config.error("temp_poll_interval must be 0 or at least 5")
        self.temp_warn = config.getfloat('temp_warn', 100., above=0.,
                                         maxval=proto.MCU_TEMP_MAX)
        # Raw bus frames in the console (they always go to klippy.log)
        self.console_frames = config.getboolean('console_frames', False)
        # Rejected replies by reason, plus retries and failed reads
        self.bus_errors = {'crc': 0, 'len': 0, 'addr': 0, 'func': 0,
                           'retries': 0, 'read_failures': 0}
        self._reject_logged = 0.
        self.temps = {}
        self._temp_hot = set()
        # MOTOR_LOG_START samples: next to the PA pressure logs by default
        # (pa_pressure_log's output_dir, else <config dir>/pa_logs)
        self.log_dir = config.get('log_dir', None)
        self.motor_log = None
        self.e_reported_addr = None
        self.calibration_warnings = []
        self.calibration_enabled = config.getboolean('calibration', False)
        self.calibration_timeout = config.getfloat(
            'calibration_timeout', 60., minval=10., maxval=180.)
        # True while a motor runs a calibration: hark_safety and the
        # temperature poll keep off the bus
        self.calibrating = False
        # (motor name, time) of the first MOTOR_CALIBRATE call
        self._cal_pending = None
        self.last_calibration = None
        self.last_faults = {}
        self.stall_armed = False
        self.stall_changed = 0.
        # Bumped by every MOTOR_STALL_MODE: a disarm queued from motor_off
        # must not undo a newer arm
        self._stall_gen = 0
        # One stall mode change at a time, so X and Y never end up in
        # different modes
        self._stall_lock = self.reactor.mutex()
        self._closed = False
        # {motor: [(param id, value)]} written at wake when they differ
        self.param_writes = self._parse_param_writes(config)
        # {motor: Klipper microsteps}: the motor's 0xc8 must match
        self.expected_subdivision = self._parse_subdivision(config)
        # {motor: {'0x56': {...}}} from the last wake, for get_status
        self.param_results = {}
        self.param_warnings = []
        # (name, pin, oid, wake level, chip); chip = per-MCU commands
        self.wake_pins = []
        chips = {}
        for item in config.getlist('wake_pins', ()):
            name, value = [part.strip() for part in item.split('=')]
            chip_name, pin = (name.split(':', 1) if ':' in name
                              else ('mcu', name))
            chip = chips.get(chip_name)
            if chip is None:
                chip = chips[chip_name] = {
                    'mcu': mcu.get_printer_mcu(self.printer, chip_name)}
                chip['mcu'].register_config_callback(
                    lambda chip=chip: self._build_pin_config(chip))
            oid = chip['mcu'].create_oid()
            chip.setdefault('oid', oid)
            # Same pin as a stepper: value 0 matches its idle level
            chip['mcu'].add_config_cmd(
                "config_digital_out oid=%d pin=%s value=0 default_value=0"
                " max_duration=0" % (oid, pin))
            self.wake_pins.append((name, pin, oid, int(value), chip))
        self.e_mcu = self.e_send = None
        e_mcu_name = config.get('extruder_motor_mcu', None)
        if e_mcu_name:
            self.e_mcu = mcu.get_printer_mcu(self.printer, e_mcu_name)
            self.e_oid = self.e_mcu.create_oid()
            self.e_mcu.add_config_cmd("config_transparent oid=%d"
                                      % (self.e_oid,))
            self.e_mcu.register_config_callback(self._build_config)
        if self.init_motors or self.cfs_detect or self.temp_poll_interval:
            self.printer.register_event_handler("klippy:ready",
                                                self._handle_ready)
        gcode = self.gcode = self.printer.lookup_object('gcode')
        gcode.register_command('MOTOR_STALL_MODE', self.cmd_MOTOR_STALL_MODE,
                               desc="Set X/Y closed-loop motor stall mode "
                                    "(1=homing/endstop, 2=print protection)")
        gcode.register_command('MOTOR_BUS_SEND', self.cmd_MOTOR_BUS_SEND,
                               desc="Send raw frame on the motor RS485 bus")
        gcode.register_command('MOTOR_INIT', self.cmd_MOTOR_INIT,
                               desc="Wake the closed-loop motors")
        gcode.register_command('MOTOR_WAIT_READY', self.cmd_MOTOR_WAIT_READY,
                               desc="Wait for the start-up motor wake, or "
                                    "fail if the motors are not ready")
        gcode.register_command('MOTOR_FAULTS', self.cmd_MOTOR_FAULTS,
                               desc="Read and decode X/Y/E motor protection")
        gcode.register_command('MOTOR_CLEAR_FAULTS',
                               self.cmd_MOTOR_CLEAR_FAULTS,
                               desc="Read, clear and re-read motor faults")
        gcode.register_command('MOTOR_TEMPS', self.cmd_MOTOR_TEMPS,
                               desc="Read the motor controller temperatures")
        gcode.register_command('MOTOR_E_ADDR', self.cmd_MOTOR_E_ADDR,
                               desc="Ask the extruder motor controller its "
                                    "bus address (diagnostic)")
        gcode.register_command('MOTOR_VALUES', self.cmd_MOTOR_VALUES,
                               desc="Read a motor's live position, speed, "
                                    "current and temperature")
        gcode.register_command('MOTOR_GET_PROBE', self.cmd_MOTOR_GET_PROBE,
                               desc="Try a range of 'get value' indices on "
                                    "one motor (diagnostic)")
        gcode.register_command('MOTOR_LOG_START', self.cmd_MOTOR_LOG_START,
                               desc="Sample a motor's live values to a CSV")
        gcode.register_command('MOTOR_LOG_STOP', self.cmd_MOTOR_LOG_STOP,
                               desc="Stop the motor log and write the CSV")
        gcode.register_command('MOTOR_CALIBRATE', self.cmd_MOTOR_CALIBRATE,
                               desc="Electrical-offset calibration of one "
                                    "X/Y closed-loop motor (two steps)")
        self.printer.register_event_handler("klippy:disconnect",
                                            self._close)
        self.printer.register_event_handler("stepper_enable:motor_off",
                                            self._handle_motor_off)

    # --- wire helpers ---
    @staticmethod
    def _parse_motors(config):
        items = config.getlist('bus_motors', None)
        if items is None:
            return BUS_MOTORS
        motors = []
        for item in items:
            name, addr = [part.strip() for part in item.split('=')]
            addr = int(addr, 0)
            if addr not in proto.MOTOR_ADDRS:
                raise config.error("bus_motors: %s address 0x%02x is outside"
                                   " 0x81-0x8f" % (name, addr))
            motors.append((name.lower(), addr))
        names = [name for name, addr in motors]
        if 'e' in names or len(set(names)) != len(names):
            raise config.error("bus_motors: names must be unique and not e")
        return tuple(motors)

    def _parse_param_writes(self, config):
        writes = {}
        for name, addr in self.bus_motors:
            option = 'write_params_' + name
            try:
                items = proto.parse_param_writes(config.get(option, ''))
            except ValueError as e:
                raise config.error("[k2_motor_bus] %s: %s" % (option, e))
            if items:
                writes[name] = items
        return writes

    def _parse_subdivision(self, config):
        expected = {}
        for name, addr in self.bus_motors:
            section = 'stepper_' + name
            if not config.has_section(section):
                continue
            micro = config.getsection(section).getint('microsteps', None,
                                                      note_valid=False)
            if micro is None:
                continue
            for pid, value in self.param_writes.get(name, ()):
                if pid == SUBDIVISION_ID and int(value) != micro:
                    raise config.error(
                        "[k2_motor_bus] write_params_%s 0x%02x=%d does not "
                        "match [%s] microsteps: %d" % (
                            name, pid, int(value), section, micro))
            expected[name] = micro
        return expected

    def _check_subdivision(self, name, values):
        """True when motor name's 0xc8 matches its stepper microsteps (or
        there is nothing to compare with)."""
        micro = self.expected_subdivision.get(name)
        if micro is None:
            return True
        got = values.get(SUBDIVISION_ID)
        if got is not None and int(got) == micro:
            return True
        msg = ("motor %s step subdivision (0xc8) reads %s but [stepper_%s] "
               "microsteps is %d: motor NOT ready (it would move %s the "
               "commanded distance)" % (
                   name.upper(), proto.format_param(SUBDIVISION_ID, got),
                   name, micro,
                   "the wrong" if got is None or not got
                   else "%gx" % (float(micro) / float(got))))
        self._param_warn(msg)
        return False

    @staticmethod
    def _crc8(data):
        return proto.crc8(data)

    def _build(self, addr, payload):
        return proto.build_frame(addr, payload)

    def _open(self):
        if self.ser is not None:
            return
        import serial
        try:
            self.ser = serial.Serial(self.serialport, self.baud, timeout=0.2,
                                     exclusive=True)
        except (OSError, ValueError) as exc:
            # A bus that cannot open is a command error, not a shutdown
            raise self.printer.command_error(
                "Motor bus: cannot open %s: %s" % (self.serialport, exc))
        logging.info("k2_motor_bus: opened %s @ %d", self.serialport,
                     self.baud)

    def _close(self):
        # A motor_off disarm still queued must not reopen the port after
        # this (a RESTART builds a new k2_motor_bus on the same reactor)
        self._closed = True
        if self.ser is not None:
            try:
                self.ser.close()
            except Exception:
                pass
            self.ser = None

    def _read_frame(self, timeout, read_len, match=None):
        # Poll between reactor pauses rather than block in a serial read: a
        # CFS stage can take 20+ s to answer, and klippy has to keep driving
        # its heaters meanwhile (a blocked reactor let the hotend drift and
        # tripped verify_heater mid tool change).
        # match = (addr, func) keeps reading past frames that fail the CRC
        # or are not the reply we asked for, and returns b'' at the deadline.
        deadline = self.reactor.monotonic() + timeout
        self.ser.timeout = 0
        buf = b''
        while True:
            buf += self.ser.read(256)
            if match is not None:
                frame, buf, rejects = proto.find_reply(
                    buf, match[0], match[1], max_len=read_len)
                self._note_rejects(rejects, match)
                if frame is not None:
                    return frame
            else:
                # Ignore any stale/noise bytes until the next frame preamble.
                start = buf.find(b'\xf7')
                buf = buf[start:] if start >= 0 else b''
                if len(buf) >= 3:
                    frame_len = buf[2]
                    if frame_len < 1 or frame_len + 3 > read_len:
                        return buf[:3]
                    if len(buf) >= frame_len + 3:
                        return buf[:frame_len + 3]
            now = self.reactor.monotonic()
            if now >= deadline:
                return b'' if match is not None else buf
            self.reactor.pause(min(deadline, now + 0.005))

    def _note_rejects(self, rejects, match):
        if not rejects:
            return
        for why in rejects:
            self.bus_errors[why] += 1
        # One log line per 10 s at most: a noisy bus must not flood the log
        now = self.reactor.monotonic()
        if now - self._reject_logged >= 10.:
            self._reject_logged = now
            logging.info("k2_motor_bus: skipped reply frames (%s) waiting "
                         "for addr %02x; totals %s", ",".join(rejects),
                         match[0], self.bus_errors)

    def xfer(self, addr, payload, read_len=64, timeout=0.2, check=None,
             retry=None):
        """Build and send a frame, then return one bounded response frame.

        With reply_check strict (or check=True) only a valid reply from addr
        is returned, else b''; motor reads are sent a second time when the
        first gets no valid reply. k2_cfs calls this too: CFS replies get the
        CRC and address checks but not the function check."""
        mode = self.reply_check
        if check is not None:
            mode = 'strict' if check else 'off'
        func = proto.request_func(addr, payload)
        match = (addr, func) if mode == 'strict' else None
        if retry is None:
            retry = mode == 'strict' and is_read_request(addr, payload)
        frame = self._build(addr, payload)
        with self._xfer_lock:
            self._open()
            for attempt in range(2 if retry else 1):
                if attempt:
                    self.bus_errors['retries'] += 1
                self.ser.reset_input_buffer()
                self.ser.write(frame)
                self.ser.flush()
                resp = self._read_frame(timeout, read_len, match)
                if resp or not retry:
                    break
            else:
                self.bus_errors['read_failures'] += 1
        if mode == 'log' and resp:
            why = proto.reply_problem(resp, addr, func) \
                if len(resp) >= 6 else 'len'
            if why is not None:
                self._note_rejects([why], (addr, func))
        return frame, resp

    # kept for any older references
    _xfer = xfer

    def _build_config(self):
        self.e_send = self.e_mcu.lookup_query_command(
            "transparent_send oid=%c write=%*s timeout_ms=%u",
            "transparent_response oid=%c read=%*s", oid=self.e_oid,
            cq=self.e_mcu.alloc_command_queue())

    def _build_pin_config(self, chip):
        chip['set'] = chip['mcu'].lookup_command(
            "update_digital_out oid=%c value=%c")
        chip['query'] = chip['mcu'].lookup_query_command(
            "query_gpio_status oid=%c gpio_pin=%c",
            "gpio_status oid=%c status=%c", oid=chip['oid'])

    def _read_wake_pins(self):
        return [chip['query'].send([chip['oid'], pin])['status']
                for name, pin, oid, value, chip in self.wake_pins]

    def _describe_pins(self, levels):
        return " ".join("%s=%d" % (pin[0], level)
                        for pin, level in zip(self.wake_pins, levels))

    def _hold_wake_pins(self):
        """Set the wake levels; return the levels to put back afterwards."""
        before = self._read_wake_pins()
        for name, pin, oid, value, chip in self.wake_pins:
            chip['set'].send([oid, value])
        logging.info("k2_motor_bus: wake pins before %s, held %s",
                     self._describe_pins(before),
                     self._describe_pins(self._read_wake_pins()))
        return before

    def _release_wake_pins(self, before):
        # Put back what the steppers left. A stepper flips its dir pin
        # relative to the current level, so forcing a level here would
        # reverse its later moves (after a print the extruder dir is often
        # left high).
        for (name, pin, oid, value, chip), level in zip(self.wake_pins,
                                                         before):
            chip['set'].send([oid, level])
        logging.info("k2_motor_bus: wake pins released %s",
                     self._describe_pins(self._read_wake_pins()))

    def e_xfer(self, addr, payload, timeout_ms=50):
        """Send a frame on the extruder motor bus behind the nozzle MCU.

        The bridge hands back whatever its receive buffer holds as soon as
        there is something in it, so a reply that lands after the bridge
        has answered sits there until the next request, which then gets
        the previous reply (11-03: every MOTOR_VALUES read on E was one
        request behind). Drain the buffer first, and when the read comes
        back without a whole frame, collect the rest with a second read."""
        frame = self._build(addr, payload)
        # One query at a time: the safety watch and the temperature poll
        # both talk to this bus from reactor timers
        with self._e_lock:
            self.e_send.send([self.e_oid, b'', 2])
            params = self.e_send.send([self.e_oid, frame, timeout_ms])
            data = bytes(params['read'])
            if proto.find_reply(data, addr, proto.request_func(
                    addr, payload))[0] is None:
                more = self.e_send.send([self.e_oid, b'', timeout_ms])
                data += bytes(more['read'])
        return frame, data

    # --- motor wake-up ---
    def _handle_ready(self):
        if self.init_motors:
            self.waking = True
        self.reactor.register_callback(lambda eventtime: self._start_up())

    def _start_up(self):
        if self.init_motors:
            try:
                self.wake_motors()
            finally:
                self.waking = False
        if self.cfs_detect:
            self.address_cfs()
        if self.temp_poll_interval:
            self.reactor.register_timer(
                self._poll_temps,
                self.reactor.monotonic() + self.temp_poll_interval)

    def _cfs_reply_mode(self, resp, cmd):
        """The mode in a CFS 00 a0/a1/a2 reply: 0 app, 1 loader, or None."""
        if self._cfs_reply_uniid(resp, cmd) is None:
            return None
        return bytes(resp[3:-1])[3]

    def _cfs_start_app(self):
        """A CFS powered up while the printer runs waits in its loader. The
        loader-to-app broadcast (00 0b 01 to 0xff, Jacob10383's start_app)
        starts its firmware; it answers about 2 s later."""
        self.xfer(0xff, (0x00, 0x0b, 0x01), timeout=0.05)
        self._pause(2.0)

    def _cfs_answer(self):
        """Ask the CFS at cfs_addr (00 a2), starting its firmware if it is
        still in the loader. Returns the reply or b''."""
        resp = self.xfer(self.cfs_addr, CFS_BOX_STATE)[1]
        if resp and self._cfs_reply_mode(resp, 0xa2) == 1:
            logging.info("k2_motor_bus: CFS in loader mode; starting it")
            self._cfs_start_app()
            resp = self.xfer(self.cfs_addr, CFS_BOX_STATE)[1]
            if resp and self._cfs_reply_mode(resp, 0xa2) == 1:
                logging.warning("k2_motor_bus: CFS stayed in loader mode")
                return b''
        return resp

    def _cfs_reply_uniid(self, resp, cmd):
        """The 12-byte unique id in a CFS 00 a0/a1/a2 reply
        (00 <cmd> <type 1> <mode> <uniid>), or None."""
        if not resp or len(resp) < 5 or not proto.check_crc(resp):
            return None
        p = bytes(resp[3:-1])
        if len(p) < 16 or p[1] != cmd or p[2] != 1 or not any(p[4:16]):
            return None
        return p[4:16]

    def address_cfs(self):
        """Find the CFS and give it its bus address if it lost it at
        power-off. Returns True when a CFS answers at cfs_addr.

        An addressed CFS answers 00 a2 at cfs_addr. One that lost its address
        is given it with 00 a0 <addr> <uniid> to 0xfe: first with cfs_uniid
        when set, then with the id it reports to the 00 a1 discover broadcast
        (stock auto_addr / Jacob10383's AutoAddressClient), so any CFS is
        found without a configured id. cfs_detected stays None (searching)
        until the answer is known."""
        try:
            resp = self._cfs_answer()
            if resp:
                self.cfs_detected = True
                self.cfs_found_uniid = self._cfs_reply_uniid(resp, 0xa2)
                return True
            for attempt in range(2):
                ids = [self.cfs_uniid] if self.cfs_uniid else []
                found = self._cfs_reply_uniid(self.xfer(
                    0xfe, (0x00, 0xa1, 0xfe, 0xfe), timeout=1.)[1], 0xa1)
                if found and found not in ids:
                    ids.append(found)
                for uniid in ids:
                    self.xfer(0xfe, (0x00, 0xa0, self.cfs_addr) +
                              tuple(uniid))
                    self._pause(0.5)
                    resp = self._cfs_answer()
                    if resp:
                        self.cfs_detected = True
                        self.cfs_found_uniid = (
                            self._cfs_reply_uniid(resp, 0xa2) or uniid)
                        logging.info("k2_motor_bus: CFS %s given address %d",
                                     uniid.hex(), self.cfs_addr)
                        return True
                self._pause(0.5)
        except Exception:
            logging.exception("k2_motor_bus: CFS addressing failed")
        logging.warning("k2_motor_bus: no CFS answers at address %d",
                        self.cfs_addr)
        self.cfs_detected = False
        return False

    def _pause(self, delay):
        self.reactor.pause(self.reactor.monotonic() + delay)

    def _start_motor(self, name, addr, send, steps):
        for attempt in range(3):
            resp = send(addr, HANDSHAKE)
            if len(resp) >= 6 and resp[4] == 0x0e and resp[5] == addr:
                break
            self._pause(0.5)
        else:
            logging.warning("k2_motor_bus: motor %s (%02x) did not answer "
                            "the handshake", name, addr)
            return False
        for payload in steps:
            send(addr, payload)
        return True

    @staticmethod
    def _param_value(pid, resp):
        """The value in a reply to 00 06 02 / 00 06 01, or None. xfer has
        already checked the frame (reply_check strict)."""
        if not resp or len(resp) < 7:
            return None
        return proto.decode_param(pid, bytes(resp[5:-1]))

    def _read_params(self, name, addr, extra=()):
        """Read PARAM_IDS (and extra) from one motor and log them. Returns
        {param id: value or None}. Sends no commit."""
        values = {}
        near_zero = {}
        for pid in PARAM_IDS + tuple(p for p in extra if p not in PARAM_IDS):
            resp = self.xfer(addr, proto.param_read_request(pid))[1]
            value = K2MotorBus._param_value(pid, resp)
            values[pid] = value
            if pid in proto.CALIBRATION_PARAM_IDS:
                near_zero[pid] = proto.is_near_zero_calibration(value)
        # Electrical offset (09) and its error (19): near zero means the
        # motor was never calibrated (check from Jacob10383's firmware). The
        # K2 Plus motors read 19 = 0.15 on all four axes with 09 normal
        # (137-346) and home and probe to 0.0025 mm (11-01), so 19 alone is
        # not evidence: warn when the offset itself is near zero.
        if near_zero.get(0x09):
            self.calibration_warnings.append(
                "motor %s (%02x) calibration offset (param 09) is near zero: "
                "it may not be calibrated" % (name.upper(), addr))
        elif near_zero.get(0x19):
            logging.info("k2_motor_bus: motor %s param 19 at or below %.2f "
                         "with param 09 normal (K2 Plus motors read 0.15)",
                         name, proto.CALIBRATION_NEAR_ZERO)
        logging.info("k2_motor_bus: motor %s params %s", name, " ".join(
            "%02x=%s" % (pid, proto.format_param(pid, value))
            for pid, value in values.items()))
        return values

    def _param_warn(self, msg):
        logging.warning("k2_motor_bus: %s", msg)
        self.param_warnings.append(msg)

    def _write_params(self, name, addr, values):
        """Set write_params_<name> on one motor: write each parameter that
        reads differently, then read it back. Returns the number of writes
        sent. Never fails the wake: a mismatch is a warning."""
        results = self.param_results[name] = {}
        wanted_list = self.param_writes.get(name, ())
        if not wanted_list:
            return 0
        if self.stall_armed:
            self._param_warn("motor %s parameters not written: stall homing "
                             "is armed" % (name.upper(),))
            return 0
        sent = 0
        for pid, wanted in wanted_list:
            tag = "motor %s param 0x%02x" % (name.upper(), pid)
            current = values.get(pid)
            want_text = proto.format_param(pid, wanted)
            entry = results['0x%02x' % pid] = {
                'before': current, 'wanted': wanted, 'after': current}
            if current is None:
                entry['result'] = 'read failed'
                self._param_warn("%s: not written (wanted %s), the read got "
                                 "no valid reply" % (tag, want_text))
                continue
            if proto.param_matches(pid, current, wanted):
                entry['result'] = 'same'
                continue
            resp = self.xfer(addr, proto.param_write_request(pid, wanted))[1]
            sent += 1
            echo = K2MotorBus._param_value(pid, resp)
            back = K2MotorBus._param_value(pid, self.xfer(
                addr, proto.param_read_request(pid))[1])
            entry['after'] = values[pid] = back
            if proto.param_matches(pid, back, wanted):
                entry['result'] = 'verified'
                logging.info("k2_motor_bus: %s: %s -> %s (verified)", tag,
                             proto.format_param(pid, current), want_text)
            else:
                entry['result'] = 'mismatch'
                self._param_warn(
                    "%s: %s -> %s NOT verified: reads back %s (write echo "
                    "%s)" % (tag, proto.format_param(pid, current),
                             want_text, proto.format_param(pid, back),
                             proto.format_param(pid, echo)))
        return sent

    def _configure_motor(self, name, addr):
        """Wake step for one X/Y motor: read the parameters, write the
        configured ones that differ, then commit (00 06 03), as stock
        motor_init does."""
        extra = tuple(pid for pid, value in self.param_writes.get(name, ()))
        values = self._read_params(name, addr, extra)
        sent = self._write_params(name, addr, values)
        done = self.xfer(addr, PARAM_COMMIT)[1]
        committed = (len(done) >= 7 and done[4] == proto.FUNC_SYS_PARAM
                     and bytes(done[5:-1]) == bytes([proto.PARAM_COMMIT_OK]))
        logging.info("k2_motor_bus: motor %s %d param writes, commit %s",
                     name, sent, done.hex(' ') if done else '(none)')
        if sent and not committed:
            self._param_warn("motor %s parameter commit (00 06 03) not "
                             "acknowledged: %s" % (
                                 name.upper(),
                                 done.hex(' ') if done else 'no reply'))
        if sent:
            results = self.param_results.get(name, {})
            ok = sum(1 for r in results.values() if r['result'] == 'verified')
            self.gcode.respond_info(
                "Motor %s: %d of %d parameters set to config values "
                "(%d already matched)" % (
                    name.upper(), ok, len(results),
                    sum(1 for r in results.values()
                        if r['result'] == 'same')))
        return values

    def wake_motors(self):
        """Replay stock motor_control's start-up handshake. After a power
        cycle one driver can miss the first pass, so repeat it a few times."""
        for attempt in range(1, WAKE_ATTEMPTS + 1):
            if self._wake_once():
                break
            logging.warning("k2_motor_bus: wake pass %d of %d incomplete: %s",
                            attempt, WAKE_ATTEMPTS, self.motors)
        self.motors_ready = bool(self.motors) and all(self.motors.values())
        logging.info("k2_motor_bus: motors %s, ready=%s", self.motors,
                     self.motors_ready)
        for msg in self.calibration_warnings:
            logging.warning("k2_motor_bus: %s", msg)
            self.gcode.respond_raw("!! Motor check: %s" % (msg,))
        for msg in self.param_warnings:
            self.gcode.respond_raw("!! Motor parameters: %s" % (msg,))
        return self.motors_ready

    def _wake_once(self):
        before = None
        self.motors = {}
        self.calibration_warnings = []
        self.param_warnings = []
        self.param_results = {}
        try:
            bus = lambda addr, payload: self.xfer(addr, payload)[1]
            if self.wake_pins:
                before = self._hold_wake_pins()
                self._pause(0.7)
            self.xfer(0xff, WAKE, timeout=0.05)
            if self.e_send is not None:
                self.e_xfer(0xff, WAKE, timeout_ms=20)
            self._pause(self.wake_delay)
            for name, addr in self.bus_motors:
                self.motors[name] = self._start_motor(
                    name, addr, bus, (STATUS, CLEAR_ERRORS, CLEAR_ERRORS))
            if before is not None:
                self._release_wake_pins(before)
                before = None
            for name, addr in self.bus_motors:
                if self.motors[name]:
                    values = self._configure_motor(name, addr)
                    if not self._check_subdivision(name, values):
                        self.motors[name] = False
            if self.e_send is not None:
                ebus = lambda addr, payload: self.e_xfer(addr, payload)[1]
                for addr in self.extruder_addrs:
                    self.motors['e'] = self._start_motor(
                        'e', addr, ebus, ((0x00, 0x11, 0x02), STATUS,
                                          CLEAR_ERRORS, CLEAR_ERRORS))
                    if self.motors['e']:
                        self.extruder_addr = addr
                        break
                if self.motors['e']:
                    self._log_extruder_addr()
        except Exception:
            logging.exception("k2_motor_bus: motor wake-up failed")
        if before is not None:
            self._release_wake_pins(before)
        return bool(self.motors) and all(self.motors.values())

    # --- protection, stall mode, temperature, address ---
    def motor_addr(self, name):
        return (self.extruder_addr if name == 'e'
                else dict(self.bus_motors)[name])

    def motor_names(self):
        names = [name for name, addr in self.bus_motors]
        if self.e_send is not None:
            names.append('e')
        return names

    def motor_request(self, name, payload, addr=None, timeout=0.2):
        """Send a request to motor x, y or e (via the nozzle MCU). Returns
        (parsed reply or None, raw reply bytes). Only a whole, valid reply
        from addr that echoes our function byte is parsed."""
        if addr is None:
            addr = self.motor_addr(name)
        func = proto.request_func(addr, payload)
        if name == 'e':
            if self.e_send is None:
                return None, b''
            # The nozzle MCU hands back whatever it read; find the reply
            for attempt in range(2 if is_read_request(addr, payload) else 1):
                raw = self.e_xfer(addr, payload)[1]
                resp = proto.find_reply(raw, addr, func)[0]
                if resp is not None:
                    break
        else:
            raw = resp = self.xfer(addr, payload, timeout=timeout)[1]
        try:
            frame = proto.parse_frame(resp)
        except ValueError:
            return None, raw
        if proto.reply_problem(resp, addr, func) is not None:
            return None, raw
        return frame, raw

    def query_protection(self, name, addr=None):
        """Decoded protection status (00 0c 0b) of one motor, or None when
        it gives no valid reply."""
        frame, raw = self.motor_request(name, STATUS, addr)
        if frame is None:
            return None
        detail = proto.decode_protection(frame)
        detail['raw'] = raw.hex(' ')
        self.last_faults[name] = detail
        return detail

    def clear_faults(self, name, addr=None):
        # No reply; stock sends it twice
        if addr is None:
            addr = self.motor_addr(name)
        for i in range(2):
            if name == 'e':
                if self.e_send is not None:
                    self.e_xfer(addr, CLEAR_ERRORS)
            else:
                self.xfer(addr, CLEAR_ERRORS, timeout=.05)

    def recover_faults(self, names=None, always_clear=False, addrs=None):
        """Read, clear what is latched, read again (after Jacob10383's
        recover_faults_for_homing_start). always_clear clears every motor
        even when it reads clean or does not answer. Returns (before, after,
        errors still latched after the clear)."""
        names = tuple(names or self.motor_names())
        addrs = addrs or {}
        before = dict((n, self.query_protection(n, addrs.get(n)))
                      for n in names)
        after = dict(before)
        for n in names:
            d = before[n]
            if always_clear or (d is not None
                                and (d['active'] or d['status'])):
                self.clear_faults(n, addrs.get(n))
                after[n] = self.query_protection(n, addrs.get(n))
        persistent = dict((n, d) for n, d in after.items()
                          if d is not None and d['has_error'])
        return before, after, persistent

    @staticmethod
    def describe_faults(details):
        return ", ".join("%s: %s" % (n.upper(), "no reply" if d is None
                                     else proto.describe_protection(d))
                         for n, d in sorted(details.items()))

    def _stall_ack(self, resp, addr):
        try:
            frame = proto.parse_frame(resp)
        except ValueError:
            return None
        if (proto.reply_problem(resp, addr, proto.FUNC_STALL_MODE)
                or not frame['payload']):
            return None
        return frame['payload'][0]

    def set_stall_mode(self, mode):
        """Send the stall mode to X and Y. The motor echoes the mode it
        took (Jacob10383's set_stall_mode validator); a missing echo gets
        one more try. Returns [(name, addr, confirmed, frame, resp)]."""
        results = []
        attempts = 1 if self.stall_mode_check == 'off' else 2
        for name, addr in self.stall_motors:
            for attempt in range(attempts):
                frame, resp = self.xfer(addr, [0x00, proto.FUNC_STALL_MODE,
                                               mode])
                ok = self._stall_ack(resp, addr) == mode
                if ok:
                    break
            results.append((name, addr, ok, frame, resp))
        return results

    def read_value(self, name, index):
        """One 'get value' (00 08 <index>) float from motor x, y or e, or
        None without a valid 4-byte reply."""
        frame, raw = self.motor_request(
            name, (0x00, proto.FUNC_GET, index), timeout=0.1)
        if frame is None or len(frame['payload']) != 4:
            return None
        return proto.decode_float(frame['payload'])

    def read_temp(self, name):
        temp = self.read_value(name, proto.GET_MCU_TEMP)
        return None if temp is None else round(temp, 1)

    def _motor_name(self, gcmd):
        name = gcmd.get('MOTOR', 'e').lower()
        if name not in self.motor_names():
            raise gcmd.error("MOTOR must be one of %s"
                             % (", ".join(self.motor_names()),))
        return name

    def _indices(self, gcmd, default):
        try:
            return [int(i, 0) for i in gcmd.get('INDEX', default).split(',')]
        except ValueError:
            raise gcmd.error("INDEX must be numbers separated by commas,"
                             " e.g. INDEX=5,6,0x11")

    def cmd_MOTOR_VALUES(self, gcmd):
        name = self._motor_name(gcmd)
        indices = self._indices(gcmd, '5,6,7,8,0x11')
        parts = []
        for index in indices:
            value = self.read_value(name, index)
            parts.append("%s(%02x)=%s" % (
                proto.GET_LABELS.get(index, 'value'), index,
                '?' if value is None else "%.4f" % value))
        gcmd.respond_info("Motor %s: %s" % (name.upper(), " ".join(parts)))

    def cmd_MOTOR_GET_PROBE(self, gcmd):
        """Raw replies to 00 08 <n> for a range of n, to find what else the
        controller exposes. Reads only; the reply's payload is shown as hex
        and, when it is 4 bytes, as a float."""
        name = self._motor_name(gcmd)
        first = gcmd.get_int('FIRST', 0, minval=0, maxval=255)
        last = gcmd.get_int('LAST', 0x1f, minval=first, maxval=255)
        lines = []
        for index in range(first, last + 1):
            frame, raw = self.motor_request(
                name, (0x00, proto.FUNC_GET, index), timeout=0.1)
            if frame is None:
                lines.append("%02x: %s" % (index, raw.hex(' ') or 'no reply'))
                continue
            payload = bytes(frame['payload'])
            text = payload.hex(' ') or '(empty)'
            if len(payload) == 4:
                text += " = %g" % (proto.decode_float(payload),)
            lines.append("%02x: status %02x %s" % (index, frame['status'],
                                                  text))
        gcmd.respond_info("Motor %s get-value probe:\n%s"
                          % (name.upper(), "\n".join(lines)))

    # --- motor value log ---
    def cmd_MOTOR_LOG_START(self, gcmd):
        if self.motor_log is not None:
            raise gcmd.error("Motor log is already running")
        name = self._motor_name(gcmd)
        interval = gcmd.get_float('INTERVAL', 0.1, minval=0.02, maxval=5.)
        indices = self._indices(gcmd, '5,6,8')
        self.motor_log = {'motor': name, 'interval': interval,
                          'indices': indices, 'rows': [], 'misses': 0,
                          'timer': None}
        self.motor_log['timer'] = self.reactor.register_timer(
            self._motor_log_poll, self.reactor.NOW)
        gcmd.respond_info("Motor %s log started: %s every %.0f ms"
                          % (name.upper(),
                             ",".join(proto.GET_LABELS.get(i, '%02x' % i)
                                      for i in indices),
                             interval * 1000.))

    def _motor_log_poll(self, eventtime):
        log = self.motor_log
        if log is None:
            return self.reactor.NEVER
        try:
            toolhead = self.printer.lookup_object('toolhead')
            mcu = self.printer.lookup_object('mcu')
            print_time = mcu.estimated_print_time(eventtime)
            extruder = toolhead.get_extruder()
            cmd_e = (extruder.find_past_position(print_time)
                     if hasattr(extruder, 'find_past_position') else 0.)
            values = [self.read_value(log['motor'], i)
                      for i in log['indices']]
            if any(v is None for v in values):
                log['misses'] += 1
            log['rows'].append((print_time, eventtime, cmd_e, values))
        except Exception:
            logging.exception("k2_motor_bus: motor log sample failed")
        return self.reactor.monotonic() + log['interval']

    def cmd_MOTOR_LOG_STOP(self, gcmd):
        log = self.motor_log
        if log is None:
            raise gcmd.error("Motor log is not running")
        self.reactor.unregister_timer(log['timer'])
        self.motor_log = None
        try:
            base = self._write_motor_log(gcmd.get('NAME', 'motor_log'), log)
        except OSError as e:
            # A gcode error, not an internal one: that would shut Klipper
            # down over a log file
            raise gcmd.error("Motor log not written: %s" % (e,))
        gcmd.respond_info("Motor %s log: %d samples (%d with a missed "
                          "read) -> %s" % (log['motor'].upper(),
                                           len(log['rows']), log['misses'],
                                           base))

    def _log_dir(self):
        if self.log_dir:
            return self.log_dir
        pa_log = self.printer.lookup_object('pa_pressure_log', None)
        if pa_log is not None and getattr(pa_log, 'out_dir', None):
            return pa_log.out_dir
        config_file = self.printer.get_start_args().get('config_file', '')
        return os.path.join(os.path.dirname(config_file), 'pa_logs')

    def _write_motor_log(self, name, log):
        log_dir = self._log_dir()
        os.makedirs(log_dir, exist_ok=True)
        base = os.path.join(log_dir, name + '_motor.csv')
        labels = [proto.GET_LABELS.get(i, 'get%02x' % i)
                  for i in log['indices']]
        with open(base, 'w') as f:
            f.write("print_time,monotonic,cmd_e," + ",".join(labels) + "\n")
            for print_time, mono, cmd_e, values in log['rows']:
                f.write("%.6f,%.6f,%.4f,%s\n" % (
                    print_time, mono, cmd_e,
                    ",".join('' if v is None else "%.6f" % v
                             for v in values)))
        return base

    def read_temps(self):
        for name in self.motor_names():
            temp = self.read_temp(name)
            if temp is None:
                continue
            self.temps[name] = temp
            if temp > self.temp_warn and name not in self._temp_hot:
                self._temp_hot.add(name)
                msg = ("Motor %s controller MCU at %.0f C (warning above "
                       "%.0f C, firmware limit %.0f C)"
                       % (name.upper(), temp, self.temp_warn,
                          proto.MCU_TEMP_MAX))
                logging.warning("k2_motor_bus: %s", msg)
                self.gcode.respond_raw("!! %s" % (msg,))
            elif temp < self.temp_warn - TEMP_HYSTERESIS:
                self._temp_hot.discard(name)
        return dict(self.temps)

    def _bus_quiet(self, eventtime):
        if self._xfer_lock.test() or self._e_lock.test():
            return False
        cfs = self.printer.lookup_object('k2_cfs', None)
        last = getattr(cfs, 'last_actuation_time', 0.)
        return not (last and eventtime - last < CFS_QUIET_TIME)

    def _poll_temps(self, eventtime):
        if not self.motors_ready:
            return eventtime + self.temp_poll_interval
        if not self._bus_quiet(eventtime):
            return eventtime + 1.
        try:
            self.read_temps()
        except Exception:
            logging.exception("k2_motor_bus: temperature poll failed")
        return self.reactor.monotonic() + self.temp_poll_interval

    def read_extruder_addr(self):
        """Ask the extruder controller its address with a broadcast 00 0e 02
        (it is the only device on its bus). 0x80 means it has none latched;
        None means no reply. Diagnostic only: we keep using extruder_addr."""
        frame, raw = self.motor_request('e', HANDSHAKE, addr=0xff)
        addr = None
        if (frame is not None and frame['func'] == proto.FUNC_READ_ADDR
                and len(frame['payload']) == 1):
            addr = frame['payload'][0]
        self.e_reported_addr = addr
        return addr

    def _log_extruder_addr(self):
        addr = self.read_extruder_addr()
        if addr == self.extruder_addr:
            logging.info("k2_motor_bus: extruder controller reports address "
                         "%02x", addr)
        else:
            logging.warning("k2_motor_bus: extruder controller reports "
                            "address %s, expected %02x",
                            "(no reply)" if addr is None else "%02x" % addr,
                            self.extruder_addr)

    def get_status(self, eventtime):
        faults = dict((n, {'status': d['status'],
                           'error_code': d['error_code'],
                           'warning_code': d['warning_code'],
                           'errors': list(d['errors']),
                           'warnings': list(d['warnings'])})
                      for n, d in self.last_faults.items())
        return {'motors_ready': self.motors_ready,
                'motors': dict(self.motors),
                'faults': faults,
                'temps': dict(self.temps),
                'e_reported_addr': self.e_reported_addr,
                'calibration_warnings': list(self.calibration_warnings),
                'param_writes': dict((n, dict(r))
                                     for n, r in self.param_results.items()),
                'param_warnings': list(self.param_warnings),
                'stall_armed': self.stall_armed,
                'calibrating': self.calibrating,
                'last_calibration': (
                    None if self.last_calibration is None
                    else {'motor': self.last_calibration['motor'],
                          'ok': self.last_calibration['ok']}),
                'bus_errors': dict(self.bus_errors)}

    # --- gcode ---
    def cmd_MOTOR_STALL_MODE(self, gcmd):
        mode = gcmd.get_int('DATA', 1, minval=0, maxval=255)
        # hark_safety leaves the bus alone while stall homing is armed
        self.stall_armed = mode == 1
        self.stall_changed = self.reactor.monotonic()
        self._stall_gen += 1
        with self._stall_lock:
            self._stall_mode_locked(gcmd, mode)

    def _stall_mode_locked(self, gcmd, mode):
        if mode == 1 and self.homing_fault_check != 'off':
            # Their homing start: a fault latched from before must not be
            # mistaken for the stall that ends the homing move
            before, after, persistent = self.recover_faults(('x', 'y'))
            if persistent:
                msg = ("motor error still latched after a clear: %s"
                       % (self.describe_faults(persistent),))
                logging.warning("k2_motor_bus: %s", msg)
                if self.homing_fault_check == 'abort':
                    raise gcmd.error("MOTOR_STALL_MODE: %s. Homing stopped; "
                                     "check the axis, then power cycle"
                                     % (msg,))
                gcmd.respond_raw("!! MOTOR_STALL_MODE: %s" % (msg,))
        frames = []
        missing = []
        confirmed = []
        for name, addr, ok, frame, resp in self.set_stall_mode(mode):
            frames.append("addr %02x: sent %s resp %s%s"
                          % (addr, frame.hex(' '),
                             resp.hex(' ') if resp else '(none)',
                             " (confirmed)" if ok else ""))
            (confirmed if ok else missing).append(
                name.upper() if ok else "%s (%02x)" % (name.upper(), addr))
        logging.info("k2_motor_bus: MOTOR_STALL_MODE DATA=%d\n%s", mode,
                     "\n".join(frames))
        meaning = {1: "homing (a stall ends the move)",
                   2: "print protection (a stall or tracking error stops "
                      "the print)"}.get(mode, "mode %d" % mode)
        gcmd.respond_info("Motors %s: stall mode %d, %s%s" % (
            ", ".join(confirmed) or "none", mode, meaning,
            ("\n" + "\n".join(frames)) if self.console_frames else ""))
        if missing and self.stall_mode_check != 'off':
            msg = ("stall mode %d not confirmed by motor %s"
                   % (mode, ", ".join(missing)))
            logging.warning("k2_motor_bus: %s", msg)
            if self.stall_mode_check == 'abort':
                raise gcmd.error("MOTOR_STALL_MODE: %s. Homing stopped"
                                 % (msg,))
            gcmd.respond_raw("!! MOTOR_STALL_MODE: %s" % (msg,))

    def _handle_motor_off(self):
        # stepper_enable:motor_off: a failed G28 (homing.py), M18/M84, a
        # restart. Only acts when our MOTOR_STALL_MODE DATA=1 is still in
        # force, so printers that never arm stall homing are untouched. The
        # bus work runs from a reactor callback, not inside the event.
        if not self.stall_armed or self._closed:
            return
        gen = self._stall_gen
        logging.info("k2_motor_bus: motors off with stall homing armed; "
                     "returning X/Y to stall mode 2 and clearing faults")
        self.reactor.register_callback(
            lambda eventtime: self._disarm_after_motor_off(gen))

    def _disarm_after_motor_off(self, gen):
        """Stall mode 2 and a fault clear on X/Y after motors-off with stall
        homing armed (what stock's MOTOR_CHECK_PROTECTION_AFTER_HOME does
        on a failed home). Skipped when a newer MOTOR_STALL_MODE came in
        meanwhile."""
        if self._closed or gen != self._stall_gen or not self.stall_armed:
            return
        names = tuple(name for name, addr in self.stall_motors)
        try:
            with self._stall_lock:
                if gen != self._stall_gen:
                    return
                results = self.set_stall_mode(2)
                before, after, persistent = self.recover_faults(
                    names, always_clear=True)
                if gen == self._stall_gen:
                    self.stall_armed = False
                    self.stall_changed = self.reactor.monotonic()
            unconfirmed = [n.upper() for n, a, ok, f, r in results if not ok]
            logging.info("k2_motor_bus: after motors off: stall mode 2 %s; "
                         "faults before %s, after %s",
                         ("not confirmed by %s" % (", ".join(unconfirmed),))
                         if unconfirmed else "confirmed",
                         self.describe_faults(before),
                         self.describe_faults(after))
            if persistent:
                msg = ("motor error still latched after a clear: %s. Power "
                       "cycle the printer if homing keeps failing"
                       % (self.describe_faults(persistent),))
                logging.warning("k2_motor_bus: %s", msg)
                self.gcode.respond_raw("!! Motors off: %s" % (msg,))
        except Exception:
            logging.exception("k2_motor_bus: disarm after motors off failed")

    def cmd_MOTOR_FAULTS(self, gcmd):
        lines = []
        for name in self.motor_names():
            d = self.query_protection(name)
            if d is None:
                lines.append("%s: no valid reply" % (name.upper(),))
                continue
            codes = ""
            if d['status'] or d['error_code'] or d['warning_code'] \
                    or self.console_frames:
                codes = " (status %02x, error %08x, warning %08x)" % (
                    d['status'], d['error_code'], d['warning_code'])
            lines.append("%s: %s%s" % (name.upper(),
                                       proto.describe_protection(d), codes))
        gcmd.respond_info("Motor protection\n%s" % ("\n".join(lines),))

    def cmd_MOTOR_CLEAR_FAULTS(self, gcmd):
        block = gcmd.get_int('BLOCK', 0, minval=0, maxval=1)
        before, after, persistent = self.recover_faults()
        gcmd.respond_info("Motor faults before: %s\nafter: %s"
                          % (self.describe_faults(before),
                             self.describe_faults(after)))
        if persistent:
            msg = ("motor error still latched after a clear: %s"
                   % (self.describe_faults(persistent),))
            if block:
                raise gcmd.error("MOTOR_CLEAR_FAULTS: %s" % (msg,))
            gcmd.respond_raw("!! MOTOR_CLEAR_FAULTS: %s" % (msg,))

    def cmd_MOTOR_TEMPS(self, gcmd):
        temps = self.read_temps()
        gcmd.respond_info("Motor controller MCU temperatures: %s (warning "
                          "above %.0f C, firmware limit %.0f C)"
                          % (", ".join("%s %.1f C" % (n.upper(), t)
                                       for n, t in sorted(temps.items()))
                             or "no reply", self.temp_warn,
                             proto.MCU_TEMP_MAX))

    def cmd_MOTOR_E_ADDR(self, gcmd):
        if self.e_send is None:
            raise gcmd.error("No extruder_motor_mcu configured")
        addr = self.read_extruder_addr()
        if addr is None:
            msg = "no reply"
        elif addr == 0x80:
            msg = ("0x80: no address latched. Run MOTOR_INIT (it wakes the "
                   "controller with its dir and step lines low)")
        elif addr != self.extruder_addr:
            msg = ("0x%02x, but we talk to 0x%02x. The controller latches "
                   "0x81 + DIR + 2 * STEP at wake, so its lines were not "
                   "both low; run MOTOR_INIT" % (addr, self.extruder_addr))
        else:
            msg = "0x%02x (as expected)" % (addr,)
        gcmd.respond_info("Extruder motor controller address: %s" % (msg,))

    # --- calibration ---
    def read_calibration_params(self, addr):
        """{param id: float or None} for CALIBRATION_READ_IDS, then the end
        of the parameter read (as the wake does)."""
        values = {}
        for pid in CALIBRATION_READ_IDS:
            resp = self.xfer(addr, (0x00, proto.FUNC_SYS_PARAM, 0x02, pid))[1]
            values[pid] = (struct.unpack('<f', resp[5:9])[0]
                           if len(resp) >= 10 else None)
        self.xfer(addr, END_PARAM_READ)
        return values

    def _calibration_block(self):
        """Why a calibration can't run now, or None."""
        stats = self.printer.lookup_object('print_stats', None)
        if stats is not None:
            state = stats.get_status(self.reactor.monotonic()).get('state')
            if state in ('printing', 'paused'):
                return "a print is %s" % (state,)
        if self.stall_armed:
            return "stall homing is armed (homing in progress?)"
        if self.calibrating:
            return "a calibration is already running"
        if not self.motors_ready:
            return "the motors are not awake (run MOTOR_INIT)"
        return None

    def _motors_off(self):
        stepper_enable = self.printer.lookup_object('stepper_enable', None)
        if stepper_enable is not None:
            stepper_enable.motor_off()

    def _refresh_calibration_warning(self, name, addr, offset):
        tag = "motor %s (%02x)" % (name.upper(), addr)
        self.calibration_warnings = [w for w in self.calibration_warnings
                                     if not w.startswith(tag)]
        if proto.is_near_zero_calibration(offset):
            self.calibration_warnings.append(
                "%s calibration offset (param 09) is near zero: it may not "
                "be calibrated" % (tag,))

    def calibrate_elec_offset(self, name):
        """Run 00 04 00 on one X/Y motor with the motors off and nothing
        else on the bus. Returns a dict with before/after params, the
        decoded reply (None without a valid one) and the raw frames."""
        addr = self.motor_addr(name)
        toolhead = self.printer.lookup_object('toolhead', None)
        if toolhead is not None:
            toolhead.wait_moves()
        self._motors_off()
        before = self.read_calibration_params(addr)
        faults_before = self.query_protection(name)
        self.calibrating = True
        self.stall_changed = self.reactor.monotonic()
        try:
            frame, resp = self.xfer(addr, proto.elec_offset_request(),
                                    timeout=self.calibration_timeout,
                                    check=True, retry=False)
        finally:
            self.calibrating = False
            self.stall_changed = self.reactor.monotonic()
        logging.info("k2_motor_bus: MOTOR_CALIBRATE %s sent %s resp %s",
                     name, frame.hex(' '), resp.hex(' ') if resp else '(none)')
        reply = None
        try:
            reply = proto.decode_elec_offset_reply(proto.parse_frame(resp))
        except ValueError:
            pass
        after = self.read_calibration_params(addr)
        faults_after = self.query_protection(name)
        self._refresh_calibration_warning(name, addr, after.get(0x09))
        result = {'motor': name, 'addr': addr, 'before': before,
                  'after': after, 'reply': reply,
                  'ok': bool(reply and reply['ok']),
                  'faults_before': faults_before,
                  'faults_after': faults_after,
                  'sent': frame.hex(' '),
                  'resp': resp.hex(' ') if resp else ''}
        self.last_calibration = result
        return result

    @staticmethod
    def _fmt(value, spec="%.4f"):
        return '?' if value is None else spec % (value,)

    def cmd_MOTOR_CALIBRATE(self, gcmd):
        if not self.calibration_enabled:
            raise gcmd.error(
                "MOTOR_CALIBRATE is off: add 'calibration: True' to "
                "[k2_motor_bus] (printer-overrides.cfg) and restart")
        names = [n for n, a in self.bus_motors if n in STALL_MOTORS]
        name = gcmd.get('MOTOR', '').lower()
        if name not in names:
            raise gcmd.error("MOTOR must be one of %s" % (", ".join(names),))
        why = self._calibration_block()
        if why is not None:
            raise gcmd.error("MOTOR_CALIBRATE: not now, %s" % (why,))
        now = self.reactor.monotonic()
        pending = self._cal_pending
        confirmed = (gcmd.get_int('CONFIRM', 0, minval=0, maxval=1)
                     and pending is not None and pending[0] == name
                     and now - pending[1] <= CALIBRATION_CONFIRM_WINDOW)
        if not confirmed:
            self._motors_off()
            self._cal_pending = (name, now)
            gcmd.respond_info(
                "MOTOR_CALIBRATE %s: motors are now off. The motor will turn "
                "its own shaft for up to %d s, so the axis must be free: "
                "printhead near the middle, bed near the middle of Y on a "
                "bed-slinger (Hi) or lowered on a K2, nothing against the "
                "belts. Don't power off while it runs. When ready, run "
                "MOTOR_CALIBRATE MOTOR=%s CONFIRM=1 within %d minutes. "
                "Home again afterwards."
                % (name.upper(), self.calibration_timeout, name.upper(),
                   CALIBRATION_CONFIRM_WINDOW // 60))
            return
        self._cal_pending = None
        gcmd.respond_info("MOTOR_CALIBRATE %s: calibrating, wait for the "
                          "answer..." % (name.upper(),))
        r = self.calibrate_elec_offset(name)
        b, a, reply = r['before'], r['after'], r['reply']
        lines = ["MOTOR_CALIBRATE %s (%02x): %s" % (
            name.upper(), r['addr'],
            "ok" if r['ok'] else
            ("no valid answer" if reply is None
             else "FAILED (status %s)" % (reply['status_code'],)))]
        if reply is not None:
            lines.append("max deviation %s deg, mean pulse %s"
                         % (self._fmt(reply['max_deviation_deg']),
                            self._fmt(reply['mean_pulse'])))
        lines.append("offset (09) %s -> %s, offset error (19) %s -> %s, "
                     "phase order (0a) %s -> %s"
                     % (self._fmt(b.get(0x09)), self._fmt(a.get(0x09)),
                        self._fmt(b.get(0x19)), self._fmt(a.get(0x19)),
                        self._fmt(b.get(0x0a), "%g"),
                        self._fmt(a.get(0x0a), "%g")))
        lines.append("faults after: %s" % (
            "no reply" if r['faults_after'] is None
            else proto.describe_protection(r['faults_after']),))
        if self.console_frames or not r['ok']:
            lines.append("sent %s\nresp %s" % (r['sent'],
                                               r['resp'] or '(none)'))
        text = "\n".join(lines)
        if r['ok']:
            gcmd.respond_info(text + "\nHome all axes before moving.")
        else:
            raise gcmd.error(text)

    def wait_ready(self, timeout):
        """Wait while the start-up wake is still running (about 10 s after
        klippy:ready). True once the motors are ready; False straight away
        if no wake is running, or when timeout runs out."""
        end = self.reactor.monotonic() + timeout
        while not self.motors_ready and self.waking:
            now = self.reactor.monotonic()
            if now >= end:
                break
            self.reactor.pause(min(now + .25, end))
        return self.motors_ready

    def cmd_MOTOR_WAIT_READY(self, gcmd):
        timeout = gcmd.get_float('TIMEOUT', 30., minval=0., maxval=120.)
        if self.motors_ready:
            return
        if self.waking:
            gcmd.respond_info("Waiting for the X/Y motors to wake up")
        if not self.wait_ready(timeout):
            raise gcmd.error(
                "The X/Y motors did not wake up (see k2_motor_bus in "
                "klippy.log). Run MOTOR_INIT, or restart the printer.")

    def cmd_MOTOR_INIT(self, gcmd):
        # The wake holds the X/Y (and E) step/dir lines. Steps still queued
        # would run with a dir line forced, leaving the MCU's idea of that
        # pin wrong (the Hi wrong-way homing), so never mid-print and never
        # with moves in flight.
        stats = self.printer.lookup_object('print_stats', None)
        if stats is not None:
            state = stats.get_status(self.reactor.monotonic()).get('state')
            if state in ('printing', 'paused'):
                raise gcmd.error("MOTOR_INIT: not while a print is %s"
                                 % (state,))
        toolhead = self.printer.lookup_object('toolhead', None)
        if toolhead is not None:
            toolhead.wait_moves()
        ok = self.wake_motors()
        gcmd.respond_info("Motors %s: %s" % ("ready" if ok else "NOT ready",
                                             self.motors))

    def cmd_MOTOR_BUS_SEND(self, gcmd):
        addr = gcmd.get_int('ADDR', minval=0, maxval=255)
        try:
            payload = bytes.fromhex(gcmd.get('PAYLOAD'))
        except ValueError:
            raise gcmd.error("PAYLOAD must be hex bytes, e.g. PAYLOAD=000c0b")
        # Telemetry records (pos/spd samples, error detail) run past 64 bytes
        read_len = gcmd.get_int('READ_LEN', 64, minval=8, maxval=1024)
        timeout = gcmd.get_float('TIMEOUT', 0.2, minval=0.05, maxval=2.)
        # Raw by default (as before); CHECK=1 waits for a valid reply
        check = bool(gcmd.get_int('CHECK', 0, minval=0, maxval=1))
        frame, resp = self.xfer(addr, payload, read_len, timeout,
                                check=check, retry=False)
        note = ""
        try:
            parsed = proto.parse_frame(resp)
        except ValueError:
            parsed = None
            if resp:
                note = "\n(not a valid frame)"
        if parsed is not None and parsed['func'] == proto.FUNC_PROTECTION \
                and len(parsed['payload']) == 8:
            note = "\n%s" % (proto.describe_protection(
                proto.decode_protection(parsed)),)
        elif parsed is not None and addr in proto.MOTOR_ADDRS:
            status = proto.decode_frame_status(parsed['status'])
            flags = [k for k in ('stalled', 'faulted', 'warned') if status[k]]
            if flags:
                note = "\nstatus %02x: %s" % (parsed['status'],
                                              ", ".join(flags))
        gcmd.respond_info("sent %s\nresp %s%s"
                          % (frame.hex(' '),
                             resp.hex(' ') if resp else '(none)', note))

def load_config(config):
    return K2MotorBus(config)
