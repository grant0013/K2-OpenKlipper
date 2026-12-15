#!/usr/bin/env python3
"""K2 host-link: start the toolhead board again after a mains power cycle.

Why (3 Dec 2026): with Klipper on an external host the K2's own computer
stays alive on USB power when the printer is switched off at the mains. When
the power comes back the toolhead board (nozzle MCU, /dev/ttyS3) waits in
its bootloader for the "start" that stock's boot would have sent, the K2
never reboots to send it, and Klipper on the host sits at
"Lost communication with MCU 'nozzle_mcu'" / "Unable to connect" until
someone runs mcu_util by hand.

What this does, on the K2, every POLL seconds:
  * ask the host's Moonraker for Klipper's state;
  * only when Klipper is shut down or in error WITH a lost-board message:
    stop the relay (it holds the UART), ask the toolhead bootloader for its
    version (mcu_util -g) and, if it answers, start the firmware
    (mcu_util -s), start the relay again and firmware-restart Klipper.
It never touches the relay while Klipper is ready, starting up or printing,
nor while the toolhead board is still sending anything (the relay's own
byte counts in /tmp/k2relay.log must show ttyS3 silent for 30 s, so a
reconnect that is working is left alone), and never restarts Klipper for
any other kind of shutdown (heater faults and the like are left for a
person to read). For work by hand on the UARTs, stop this first:
start-stop-daemon -K -p /var/run/k2nozzlewatch.pid, then kill its python.

  nozzlewatch.py            run the watch loop (started by start.sh)
  nozzlewatch.py --check    say what it sees and would do, change nothing
  nozzlewatch.py --selftest check the message rules

Log: /tmp/k2nozzlewatch.log (start.sh redirects stdout there).
"""
import fcntl
import json
import os
import re
import signal
import subprocess
import sys
import time
import urllib.request

HL = "/mnt/UDISK/k2-hostlink"
PORT = "/dev/ttyS3"
RELAY_PID = "/var/run/k2relay.pid"
RELAY_LOG = "/tmp/k2relay.log"
SILENT_LINES = 3    # relay reports (one per 10 s) with no toolhead bytes
LOCK = "/var/run/k2nozzlewatch.lock"
SCREEN_CFG = "/mnt/UDISK/printer_data_mainline/config/harkscreen.cfg"
# Moonraker on the host PC comes from harkscreen.cfg (moonraker: http://<host>:7126);
# without it the watch only logs that it cannot ask and never acts
DEFAULT_MOONRAKER = ""
# The relay line from start.sh; keep the two in step.
RELAY_START = [
    "start-stop-daemon", "-S", "-b", "-m", "-p", RELAY_PID, "-N", "-10",
    "-x", "/bin/sh", "--", "-c",
    "while true; do taskset 0x2 python3 -u %s/relay.py >> /tmp/k2relay.log "
    "2>&1; sleep 2; done" % HL]

POLL = 10.          # seconds between looks at Klipper's state
SETTLE = 20.        # a lost-board state must last this long before we act
FAST_TRIES = 10     # this many tries FAST_GAP apart, then SLOW_GAP
FAST_GAP = 45.      # the relay needs 30 s of counts after each try
SLOW_GAP = 120.
RESTART_TRIES = 5   # firmware restarts per episode once the board started
READY_WAIT = 60.    # seconds to wait for "ready" after a firmware restart
UTIL_TIMEOUT = 6.
HANDSHAKE_TRIES = 3  # tries that also attempt the -c handshake

LOST = re.compile(r"Lost communication with MCU|Unable to connect|"
                  r"No communication with MCU|Timeout on connect", re.I)
VERSION = re.compile(r"\bnoz\w*_\w+")


def log(text):
    print("%s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), text), flush=True)


def lost_board(state, message):
    """Klipper stopped because it cannot talk to a board."""
    return state in ("shutdown", "error") and bool(LOST.search(message or ""))


def moonraker_url():
    try:
        for line in open(SCREEN_CFG):
            m = re.match(r"\s*moonraker\s*[:=]\s*(\S+)", line)
            if m:
                return m.group(1).rstrip("/")
    except OSError:
        pass
    return DEFAULT_MOONRAKER


def klipper_info(base):
    """(state, message), or (None, reason) when Moonraker cannot be asked."""
    try:
        with urllib.request.urlopen(base + "/printer/info", timeout=6) as r:
            res = json.load(r)["result"]
        return res.get("state"), res.get("state_message", "")
    except Exception as e:      # network down, host rebooting, bad reply
        return None, str(e)


def firmware_restart(base):
    try:
        req = urllib.request.Request(base + "/printer/firmware_restart",
                                     data=b"", method="POST")
        urllib.request.urlopen(req, timeout=10).read()
        return True
    except Exception as e:
        log("firmware restart not sent: %s" % (e,))
        return False


def toolhead_silent(path=RELAY_LOG):
    """From the relay's 10 s byte counts: True when the toolhead UART has
    sent nothing over the last SILENT_LINES reports, False when it has,
    None when that cannot be told yet (relay just started, no log)."""
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 4096))
            lines = f.read().decode("latin-1", "replace").split("\n")
    except OSError:
        return None
    counts = []
    for line in lines:
        if "relay up" in line:
            counts = []
            continue
        m = re.search(r"\bttyS3=(\d+)", line)
        if m:
            counts.append(int(m.group(1)))
    if len(counts) < SILENT_LINES:
        return None
    return len(set(counts[-SILENT_LINES:])) == 1


def relay_pids():
    """PIDs of relay.py and of the shell loop that restarts it."""
    pids = []
    for name in os.listdir("/proc"):
        if not name.isdigit() or int(name) == os.getpid():
            continue
        try:
            raw = open("/proc/%s/cmdline" % name, "rb").read()
        except OSError:
            continue
        args = raw.split(b"\0")
        if any(b"k2-hostlink/relay.py" in a for a in args):
            pids.append(int(name))
    return sorted(pids)


def stop_relay():
    subprocess.call(["start-stop-daemon", "-K", "-p", RELAY_PID],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + 4.
    while time.monotonic() < deadline:
        pids = relay_pids()
        if not pids:
            return True
        for pid in pids:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
        time.sleep(0.3)
    for pid in relay_pids():
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    time.sleep(0.3)
    return not relay_pids()


def start_relay():
    if relay_pids():
        return True
    subprocess.call(RELAY_START, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL)
    time.sleep(1.)
    return bool(relay_pids())


def util(flag):
    """Run mcu_util on the toolhead port; its output, '' on a timeout."""
    try:
        out = subprocess.run(["mcu_util", "-i", PORT, flag],
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             timeout=UTIL_TIMEOUT).stdout
        return out.decode("latin-1", "replace")
    except subprocess.TimeoutExpired:
        return ""
    except OSError as e:
        return "error: %s" % (e,)


def start_toolhead(handshake=True):
    """With the relay stopped: is the toolhead board in its bootloader, and
    if so start its firmware. Returns 'started', 'no answer' or 'not
    started: ...'. The relay is always started again by the caller."""
    version = VERSION.search(util("-g"))
    if version is None and handshake:
        # -g wants a handshake first on some boards
        util("-c")
        version = VERSION.search(util("-g"))
    if version is None:
        return "no answer"
    out = util("-s")
    if "app_run" in out:
        return "started (%s)" % (version.group(0),)
    return "not started: %s" % (out.strip()[-80:] or "no reply",)


class Watch:
    """The decisions, kept apart from the hardware so they can be tested:
    info() -> (state, message), recover() -> text from start_toolhead (the
    relay stopped and started around it; its argument says whether to try the
    handshake too), restart() -> bool, wait_ready()
    -> bool, clock() -> seconds."""

    def __init__(self, info, recover, restart, wait_ready, clock=time.monotonic,
                 say=log, silent=lambda: True):
        self.info, self.recover, self.restart = info, recover, restart
        self.silent = silent    # -> True / False / None (see toolhead_silent)
        self.wait_ready, self.clock, self.say = wait_ready, clock, say
        self.since = None       # when this lost-board episode was first seen
        self.tries = 0
        self.last_try = None
        self.started = False    # the board's firmware was started this episode
        self.restarts = 0
        self.last_state = None

    def step(self):
        state, message = self.info()
        now = self.clock()
        if state != self.last_state:
            self.say("klipper: %s%s" % (
                state or "not reachable",
                (" (%s)" % message.strip().split("\n")[0][:90])
                if state in ("shutdown", "error") else ""))
            self.last_state = state
        if not lost_board(state, message):
            if state == "ready" and self.since is not None:
                self.say("episode over after %d tries" % (self.tries,))
            if state is not None:
                # anything but "cannot ask": the episode is over or never was
                self.since, self.tries, self.last_try = None, 0, None
                self.started, self.restarts = False, 0
            return "idle"
        if self.since is None:
            self.since = now
        if now - self.since < SETTLE:
            return "settling"
        gap = FAST_GAP if self.tries < FAST_TRIES else SLOW_GAP
        if self.last_try is not None and now - self.last_try < gap:
            return "waiting"
        # Look again right before touching the relay
        state, message = self.info()
        if not lost_board(state, message):
            return "idle"
        if self.restarts > RESTART_TRIES:
            return "gave up"    # until Klipper's state changes
        if not self.silent():
            return "toolhead talking"   # or not known yet: leave it be
        self.tries += 1
        self.last_try = now
        result = self.recover(self.tries <= HANDSHAKE_TRIES)
        quiet = self.tries > FAST_TRIES and result == "no answer"
        if not quiet:
            self.say("try %d: toolhead board %s" % (self.tries, result))
        if result.startswith("started"):
            self.started = True
        if not self.started:
            return "no board"
        if self.restarts >= RESTART_TRIES:
            if self.restarts == RESTART_TRIES:
                self.say("klipper still not ready after %d restarts: needs "
                         "a look" % (self.restarts,))
                self.restarts += 1
            return "gave up"
        self.restarts += 1
        if not self.restart():
            return "restart failed"
        if self.wait_ready():
            self.say("klipper ready again")
            return "recovered"
        return "restarted"


def recover(handshake=True):
    if not stop_relay():
        log("relay would not stop; leaving the toolhead alone")
        start_relay()
        return "no answer"
    try:
        return start_toolhead(handshake)
    finally:
        if not start_relay():
            log("RELAY DID NOT START AGAIN")
        time.sleep(3.)


def main():
    base = moonraker_url()
    if "--selftest" in sys.argv:
        return selftest()
    if "--check" in sys.argv:
        state, message = klipper_info(base)
        print("moonraker %s" % base)
        print("klipper   %s | %s" % (state, (message or "").strip()[:120]))
        print("relay     pids %s" % (relay_pids(),))
        print("toolhead  silent for 30 s: %s" % (toolhead_silent(),))
        print("would act %s" % (lost_board(state, message)
                                and bool(relay_pids())
                                and toolhead_silent() is True,))
        return 0
    lock = open(LOCK, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log("another watch is running; this one stops")
        time.sleep(300.)    # start.sh's loop would otherwise retry at once
        return 0

    def wait_ready():
        deadline = time.monotonic() + READY_WAIT
        while time.monotonic() < deadline:
            time.sleep(4.)
            state, _ = klipper_info(base)
            if state == "ready":
                return True
            if state in ("shutdown", "error"):
                return False
        return False

    watch = Watch(lambda: klipper_info(base), recover,
                  lambda: firmware_restart(base), wait_ready,
                  silent=lambda: bool(relay_pids()) and toolhead_silent())
    log("toolhead watch started, moonraker %s" % (base,))
    while True:
        try:
            watch.step()
        except Exception as e:      # never die on one bad pass
            log("pass failed: %r" % (e,))
        time.sleep(POLL)


def selftest():
    yes = [("shutdown", "Lost communication with MCU 'nozzle_mcu'\nOnce..."),
           ("error", "mcu 'nozzle_mcu': Unable to connect\nOnce the..."),
           ("shutdown", "Lost communication with MCU 'mcu'")]
    no = [("ready", "Printer is ready"),
          ("startup", "The klippy host software is attempting to connect"),
          ("shutdown", "Heater extruder not heating at expected rate"),
          ("shutdown", "MCU 'mcu' shutdown: ADC out of range"),
          ("shutdown", "MCU 'nozzle_mcu' shutdown: Timer too close"),
          ("error", "Option 'foo' is not valid in section 'printer'"),
          ("ready", "Lost communication with MCU 'nozzle_mcu'"),
          (None, "timed out")]
    bad = [c for c in yes if not lost_board(*c)] + \
          [c for c in no if lost_board(*c)]
    assert VERSION.search("noz0_130_G30-noz0_021_000\n")
    assert not VERSION.search("handshake timeout\n")
    import tempfile
    def silent(text):
        with tempfile.NamedTemporaryFile("w", suffix=".log") as f:
            f.write(text)
            f.flush()
            return toolhead_silent(f.name)
    row = "19:45:%02d ttyGS0=%d ttyS2=%d ttyGS1=%d ttyS3=%d ttyGS2=0 ttyS5=0\n"
    quiet = "".join(row % (i, i, i, 2451, 0) for i in range(5))
    busy = "".join(row % (i, i, i, i, 1000 * i) for i in range(5))
    assert silent(quiet) is True and silent(busy) is False
    assert silent(busy + quiet) is True and silent(quiet + busy) is False
    assert silent(quiet + "relay up: x; discarded\n" + row % (1, 1, 1, 1, 0)) is None
    assert silent("") is None and toolhead_silent("/nonexistent") is None
    print("FAILED: %s" % (bad,) if bad else "message rules ok")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
