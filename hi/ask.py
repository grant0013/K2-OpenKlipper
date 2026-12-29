#!/usr/bin/env python3
"""Questions to whichever Klipper runs on the printer, over its own socket.

  ask.py state            ready, startup, error, shutdown, or none
  ask.py print            printing, paused, standby..., or none
  ask.py wait SECONDS     waits until Klipper has reached the boards (ready or
                          shutdown); exit 1 when it has not by then
  ask.py firmware_restart
  ask.py web PORT         exit 0 when Moonraker answers there
  ask.py running TEXT     prints the process ids with TEXT in their command

Copyright (C) 2026  Hark Tech
This file may be distributed under the terms of the GNU GPLv3 license.
"""
import json, os, socket, sys, time, urllib.request

UDS = os.environ.get("HI_UDS", "/tmp/klippy_uds")


def ask(method, params=None):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(3)
    try:
        s.connect(UDS)
        s.sendall(json.dumps({"id": 1, "method": method,
                              "params": params or {}}).encode() + b"\x03")
        buf = b""
        while b"\x03" not in buf:
            c = s.recv(4096)
            if not c:
                return {}
            buf += c
        return json.loads(buf.split(b"\x03")[0].decode()).get("result") or {}
    except (OSError, ValueError, AttributeError):
        return {}
    finally:
        s.close()


def state():
    return ask("info").get("state", "none")


def print_state():
    """A print that a shutdown has already ended does not count."""
    if state() in ("none", "shutdown", "error"):
        return "none" if state() == "none" else "stopped"
    res = ask("objects/query", {"objects": {"print_stats": ["state"]}})
    return res.get("status", {}).get("print_stats", {}).get("state", "none")


def wait(seconds):
    # Not time.time(): the printer has no battery clock, and while this waits
    # the network sets it years ahead
    start = time.monotonic()
    while time.monotonic() - start < seconds:
        st = state()
        if st in ("ready", "shutdown"):
            print("Klipper %s after %.0f s" % (st, time.monotonic() - start))
            return 0
        time.sleep(2)
    print("Klipper %s after %.0f s" % (state(), seconds))
    return 1


def running(text):
    for pid in os.listdir("/proc") if os.path.isdir("/proc") else []:
        if not pid.isdigit() or int(pid) == os.getpid():
            continue
        try:
            with open("/proc/%s/cmdline" % pid, "rb") as f:
                cmd = f.read().replace(b"\0", b" ").decode("utf-8", "replace")
        except OSError:
            continue
        if text in cmd and "ask.py running" not in cmd:
            print(pid)


def web(port):
    try:
        with urllib.request.urlopen(
                "http://127.0.0.1:%s/server/info" % port, timeout=5) as r:
            return 0 if b"klippy" in r.read() else 1
    except (OSError, ValueError):
        return 1


def main(argv):
    if argv[:1] == ["state"]:
        print(state())
    elif argv[:1] == ["print"]:
        print(print_state())
    elif argv[:1] == ["wait"]:
        return wait(float(argv[1]))
    elif argv[:1] == ["firmware_restart"]:
        ask("gcode/firmware_restart")
    elif argv[:1] == ["web"]:
        return web(argv[1])
    elif argv[:1] == ["running"]:
        running(argv[1])
    else:
        sys.exit(__doc__)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
