# The Creality Hi's own buzzer (PWM channel 6 of the mainboard, as stock's
# /usr/bin/buzzer.sh drives it: 4 kHz).
#
# Alarm, repeated until someone deals with it, when a print
#   - is paused and an error message ("!!") came with it: runout, no flow, a
#     failed colour change. A pause by hand has no error and stays silent
#   - ends with an error, or the printer shuts down during it
# Two short beeps when a print is done.
#
# BUZZER TEST=1       the alarm once
# BUZZER STOP=1       silence the present alarm
# BUZZER ENABLE=0|1   off / on until the next restart
#
# Copyright (C) 2026  Hark Tech
# This file may be distributed under the terms of the GNU GPLv3 license.
import logging, os, threading

ERROR_WINDOW = 120.     # an error this long before the pause belongs to it


class Pwm:
    def __init__(self, chip, channel, frequency):
        self.chip, self.channel = chip, channel
        self.period = int(1e9 / frequency)
        self.path = os.path.join(chip, "pwm%d" % channel)

    def _write(self, path, value):
        with open(path, "w") as f:
            f.write(str(value))

    def setup(self):
        if not os.path.isdir(self.path):
            self._write(os.path.join(self.chip, "export"), self.channel)
        self._write(os.path.join(self.path, "period"), self.period)
        self._write(os.path.join(self.path, "duty_cycle"), self.period // 2)

    def set(self, on):
        self._write(os.path.join(self.path, "enable"), int(on))

    def silence(self):
        if os.path.isdir(self.path):
            self.set(0)


class HarkBuzzer:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.gcode = self.printer.lookup_object('gcode')
        self.pwm = Pwm(config.get('pwm_chip', '/sys/class/pwm/pwmchip0'),
                       config.getint('pwm_channel', 6, minval=0),
                       config.getfloat('frequency', 4000., above=100.))
        self.alarm_beeps = config.getint('alarm_beeps', 5, minval=1,
                                         maxval=20)
        self.finish_beeps = config.getint('finish_beeps', 2, minval=0,
                                          maxval=20)
        # Alarm again this often, for the first repeat_fast_time seconds and
        # after that
        self.repeat_fast = config.getfloat('repeat_fast', 30., minval=5.)
        self.repeat_fast_time = config.getfloat('repeat_fast_time', 600.,
                                                minval=0.)
        self.repeat_slow = config.getfloat('repeat_slow', 120., minval=5.)
        self.enabled = config.getboolean('enabled', True)
        self.last_state = None
        self.error_at = None
        self.paused_at = None
        self.alarm_since = None     # alarm running since
        self.next_alarm = 0.
        self.shut = False
        self.stop = threading.Event()
        self.thread = None
        self.gcode.register_output_handler(self._output)
        self.gcode.register_command('BUZZER', self.cmd_BUZZER,
                                    desc="Test, stop or switch the buzzer",
                                    when_not_ready=True)
        for event, func in (('klippy:ready', self._ready),
                            ('klippy:shutdown', self._shutdown),
                            ('klippy:disconnect', self._disconnect)):
            self.printer.register_event_handler(event, func)

    def _ready(self):
        self._quiet()
        self.reactor.register_timer(self._poll, self.reactor.NOW)

    # --- sound (own thread: sleeping must not hold Klipper up) ----------
    def _quiet(self):
        self.stop.set()
        if self.thread is not None:
            self.thread.join(1.)
        try:
            self.pwm.silence()
        except OSError:
            logging.exception("hark_buzzer: could not silence")

    def _play(self, beeps, on, off):
        if self.thread is not None and self.thread.is_alive():
            return
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._sound, daemon=True,
                                       args=(self.stop, beeps, on, off))
        self.thread.start()

    def _sound(self, stop, beeps, on, off):
        try:
            self.pwm.setup()
            for i in range(beeps):
                if stop.is_set():
                    break
                self.pwm.set(1)
                stop.wait(on)
                self.pwm.set(0)
                stop.wait(off)
        except OSError:
            logging.exception("hark_buzzer: no sound")
        finally:
            try:
                self.pwm.silence()
            except OSError:
                pass

    def _sound_alarm(self):
        self._play(self.alarm_beeps, .35, .2)

    # --- when -----------------------------------------------------------
    def _output(self, msg):
        if msg.startswith('!!'):
            self.error_at = self.reactor.monotonic()

    def _start_alarm(self, now):
        if self.alarm_since is None:
            self.alarm_since = self.next_alarm = now

    def _poll(self, eventtime):
        if self.shut:
            # print_stats may still say printing: only repeat the alarm
            self._repeat(eventtime)
            return eventtime + 1.
        stats = self.printer.lookup_object('print_stats', None)
        if stats is None:
            return self.reactor.NEVER
        self.judge(eventtime, stats.get_status(eventtime)['state'])
        return eventtime + 1.

    def judge(self, now, state):
        last, self.last_state = self.last_state, state
        if state != last:
            self.alarm_since = None
            if state == 'paused':
                self.paused_at = now
            elif last in ('printing', 'paused'):
                if state == 'error':
                    self._start_alarm(now)
                elif state == 'complete' and self.enabled \
                        and self.finish_beeps:
                    self._play(self.finish_beeps, .15, .15)
        if (state == 'paused' and self.error_at is not None
                and self.error_at > self.paused_at - ERROR_WINDOW):
            self._start_alarm(now)
        elif state == 'printing' and last == 'paused':
            # Dealt with: a later pause by hand is not this error's
            self.error_at = None
        self._repeat(now)

    def _repeat(self, now):
        if self.alarm_since is None or now < self.next_alarm:
            return
        fast = now - self.alarm_since < self.repeat_fast_time
        self.next_alarm = now + (self.repeat_fast if fast
                                 else self.repeat_slow)
        if self.enabled:
            self._sound_alarm()

    def _shutdown(self):
        # The timers go on after a shutdown: _poll sounds and repeats it
        self.shut = True
        if self.last_state in ('printing', 'paused'):
            self._start_alarm(self.reactor.monotonic())

    def _disconnect(self):
        self._quiet()

    def cmd_BUZZER(self, gcmd):
        enable = gcmd.get_int('ENABLE', None, minval=0, maxval=1)
        if enable is not None:
            self.enabled = bool(enable)
        if gcmd.get_int('STOP', 0) or enable == 0:
            # A new error while still paused may call again
            self.alarm_since = self.error_at = None
            self.stop.set()
        if gcmd.get_int('TEST', 0):
            self._sound_alarm()
        gcmd.respond_info("Buzzer %s%s" % (
            "on" if self.enabled else "off",
            ", alarm running" if self.alarm_since is not None else ""))

    def get_status(self, eventtime):
        return {'enabled': self.enabled,
                'alarm': self.alarm_since is not None}


def load_config(config):
    return HarkBuzzer(config)
