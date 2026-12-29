#!/usr/bin/env python3
"""Boot helper for the Hi host-link (rc.local runs it before start.sh).

Stock Klipper's start-up is what brings the nozzle board out of its
bootloader (the "app_run" handshake), so start.sh must not kill stock before
stock has talked to the boards. Waits until stock klippy reports ready or
shutdown (both mean the MCUs were reached), then exits 0. Exits 1 after the
timeout; the boot hook still runs start.sh, and the log says so.
"""
import json, socket, sys, time

UDS = "/tmp/klippy_uds"
TIMEOUT = float(sys.argv[1]) if len(sys.argv) > 1 else 240.0


def stock_state():
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(3)
    try:
        s.connect(UDS)
        s.sendall(json.dumps({"id": 1, "method": "info", "params": {}}).encode() + b"\x03")
        buf = b""
        while b"\x03" not in buf:
            c = s.recv(4096)
            if not c:
                return None
            buf += c
        return json.loads(buf.split(b"\x03")[0].decode())["result"]["state"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    finally:
        s.close()


start = time.time()
while time.time() - start < TIMEOUT:
    st = stock_state()
    if st in ("ready", "shutdown"):
        print("stock klippy %s after %.0fs wait" % (st, time.time() - start))
        time.sleep(5)
        sys.exit(0)
    time.sleep(2)
print("stock klippy not up after %.0fs; starting host-link anyway" % TIMEOUT)
sys.exit(1)
