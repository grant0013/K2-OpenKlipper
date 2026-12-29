#!/usr/bin/env python3
"""Hark Screen for the Creality Hi's 2.8" panel (240x320 portrait, mounted
landscape: the UI draws at 320x240 and show() rotates it, as Creality's own
screen does).

A compact sibling of harkscreen.py (the K2's 800x480 screen): it reuses that
file's Moonraker client, touch reader, Wi-Fi, M73 ETA and config loader, with
pages sized for the small panel and five of them always at hand on the left:

  home      temperatures, the spool, or the print that is running with Tune
            (Z height, speed, flow, temperatures, fan, PA, skip a part)
  files     the print files: look, start, delete
  filament  the spool holder (or the CFS slots): load, unload, set up a new
            spool (type, brand, profile, colour), change each of its
            settings, measure pressure advance and max flow, print the tests
  control   move, heat, fan and light, clean, purge, bed map and levelling
  setup     what a print start does, Wi-Fi, brightness, the printer itself

One method per page: draw_<page>, called through Screen.PAGES. A page only
draws and lists its buttons as (rect, action); act() does what was tapped.
Draws with Pillow straight to /dev/fb0 and talks to Moonraker on the printer
(or, on the optional PC route, on that PC: harkscreen.cfg, [screen]
moonraker). Taps are ignored for a moment after a page change, so a quick
double tap does not land on the new page, and a command is not sent again
while it is still running.

This file may be distributed under the terms of the GNU GPLv3 license.
"""
import json, math, os, re, subprocess, sys, threading, time
import urllib.error, urllib.parse, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import harkscreen as hs  # noqa: E402
import hi_icons as icons  # noqa: E402
from PIL import Image, ImageDraw, ImageFont  # noqa: E402

W, H = 320, 240            # drawn layout (landscape)
FB_W, FB_H = 240, 320      # panel framebuffer (portrait)
RAIL_W, HEAD_H = 46, 28    # the five pages on the left, the title on top
BODY = (RAIL_W + 5, HEAD_H + 2, W - 5, H - 5)
# The installed program (hi/install.sh); this folder is in it
OKL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

hs.GCODE_DIR = "/mnt/UDISK/printer_data/gcodes"   # the Hi's print files (Eta)
hs.DEFAULTS = {
    "brand": {"name": "Hi OpenKlipper"},
    "theme": {"background": "#0d1217", "panel": "#1a232c",
              "panel_edge": "#33424f", "button": "#283542",
              "accent": "#2f80ed",
              "text": "#f3f6f9", "muted": "#a4b4c3", "ok": "#35c77a",
              "warn": "#ffb02e", "error": "#ff6b6b",
              "font": "/etc/sysConfig/defData/SourceHanSansSC-Bold.otf",
              "font_scale": "1.0"},
    "screen": {"moonraker": "http://127.0.0.1:7125", "refresh": "1.0",
               "sleep_after": "600",
               # Bench 15 Nov 2026: raw touch = framebuffer pixels
               "touch_max_x": "240", "touch_max_y": "320",
               "touch_swap_xy": "no", "touch_invert_x": "no",
               "touch_invert_y": "no", "rotate": "90"},
    "materials": {"PLA": "220/60", "PETG": "250/80", "ABS": "260/100"},
}

OBJECTS = {
    "print_stats": ["state", "filename", "message", "print_duration",
                    "info"],
    "gcode_macro _HI_RUNOUT": ["hand_load"],
    "virtual_sdcard": ["progress", "file_position", "file_size"],
    "display_status": ["progress", "message"],
    "idle_timeout": ["state"],
    "gcode_macro PAUSE": ["extruder_target"],
    "extruder": ["temperature", "target", "pressure_advance"],
    "heater_bed": ["temperature", "target"],
    "fan": ["speed"],
    "toolhead": ["homed_axes", "position", "max_accel", "axis_minimum",
                 "axis_maximum", "square_corner_velocity"],
    "gcode_move": ["speed_factor", "extrude_factor", "homing_origin"],
    # Z adjust (saved offset) and the calibration card
    "gcode_macro START_PRINT": ["hot_z_comp", "z_offset", "hot_z_material",
                                "z_tilt"],
    "bed_mesh": ["profile_name", "mesh_min", "mesh_max", "probed_matrix"],
    "z_tilt": ["applied"],
    "webhooks": ["state", "state_message"],
    "k2_motor_bus": ["motors_ready"],
    "pause_resume": ["is_paused"],
    # CFS and automatic pressure advance (absent objects are just left out)
    "k2_cfs": ["fitted", "online", "active_slot", "feed_slot",
               "change_pending"],
    "hark_cfs_slots": ["slots"],
    "hark_flow_cal": ["pa_auto", "auto", "last"],
    "gcode_macro _FLOW_AUTO": ["on_print_start"],
    "hark_filament_override": ["enabled", "fan_cap_materials"],
    "output_pin LED": ["value"],
    "gcode_macro _PA_STATIC_SAVE": ["last"],
    "gcode_macro _PA_AUTO": ["on_print_start"],
    "filament_switch_sensor filament_sensor": ["filament_detected",
                                               "enabled"],
    # a finished flow or retraction test waiting for its best result
    "hark_calib": ["pending"],
}

CFS_SLOTS = "ABCD"
# Same names and colours as the KlipperScreen CFS panel and hark_cfs_slots
COLOURS = (
    ("Black", "000000"), ("White", "FFFFFF"), ("Grey", "808080"),
    ("Silver", "C0C0C0"), ("Red", "E53935"), ("Orange", "FB8C00"),
    ("Yellow", "FDD835"), ("Gold", "FFC107"), ("Green", "43A047"),
    ("Lime", "C0CA33"), ("Cyan", "26EEEE"), ("Blue", "1E88E5"),
    ("Navy", "1A237E"), ("Purple", "8E24AA"), ("Pink", "EC407A"),
    ("Brown", "6D4C41"), ("Beige", "D7CCC8"),
)
TYPE_ORDER = ("PLA", "PETG", "ABS", "ASA", "TPU", "PLA-CF", "PETG-CF")
# What can be set for a spool: title, short name, CFS_SLOT_SET's word for it,
# how it is written, lowest, highest, step sizes, and where + starts from when
# it is not set (None = always set; 0 = leave it to the print file)
SPOOL_SETTINGS = {
    "nozzle_first": ("Nozzle, first layer", "First layer", "NOZZLE_FIRST",
                     "%d\u00b0", 170, 300, (1, 5, 10), 220),
    "nozzle_temp": ("Nozzle temperature", "Nozzle", "NOZZLE", "%d\u00b0",
                    170, 300, (1, 5, 10), None),
    "bed_temp": ("Bed temperature", "Bed", "BED", "%d\u00b0", 0, 110,
                 (1, 5, 10), None),
    "pressure_advance": ("Pressure advance", "Pressure adv.", "PA", "%.4f",
                         .005, .2, (.0005, .001, .005), .04),
    "flow_ratio": ("Flow ratio", "Flow ratio", "FLOW", "%.3f", .8, 1.2,
                   (.005, .01, .05), .95),
    "max_flow": ("Max flow", "Max flow", "MAX_FLOW", "%.1f mm\u00b3/s", 1,
                 40, (.5, 1, 5), 10),
    "fan_min": ("Fan, lowest", "Fan lowest", "FAN_MIN", "%d%%", 5, 100,
                (5, 10, 25), 20),
    "fan_max": ("Fan, highest", "Fan highest", "FAN_MAX", "%d%%", 5, 100,
                (5, 10, 25), 80),
    "retract_length": ("Retraction", "Retraction", "RETRACT", "%.2f mm", .1,
                       3, (.05, .1, .5), .5),
    "retract_speed": ("Retraction speed", "Retract speed", "RETRACT_SPEED",
                      "%d mm/s", 10, 80, (1, 5, 10), 40),
}
SETTING_PAGES = (("nozzle_first", "nozzle_temp", "bed_temp",
                  "pressure_advance", "flow_ratio", "max_flow"),
                 ("fan_min", "fan_max", "retract_length", "retract_speed"))
PA_REASONS = {"none": "no result", "implausible": "looks wrong"}


def colour_rgb(hexval):
    h = (hexval or "").strip().lstrip("#")
    if len(h) < 6:
        return None
    try:
        return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError:
        return None


def colour_name(hexval):
    h = (hexval or "").strip().lstrip("#").upper()
    for name, v in COLOURS:
        if v == h:
            return name
    return ("#" + h) if h else ""


def filament_types(filaments):
    present = sorted({f.get("type") for f in filaments if f.get("type")})
    return [t for t in TYPE_ORDER if t in present] + \
        [t for t in present if t not in TYPE_ORDER]


def filaments_of_type(filaments, mtype):
    """Custom profiles first, then Creality's own, then generic ones."""
    found = [f for f in filaments if f.get("type") == mtype]
    found.sort(key=lambda f: (f.get("source") == "creality",
                              f.get("brand") != "Creality",
                              f.get("name", "")))
    return found


def filament_brands(filaments, mtype, used=()):
    """The brands with a profile of this type: those used here first."""
    found = {f.get("brand") or "Other" for f in filaments
             if f.get("type") == mtype}
    first = [b for i, b in enumerate(used) if b in found
             and b not in used[:i]]
    rest = sorted(found - set(first), key=lambda b: (
        b == "Other", b != "Generic", b != "Creality", b.lower()))
    return first + rest


def family(kind):
    """PLA and PLA-CF print alike; PLA and PETG do not."""
    return re.split(r"[^A-Z0-9]", str(kind or "").upper())[0]


def flow_auto_on(st):
    """FLOW_CAL_AUTO's switch, else the print start's own default."""
    sw = st.get("hark_flow_cal", {}).get("auto")
    if sw is None:
        sw = st.get("gcode_macro _FLOW_AUTO", {}).get("on_print_start", 0)
    return bool(sw)


def pa_auto_on(st):
    """PA_CAL_AUTO's switch, else the print start's own default."""
    sw = st.get("hark_flow_cal", {}).get("pa_auto")
    if sw is None:
        sw = st.get("gcode_macro _PA_AUTO", {}).get("on_print_start", 0)
    return bool(sw)


def external_host(url):
    """The address in a Moonraker URL, or None when it is this printer's
    own: Klipper then runs on another computer (the USB host-link)."""
    host = urllib.parse.urlsplit(url).hostname or ""
    return None if host in ("", "localhost", "127.0.0.1", "::1") else host


def pause_text(st, alert):
    """(what happened, what to do) for a paused print, or None. A runout on
    the spool holder takes two RESUMEs: the first loads and purges the new
    filament (_HI_RUNOUT), the second carries on."""
    fitted = st.get("k2_cfs", {}).get("fitted")
    has = st.get("filament_switch_sensor filament_sensor", {}).get(
        "filament_detected")
    if not fitted and st.get("gcode_macro _HI_RUNOUT", {}).get("hand_load"):
        if has is False:
            return ("Filament ran out",
                    "Push new filament in until the extruder grips it")
        return ("New filament is in",
                "This loads and purges it, then waits for you")
    if not fitted and has is False:
        return ("No filament at the toolhead",
                "Push it in until the extruder grips it")
    if (alert or "").startswith("New filament loaded and purged"):
        return ("Did fresh plastic come out at the chute?",
                "Then the print can go on. If not, load again.")
    return ("Paused by the printer", alert) if alert else None


KEEP_WORDS = 600           # drawn words kept (about 1 MB)
TAP_LOCK = 0.26            # s: taps ignored after a page change
STATE_LOCK = 0.8           # ... after Pause turned into Resume and the like
CONFIRM_TIME = 60.         # s: an unanswered question goes away
LOST = "The printer's web service (Moonraker) does not answer"
NO_KLIPPER = "Klipper is not running, or still starting"
STARTING = "Starting"
# Commands the screen sends: what the header says while one runs
JOBS = {"G28": "Homing", "LOAD_FILAMENT": "Loading filament",
        "UNLOAD_FILAMENT": "Unloading", "CFS_LOAD_SLOT": "Loading filament",
        "CFS_UNLOAD_ACTIVE": "Unloading", "NOZZLE_CLEAR": "Cleaning nozzle",
        "PA_CAL_STATIC": "Measuring PA", "MOTOR_INIT": "Waking motors",
        "FLOW_CAL_STATIC": "Measuring max flow", "HI_PURGE": "Purging",
        "BED_MESH_CALIBRATE": "Mapping the bed",
        "Z_TILT_ADJUST": "Levelling the gantry",
        "RESUME": "Resuming", "PAUSE": "Pausing", "CALIBRATE_FLOW":
        "Flow test", "CALIBRATE_RETRACTION": "Retraction test"}
# These go out whatever else is running
ANYTIME = ("CANCEL_PRINT", "TURN_OFF_HEATERS")


def job_name(script):
    names = [JOBS[w] for w in script.split() if w in JOBS]
    # Homing first is only the way there
    return next((n for n in names if n != "Homing"),
                names[0] if names else "Working")


def short_error(err):
    """Klipper's message without its standing advice on what to type."""
    err = (err or "").replace("\r", "")
    for cut in ("Once the underlying issue", "This generally occurs",
                "Printer is shutdown", "Printer is halted"):
        i = err.find(cut)
        if i > 0:
            err = err[:i]
    return " ".join(err.split())


def starting(err):
    return err == STARTING or "attempting to connect" in (err or "")


def seen(value, key="", skip=()):
    """A status rounded to what the pages can show, to redraw only when a
    page would look different."""
    if isinstance(value, dict):
        return {k: seen(v, k, skip) for k, v in value.items()
                if k not in ("file_position", "print_duration")
                and k not in skip}
    if isinstance(value, (list, tuple)):
        return [seen(v, key, skip) for v in value]
    if isinstance(value, float):
        return round(value, {"temperature": 0, "target": 0, "progress": 2,
                             "position": 1}.get(key, 4))
    return value

Z_STEPS = (-0.02, -0.01, 0.01, 0.02)


def _shaper(kind, freq, dr):
    """(A, T) of Klipper's standard input shapers (shaper_defs.py)."""
    df = math.sqrt(1. - dr ** 2)
    t_d = 1. / (freq * df)
    if kind == "zv":
        K = math.exp(-dr * math.pi / df)
        return [1., K], [0., .5 * t_d]
    if kind == "mzv":
        K = math.exp(-.75 * dr * math.pi / df)
        a1 = 1. - 1. / math.sqrt(2.)
        return ([a1, (math.sqrt(2.) - 1.) * K, a1 * K * K],
                [0., .375 * t_d, .75 * t_d])
    if kind == "zvd":
        K = math.exp(-dr * math.pi / df)
        return [1., 2. * K, K ** 2], [0., .5 * t_d, t_d]
    if kind == "ei":
        v = 1. / 20.
        a1 = (0.24968 + 0.24961 * v) + ((0.80008 + 1.23328 * v)
                                        + (0.49599 + 3.17316 * v) * dr) * dr
        a3 = (0.25149 + 0.21474 * v) + ((-0.83249 + 1.41498 * v)
                                        + (0.85181 - 4.90094 * v) * dr) * dr
        t2 = 0.4999 + (((0.46159 + 8.57843 * v) * v)
                       + (((4.26169 - 108.644 * v) * v)
                          + ((1.75601 + 336.989 * v) * v) * dr) * dr) * dr
        return [a1, 1. - a1 - a3, a3], [0., t2 * t_d, t_d]
    return None


def shaper_max_accel(kind, freq, damping=0.1, scv=5.):
    """Klipper's 'recommended max_accel' for a shaper (the bisection in
    shaper_calibrate.py, smoothing <= 0.12), or None if unknown."""
    try:
        sh = _shaper(str(kind).lower(), float(freq), float(damping))
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    if sh is None or float(freq) <= 0:
        return None
    A, T = sh
    inv_d = 1. / sum(A)
    ts = sum(a * t for a, t in zip(A, T)) * inv_d

    def smoothing(accel):
        half = accel * .5
        o90 = o180 = 0.
        for a, t in zip(A, T):
            if t >= ts:
                o90 += a * (scv + half * (t - ts)) * (t - ts)
            o180 += a * half * (t - ts) ** 2
        return max(o90 * inv_d * math.sqrt(2.), o180 * inv_d)

    ok = lambda accel: smoothing(accel) <= 0.12
    if not ok(1e-9):
        return 0.
    left = right = 1.
    while not ok(left):
        right, left = left, left * .5
    if right == left:
        while ok(right):
            right *= 2.
    while right - left > 1e-8:
        mid = (left + right) * .5
        if ok(mid):
            left = mid
        else:
            right = mid
    return left


def mesh_range(bm):
    """max - min of the probed bed mesh in mm, or None with no mesh."""
    pts = [z for row in (bm or {}).get("probed_matrix") or [] for z in
           (row or []) if isinstance(z, (int, float))]
    return (max(pts) - min(pts)) if pts else None

WEB_PORT = 4409            # Mainsail on the printer (hi/nginx.conf)
TABS = (("status", "home"), ("files", "files"), ("filament", "spool"),
        ("control", "control"), ("machine", "gear"))     # (page, icon)
STEPS = (.1, 1., 10., 50.)
BRIGHTNESS = (25, 50, 75, 100)
SLEEP_CHOICES = ((300, "5 min"), (600, "10 min"), (1800, "30 min"),
                 (0, "Never"))
ROWS = 4                   # files per page


def fmt_time(sec):
    sec = int(sec or 0)
    h, m = sec // 3600, (sec % 3600) // 60
    return "%dh %02dm" % (h, m) if h else "%dm" % m


def ago(ts):
    d = time.time() - ts
    if d < 3600:
        return "%dm ago" % max(1, d // 60)
    if d < 86400:
        return "%dh ago" % (d // 3600)
    return "%dd ago" % (d // 86400)


class Mr(hs.Moonraker):
    def query(self):
        q = "&".join(urllib.parse.quote(n) + "=" + ",".join(f)
                     for n, f in OBJECTS.items())
        with urllib.request.urlopen(
                self.base + "/printer/objects/query?" + q, timeout=3) as r:
            return json.load(r)["result"]["status"]

    def objects(self, what):
        with urllib.request.urlopen(
                self.base + "/printer/objects/query?" + what, timeout=5) as r:
            return json.load(r)["result"]["status"]

    def library(self):
        """What the filament pages pick from: profiles (hark_cfs_slots:
        library + Creality's), colours, and what was tuned here."""
        h = self.objects("hark_cfs_slots=library,materials,colours,tuned"
                         ).get("hark_cfs_slots", {})
        return (list(h.get("library") or []) + list(h.get("materials") or []),
                [c for c in h.get("colours") or [] if c.get("hex")],
                h.get("tuned") or {})

    def messages(self, count=80):
        """The console without temperature reports, as (time, text)."""
        with urllib.request.urlopen(
                self.base + "/server/gcode_store?count=%d" % count,
                timeout=5) as r:
            items = json.load(r)["result"]["gcode_store"]
        out = []
        for m in items:
            # every line of a longer message starts with "// "
            line = " ".join((m.get("message") or "").replace("\n// ", "\n"
                                                             ).split())
            if (m.get("type") == "response" and line
                    and not line.startswith(("B:", "T0:", "ok"))
                    and "action:" not in line):
                out.append((float(m.get("time") or 0.),
                            line.replace("echo: ", "")))
        return out

    def delete_file(self, path):
        req = urllib.request.Request(
            self.base + "/server/files/gcodes/" + urllib.parse.quote(path),
            method="DELETE")
        urllib.request.urlopen(req, timeout=10).read()


class Eta(hs.Eta):
    """Reads the file in the background: the first drawing of a print does
    not wait for a 100 MB file."""
    size = None

    def check(self, filename, size):
        """The same name with another size is another file."""
        if size != self.size:
            self.size, self.filename = size, None

    def remaining_min(self, filename, file_position):
        if filename != self.filename:
            self.filename, self.marks, self.failed_at = filename, [], 0.
            threading.Thread(target=self._first, args=(filename,),
                             daemon=True).start()
        return super().remaining_min(filename, file_position)

    def _first(self, filename):
        try:
            marks = self._scan_local(filename)
        except OSError:
            marks = None               # not here: super() asks Moonraker
        if self.filename == filename:
            if marks is None:
                self.failed_at = -1.
            else:
                self.marks = marks


class Thumbs(threading.Thread):
    """Fetches print-file thumbnails and metadata off the draw loop."""
    KEEP = 60                      # pictures
    RETRY = 20.                    # s, after a failure

    def __init__(self, screen):
        super().__init__(daemon=True)
        self.screen = screen
        self.cache = {}            # (file, size) -> Image or None
        self.meta = {}             # file -> metadata dict
        self.want = []
        self.failed = {}           # file -> when
        self.times = {}            # file -> its modification time
        self.lock = threading.Lock()
        self.event = threading.Event()

    def get(self, filename, size):
        key = (filename, size)
        with self.lock:
            if key in self.cache:
                return self.cache[key]
            if time.time() - self.failed.get(filename, 0.) < self.RETRY:
                return None
            if key not in self.want:
                self.want.append(key)
        self.event.set()
        return None

    def forget(self, filename):
        """The file may have changed: read it again when next shown."""
        with self.lock:
            self.meta.pop(filename, None)
            self.failed.pop(filename, None)
            for key in [k for k in self.cache if k[0] == filename]:
                del self.cache[key]

    def listed(self, files):
        """A new file list: forget what was replaced under the same name."""
        times = {path: mtime for path, mtime, _ in files}
        for path, mtime in times.items():
            if self.times.get(path, mtime) != mtime:
                self.forget(path)
        self.times = times

    def metadata(self, filename):
        with self.lock:
            if time.time() - self.failed.get(filename, 0.) < self.RETRY:
                return {}
            if filename in self.meta:
                return self.meta[filename]
            if (filename, 0) not in self.want:
                self.want.append((filename, 0))
        self.event.set()
        return None

    def run(self):
        while True:
            self.event.wait(2)
            self.event.clear()
            while True:
                with self.lock:
                    if not self.want:
                        break
                    filename, size = self.want.pop(0)
                mr = Mr(self.screen.cfg.get("screen", "moonraker"))
                try:
                    meta = self.meta.get(filename)
                    if meta is None:
                        meta = mr.metadata(filename)
                        with self.lock:
                            self.meta[filename] = meta
                    img = None
                    if size:
                        full = mr.thumb_image(filename, meta)
                        if full is not None:
                            full.thumbnail((size, size))
                            img = full
                except Exception as e:
                    # Moonraker busy, or still reading a file just sent
                    print("thumb %s: %s" % (filename, e), flush=True)
                    with self.lock:
                        self.failed[filename] = time.time()
                    continue
                with self.lock:
                    if size:
                        while len(self.cache) >= self.KEEP:
                            del self.cache[next(iter(self.cache))]
                        self.cache[(filename, size)] = img
                self.screen.dirty = True


class Data(threading.Thread):
    def __init__(self, screen):
        super().__init__(daemon=True)
        self.screen = screen
        self.st, self.err = {}, STARTING
        self.lib_at = self.lib_try = 0.
        self.wifi_at = self.console_at = 0.
        self.settings_at = 0.
        self.was_ready = False
        self.ok_at = 0.            # last good answer from Moonraker
        self.paused_at = self.alert_at = 0.
        self.printing_at = 0.      # started or resumed
        self.last_state = None
        self.error_key = None      # the print error on show
        self.error_quiet = False   # the printer stood still after it
        self.flow_seen, self.flow_stamp = False, None   # max flow test

    def follow(self, st):
        """What a change of the print's state means for the screen."""
        ps = st.get("print_stats", {})
        state = ps.get("state")
        if state != self.last_state:
            if state == "printing":
                self.printing_at = time.time()
                if self.last_state not in ("paused", None):
                    self.screen.thumbs.forget(ps.get("filename") or "")
            self.last_state = state
        # An old print error goes once the printer has moved on
        key = (ps.get("filename"), ps.get("message"))
        if state != "error":
            self.error_key = self.screen.error_ack = None
        elif key != self.error_key:
            self.error_key, self.error_quiet = key, False
        elif st.get("idle_timeout", {}).get("state") != "Printing":
            self.error_quiet = True
        elif self.error_quiet:
            self.screen.error_ack = key

    def check_pause(self, mr, st):
        """The printer's own error line for this pause, for the status page."""
        now = time.time()
        if st.get("print_stats", {}).get("state") != "paused":
            self.paused_at, self.screen.alert = 0., None
            return
        self.paused_at = self.paused_at or now
        if now - self.alert_at < 3:
            return
        self.alert_at = now
        # Not what went wrong before the print was last resumed, nor before
        # somebody pressed Pause here
        since = max(self.paused_at - 120, self.printing_at,
                    self.screen.paused_here)
        lines = [text for at, text in mr.alerts() if at > since]
        alert = lines[-1] if lines else None
        if alert != self.screen.alert:
            self.screen.alert, self.screen.dirty = alert, True

    def run(self):
        files_at = 0.
        while True:
            mr = Mr(self.screen.cfg.get("screen", "moonraker"))
            st, err = {}, None
            try:
                st = mr.query()
                self.ok_at = time.time()
                self.follow(st)
                self.extra("pause", self.check_pause, mr, st)
                wh = st.get("webhooks", {})
                if wh.get("state") != "ready":
                    err = wh.get("state_message") or "Klipper %s" % wh.get(
                        "state", "?")
                ready = wh.get("state") == "ready"
                if ready and not self.was_ready:
                    self.reapply(mr)
                self.was_ready = ready
                if (self.screen.page == "machine"
                        and self.screen.sub == "cal"
                        and time.time() - self.settings_at > 60):
                    ok = self.extra("settings", self.read_settings, mr)
                    self.settings_at = time.time() - (0 if ok else 55)
                if (self.screen.page == "files"
                        and time.time() - files_at > 10):
                    files_at = time.time()
                    self.extra("files", self.read_files, mr)
                if ready:
                    self.extra("flow", self.follow_flow, st)
                    self.look(mr, st)
            except Exception:
                # One late answer: keep the last picture for a moment
                # instead of flashing an error
                if self.st and time.time() - self.ok_at < 10:
                    time.sleep(1)
                    continue
                try:
                    info = mr.info()
                    err = NO_KLIPPER if info.get("state") == "ready" else (
                        info.get("state_message") or "Klipper " + info.get(
                            "state", "starting"))
                except urllib.error.HTTPError:
                    err = NO_KLIPPER       # Moonraker answers, Klipper not
                except Exception:
                    err = LOST
            if (self.screen.page == "machine"
                    and time.time() - self.wifi_at > 5):
                self.wifi_at = time.time()
                self.extra("wifi", self.read_wifi)
            if self.screen.page != "files":
                files_at = 0.
            if self.screen.sub != "cal":
                self.settings_at = 0.
            self.publish(st, err)
            time.sleep(max(.2, self.screen.cfg.num("screen", "refresh")))

    def publish(self, st, err):
        # Only the Move page shows where the toolhead is
        skip = () if self.screen.sub == "move" else ("position",)
        changed = (seen(st, skip=skip), err) != (
            seen(self.st, skip=skip), self.err)
        self.st, self.err = st, err
        if changed:                # after the values, or the draw loop could
            self.screen.dirty = True      # draw the old ones and be content

    @staticmethod
    def extra(what, read, *args):
        """One list that does not come is not a lost printer."""
        try:
            read(*args)
            return True
        except Exception as e:
            print("%s: %s" % (what, e), flush=True)
            return False

    def read_settings(self, mr):
        self.screen.settings = mr.settings()
        self.screen.dirty = True

    def read_files(self, mr):
        files = mr.files()
        self.screen.thumbs.listed(files)
        self.screen.files, self.screen.files_known = files, True
        self.screen.dirty = True

    def look(self, mr, st):
        """The lists one page needs, only while it is open. The filament list
        is long: once after a start, and again while a spool is set up, but
        not during a print unless somebody is on those pages."""
        s, now = self.screen, time.time()
        here = s.page == "filament" and bool(s.sub)
        want = here and now - self.lib_at > 60 or s.lib_stale \
            or not s.library
        if want and (here or not s.printing(st)) and now - self.lib_try > 5:
            self.lib_try = now
            stale, s.lib_stale = s.lib_stale, False
            if self.extra("library", self.read_library, mr):
                self.lib_at = now
            else:
                s.lib_stale = stale
        busy = s.doing(st) and not s.printing(st)
        reading = s.page == "machine" and (s.sub or "").startswith("messages")
        if (busy or reading) and now - self.console_at > 2:
            self.console_at = now
            self.extra("messages", self.read_messages, mr, busy)
        if not busy and s.busy_line:
            s.busy_line = ""
        if (s.sub or "").startswith("skip"):
            self.extra("parts", self.read_parts, mr)

    def read_messages(self, mr, busy):
        rows = mr.messages()
        since = self.screen.job_at if self.screen.job else time.time() - 30
        line = rows[-1][1].lstrip("/! ") if busy and rows \
            and rows[-1][0] >= since - 1 else ""
        if (rows, line) != (self.screen.messages, self.screen.busy_line):
            self.screen.messages, self.screen.busy_line = rows, line
            self.screen.dirty = True

    def read_parts(self, mr):
        found = mr.objects("exclude_object").get("exclude_object") or {
            "objects": []}
        if found != self.screen.objects:
            self.screen.objects, self.screen.dirty = found, True

    def read_wifi(self):
        now = self.screen.wifi.status()
        if self.screen.wifi.busy or {**now, "rssi": 0} != {
                **self.screen.wifi_status, "rssi": 0}:
            self.screen.dirty = True
        self.screen.wifi_status = now

    def follow_flow(self, st):
        """The max flow test does not say which filament it was for: note
        what was set when a new one came in."""
        stamp = (st.get("hark_flow_cal", {}).get("last") or {}).get("stamp")
        if not self.flow_seen:     # from before this start: whose, who knows
            self.flow_seen, self.flow_stamp = True, stamp
        if stamp == self.flow_stamp:
            return
        self.flow_stamp = stamp
        slot = self.screen.slot_in_use(st)
        if stamp is not None and slot:
            rec = self.screen.record(st, slot)
            self.screen.flow_of = [stamp, slot, rec.get("filament"),
                                   rec.get("color")]
            self.screen.save_pref("flow_of", self.screen.flow_of)

    def read_library(self, mr):
        s = self.screen
        s.library, s.palette, s.tuned = mr.library()
        s.dirty = True

    def reapply(self, mr):
        """Klipper (re)started: SET_GCODE_VARIABLE does not survive that,
        so send what was set on this screen again."""
        for name, how in (("z_offset", "%.3f"), ("z_tilt", "%d")):
            v = self.screen.prefs.get(name)
            if v is None:
                continue
            try:
                mr.run_gcode("SET_GCODE_VARIABLE MACRO=START_PRINT "
                             "VARIABLE=%s VALUE=%s" % (name, how % float(v)),
                             timeout=10)
            except Exception as e:
                print("%s: %s" % (name, e), flush=True)


class Screen:
    def __init__(self, cfg):
        self.cfg = cfg
        self.st = {}               # what the page is drawn from
        self.page = "status"
        self.sub = None            # "move" on control, file path on files
        self.confirm = None        # (question, action, word on the button)
        self.edit = None           # the value being changed (draw_edit)
        self.kb = None             # the keyboard, for a Wi-Fi password
        self.confirm_at = 0.
        self.notice = None         # (text, colour, until)
        self.job = None            # (what, G-code) sent and not done yet
        self.job_at = 0.           # when it was sent
        self.busy_line = ""        # what the printer says meanwhile
        self.job_lock = threading.Lock()
        self.sent = set()          # every script on its way
        self.jogs = 0              # moves sent and not done yet
        self.jog_at = 0.           # when the last one was sent
        self.jog_lock = threading.Lock()
        self.shown_state = None
        self.paused_here = 0.      # when Pause was pressed on this screen
        self.error_ack = None      # print error already seen
        self.files = []
        self.files_known = False
        self.library = []          # filament profiles for the slot editor
        self.palette, self.tuned = [], {}      # its colours, tuned values
        self.lib_stale = False     # a spool was changed: read them again
        self.draft = None          # new spool: (slot, profile, colour, back)
        self.picked = None         # colour tapped and not saved yet
        self.objects = {}          # the parts of the print (exclude_object)
        self.part = None           # the one to skip
        self.messages = []         # the printer's console
        self.wifi, self.wifi_status = hs.Wifi(), {}
        self.settings = {}         # configfile settings (calibration card)
        self.lock_until = 0.       # taps ignored until (page change)
        self.file_page = 0
        self.step = 10.
        self.prefs = hs.load_prefs()
        self.pref_lock = threading.Lock()
        # The last max flow test: [its stamp, slot, filament, colour]
        self.flow_of = list(self.prefs.get("flow_of") or [None] * 4)
        self.buttons = []
        self.dirty = True
        self.asleep = None         # not known: a new start may find it off
        self.flash = None
        self.ip = "?"
        self.alert = None          # the printer's message for this pause
        self.fb = os.open(hs.FB, os.O_RDWR)
        self.thumbs = Thumbs(self)
        self.eta = Eta(lambda: self.cfg.get("screen", "moonraker"))
        self.apply_config()

    # --- look ------------------------------------------------------------
    def apply_config(self):
        c = self.cfg
        self.col = {k: hs.hex_rgb(c.get("theme", k)) for k in (
            "background", "panel", "panel_edge", "button", "accent", "text",
            "muted", "ok", "warn", "error")}
        scale = c.num("theme", "font_scale")
        self.fonts, self.words, self.wide = {}, {}, {}
        for name, size in (("s", 13), ("m", 16), ("l", 20), ("xl", 30),
                           ("xxl", 40)):
            try:
                self.fonts[name] = ImageFont.truetype(
                    c.get("theme", "font"), int(size * scale))
            except OSError:
                self.fonts[name] = ImageFont.load_default()
        self.dirty = True

    def materials(self):
        out = {}
        for name, value in self.cfg.cp.items("materials"):
            try:
                n, b = value.split("/")
                out[name.upper()] = (int(n), int(b))
            except ValueError:
                pass
        return out or {"PLA": (220, 60)}

    def length(self, font, s):
        """How wide s is, in pixels; measured once."""
        key = (font, s)
        w = self.wide.get(key)
        if w is None:
            if len(self.wide) >= 8 * KEEP_WORDS:
                self.wide.clear()
            w = self.wide[key] = self.fonts[font].getlength(s)
        return w

    def fit(self, s, font, width):
        if self.length(font, s) <= width:
            return s
        while s and self.length(font, s + "...") > width:
            s = s[:-1]
        return s + "..."

    def fit_middle(self, s, font, width):
        """Files of one job share a long start and differ at the end."""
        if self.length(font, s) <= width:
            return s
        keep = len(s) - 1
        while keep > 4 and self.length(font, 
                s[:keep - keep // 2] + "..." + s[-(keep // 2):]) > width:
            keep -= 1
        return s[:keep - keep // 2] + "..." + s[-(keep // 2):]

    # --- state helpers ---------------------------------------------------
    def state(self, st):
        return st.get("print_stats", {}).get("state") or "standby"

    def printing(self, st):
        return self.state(st) in ("printing", "paused")

    def doing(self, st):
        """What the printer is busy with outside a print, or what this
        screen has sent and is not done yet; None when it is free."""
        if self.job:
            return self.job[0]
        if (not self.printing(st)
                and st.get("idle_timeout", {}).get("state") == "Printing"):
            return "Working"
        return None

    def free(self, st):
        return not self.printing(st) and not self.doing(st)

    def print_error(self, st):
        """(file, message) of a print that failed, until OK is pressed or
        the printer does something else; None without one."""
        ps = st.get("print_stats", {})
        key = (ps.get("filename"), ps.get("message"))
        return key if self.state(st) == "error" and key != self.error_ack \
            else None

    def host(self):
        return external_host(self.cfg.get("screen", "moonraker"))

    def home(self, st):
        """Z not known: homing brings the nozzle down to the bed."""
        act = ("gcode", "G28", "Homed")
        if "z" in (st.get("toolhead", {}).get("homed_axes") or ""):
            return act
        return ("confirm", "Is the bed clear? The nozzle comes down to it.",
                act, "Home")

    def progress(self, st):
        p = st.get("display_status", {}).get("progress")
        if not p:
            p = st.get("virtual_sdcard", {}).get("progress") or 0.
        return float(p or 0.)

    def remaining(self, st):
        ps, vs = st.get("print_stats", {}), st.get("virtual_sdcard", {})
        self.eta.check(ps.get("filename") or "", vs.get("file_size"))
        rem = self.eta.remaining_min(ps.get("filename") or "",
                                     vs.get("file_position") or 0)
        if rem is not None:
            return rem * 60
        p, dur = self.progress(st), ps.get("print_duration") or 0
        if p > .02 and dur:
            return dur * (1 - p) / p
        return None

    def say(self, text, colour="text", secs=4.):
        self.notice = (text, colour, time.time() + secs)
        self.dirty = True

    def run(self, script, done=None, timeout=1800, job=None):
        """Run G-code in the background; errors come back as a notice.
        Klipper queues what it is sent, so a second tap would load twice or
        resume twice: one job at a time, and nothing twice."""
        with self.job_lock:
            if script in self.sent or (job and self.job):
                self.say("Still busy: %s" % (self.job or (job or "Working",)
                                             )[0].lower(), "warn", 2.)
                return
            self.sent.add(script)
            if job:
                self.job, self.job_at = (job, script), time.time()
        self.dirty = True

        def go():
            mr = Mr(self.cfg.get("screen", "moonraker"))
            try:
                mr.run_gcode(script, timeout=timeout)
                if script.startswith("CFS_SLOT") or "PA_CAL" in script:
                    self.lib_stale = True
                if done and done[0] == "@":
                    self.say(*self.result(mr, done[1:]))
                elif done:
                    self.say(done, "ok")
            except Exception as e:
                if not job and "timed out" in str(e):
                    self.say("The printer is busy: it does this as soon as "
                             "it can", "warn", 8.)
                else:
                    self.say(self.why(e), "error", 20.)
            finally:
                with self.job_lock:
                    self.sent.discard(script)
                    if self.job and self.job[1] == script:
                        self.job = None
                self.dirty = True
        threading.Thread(target=go, daemon=True).start()

    def result(self, mr, what):
        """What a load or a measurement came to, as say() wants it."""
        st = mr.query()
        if what == "load":
            words = "%s is loaded" % (self.record(st, "E").get("name")
                                      or "The filament")
            return words + (". Check the purge, then resume" if self.state(st)
                            == "paused" else ""), "ok", 8.
        if what == "pa":
            last = st.get("gcode_macro _PA_STATIC_SAVE", {}).get("last") or {}
            if last.get("saved"):
                return "Measured and saved: PA %.4f" % (
                    last.get("pa") or 0), "ok", 8.
            return "PA not saved: %s" % PA_REASONS.get(
                last.get("reason"), last.get("reason") or "no result"), \
                "warn", 20.
        last = st.get("hark_flow_cal", {}).get("last") or {}
        if last.get("cap"):
            return "Measured: max flow %.1f mm\u00b3/s" % last["cap"], "ok", 8.
        if last.get("at_least"):
            return "No limit found up to %g mm\u00b3/s" % last["at_least"], \
                "ok", 8.
        return "The max flow test gave no result", "warn", 20.

    @staticmethod
    def why(e):
        """An error as a sentence, not as Python's own words."""
        if isinstance(e, urllib.error.HTTPError):
            return "The printer said no (HTTP %d)" % e.code
        if isinstance(e, (urllib.error.URLError, OSError)):
            return "No answer from the printer (Moonraker)"
        return short_error(str(e)) or "It did not work"

    def post(self, path, text):
        """A restart or the emergency stop: say so only when it was taken."""
        def go():
            try:
                urllib.request.urlopen(urllib.request.Request(
                    self.cfg.get("screen", "moonraker").rstrip("/") + path,
                    data=b""), timeout=10).read()
                self.say(text, "warn", 6.)
            except Exception as e:
                self.say(self.why(e), "error", 20.)
        threading.Thread(target=go, daemon=True).start()

    def jog(self, axis, sign):
        """One move at a time, from where the last one ended, and never past
        the ends. Steps of 1 mm or more stop 1 mm above the bed."""
        with self.job_lock:
            if self.jogs >= 3:
                return
            self.jogs += 1
        step = self.step

        def go():
            mr = Mr(self.cfg.get("screen", "moonraker"))
            i = "XYZ".index(axis)
            try:
                with self.jog_lock:
                    th = mr.query().get("toolhead", {})
                    at = th["position"][i]
                    low, high = th["axis_minimum"][i], th["axis_maximum"][i]
                    if axis == "Z":
                        low = max(low, 1. if step >= 1 else 0.)
                    to = at + sign * step
                    to = max(to, min(low, at)) if sign < 0 else \
                        min(to, max(high, at))
                    if abs(to - at) < .01:
                        self.say("%s is at its %s" % (axis, "end" if axis
                                 != "Z" or sign > 0 else "lowest for this "
                                 "step"), "muted")
                        return
                    try:
                        mr.run_gcode("G91\nG1 %s%.2f F%d\nG90" % (
                            axis, to - at, 600 if axis == "Z" else 6000),
                            timeout=120)
                    except Exception:
                        # Klipper stops at the failed line, before the G90
                        mr.run_gcode("G90", timeout=30)
                        raise
            except Exception as e:
                self.say(self.why(e), "error", 20.)
            finally:
                with self.job_lock:
                    self.jogs -= 1
                    self.jog_at = time.time()
        threading.Thread(target=go, daemon=True).start()

    # --- parts of a page --------------------------------------------------
    def text(self, d, xy, s, font="m", color="text", anchor="la",
             width=None):
        if width:
            s = self.fit(s, font, width)
        # Most words are the same on every redraw, and drawing letters is
        # nearly all of the work: keep them
        key = (font, s, anchor)
        kept = self.words.get(key)
        if kept is None:
            f = self.fonts[font]
            x0, y0, x1, y1 = d.textbbox((0, 0), s, font=f, anchor=anchor)
            x0, y0 = int(math.floor(x0)), int(math.floor(y0))
            m = Image.new("L", (max(1, int(math.ceil(x1)) - x0),
                                max(1, int(math.ceil(y1)) - y0)), 0)
            ImageDraw.Draw(m).text((-x0, -y0), s, font=f, fill=255,
                                   anchor=anchor)
            if len(self.words) >= KEEP_WORDS:
                self.words.clear()
            kept = self.words[key] = (m, x0, y0)
        m, x0, y0 = kept
        self.img.paste(self.col.get(color, color),
                       (int(xy[0]) + x0, int(xy[1]) + y0), m)

    def icon(self, name, cx, cy, size, color="text"):
        """An icon with its middle at cx, cy."""
        m = icons.mask(name, size)
        self.img.paste(self.col.get(color, color),
                       (int(cx - size / 2), int(cy - size / 2)), m)

    def box(self, d, rect, action=None, fill="panel", edge=None, width=1,
            radius=9):
        """A rounded box; with an action it is a button, and lights up for a
        moment when it is tapped."""
        fill = self.col.get(fill, fill)
        if action and self.flash and self.flash[0] == rect \
                and time.time() - self.flash[1] < .25:
            fill = hs.mix(fill, (255, 255, 255), .35)
        d.rounded_rectangle(rect, radius, fill=fill, outline=self.col.get(
            edge, edge), width=width)
        if action:
            self.buttons.append((rect, action))

    def button(self, d, rect, label, action, kind="panel", icon=None,
               sub=None, enabled=True, stack=False):
        """kind: panel, go (the main one), ok, warn, danger, flat. stack puts
        the icon above the word."""
        c = self.col
        fill, ink, edge = {
            "panel": ("button", "text", None), "go": ("accent", "text", None),
            "ok": ("ok", "background", None),
            "warn": ("warn", "background", None),
            "danger": (hs.mix(c["error"], c["background"], .74), "text",
                       "error"),
            "flat": ("panel", "text", "panel_edge")}[kind]
        soft = "muted" if kind in ("panel", "flat") else ink
        if not enabled:
            fill = hs.mix(c["panel"], c["background"], .4)
            ink = soft = hs.mix(c["muted"], c["background"], .5)
            edge = None
        self.box(d, rect, action if enabled else None, fill, edge)
        x0, y0, x1, y1 = rect
        cx, cy, room = (x0 + x1) // 2, (y0 + y1) // 2, x1 - x0 - 6
        if icon and not label:
            self.icon(icon, cx, cy, 22, ink)
            return
        if stack:
            up = 14 if sub else 9
            self.icon(icon, cx, cy - up, 22, ink)
            self.text(d, (cx, cy + (7 if sub else 14)), label, "s", ink,
                      "mm", room)
            if sub:
                self.text(d, (cx, cy + 21), sub, "s", soft, "mm", room)
            return
        lead = 24 if icon else 0
        font = "m" if self.length("m", label) + lead <= room else "s"
        up = 8 if sub else 0
        if icon:
            wide = min(room, self.length(font, label) + lead)
            self.icon(icon, cx - wide / 2 + 9, cy - up, 18, ink)
        self.text(d, (cx + lead // 2, cy - up), label, font, ink, "mm",
                  room - lead)
        if sub:
            self.text(d, (cx, cy + 10), sub, "s", soft, "mm", room)

    @staticmethod
    def cells(box, cols, rows, gap=6):
        """The rectangles of a grid, row by row."""
        x0, y0, x1, y1 = box
        w = (x1 - x0 - gap * (cols - 1)) / cols
        h = (y1 - y0 - gap * (rows - 1)) / rows
        return [(int(x0 + c * (w + gap)), int(y0 + r * (h + gap)),
                 int(x0 + c * (w + gap) + w), int(y0 + r * (h + gap) + h))
                for r in range(rows) for c in range(cols)]

    def tile(self, d, rect, label, value, action=None, color="text"):
        """A small label with its value under it."""
        self.box(d, rect, action)
        x0, y0, x1, y1 = rect
        mid, up = (y0 + y1) // 2, min(12, (y1 - y0) // 4)
        self.text(d, (x0 + 9, mid - up), label, "s", "muted", "lm",
                  x1 - x0 - 12)
        self.text(d, (x0 + 9, mid + up - 2), value, "m",
                  color if action or color != "text" else "muted", "lm",
                  x1 - x0 - 12)

    def row(self, d, rect, label, action, icon=None, value=None, sub=None,
            toggle=None, swatch=None, color="muted", enabled=True):
        """A line of a list: something to open, or a switch."""
        self.box(d, rect, action if enabled else None)
        x0, y0, x1, y1 = rect
        cy, x, ink = (y0 + y1) // 2, x0 + 10, "text" if enabled else "muted"
        if icon:
            self.icon(icon, x + 9, cy, 20, ink)
            x += 28
        if swatch is not None:
            self.swatch(d, (x, cy - 10, x + 20, cy + 10), swatch)
            x += 28
        if toggle is not None:
            end = x1 - 54
            on = self.col["accent" if toggle else "button"]
            if not enabled:
                on = hs.mix(on, self.col["background"], .5)
            d.rounded_rectangle((x1 - 48, cy - 12, x1 - 8, cy + 12), 12,
                                fill=on)
            kx = x1 - 20 if toggle else x1 - 36
            d.ellipse((kx - 9, cy - 9, kx + 9, cy + 9), fill=self.col[ink])
        else:
            end = x1 - 24
            if enabled:
                self.icon("next", x1 - 13, cy, 16, "muted")
        if value:
            value = self.fit(value, "s", (end - x) * 2 // 3)
            self.text(d, (end, cy), value, "s", color, "rm")
            end -= int(self.length("s", value)) + 6
        if sub:
            self.text(d, (x, cy - 9), label, "s", ink, "lm", end - x)
            self.text(d, (x, cy + 8), sub, "s", "muted", "lm", end - x)
        else:
            font = "m" if self.length("m", label) <= end - x else "s"
            self.text(d, (x, cy), label, font, ink, "lm", end - x)

    def pager(self, d, page, pages, action):
        """Up and down at the right edge; action(page) opens one. Returns the
        box that is left for the list."""
        x0, y0, x1, y1 = BODY
        if pages <= 1:
            return BODY
        mid = (y0 + y1) // 2
        self.button(d, (x1 - 44, y0, x1, mid - 13), "", action(page - 1),
                    icon="up", enabled=page > 0)
        self.text(d, (x1 - 22, mid), "%d/%d" % (page + 1, pages), "s",
                  "muted", "mm")
        self.button(d, (x1 - 44, mid + 13, x1, y1), "", action(page + 1),
                    icon="down", enabled=page + 1 < pages)
        return (x0, y0, x1 - 50, y1)

    def swatch(self, d, rect, hexval, radius=5, edge=None):
        rgb = colour_rgb(hexval)
        # Black filament on a dark page needs an edge that shows
        d.rounded_rectangle(
            rect, radius, fill=rgb or self.col["background"],
            outline=edge or (self.col["panel_edge"] if rgb is None else
                             self.col["muted"] if max(rgb) < 100 else None),
            width=3 if edge else 1)

    def spool(self, cx, cy, radius, hexval):
        self.img.paste(icons.spool_picture(
            radius, colour_rgb(hexval), self.col["panel"],
            self.col["panel_edge"]), (cx - radius, cy - radius))

    def bar(self, d, rect, share, color="accent"):
        x0, y0, x1, y1 = rect
        d.rounded_rectangle(rect, 4, fill=self.col["button"])
        if share > 0:
            d.rounded_rectangle((x0, y0, x0 + max(8, int(
                (x1 - x0) * min(1., share))), y1), 4, fill=self.col[color])

    def picture(self, d, rect, filename, size):
        self.box(d, rect)
        thumb = self.thumbs.get(filename, size) if filename else None
        if thumb is not None:
            self.img.paste(thumb, ((rect[0] + rect[2] - thumb.width) // 2,
                                   (rect[1] + rect[3] - thumb.height) // 2),
                           thumb if thumb.mode == "RGBA" else None)

    def paragraph(self, d, x, y, s, width, lines=9, color="text", step=16):
        """Wrapped small text; returns where the next line would go."""
        rows = self.wrap(s, "s", width)
        if len(rows) > lines:
            rows = rows[:lines - 1] + [self.fit(" ".join(rows[lines - 1:]),
                                                "s", width)]
        for i, line in enumerate(rows):
            self.text(d, (x, y + i * step), line, "s", color, "lm")
        return y + len(rows) * step

    def head(self, d, title, back=None, right=None, color="text"):
        """The line at the top: a way back, what this page is, and the
        temperatures (or what the page wants there)."""
        x = BODY[0] + 3
        if back:
            self.box(d, (BODY[0] - 2, 2, BODY[0] + 40, HEAD_H - 2), back,
                     radius=7)
            self.icon("back", BODY[0] + 19, HEAD_H // 2, 18)
            x = BODY[0] + 48
        if right is None:
            e, b = self.st.get("extruder"), self.st.get("heater_bed")
            right = "" if not e or not b else "%d\u00b0  %d\u00b0" % (
                round(e.get("temperature") or 0),
                round(b.get("temperature") or 0))
        end = W - 8
        if right:
            self.text(d, (end, HEAD_H // 2), right, "s", "muted", "rm")
            end -= int(self.length("s", right)) + 8
        self.text(d, (x, HEAD_H // 2), title, "m", color, "lm", end - x)

    # --- drawing ---------------------------------------------------------
    def frame(self, st, err):
        img = Image.new("RGB", (W, H), self.col["background"])
        self.img, self.st = img, st
        d = ImageDraw.Draw(img)
        self.buttons = []
        name, _, arg = (self.sub or "").partition(":")
        if self.page == "files" and self.sub:
            name, arg = "file", self.sub
        self.draw_rail(d)
        page = getattr(self, "draw_%s" % self.PAGES.get(
            (self.page, name), self.page))
        if err and not (self.page == "machine" and name in (
                "", "screen", "wifi", "printer", "messages")
                or self.page == "files" and st):
            self.draw_error(d, err)
        elif self.page in ("status", "filament") and not name \
                and self.doing(st) and not self.printing(st):
            self.draw_busy(d, st)
        elif arg:
            page(d, st, err, *arg.split(":")) if name != "file" else page(
                d, st, err, arg)
        else:
            page(d, st, err)
        if self.notice and time.time() < self.notice[2]:
            self.draw_notice(d)
        pick = self.calib_pick(st)
        if self.kb:
            self.draw_keyboard(d)
        elif self.confirm:
            self.draw_confirm(img)
        elif self.edit:
            self.draw_edit(img)
        elif pick:
            self.draw_calib_pick(img, pick)
        return img

    # (page, first word of sub) -> draw_...; the page itself otherwise
    PAGES = {
        ("status", "zadjust"): "zadjust", ("status", "tune"): "tune",
        ("status", "skip"): "skip", ("files", "file"): "file",
        ("filament", "slot"): "slot", ("filament", "types"): "types",
        ("filament", "recent"): "recent", ("filament", "brands"): "brands",
        ("filament", "prof"): "profiles", ("filament", "colour"): "colours",
        ("filament", "set"): "settings", ("filament", "measure"): "measure",
        ("filament", "calib"): "calib", ("control", "move"): "move",
        ("control", "heat"): "heat", ("control", "fan"): "fan",
        ("control", "bed"): "bed", ("machine", "options"): "options",
        ("machine", "wifi"): "wifi", ("machine", "screen"): "screen",
        ("machine", "printer"): "printer", ("machine", "cal"): "cal",
        ("machine", "messages"): "messages"}

    def draw_rail(self, d):
        d.rectangle((0, 0, RAIL_W - 1, H), fill=self.col["panel"])
        for i, (page, name) in enumerate(TABS):
            y, on = i * 48, page == self.page
            rect = (0, y, RAIL_W - 1, y + 47)
            if on:
                d.rounded_rectangle((3, y + 3, RAIL_W - 4, y + 44), 9,
                                    fill=self.col["accent"])
            self.icon(name, RAIL_W // 2, y + 24, 26,
                      "text" if on else "muted")
            self.buttons.append((rect, ("page", page)))

    def draw_notice(self, d):
        """Over the top of the page, away from the buttons at the bottom; a
        tap on it closes it."""
        text, colour = self.notice[:2]
        sign = {"ok": "check", "error": "warn", "warn": "warn"}.get(colour)
        left = 38 if sign else 14
        lines = self.wrap(text, "s", W - left - 18)[:5]
        rect = (4, 4, W - 4, max(44, 20 + 17 * len(lines)))
        edge = self.col.get(colour if colour != "text" else "muted",
                            self.col["muted"])
        d.rounded_rectangle(rect, 9, fill=hs.mix(
            edge, self.col["background"], .76), outline=edge, width=2)
        mid = (rect[1] + rect[3]) // 2
        if sign:
            self.icon(sign, 22, mid, 20, colour)
        y = mid - (len(lines) - 1) * 17 // 2
        for i, line in enumerate(lines):
            self.text(d, (left, y + i * 17), line, "s", "text", "lm")
        self.buttons.insert(0, (rect, ("close_notice",)))

    def heating(self, st):
        return any((h.get("target") or 0) - (h.get("temperature") or 0) > 3
                   for h in (st.get("extruder", {}), st.get("heater_bed", {})))

    def draw_error(self, d, err):
        up = starting(err)
        self.head(d, "Starting up" if up else "Printer not ready",
                  color="warn" if up else "error", right="")
        x0, y0, x1, y1 = BODY
        self.box(d, (x0, y0, x1, y1 - 52), edge="panel_edge" if up else
                 "error")
        self.icon("restart" if up else "warn", (x0 + x1) // 2, y0 + 26, 30,
                  "warn" if up else "error")
        why = ("The printer is starting. This takes about two minutes."
               if up else short_error(err))
        y = self.paragraph(d, x0 + 10, y0 + 56, why, x1 - x0 - 20, 6)
        if self.can_restart(err):
            self.button(d, (x0, y1 - 46, x1, y1), "Restart firmware",
                        ("gcode_post", "/printer/firmware_restart"), "go",
                        "restart")
        elif self.host():
            self.text(d, ((x0 + x1) // 2, y1 - 24),
                      "Klipper runs on the PC at %s" % self.host(), "s",
                      "muted", "mm")
        elif not up:
            self.paragraph(d, x0 + 10, y + 6, "It may come back by itself. "
                           "If not, switch the printer off and on.",
                           x1 - x0 - 20, 2, "muted")

    def can_restart(self, err):
        """A restart goes through Klipper, so it has to be there."""
        return err not in (LOST, NO_KLIPPER) and not starting(err)

    def wrap(self, s, font, width):
        """Lines no wider than width. A word that is too long by itself (a
        file name) is cut, after a - or _ when there is one."""
        lines, cur = [], ""
        for w in (s or "").split():
            t = (cur + " " + w).strip()
            if self.length(font, t) <= width:
                cur = t
                continue
            if cur:
                lines.append(cur)
            while self.length(font, w) > width:
                n = len(w) - 1
                while n > 1 and self.length(font, w[:n]) > width:
                    n -= 1
                cut = max(w.rfind(c, 0, n) for c in "-_.") + 1
                n = cut if cut > n // 2 else n
                lines.append(w[:n])
                w = w[n:]
            cur = w
        if cur:
            lines.append(cur)
        return lines

    def name_lines(self, path, font, width, count):
        """A file's name on count lines, its end always in sight: that is
        where the files of one job differ."""
        name = os.path.splitext(os.path.basename(path or ""))[0]
        lines = self.wrap(name.replace("_", " "), font, width)
        if len(lines) > count:
            rest = name.replace("_", " ")[
                len(" ".join(lines[:count - 1])):].strip()
            lines = lines[:count - 1] + [self.fit_middle(rest, font, width)]
        return lines

    @staticmethod
    def plain_name(path):
        return os.path.splitext(os.path.basename(path or ""))[0].replace(
            "_", " ")

    def stop_action(self):
        return ("confirm", "Stop at once? Motors and heaters go off, and "
                "Klipper needs a restart.", ("stop",), "Stop")

    def draw_busy(self, d, st):
        """Something is running outside a print: what, how far, and a way to
        stop it."""
        x0, y0, x1, y1 = BODY
        self.head(d, self.doing(st), color="warn")
        self.box(d, (x0, y0, x1, y1 - 52))
        e, b = st.get("extruder", {}), st.get("heater_bed", {})
        what, h = ("bed", b) if (b.get("target") or 0) - (
            b.get("temperature") or 0) > 3 and not (
            (e.get("target") or 0) - (e.get("temperature") or 0) > 3) \
            else ("nozzle", e)
        cur, tgt = h.get("temperature") or 0, h.get("target") or 0
        slot = self.slot_in_use(st)
        rec = self.record(st, slot)
        self.spool(x0 + 38, y0 + 42, 30, rec.get("color")
                   if rec.get("name") else None)
        self.text(d, (x0 + 82, y0 + 27), "%d\u00b0" % round(cur), "xl",
                  "text", "lm")
        self.text(d, (x0 + 82, y0 + 55), "%s, %s" % (
            what, "heating to %d\u00b0" % tgt if tgt - cur > 3 else
            "at %d\u00b0" % tgt if tgt else "heater off"), "s", "muted", "lm",
            x1 - x0 - 88)
        if tgt - cur > 3:
            self.bar(d, (x0 + 10, y0 + 80, x1 - 10, y0 + 88),
                     (cur - 20) / max(1., tgt - 20), "warn")
        if self.busy_line:
            self.paragraph(d, x0 + 10, y0 + 104, self.busy_line,
                           x1 - x0 - 20, 3)
        self.button(d, (x0, y1 - 46, x1, y1), "Stop now", self.stop_action(),
                    "danger", "stop")

    # --- home -------------------------------------------------------------
    def temp_tile(self, d, rect, name, heater, key):
        self.box(d, rect, ("goto", "control", "heat"))
        x0, y0, x1, y1 = rect
        cur, tgt = heater.get("temperature") or 0, heater.get("target") or 0
        mid = (y0 + y1) // 2
        self.icon(name, x0 + 17, mid, 22, "muted")
        self.text(d, (x0 + 33, mid), "%d\u00b0" % round(cur), "xl",
                  "warn" if tgt and abs(cur - tgt) > 3 else "text", "lm")
        self.text(d, (x1 - 7, mid + 5), "%d\u00b0" % tgt if tgt else "off",
                  "s", "text" if tgt else "muted", "rm")

    def draw_status(self, d, st, err=None):
        if self.printing(st):
            self.draw_printing(d, st)
            return
        x0, y0, x1, y1 = BODY
        failed = self.print_error(st)
        homed = st.get("toolhead", {}).get("homed_axes") == "xyz"
        state, name = self.state(st), ""
        if failed:
            line, colour = "Print error", "error"
        elif state == "complete":
            line, colour = "Finished", "ok"
            name = st.get("print_stats", {}).get("filename")
        elif state == "cancelled":
            line, colour = "Cancelled", "muted"
            name = st.get("print_stats", {}).get("filename")
        elif self.heating(st):
            line, colour = "Heating", "warn"
        else:
            line, colour = "Ready", "ok"
        self.head(d, line, right=self.host() or self.ip, color=colour)
        half = (x1 - x0 - 6) // 2
        self.temp_tile(d, (x0, y0, x0 + half, y0 + 48), "nozzle",
                       st.get("extruder", {}), "extruder")
        self.temp_tile(d, (x0 + half + 6, y0, x1, y0 + 48), "bed",
                       st.get("heater_bed", {}), "heater_bed")
        by, y = y1 - 46, y0 + 54
        if failed:
            self.box(d, (x0, y, x1, by - 6), edge="error")
            self.paragraph(d, x0 + 10, y + 15, short_error(failed[1])
                           or "The print stopped", x1 - x0 - 20, 6, "error")
            self.button(d, (x0, by, x0 + half, y1), "OK",
                        ("error_ok", failed), "go", "check")
            self.button(d, (x0 + half + 6, by, x1, y1), "Files",
                        ("page", "files"), icon="files")
            return
        if name:
            self.text(d, (x0 + 4, y + 7), self.fit_middle(
                self.plain_name(name), "s", x1 - x0 - 8), "s", "text", "lm")
            y += 20
        self.spool_card(d, (x0, y, x1, by - 6), st, self.slot_in_use(st),
                        ("page", "filament"))
        self.button(d, (x0, by, x1 - 112, y1), "Print a file",
                    ("page", "files"), "go", "files")
        self.button(d, (x1 - 106, by, x1 - 56, y1), "", self.home(st),
                    icon="home", kind="panel" if homed else "flat")
        self.light_button(d, (x1 - 50, by, x1, y1), st)

    def light_button(self, d, rect, st, label=""):
        on = bool(st.get("output_pin LED", {}).get("value"))
        self.button(d, rect, label, (
            "quick", "SET_PIN PIN=LED VALUE=%d" % (not on),
            "Light %s" % ("off" if on else "on")), "go" if on else "panel",
            "light", enabled="output_pin LED" in st, stack=bool(label))

    def slot_in_use(self, st):
        """The slot the nozzle is fed from: E is the spool holder. None with
        a CFS and nothing loaded."""
        if not self.cfs_ok(st):
            return "E"
        c = st.get("k2_cfs", {})
        return c.get("active_slot") or c.get("feed_slot")

    @staticmethod
    def record(st, slot):
        return st.get("hark_cfs_slots", {}).get("slots", {}).get(slot) or {}

    def slot_state(self, st, slot):
        """(words, colour) for where this slot's filament is."""
        rec = self.record(st, slot)
        if slot == "E":
            sw = st.get("filament_switch_sensor filament_sensor", {})
            has = sw.get("filament_detected")
            if not has and sw.get("enabled") is False:
                return "Its switch is off", "muted"
            return ("Loaded", "ok") if has else (
                "Not in the toolhead", "warn") if has is False else (
                "", "muted")
        c = st.get("k2_cfs", {})
        if slot == c.get("active_slot"):
            return "In the nozzle", "ok"
        if slot == c.get("feed_slot"):
            return "On its way", "warn"
        return ("In the CFS", "muted") if rec.get("loaded") else (
            "Empty", "muted")

    def spool_card(self, d, rect, st, slot, action=None):
        """The filament with its colour, temperatures and where it is."""
        self.box(d, rect, action)
        x0, y0, x1, y1 = rect
        rec = self.record(st, slot)
        name = rec.get("name") or rec.get("type")
        r, mid = min(30, (y1 - y0) // 2 - 5), (y0 + y1) // 2
        self.spool(x0 + 8 + r, mid, r, rec.get("color") if name else None)
        x, end = x0 + 16 + 2 * r, x1 - (24 if action else 8)
        if action:
            self.icon("next", x1 - 13, mid, 16, "muted")
        if not name:
            self.text(d, (x, mid - 9), "No filament in the nozzle"
                      if slot is None else "No spool set", "m", "text", "lm",
                      end - x)
            self.text(d, (x, mid + 10), "Tap to pick one" if action else
                      "Press New spool", "s", "muted", "lm", end - x)
            return
        words, colour = self.slot_state(st, slot)
        heat = "%d\u00b0 / %d\u00b0" % (rec.get("nozzle_temp") or 0,
                                        rec.get("bed_temp") or 0) \
            if rec.get("nozzle_temp") else ""
        pa = rec.get("pressure_advance") or 0
        three = y1 - y0 >= 62
        up = 19 if three else 9
        self.text(d, (x, mid - up), ("%s  " % slot if slot != "E" else "")
                  + name, "m" if self.length("m", name) + 20
                  <= end - x else "s", "text", "lm", end - x)
        if three:
            bits = [rec.get("type") or "", self.colour_word(
                rec.get("color")), heat]
            self.text(d, (x, mid + 1), "  ".join(b for b in bits if b), "s",
                      "muted", "lm", end - x)
            self.text(d, (x, mid + 21), words, "s", colour, "lm")
            if pa:
                self.text(d, (end, mid + 21), "PA %.3f" % pa, "s", "text",
                          "rm")
        else:
            self.text(d, (x, mid + 10), words, "s", colour, "lm")
            self.text(d, (end, mid + 10), heat, "s", "muted", "rm")

    # --- printing ---------------------------------------------------------
    def draw_printing(self, d, st):
        ps = st.get("print_stats", {})
        paused = self.state(st) == "paused"
        why = pause_text(st, self.alert) if paused else None
        doing = self.doing(st)
        self.head(d, doing or ("Paused" if paused else "Preparing print"
                               if not ps.get("print_duration") else
                               "Printing"),
                  color="warn" if paused or doing else "ok")
        x0, y0, x1, y1 = BODY
        by = y1 - 46
        if why:
            self.draw_pause(d, st, why)
            return
        fn, z = ps.get("filename") or "", 92
        self.picture(d, (x0, y0, x0 + z, y0 + z), fn, 84)
        x, p = x0 + z + 9, self.progress(st)
        self.text(d, (x, y0 + 15), "%d%%" % (p * 100), "xl", "text", "lm")
        info = ps.get("info") or {}
        if info.get("current_layer") and info.get("total_layer"):
            self.text(d, (x1 - 2, y0 + 8), "Layer", "s", "muted", "rm")
            self.text(d, (x1 - 2, y0 + 24), "%s / %s" % (
                info["current_layer"], info["total_layer"]), "s", "text",
                "rm")
        rem = self.remaining(st)
        if rem is not None:
            self.text(d, (x, y0 + 45), fmt_time(rem) + " left", "m", "text",
                      "lm")
            if not paused:
                self.text(d, (x, y0 + 63), "done at " + self.clock(rem), "s",
                          "muted", "lm")
        self.text(d, (x, y0 + 83), self.fit_middle(
            self.plain_name(fn), "s", x1 - x), "s", "muted", "lm")
        self.bar(d, (x0, y0 + z + 7, x1, y0 + z + 15), p,
                 "warn" if paused else "accent")
        self.loaded_line(d, st, (x0 + 2, y0 + z + 31), x1 - x0 - 4)
        a, b, c = self.cells((x0, by, x1, y1), 3, 1)
        self.button(d, a, "Resume" if paused else "Pause",
                    ("gcode", "RESUME" if paused else "PAUSE", None),
                    "ok" if paused else "panel",
                    "play" if paused else "pause", enabled=not self.job)
        self.button(d, b, "Tune", ("sub", "tune"), icon="control")
        # Cancel on the far side, away from Pause
        self.cancel_button(d, c)

    def clock(self, secs):
        t = time.localtime(time.time() + secs)
        return time.strftime("%H:%M" if secs < 72000 else "%a %H:%M", t)

    def cancel_button(self, d, rect):
        self.button(d, rect, "Cancel", (
            "confirm", "Cancel this print?",
            ("gcode", "CANCEL_PRINT", "Print cancelled"), "Cancel it"),
            "danger", "cross")

    def draw_pause(self, d, st, why):
        """Paused by the printer: what happened, and what to do about it."""
        x0, y0, x1, y1 = BODY
        self.box(d, (x0, y0, x1, y1 - 104), fill=hs.mix(
            self.col["warn"], self.col["background"], .87), edge="warn")
        self.icon("warn", x0 + 21, y0 + 22, 26, "warn")
        lines = self.wrap(why[0], "m", x1 - x0 - 54)[:2]
        for i, line in enumerate(lines):
            self.text(d, (x0 + 42, y0 + (22 if len(lines) == 1 else 14)
                          + i * 18), line, "m", "text", "lm")
        self.paragraph(d, x0 + 12, y0 + 55, why[1], x1 - x0 - 24, 3)
        top = (x0, y1 - 98, x1, y1 - 52)
        look = self.alert and why[0].startswith("Did fresh")
        ran = "hand_load" in str(st.get("gcode_macro _HI_RUNOUT")) and st[
            "gcode_macro _HI_RUNOUT"].get("hand_load") \
            and not st.get("k2_cfs", {}).get("fitted")
        resume = ("gcode", "RESUME", None)
        if look:
            yes, no = self.cells(top, 2, 1)
            self.button(d, yes, "Yes, print on", resume, "ok",
                        enabled=not self.job)
            act, ok = self.load_action(st, "E")
            self.button(d, no, "No, load again", act, enabled=ok)
        else:
            # RESUME refuses without filament at the switch
            has = self.cfs_ok(st) or self.slot_state(st, "E")[1] != "warn"
            self.button(d, top, "Waiting for filament" if not has else
                        "Load and purge" if ran else "Resume",
                        resume, "ok", "load" if ran else "play",
                        enabled=has and not self.job)
        a, b, c = self.cells((x0, y1 - 46, x1, y1), 3, 1)
        self.button(d, a, "Spool", ("page", "filament"), icon="spool")
        self.button(d, b, "Tune", ("sub", "tune"), icon="control")
        self.cancel_button(d, c)

    def loaded_line(self, d, st, xy, width):
        """The filament in use with its colour: "B  Hyper PETG  PA 0.066"."""
        x, y = xy
        slot = self.slot_in_use(st)
        if not slot or (slot == "E" and self.slot_state(st, slot)[1]
                        == "warn"):
            self.text(d, (x, y), "No filament at the toolhead" if slot else
                      "No CFS slot in the nozzle", "s", "warn", "lm", width)
            return
        rec = self.record(st, slot)
        label = rec.get("name") or rec.get("type") or ""
        if not label:
            return
        self.swatch(d, (x, y - 8, x + 16, y + 8), rec.get("color"), 4)
        pa = st.get("extruder", {}).get("pressure_advance")
        self.text(d, (x + 24, y), ("%s  " % slot if slot != "E" else "")
                  + label + ("   PA %.3f" % pa if pa else ""), "s", "text",
                  "lm", width - 24)

    def draw_tune(self, d, st, err=None):
        """Changes to the print that is running; the file and the spool keep
        their own values."""
        on, paused = self.printing(st), self.state(st) == "paused"
        self.head(d, "Tune print", ("sub", None), "%d%%" % (
            self.progress(st) * 100) if on else None)
        cells = self.cells(BODY, 3, 3)
        live = self.z_values(st)
        self.tile(d, cells[0], "Z height", "%+.3f" % (
            live[0] if live[3] is None else live[3]), ("sub", "zadjust"))
        for rect, key in zip(cells[1:], ("speed", "flow", "nozzle", "bed",
                                         "fan", "pa")):
            spec = self.live_spec(key, st)
            # A paused nozzle waits cooled down; Resume heats it again
            open_ = on and not (paused and key in ("nozzle", "fan"))
            self.tile(d, rect, spec["short"], spec["fmt"] % spec["value"],
                      ("edit", spec) if open_ else None)
        self.button(d, cells[7], "Skip part", ("sub", "skip"), icon="skip",
                    stack=True, enabled=on)
        self.light_button(d, cells[8], st, "Light")

    def live_spec(self, key, st):
        """What a box to change this value while running needs."""
        gm, e = st.get("gcode_move", {}), st.get("extruder", {})
        pct = lambda v: int(round((v or 0) * 100))
        heat = lambda h: int(st.get(h, {}).get("target") or 0)
        spec = {
            "speed": ("Print speed", "Speed", "%d%%", pct(
                gm.get("speed_factor", 1)), 10, 300, (5, 10, 25), "M220 S%d",
                "Of the speeds in the file"),
            "flow": ("Flow", "Flow", "%d%%", pct(gm.get("extrude_factor", 1)),
                     50, 150, (1, 2, 5), "M221 S%d", "For this print only"),
            "nozzle": ("Nozzle temperature", "Nozzle", "%d\u00b0",
                       heat("extruder"), 0, 300, (1, 5, 10), "M104 S%d",
                       "0 is off"),
            "bed": ("Bed temperature", "Bed", "%d\u00b0", heat("heater_bed"),
                    0, 110, (1, 5, 10), "M140 S%d", "0 is off"),
            "fan": ("Part fan", "Fan", "%d%%", pct(
                st.get("fan", {}).get("speed")), 0, 100, (5, 10, 25), None,
                "Until the file changes it" if self.printing(st) else ""),
            "pa": ("Pressure advance", "PA", "%.3f", round(float(
                e.get("pressure_advance") or 0), 4), 0., .2, (.001, .005,
                .01), "SET_PRESSURE_ADVANCE ADVANCE=%.4f",
                "For this print only"),
        }[key]
        title, short, fmt, value, low, high, steps, code, note = spec
        rec, start = self.record(st, self.slot_in_use(st)), None
        if key == "nozzle":
            start = int(rec.get("nozzle_temp") or 0) or 220
            if self.printing(st):          # colder than this stops the print
                low, note = 170, "Until the file changes it"
        elif key == "bed":
            start = int(rec.get("bed_temp") or 0) or 60

        def make(v):
            # M106 is changed on the Hi (it halves); M106.1 is the real speed
            script = "M106.1 S%d" % round(v * 2.55) if key == "fan" \
                else code % v
            return ("quick", script, "%s: %s" % (short, fmt % v))
        return {"id": key, "title": title, "short": short, "fmt": fmt,
                "value": value, "low": low, "high": high, "steps": steps,
                "note": note, "from": start, "make": make}

    def draw_skip(self, d, st, err=None, page="0"):
        """Leave one part out and print the rest on."""
        self.head(d, "Skip a part", ("sub", "tune"))
        x0, y0, x1, y1 = BODY
        parts = self.objects.get("objects") or []
        gone = self.objects.get("excluded_objects") or []
        now = self.objects.get("current_object")
        if len(parts) < 2 or not self.printing(st):
            self.box(d, (x0, y0, x1, y1))
            self.paragraph(
                d, x0 + 12, y0 + 40, "Reading the parts..." if not
                self.objects and self.printing(st) else
                "Only one part to print: there is nothing to skip."
                if len(parts) == 1 else "This file does not say where its "
                "parts are. Switch on Label objects in the slicer.",
                x1 - x0 - 24)
            return
        z = 128
        self.box(d, (x0, y0, x0 + z, y0 + z))
        th = st.get("toolhead", {})
        size = [max(1., (th.get("axis_maximum") or [260, 260])[i]
                    or 260.) for i in (0, 1)]
        size = [min(s, 260.) for s in size]
        at = lambda px, py: (
            int(x0 + 5 + min(max(px / size[0], 0), 1) * (z - 10)),
            int(y0 + z - 5 - min(max(py / size[1], 0), 1) * (z - 10)))
        for i, o in enumerate(parts):
            name = o.get("name")
            pts = [at(*p[:2]) for p in o.get("polygon") or []]
            fill = ("error" if name in gone else "accent" if name
                    == self.part else "ok" if name == now else "button")
            if len(pts) > 2:
                d.polygon(pts, fill=self.col[fill],
                          outline=self.col["muted"])
            centre = o.get("center") or (o.get("polygon") or [[0, 0]])[0]
            cx, cy = at(*centre[:2])
            self.text(d, (cx, cy), str(i + 1), "s", "text", "mm")
            if name not in gone:
                xs = [p[0] for p in pts] or [cx]
                ys = [p[1] for p in pts] or [cy]
                self.buttons.append(((min(xs), min(ys), max(xs), max(ys)),
                                     ("part", name)))
        per, page = 4, int(page)
        pages = (len(parts) + per - 1) // per
        page = min(page, pages - 1)
        lx = x0 + z + 6
        for rect, (i, o) in zip(self.cells((lx, y0, x1, y0 + z), 1, per, 4),
                                list(enumerate(parts))[page * per:]):
            name = o.get("name") or "?"
            out = name in gone
            self.box(d, rect, None if out else ("part", name),
                     "accent" if name == self.part else "panel")
            self.text(d, (rect[0] + 7, (rect[1] + rect[3]) // 2),
                      "%d  %s" % (i + 1, "skipped" if out else self.fit_middle(
                          name.replace("_", " "), "s",
                          rect[2] - rect[0] - 28)), "s",
                      "muted" if out else "text", "lm")
        y = y0 + z + 6
        if pages > 1:
            self.button(d, (x0, y, x0 + 60, y1), "%d/%d" % (page + 1, pages),
                        ("sub", "skip:%d" % ((page + 1) % pages)),
                        icon="next", stack=True)
        names = [o.get("name") for o in parts]
        ok = self.part in names and self.part not in gone
        nr = names.index(self.part) + 1 if ok else 0
        self.button(d, (x0 + 66 if pages > 1 else x0, y, x1, y1),
                    "Skip part %d" % nr if ok else "Tap a part first",
                    ("confirm", "Skip part %d for good? The others print on."
                     % nr, ("quick", "EXCLUDE_OBJECT NAME=%s" % self.part,
                            "Part %d is skipped" % nr), "Skip it"),
                    "danger", "skip", enabled=ok)

    def hot_comp(self, st):
        """What START_PRINT lowers the nozzle by for this print: hot_z_comp
        plus the filament's own hot_z_material. None while the file's
        filament is not known."""
        sp = st.get("gcode_macro START_PRINT", {})
        hot = float(sp.get("hot_z_comp") or 0.)
        extra = sp.get("hot_z_material") or {}
        if not extra:
            return hot
        meta = self.thumbs.metadata(
            st.get("print_stats", {}).get("filename") or "")
        kinds = [f["type"] for f in hs.file_filaments(meta or {})]
        if not kinds or not kinds[0]:
            return None
        for kind, z in extra.items():      # as the macro: the last match
            if kinds[0].startswith(str(kind).upper()):
                hot = float(sp.get("hot_z_comp") or 0.) + float(z)
        return hot

    def z_values(self, st):
        """(live offset, saved z_offset, hot compensation, value to save)."""
        sp = st.get("gcode_macro START_PRINT", {})
        ho = st.get("gcode_move", {}).get("homing_origin") or [0, 0, 0]
        live = float(ho[2] if len(ho) > 2 else 0.)
        hot = self.hot_comp(st)
        saved = float(sp.get("z_offset") or 0.)
        return live, saved, hot, (None if hot is None
                                  else round(live + hot, 3))

    def draw_zadjust(self, d, st, err=None):
        """Babystep the nozzle while printing; Save keeps it for every
        print (START_PRINT applies Z = -hot compensation + z_offset)."""
        self.head(d, "Z height", ("sub", "tune"))
        x0, y0, x1, y1 = BODY
        busy = self.printing(st)
        # not while paused: RESUME restores the G-code state saved at the
        # pause, offset included, so a step made then would be undone
        stepping = self.state(st) == "printing"
        live, saved, hot, new = self.z_values(st)
        self.box(d, (x0, y0, x1, y0 + 54))
        self.text(d, (x0 + 10, y0 + 27), "%+.3f" % (
            live if new is None else new), "xl", "text", "lm")
        same = new is not None and abs(saved - new) < 5e-4
        self.text(d, (x1 - 10, y0 + 18), "saved" if same else
                  "saved is %+.3f" % saved, "s", "ok" if same else "warn",
                  "rm")
        if hot:
            self.text(d, (x1 - 10, y0 + 36), "hot nozzle %+.3f" % -hot, "s",
                      "muted", "rm")
        for rect, step in zip(self.cells((x0, y0 + 60, x1, y0 + 116), 4, 1),
                              Z_STEPS):
            self.button(d, rect, "%+.2f" % step, ("z_step", step),
                        sub="closer" if step < 0 else "higher",
                        enabled=stepping)
        self.text(d, ((x0 + x1) // 2, y0 + 137), "Paused: resume to adjust"
                  if busy and not stepping else "Only while printing"
                  if not busy else "Watch the first layer, then save", "s",
                  "muted", "mm")
        can = busy and new is not None and not same
        self.button(d, (x0, y1 - 46, x1, y1),
                    "Save %+.3f" % new if can else "Save",
                    ("confirm", "Save Z offset %+.3f for future prints?"
                     % (new or 0.), ("z_save",), "Save"), "go", "check",
                    enabled=can)

    # --- files -------------------------------------------------------------
    def draw_files(self, d, st, err=None):
        files = self.files
        pages = max(1, (len(files) + ROWS - 1) // ROWS)
        self.file_page = min(self.file_page, pages - 1)
        self.head(d, "Print files")
        x0, y0, x1, y1 = self.pager(d, self.file_page, pages, lambda p: (
            "files_page", p - self.file_page))
        if not files:
            self.box(d, BODY)
            self.text(d, ((x0 + x1) // 2, 120), "No print files"
                      if self.files_known else "Reading the print files...",
                      "s", "muted", "mm")
        for rect, (path, mtime, _) in zip(
                self.cells((x0, y0, x1, y1), 1, ROWS, 5),
                files[self.file_page * ROWS:(self.file_page + 1) * ROWS]):
            self.box(d, rect, ("file", path))
            th, cy = rect[3] - rect[1] - 6, (rect[1] + rect[3]) // 2
            thumb = self.thumbs.get(path, th)
            if thumb is not None:
                self.img.paste(thumb, (x0 + 3 + (th - thumb.width) // 2,
                                       cy - thumb.height // 2),
                               thumb if thumb.mode == "RGBA" else None)
            x = x0 + th + 9
            self.text(d, (x, cy - 9), self.fit_middle(
                self.plain_name(path), "s", x1 - x - 5), "s", "text", "lm")
            meta = self.thumbs.metadata(path) or {}
            sub = [ago(mtime)]
            if meta.get("estimated_time"):
                sub.insert(0, fmt_time(meta["estimated_time"]))
            self.text(d, (x, cy + 8), "   ".join(sub), "s", "muted", "lm")

    def file_kinds(self, meta):
        kinds = []
        for f in hs.file_filaments(meta):
            if f["type"] and f["type"] not in kinds:
                kinds.append(f["type"])
        return kinds

    def file_warning(self, st, meta):
        """What is wrong with starting this file now, or None."""
        if self.cfs_ok(st):
            return None
        if self.slot_state(st, "E")[1] == "warn":
            return "No filament at the toolhead", "Tap to load some"
        rec, kinds = self.record(st, "E"), self.file_kinds(meta)
        if rec.get("type") and kinds and family(kinds[0]) != family(
                rec["type"]):
            return ("File is %s, spool is %s" % (kinds[0], rec["type"]),
                    "Tap to change the spool")
        return None

    def draw_file(self, d, st, err, path):
        meta = self.thumbs.metadata(path) or {}
        self.head(d, "Print this file", ("sub", None), "")
        x0, y0, x1, y1 = BODY
        by, wrong = y1 - 46, None if err else self.file_warning(st, meta)
        for i, line in enumerate(self.name_lines(path, "s", x1 - x0 - 6, 2)):
            self.text(d, (x0 + 3, y0 + 6 + i * 15), line, "s", "text", "lm")
        y = y0 + 33
        z = by - 6 - y - (46 if wrong else 0)
        self.picture(d, (x0, y, x0 + 100, y + z), path, min(z, 100) - 8)
        rows = []
        if meta.get("estimated_time"):
            rows.append(("Time", fmt_time(meta["estimated_time"])))
        if meta.get("filament_weight_total"):
            rows.append(("Weight", "%.0f g" % meta["filament_weight_total"]))
        kinds = self.file_kinds(meta)
        if kinds:
            rows.append(("Filament", ", ".join(kinds)))
        if meta.get("first_layer_extr_temp"):
            rows.append(("Heat", "%d\u00b0 / %d\u00b0" % (
                meta["first_layer_extr_temp"],
                meta.get("first_layer_bed_temp") or 0)))
        if meta.get("layer_height"):
            rows.append(("Layer", "%.2f mm" % meta["layer_height"]))
        step = 20 if z >= 100 else 21
        for i, (k, v) in enumerate(rows[:z // max(19, step)]):
            self.text(d, (x0 + 110, y + 8 + i * step), k, "s", "muted", "lm")
            self.text(d, (x1 - 2, y + 8 + i * step), v, "s", "text", "rm",
                      x1 - x0 - 172)
        if wrong:
            rect = (x0, by - 46, x1, by - 6)
            self.box(d, rect, ("goto", "filament", None if "load" in wrong[1]
                               else "types:E:0"), hs.mix(
                self.col["warn"], self.col["background"], .82), "warn")
            self.icon("warn", x0 + 19, by - 26, 22, "warn")
            self.text(d, (x0 + 37, by - 34), wrong[0], "s", "text", "lm",
                      x1 - x0 - 42)
            self.text(d, (x0 + 37, by - 17), wrong[1], "s", "muted", "lm")
        running = self.printing(st) and st.get("print_stats", {}).get(
            "filename") == path
        self.button(d, (x0, by, x0 + 50, y1), "", (
            "confirm", "Delete this file from the printer? This cannot be "
            "undone.", ("delete", path), "Delete"), icon="trash",
            enabled=not err and not running)
        ask = "Bed clear? Start this print?"
        if wrong:
            ask = wrong[0] + ". Start this print anyway?"
        if meta.get("estimated_time") and not wrong:
            ask += " It takes %s." % fmt_time(meta["estimated_time"])
        self.button(d, (x0 + 56, by, x1, y1), "Not ready" if err else
                    "Printing..." if self.printing(st) else
                    self.doing(st) or "Print",
                    ("confirm", ask, ("start", path), "Start"), "go", "play",
                    enabled=not err and self.free(st))

    # --- filament ----------------------------------------------------------
    def cfs_ok(self, st):
        c = st.get("k2_cfs", {})
        return bool(c.get("fitted")) and bool(c.get("online"))

    def colour_word(self, hexval):
        h = (hexval or "").strip().lstrip("#").upper()
        for c in self.palette:
            if c.get("hex") == h:
                return c.get("name") or ""
        return colour_name(h) if colour_name(h)[:1] != "#" else ""

    def load_temp(self, st, slot):
        """What to load at: the spool's own, or in a pause the print's (PAUSE
        keeps it: the nozzle itself is down at 140 by then). 0 = leave it to
        the macro."""
        if self.state(st) == "paused":
            t = max(st.get("gcode_macro PAUSE", {}).get("extruder_target")
                    or 0, st.get("extruder", {}).get("target") or 0)
        else:
            t = self.record(st, slot).get("nozzle_temp") or 0
        return int(t) if t >= 170 else 0

    def load_action(self, st, slot):
        """(action, possible)"""
        rec, t = self.record(st, slot), self.load_temp(st, slot)
        paused = self.state(st) == "paused"
        ready = self.state(st) != "printing" and not self.doing(st)
        if slot == "E":
            if not rec.get("name") and not rec.get("type") and not paused:
                return ("sub", "types:E:0"), ready
            return ("confirm", "Load %s? The nozzle heats%s at the chute."
                    % (rec.get("name") or "filament",
                       " to %d\u00b0" % t if t else ""),
                    ("gcode", "LOAD_FILAMENT" + (" TEMP=%d" % t if t else ""),
                     "@load"), "Load"), ready
        return ("confirm", "Load slot %s? The nozzle heats to %d\u00b0 at the "
                "chute." % (slot, t or 220),
                ("gcode", "CFS_LOAD_SLOT SLOT=%s" % slot,
                 "Slot %s loaded" % slot), "Load"), \
            ready and not paused and bool(rec.get("loaded"))

    def unload_action(self, st, slot):
        free = self.free(st)
        if slot == "E":
            has = st.get("filament_switch_sensor filament_sensor", {}).get(
                "filament_detected")
            t = self.load_temp(st, "E")
            return ("confirm", "Heat the nozzle, cut and unload the "
                    "filament?", ("gcode", "UNLOAD_FILAMENT" + (
                        " TEMP=%d" % t if t else ""),
                        "Pull the filament out now"), "Unload"), \
                free and has is not False
        active = st.get("k2_cfs", {}).get("active_slot")
        return ("confirm", "Cut and unload slot %s?" % slot,
                ("gcode", "CFS_UNLOAD_ACTIVE", "Slot %s unloaded" % slot),
                "Unload"), free and slot == active

    def can_edit(self, st, slot):
        """A print reads its spool's settings while it runs. The spool holder
        may be changed in a pause: that is when a new spool goes on."""
        if slot == "E":
            return self.state(st) != "printing" and not self.doing(st)
        return not (self.printing(st) and slot == self.slot_in_use(st))

    def draw_filament(self, d, st, err=None):
        if not self.cfs_ok(st):
            self.draw_slot(d, st, err, "E")
            return
        self.head(d, "Filament")
        x0, y0, x1, y1 = BODY
        c = st.get("k2_cfs", {})
        active = self.slot_in_use(st)
        for slot, rect in zip(CFS_SLOTS, self.cells(
                (x0, y0, x1, y0 + 128), 4, 1, 5)):
            rec, on = self.record(st, slot), slot == active
            self.box(d, rect, ("sub", "slot:" + slot), edge="accent" if on
                     else None, width=2)
            rx0, ry0, rx1, _ = rect
            cx, room = (rx0 + rx1) // 2, rx1 - rx0 - 6
            loaded = rec.get("loaded")
            self.spool(cx, ry0 + 28, 22, rec.get("color") if loaded else None)
            self.text(d, (cx, ry0 + 63), slot, "l", "text", "mm")
            if loaded:
                pa = rec.get("pressure_advance") or 0
                for i, line in enumerate((rec.get("type") or "?",
                                          self.short_name(rec),
                                          "%.3f" % pa if pa else "")):
                    self.text(d, (cx, ry0 + 82 + i * 16), line, "s",
                              "muted" if i else "text", "mm", room)
            else:
                self.text(d, (cx, ry0 + 82), "Empty", "s", "muted", "mm")
        words, colour = "", "muted"
        if c.get("change_pending"):
            words, colour = "Colour change %s failed: Resume retries" % c[
                "change_pending"], "error"
        elif active:
            words = "%s: %s" % (active, self.slot_state(st, active)[0])
            colour = self.slot_state(st, active)[1]
        self.text(d, (x0 + 4, y0 + 143), words, "s", colour, "lm",
                  x1 - x0 - 8)
        act, ok = self.unload_action(st, active)
        self.button(d, (x0, y1 - 46, x1, y1), "Unload %s" % active if active
                    else "Unload", act, icon="unload", enabled=ok)

    @staticmethod
    def short_name(rec):
        """The name without its type, which stands above it."""
        name, kind = rec.get("name") or "", rec.get("type") or ""
        return " ".join(w for w in name.split() if w != kind) or name

    def draw_slot(self, d, st, err, slot):
        """One spool: what it is, load and unload, and the way to change,
        set and measure it."""
        spool = slot == "E" and not self.cfs_ok(st)
        busy = self.doing(st)      # in a pause: a load shows here
        self.head(d, busy or ("Filament" if spool else "Slot %s" % slot),
                  None if spool else ("sub", None),
                  color="warn" if busy else "text")
        x0, y0, x1, y1 = BODY
        rec = self.record(st, slot)
        known = bool(rec.get("name") or rec.get("type"))
        edit = self.can_edit(st, slot)
        self.spool_card(d, (x0, y0, x1, y0 + 76), st, slot)
        top, low = self.cells((x0, y0 + 82, x1, y1), 1, 2)
        a, b = self.cells(top, 2, 1)
        load, can = self.load_action(st, slot)
        unload, out = self.unload_action(st, slot)
        self.button(d, a, "Load", load, "go", "load", enabled=can)
        self.button(d, b, "Unload", unload, icon="unload", enabled=out)
        a, b, c = self.cells(low, 3, 1)
        self.button(d, a, "New spool", ("sub", "types:%s:0" % slot),
                    icon="spool", stack=True, enabled=edit)
        self.button(d, b, "Settings", ("sub", "set:%s:0" % slot),
                    icon="options", stack=True, enabled=known)
        self.button(d, c, "Measure", ("sub", "measure:%s" % slot),
                    icon="gauge", stack=True, enabled=known)

    # A new spool: type, brand, profile, colour, and one Save at the end
    def draw_types(self, d, st, err, slot, page="0"):
        self.head(d, "New spool: type", ("sub", "slot:" + slot), "1 of 4")
        x0, y0, x1, y1 = BODY
        types, page = filament_types(self.library), int(page)
        if not types:
            self.box(d, BODY)
            self.text(d, ((x0 + x1) // 2, 120), "Reading the filament "
                      "list...", "s", "muted", "mm")
            return
        used = self.recent_spools()
        if used:
            self.row(d, (x0, y0, x1, y0 + 42), "Used before", ("sub",
                     "recent:%s:0" % slot), sub=", ".join(
                         f.get("name") or "" for f, _ in used[:3]),
                     swatch=used[0][1])
            y0 += 48
        per = 9 if len(types) <= 9 else 8
        pages = (len(types) + per - 1) // per
        cells = self.cells((x0, y0, x1, y1), 3, 3)
        now = self.record(st, slot).get("type")
        for rect, t in zip(cells, types[page * per:(page + 1) * per]):
            self.button(d, rect, t, ("sub", "brands:%s:%s:0" % (slot, t)),
                        "go" if t == now else "panel")
        if pages > 1:
            self.button(d, cells[8], "More", ("sub", "types:%s:%d" % (
                slot, (page + 1) % pages)), "flat")

    def recent_spools(self):
        """(profile, colour) of the spools used here before, newest first:
        what was picked on this screen, then what the printer has tuned."""
        known = {f.get("id"): f for f in self.library}
        out = []
        for fid, colour in list(self.prefs.get("spools") or []) + [
                (fid, c) for fid, by in reversed(list(self.tuned.items()))
                for c in by if c != "*"]:
            if fid in known and (known[fid], colour) not in out:
                out.append((known[fid], colour))
        return out[:16]

    def draw_recent(self, d, st, err, slot, page="0"):
        self.head(d, "Used before", ("sub", "types:%s:0" % slot), "")
        used, page = self.recent_spools(), int(page)
        pages = max(1, (len(used) + 3) // 4)
        box = self.pager(d, page, pages, lambda p: (
            "sub", "recent:%s:%d" % (slot, p)))
        for rect, (f, colour) in zip(self.cells(box, 1, 4, 5),
                                     used[page * 4:]):
            by = self.tuned.get(f.get("id")) or {}
            t = by.get(colour) or by.get("*") or {}
            pa = t.get("pressure_advance") or f.get("pressure_advance")
            self.row(d, rect, f.get("name"), ("draft", slot, f.get("id"),
                                              colour),
                     sub="%s   %d\u00b0%s" % (
                         self.colour_word(colour) or "#" + colour,
                         t.get("nozzle_temp") or f.get("nozzle_temp") or 0,
                         "   PA %.3f" % pa if pa else ""), swatch=colour)

    def draw_brands(self, d, st, err, slot, mtype, page="0"):
        self.head(d, "%s: brand" % mtype, ("sub", "types:%s:0" % slot),
                  "2 of 4")
        used = [f.get("brand") for f, _ in self.recent_spools()]
        brands = filament_brands(self.library, mtype, used)
        page = int(page)
        pages = max(1, (len(brands) + 7) // 8)
        box = self.pager(d, page, pages, lambda p: (
            "sub", "brands:%s:%s:%d" % (slot, mtype, p)))
        for rect, brand in zip(self.cells(box, 2, 4, 5), brands[page * 8:]):
            self.button(d, rect, brand, ("sub", "prof:%s:%s:%s:0" % (
                slot, mtype, brand)))

    def draw_profiles(self, d, st, err, slot, mtype, brand, page="0"):
        self.head(d, "%s %s" % (brand, mtype), ("sub", "brands:%s:%s:0" % (
            slot, mtype)), "3 of 4")
        found = [f for f in filaments_of_type(self.library, mtype)
                 if (f.get("brand") or "Other") == brand]
        page, pages = int(page), max(1, (len(found) + 3) // 4)
        box = self.pager(d, page, pages, lambda p: (
            "sub", "prof:%s:%s:%s:%d" % (slot, mtype, brand, p)))
        now = self.record(st, slot).get("filament")
        for rect, f in zip(self.cells(box, 1, 4, 5), found[page * 4:]):
            t = (self.tuned.get(f.get("id")) or {}).get("*") or {}
            pa = t.get("pressure_advance") or f.get("pressure_advance")
            name = f.get("name") or f.get("id")
            if name.lower().startswith(brand.lower() + " "):
                name = name[len(brand) + 1:]
            self.row(d, rect, name, ("draft", slot, f.get("id"), ""),
                     sub="%d\u00b0 / %d\u00b0%s%s" % (
                         t.get("nozzle_temp") or f.get("nozzle_temp") or 0,
                         t.get("bed_temp") or f.get("bed_temp") or 0,
                         "   PA %.3f" % pa if pa else "",
                         "   now" if f.get("id") == now else ""))

    def draw_colours(self, d, st, err, slot, page="0"):
        x0, y0, x1, y1 = BODY
        draft = self.draft if self.draft and self.draft[0] == slot else None
        rec = self.record(st, slot)
        self.head(d, "Colour", ("sub", draft[3] if draft else
                                "set:%s:0" % slot), "4 of 4" if draft else "")
        colours = self.palette or [{"name": n, "hex": h} for n, h in COLOURS]
        now = self.picked if self.picked is not None else (
            draft[2] if draft else rec.get("color") or "")
        now = now.strip().lstrip("#").upper()
        page, pages = int(page), (len(colours) + 17) // 18
        page = min(page, pages - 1)
        for rect, c in zip(self.cells((x0, y0, x1, y1 - 50), 6, 3),
                           colours[page * 18:]):
            on = c["hex"] == now
            self.swatch(d, rect, c["hex"], 9,
                        self.col["accent"] if on else None)
            if on:
                rgb = colour_rgb(now) or (0, 0, 0)
                self.icon("check", (rect[0] + rect[2]) // 2,
                          (rect[1] + rect[3]) // 2, 20,
                          "background" if sum(rgb) > 380 else "text")
            self.buttons.append((rect, ("pick", c["hex"])))
        by = y1 - 44
        self.text(d, (x0 + 3, (by + y1) // 2), (self.colour_word(now) or
                  "#" + now) if now else "Pick one", "s", "text", "lm", 84)
        if pages > 1:
            self.button(d, (x0 + 90, by, x0 + 140, y1), "%d/%d" % (
                page + 1, pages), ("sub", "colour:%s:%d" % (
                    slot, (page + 1) % pages)), "flat")
        self.button(d, (x0 + 146, by, x1, y1), "Save spool" if draft else
                    "Save", ("spool_save", slot, now), "go", "check",
                    enabled=bool(now) and self.can_edit(st, slot))

    # --- a spool's settings -------------------------------------------------
    def slot_spec(self, slot, key, rec, st):
        """What the box to change one setting of a spool needs."""
        title, short, param, fmt, low, high, steps, begin = SPOOL_SETTINGS[
            key]
        value = rec.get(key) or 0
        note = ""
        if key in ("nozzle_temp", "nozzle_first") and rec.get("min_temp") \
                and rec.get("max_temp"):
            note = "Its maker says %d to %d\u00b0" % (rec["min_temp"],
                                                      rec["max_temp"])
        elif key == "max_flow":
            note = "Sets how fast it purges and primes"
        elif key == "fan_max":
            only = st.get("hark_filament_override", {}).get(
                "fan_cap_materials") or []
            note = "Limits the fan for %s only" % ", ".join(only) if only \
                and "ALL" not in [str(m).upper() for m in only] else \
                "The most the fan may do"
        elif key == "fan_min":
            note = "Kept with the spool, not used in prints"
        elif begin is not None:
            note = "All the way down: the file's own"

        def make(v):
            said = "Saved: %s %s" % (short.lower() if short != "PA" else
                                     short, fmt % v if v or begin is None
                                     else "as in the file")
            if slot == "E" and key == "nozzle_temp" and pa_auto_on(st):
                said += ". The next print measures PA again"
            return ("quick", "CFS_SLOT_SET SLOT=%s %s=%s" % (
                slot, param, ("%.4f" % v).rstrip("0").rstrip(".")), said)
        return {"id": slot + key, "title": title, "short": short, "fmt": fmt,
                "value": value, "low": low, "high": high, "steps": steps,
                "note": note, "begin": begin, "make": make}

    def draw_settings(self, d, st, err, slot, page="0"):
        rec, page = self.record(st, slot), int(page)
        self.head(d, rec.get("name") or "Spool settings",
                  ("sub", "slot:" + slot), "%d/2" % (page + 1))
        edit = self.can_edit(st, slot)
        cells = self.cells(BODY, 2, 4, 5)
        for rect, key in zip(cells, SETTING_PAGES[page]):
            spec = self.slot_spec(slot, key, rec, st)
            v = spec["value"]
            self.tile(d, rect, spec["short"], spec["fmt"] % v if v
                      or spec["begin"] is None else "as in the file",
                      ("edit", spec) if edit else None)
        if page == 0:
            self.button(d, cells[6], "Colour", ("colour", slot), "flat",
                        enabled=edit)
            self.button(d, cells[7], "More", ("sub", "set:%s:1" % slot),
                        icon="next")
            return
        fil = next((f for f in self.library if f.get("id")
                    == rec.get("filament")), None)
        self.button(d, cells[4], "Reset all", (
            "confirm", "Put every setting of this spool back to the profile "
            "%s? Measured values go too." % (rec.get("name") or ""),
            ("quick", self.reset_script(slot, rec, fil), "Back to the "
             "profile's settings"), "Reset"), "flat",
            enabled=edit and bool(fil))
        self.button(d, cells[5], "Mark empty", (
            "confirm", "Mark this spool as not set?" if slot == "E" else
            "Mark slot %s as empty?" % slot,
            ("quick", "CFS_SLOT_CLEAR SLOT=%s" % slot, "Marked as empty",
             "slot:" + slot), "Mark empty"), "flat",
            enabled=edit and bool(rec.get("loaded"))
            and (slot == "E" or slot != self.slot_in_use(st)))
        x0, _, x1, y1 = BODY
        self.button(d, (x0, cells[6][1], x1, y1), "Back to page 1",
                    ("sub", "set:%s:0" % slot), icon="left")

    @staticmethod
    def reset_script(slot, rec, fil):
        """Every value by name: the profile alone would bring back what was
        tuned for it. 0 forgets a tuned value."""
        if not fil:
            return ""
        out = "CFS_SLOT_SET SLOT=%s FILAMENT=%s" % (slot, fil.get("id"))
        if rec.get("color"):
            out += " COLOR=%s" % rec["color"].strip().lstrip("#").upper()
        for key, s in SPOOL_SETTINGS.items():
            out += " %s=%g" % (s[2], fil.get(key) or 0)
        return out

    # --- measuring ----------------------------------------------------------
    def draw_measure(self, d, st, err, slot):
        self.head(d, "Measure", ("sub", "slot:" + slot))
        x0, y0, x1, y1 = BODY
        rec = self.record(st, slot)
        inside = slot == self.slot_in_use(st)
        has = slot != "E" or self.slot_state(st, "E")[1] == "ok"
        ok = self.free(st) and has and (slot == "E" or bool(
            rec.get("loaded")))
        first = "" if inside else "CFS_LOAD_SLOT SLOT=%s PA=0 COOL=0\n" % slot
        ask = "%s at the chute? About 1 minute once the nozzle is hot%s."
        ask2 = "" if inside else ", after loading it"
        pa = rec.get("pressure_advance") or 0
        last = st.get("gcode_macro _PA_STATIC_SAVE", {}).get("last") or {}
        if last.get("slot") == slot and not last.get("saved"):
            note, colour = "Last test not saved: %s" % PA_REASONS.get(
                last.get("reason"), last.get("reason") or "?"), "warn"
        elif last.get("slot") == slot and abs(
                (last.get("pa") or 0) - pa) < 6e-5:
            note, colour = "Measured and saved", "ok"
        else:
            note, colour = "Saved for this spool" if pa else "", "muted"
        soft = str(rec.get("type") or "")[:3].upper() in ("TPU", "TPE")
        if soft:
            note, colour, ok = "Not for flexible filament", "muted", False
        rows = [("Pressure advance", "%.4f" % pa if pa else "not measured",
                 note, colour, ("gcode", first + "PA_CAL_STATIC SLOT=%s "
                                "SAVE=1" % slot, "@pa"))]
        flow = self.flow_result(st, slot)
        own = rec.get("max_flow") or 0
        cap = flow.get("cap")
        if cap:
            n = len(flow.get("readings") or [])
            note = "%d test%s, the spool says %g" % (n, "" if n == 1 else "s",
                                                     own)
            colour = "ok" if abs(cap - own) < .05 else "warn"
            val = "%.1f mm\u00b3/s" % cap
        elif flow.get("at_least"):
            val, note, colour = "over %g mm\u00b3/s" % flow["at_least"], \
                "No limit found", "ok"
        else:
            val, note, colour = ("%g mm\u00b3/s" % own if own else "not set",
                                 "The spool's own setting", "muted")
        rows.append(("Max flow", val, "Not for flexible filament" if soft
                     else note, colour,
                     ("gcode", first + "FLOW_CAL_STATIC SLOT=%s" % slot,
                      "@flow")))
        for i, (label, val, note, colour, act) in enumerate(rows):
            y = y0 + i * 70
            self.box(d, (x0, y, x1, y + 64))
            room = x1 - x0 - 108
            self.text(d, (x0 + 10, y + 13), label, "s", "muted", "lm", room)
            self.text(d, (x0 + 10, y + 31), val, "m", "text", "lm", room)
            self.text(d, (x0 + 10, y + 51), note, "s", colour, "lm",
                      x1 - x0 - 14)
            self.button(d, (x1 - 92, y + 6, x1 - 6, y + 40), "Measure", (
                "confirm", ask % ("Measure " + label.lower(), ask2), act,
                "Measure"), "go", enabled=ok)
        a, b = self.cells((x0, y0 + 140, x1, y1), 2, 1)
        use = bool(cap) and abs(cap - own) >= .05
        self.button(d, a, "Use %.1f" % cap if use else "Use result", (
            "quick", "CFS_SLOT_SET SLOT=%s MAX_FLOW=%.1f" % (slot, cap or 0),
            "Saved: max flow %.1f mm\u00b3/s" % (cap or 0)), icon="check",
            enabled=use and self.can_edit(st, slot))
        self.button(d, b, "Print tests", ("sub", "calib:" + slot),
                    icon="next")

    def flow_result(self, st, slot):
        """The last max flow test, if it was for the filament now set."""
        last = st.get("hark_flow_cal", {}).get("last") or {}
        rec = self.record(st, slot)
        mine = [last.get("stamp"), slot, rec.get("filament"),
                rec.get("color")]
        return last if last and self.flow_of == mine else {}

    def draw_calib(self, d, st, err, slot):
        """Print a test, then pick the best result."""
        self.head(d, "Print tests", ("sub", "measure:" + slot))
        x0, y0, x1, y1 = BODY
        rec = self.record(st, slot)
        fitted = bool(st.get("k2_cfs", {}).get("fitted"))
        ok = self.free(st) and bool(rec.get("loaded")) and (
            fitted != (slot == "E")) and (
            slot != "E" or self.slot_state(st, "E")[1] == "ok")
        rows = (("Flow ratio", "9 pads, about 25 min", rec.get("flow_ratio"),
                 "%.2f", "CALIBRATE_FLOW SLOT=%s" % slot,
                 "Print 9 flow pads (about 25 min), then pick the best?"),
                ("Retraction", "about 30 min", rec.get("retract_length"),
                 "%.1f mm", "CALIBRATE_RETRACTION SLOT=%s" % slot,
                 "Print the retraction test (about 30 min), then pick the "
                 "best?"))
        for rect, (label, sub, now, fmt, code, ask) in zip(
                self.cells((x0, y0, x1, y0 + 116), 1, 2), rows):
            self.row(d, rect, label, ("confirm", "Bed clear? " + ask,
                                      ("gcode", code, "The test is printing"),
                                      "Print"), sub=sub,
                     value=fmt % now if now else "not set", color="text",
                     enabled=ok)
        self.paragraph(d, x0 + 6, y0 + 136, "The test prints with the spool's "
                       "settings. When it is done, this screen asks which "
                       "part looks best and saves it.", x1 - x0 - 12, 4,
                       "muted")

    def calib_pick(self, st):
        """A finished flow or retraction test waiting for its best result."""
        pick = (st.get("hark_calib") or {}).get("pending") or {}
        return (pick if pick.get("values") and not self.printing(st)
                else None)

    # --- control ------------------------------------------------------------
    def clean_nozzle(self, st):
        """Wipe at the temperatures of the filament that is in (PETG smears
        at PLA's), after homing when that is still to do."""
        kind = re.sub(r"[^A-Z0-9+-]", "", str(self.record(
            st, self.slot_in_use(st)).get("type") or "").upper())
        homed = st.get("toolhead", {}).get("homed_axes") == "xyz"
        return ("confirm", "Is the bed clear? This %swipes the nozzle on the "
                "strip and measures Z." % ("" if homed else "homes, "),
                ("gcode", "%sNOZZLE_CLEAR%s\nG28 Z" % (
                    "" if homed else "G28\n",
                    " MATERIAL=%s" % kind if kind else ""),
                 "Nozzle cleaned"), "Clean")

    def purge_action(self, st):
        """Push some filament out at the chute, wipe, heater off."""
        rec = self.record(st, self.slot_in_use(st))
        t = int(rec.get("nozzle_temp") or 0)
        homed = st.get("toolhead", {}).get("homed_axes") or ""
        go = "" if "x" in homed and "y" in homed else "G28 X Y\n"
        go += "_CFS_SAFE_Z\n" if "z" in homed else ""
        return ("confirm", "Heat to %d\u00b0 and push 30 mm of filament out "
                "at the chute?" % t, (
                    "gcode", go + "G90\nG1 X-18.5 Y130 F12000\nM109 S%d\n"
                    "HI_PURGE LENGTH=30 COOL=1" % t, "Purged"), "Purge"), \
            t >= 170 and self.slot_state(st, "E")[1] == "ok"

    def draw_control(self, d, st, err=None):
        busy = self.doing(st)
        self.head(d, busy or "Control", color="warn" if busy else "text")
        free, idle = self.free(st), not self.printing(st)
        purge, can = self.purge_action(st)
        for rect, (label, name, action, ok) in zip(self.cells(BODY, 3, 3), (
                ("Move", "move", ("sub", "move"), idle),
                ("Heat", "temp", ("sub", "heat"), True),
                ("Fan, light", "fan", ("sub", "fan"), True),
                ("Home", "home", self.home(st), free),
                ("Clean tip", "clean", self.clean_nozzle(st), free),
                ("Purge", "load", purge, free and can),
                ("Bed", "level", ("sub", "bed"), True),
                ("Motors off", "motor", ("gcode", "M84", "Motors off"), free),
                ("Cool down", "bed", ("gcode", "TURN_OFF_HEATERS",
                                      "Heaters off"), idle))):
            self.button(d, rect, label, action, icon=name, stack=True,
                        enabled=ok)

    def draw_move(self, d, st, err=None):
        x0, y0, x1, y1 = BODY
        homed = st.get("toolhead", {}).get("homed_axes") or ""
        pos = st.get("toolhead", {}).get("position") or [0, 0, 0]
        self.head(d, "Move", ("sub", None), "  ".join(
            "%s%s" % (a, "%.*f" % (1 if a == "Z" else 0, pos[i])
                      if a.lower() in homed else "?")
            for i, a in enumerate("XYZ")))
        # A move keeps the printer "busy" a little longer than it takes; the
        # next one may follow, and waits for its turn in jog()
        still = not self.printing(st) and (self.free(st) or not self.job and (
            self.jogs or time.time() - self.jog_at < 5))
        okxy = still and "x" in homed and "y" in homed
        okz = still and "z" in homed
        c = self.cells((x0, y0, x1, y1 - 46), 5, 3)
        for i, axis, sign, name, ok in (
                (1, "Y", 1, "up", okxy), (5, "X", -1, "left", okxy),
                (7, "X", 1, "right", okxy), (11, "Y", -1, "down", okxy),
                (4, "Z", 1, "up", okz), (14, "Z", -1, "down", okz)):
            self.button(d, c[i], "", ("jog", axis, sign), icon=name,
                        enabled=ok)
        self.button(d, c[6], "", self.home(st), "flat", "home",
                    enabled=self.free(st))
        self.text(d, ((c[9][0] + c[9][2]) // 2, (c[9][1] + c[9][3]) // 2),
                  "Z", "l", "muted", "mm")
        self.text(d, ((c[3][0] + c[3][2]) // 2, (c[9][1] + c[9][3]) // 2),
                  "" if homed == "xyz" else "home", "s", "warn", "mm")
        for rect, step in zip(self.cells((x0, y1 - 40, x1, y1), 4, 1), STEPS):
            self.button(d, rect, "%g mm" % step, ("step", step),
                        "go" if step == self.step else "flat")

    def draw_heat(self, d, st, err=None):
        self.head(d, "Heat", ("sub", None), "")
        x0, y0, x1, y1 = BODY
        printing, free = self.printing(st), self.free(st)
        paused = self.state(st) == "paused"
        for i, (key, name, heater) in enumerate((
                ("nozzle", "nozzle", "extruder"), ("bed", "bed",
                                                   "heater_bed"))):
            h, y = st.get(heater, {}), y0 + i * 54
            cur, tgt = h.get("temperature") or 0, h.get("target") or 0
            ok = (printing and not (paused and key == "nozzle")) or free
            self.box(d, (x0, y, x1, y + 48), ("edit", self.live_spec(
                key, st)) if ok else None)
            self.icon(name, x0 + 19, y + 24, 24, "muted")
            self.text(d, (x0 + 38, y + 24), "%d\u00b0" % round(cur), "xl",
                      "warn" if tgt and abs(cur - tgt) > 3 else "text", "lm")
            self.text(d, (x1 - 30, y + 24), "to %d\u00b0" % tgt if tgt else
                      "off", "m", "text" if tgt else "muted", "rm")
            if ok:
                self.icon("next", x1 - 14, y + 24, 16, "muted")
        self.text(d, (x0 + 4, y0 + 119), "Heat both for" if free else
                  "Presets are for when nothing prints", "s", "muted", "lm")
        presets = self.presets(st)
        cells = self.cells((x0, y0 + 131, x1, y1), len(presets) + 1, 1, 5)
        for rect, (name, n, b) in zip(cells, presets):
            self.button(d, rect, "", ("gcode", "M104 S%d\nM140 S%d" % (
                n, b), "Heating for %s: %d\u00b0 and %d\u00b0" % (name, n, b)),
                "go" if name == "Spool" else "panel", enabled=free)
            for dy, words in ((-21, name), (1, "%d\u00b0" % n),
                              (19, "%d\u00b0" % b)):
                self.text(d, ((rect[0] + rect[2]) // 2,
                              (rect[1] + rect[3]) // 2 + dy), words, "s",
                          "text" if free else "muted", "mm",
                          rect[2] - rect[0] - 4)
        self.button(d, cells[-1], "Off", ("gcode", "TURN_OFF_HEATERS",
                                          "Heaters off"), "danger",
                    enabled=not printing)

    def presets(self, st):
        """(name, nozzle, bed): the loaded spool's own first."""
        rec, out = self.record(st, self.slot_in_use(st)), []
        if (rec.get("nozzle_temp") or 0) >= 170:
            out.append(("Spool", int(rec["nozzle_temp"]),
                        int(rec.get("bed_temp") or 0)))
        return out + [(k, n, b) for k, (n, b) in
                      list(self.materials().items())[:3]]

    def draw_fan(self, d, st, err=None):
        self.head(d, "Fan and light", ("sub", None))
        x0, y0, x1, y1 = BODY
        speed = int(round((st.get("fan", {}).get("speed") or 0) * 100))
        ok = self.printing(st) and self.state(st) != "paused" \
            or self.free(st)
        spec = self.live_spec("fan", st)
        self.box(d, (x0, y0, x1, y0 + 134))
        self.icon("fan", x0 + 21, y0 + 24, 26)
        self.text(d, (x0 + 42, y0 + 24), "Part fan", "m", "text", "lm")
        self.text(d, (x1 - 12, y0 + 24), "%d%%" % speed if speed else "off",
                  "l", "text", "rm")
        for rect, v in zip(self.cells((x0 + 8, y0 + 50, x1 - 8, y0 + 100), 5,
                                      1, 5), (0, 25, 50, 75, 100)):
            self.button(d, rect, "%d" % v if v else "Off", spec["make"](v),
                        "go" if v == speed else "panel", enabled=ok)
        self.text(d, ((x0 + x1) // 2, y0 + 118), "Until the file changes it"
                  if self.printing(st) else "Starts at 20% or more", "s",
                  "muted", "mm")
        on = bool(st.get("output_pin LED", {}).get("value"))
        self.row(d, (x0, y0 + 140, x1, y1), "Light", (
            "quick", "SET_PIN PIN=LED VALUE=%d" % (not on),
            "Light %s" % ("off" if on else "on")), "light", toggle=on,
            enabled="output_pin LED" in st)

    def draw_bed(self, d, st, err=None):
        self.head(d, "Bed", ("sub", None))
        x0, y0, x1, y1 = BODY
        z, bm = 106, st.get("bed_mesh", {})
        self.box(d, (x0, y0, x0 + z, y0 + z))
        rows = [[v for v in r or [] if isinstance(v, (int, float))]
                for r in bm.get("probed_matrix") or []]
        rows = [r for r in rows if r]
        if rows:
            ch = (z - 10) / len(rows)
            # the first row is the front of the bed
            for j, r in enumerate(reversed(rows)):
                cw = (z - 10) / len(r)
                for i, v in enumerate(r):
                    d.rectangle((int(x0 + 5 + i * cw), int(y0 + 5 + j * ch),
                                 int(x0 + 5 + (i + 1) * cw) - 2,
                                 int(y0 + 5 + (j + 1) * ch) - 2),
                                fill=self.height_colour(v))
        else:
            self.text(d, (x0 + z // 2, y0 + z // 2), "No bed map", "s",
                      "muted", "mm")
        rng = mesh_range(bm)
        tilt = st.get("z_tilt", {}).get("applied")
        saved = self.z_values(st)[1]
        for i, (k, v, colour) in enumerate((
                ("Highest to lowest", "%.2f mm" % rng if rng is not None else
                 "not measured", "text" if rng is None or rng <= .3 else
                 "warn"),
                ("Gantry", "level" if tilt else "not levelled",
                 "ok" if tilt else "muted"),
                ("Saved Z offset", "%+.3f" % saved, "text"))):
            y = y0 + 8 + i * 36
            self.text(d, (x0 + z + 10, y), k, "s", "muted", "lm")
            self.text(d, (x0 + z + 10, y + 17), v, "m", colour, "lm",
                      x1 - x0 - z - 12)
        free = self.free(st)
        g28 = "" if st.get("toolhead", {}).get("homed_axes") == "xyz" \
            else "G28\n"
        ask = "Is the bed clear and the nozzle clean? %s"
        a, b, c, e = self.cells((x0, y0 + z + 6, x1, y1), 2, 2)
        self.button(d, a, "Map bed", ("confirm", ask % "This maps the whole "
                    "bed.", ("gcode", g28 + "BED_MESH_CALIBRATE "
                             "PROBE_SPEED=3", "Bed mapped"), "Map it"), "go",
                    enabled=free)
        self.button(d, b, "Level", ("confirm", ask % "This levels the "
                    "gantry.", ("gcode", g28 + "Z_TILT_ADJUST PROBE_SPEED=3\n"
                                "G28 Z FORCE=1", "Gantry levelled"),
                    "Level it"), enabled=free)
        self.button(d, c, "Measure Z", ("confirm", "Is the bed clear? The "
                    "nozzle comes down to measure Z.",
                    ("gcode", g28 + "G28 Z FORCE=1", "Z measured"),
                    "Measure"), enabled=free)
        self.button(d, e, "Z offset", ("edit", {
            "id": "z", "title": "Z offset for every print", "short": "",
            "fmt": "%+.3f", "value": round(saved, 3), "low": -.5, "high": .5,
            "steps": (.01, .02, .05), "note": "Lower is closer to the bed",
            "make": lambda v: ("z_set", v)}), enabled=not self.printing(st))

    def height_colour(self, v):
        """Blue is low, orange is high, 0.3 mm is full colour."""
        end = self.col["warn"] if v > 0 else self.col["accent"]
        return hs.mix(self.col["button"], end, min(1., abs(v) / .3))

    # --- setup --------------------------------------------------------------
    def sleep_after(self):
        return int(self.prefs.get("sleep_after",
                                  self.cfg.num("screen", "sleep_after")))

    def draw_machine(self, d, st, err=None):
        bad = err or (not st.get("k2_motor_bus", {}).get("motors_ready")
                      and "Motors not ready")
        self.head(d, "Setup" if not bad else "Starting up" if err and
                  starting(err) else bad if not err else "Not ready",
                  color="warn" if bad else "text")
        slp = self.sleep_after()
        ver = hs.read_text(os.path.join(OKL_DIR, "VERSION")) or "?"
        for rect, (label, name, sub, value, ok) in zip(
                self.cells(BODY, 1, 4, 5), (
                ("Print options", "options", "options", None, not err),
                ("Wi-Fi", "wifi", "wifi", self.wifi_status.get("ssid"), True),
                ("Screen", "screen", "screen", "%d%%, %s" % (
                    self.prefs.get("brightness", 100),
                    dict(SLEEP_CHOICES).get(slp, "%d s" % slp)), True),
                ("Printer", "info", "printer", ver, True))):
            self.row(d, rect, label, ("sub", sub), name, value, enabled=ok)

    def draw_options(self, d, st, err=None):
        """What every print start does."""
        self.head(d, "Print options", ("sub", None))
        idle = not self.printing(st)
        pa, flow = pa_auto_on(st), flow_auto_on(st)
        own = st.get("hark_filament_override", {}).get("enabled")
        tilt = bool(st.get("gcode_macro START_PRINT", {}).get("z_tilt", 1))
        word = lambda on: "off" if on else "on"
        for rect, (label, sub, on, action, ok) in zip(
                self.cells(BODY, 1, 4, 5), (
                ("Measure PA", "for a new spool, 1 min", pa, (
                    "quick", "PA_CAL_AUTO ENABLE=%d" % (not pa),
                    "Measuring PA: " + word(pa)), True),
                ("Measure max flow", "every print, 25 s", flow, (
                    "quick", "FLOW_CAL_AUTO ENABLE=%d" % (not flow),
                    "Measuring max flow: " + word(flow)), True),
                ("Use spool settings", "instead of the file's", bool(own), (
                    "quick", "FILAMENT_OVERRIDE ENABLE=%d" % (not own),
                    "Using the %s settings" % ("file's" if own else
                                               "spool's")),
                 idle and own is not None),
                ("Level the gantry", "before every print", tilt, (
                    "tilt", not tilt), idle))):
            self.row(d, rect, label, action, sub=sub, toggle=on, enabled=ok)

    def draw_screen(self, d, st, err=None):
        self.head(d, "Screen", ("sub", None))
        x0, y0, x1, y1 = BODY
        now, slp = self.prefs.get("brightness", 100), self.sleep_after()
        for y, title, items in (
                (y0, "Brightness", [("%d%%" % v, ("brightness", v), v == now)
                                    for v in BRIGHTNESS]),
                (y0 + 104, "Turn off after", [(
                    label, ("sleep", v), v == slp)
                    for v, label in SLEEP_CHOICES])):
            self.text(d, (x0 + 4, y + 14), title, "m", "text", "lm")
            for rect, (label, act, on) in zip(self.cells(
                    (x0, y + 32, x1, y + 88), 4, 1), items):
                self.button(d, rect, label, act, "go" if on else "panel")

    def draw_printer(self, d, st, err=None):
        self.head(d, "Printer", ("sub", None))
        x0, y0, x1, y1 = BODY
        host, free = self.host(), self.free(st) and not err
        ver = hs.read_text(os.path.join(OKL_DIR, "VERSION")) or "?"
        for i, (k, v) in enumerate((
                ("On the PC" if host else "Mainsail", host or "%s:%d" % (
                    self.ip, WEB_PORT)),
                ("This Hi" if host else "Version", self.ip if host
                 else ver))):
            self.text(d, (x0 + 4, y0 + 8 + i * 18), k, "s", "muted", "lm")
            self.text(d, (x0 + 76, y0 + 8 + i * 18), v, "s", "text", "lm",
                      x1 - x0 - 78)
        c = self.cells((x0, y0 + 42, x1, y1), 2, 3)
        self.button(d, c[0], "Messages", ("sub", "messages:0"), icon="msg")
        self.button(d, c[1], "Values", ("sub", "cal"), icon="gauge",
                    enabled=not err)
        self.button(d, c[2], "Restart", (
            "confirm", "Restart Klipper (firmware)?",
            ("gcode_post", "/printer/firmware_restart"), "Restart"),
            icon="restart", enabled=not self.printing(st) and (
                not err or self.can_restart(err)))
        self.button(d, c[3], "Motor init", ("gcode", "MOTOR_INIT",
                                            "Motors initialised"),
                    icon="motor", enabled=free)
        # With Klipper on a PC the Hi goes back to stock from there
        # (host/hi/start.sh)
        if not host:
            self.button(d, (x0, c[4][1], x1, y1), "Back to Creality", (
                "confirm", "Switch to Creality's firmware? The printer "
                "restarts.", ("stock",), "Switch"), "danger",
                enabled=not self.printing(st))

    def draw_messages(self, d, st, err=None, page="0"):
        """The printer's own messages, newest first."""
        page, x0 = int(page), BODY[0]
        self.head(d, "Messages", ("sub", "printer"))
        room = BODY[2] - x0 - 50 - 16
        rows = []
        for at, text in reversed(self.messages):
            bad = text.startswith("!!")
            lines = self.wrap(text.lstrip("/! "), "s", room - 40)[:4]
            for i, line in enumerate(lines):
                rows.append((time.strftime("%H:%M", time.localtime(at))
                             if i == 0 else "", line, bad))
        per = 12
        pages = max(1, (len(rows) + per - 1) // per)
        page = min(page, pages - 1)
        box = self.pager(d, page, pages, lambda p: ("sub", "messages:%d" % p))
        self.box(d, box)
        if not rows:
            self.text(d, ((box[0] + box[2]) // 2, 120), "No messages", "s",
                      "muted", "mm")
        for i, (at, line, bad) in enumerate(rows[page * per:
                                                 (page + 1) * per]):
            y = box[1] + 14 + i * 16
            self.text(d, (x0 + 8, y), at, "s", "muted", "lm")
            self.text(d, (x0 + 48, y), line, "s", "error" if bad else "text",
                      "lm")

    def cal_rows(self, st):
        """(label, value, colour) for the calibration card."""
        cfg = self.settings or {}
        ish = cfg.get("input_shaper") or {}
        th = st.get("toolhead", {})
        scv = th.get("square_corner_velocity") or 5.
        rows, recs = [], []
        for ax in "xy":
            kind = ish.get("shaper_type_" + ax) or ish.get("shaper_type")
            freq = ish.get("shaper_freq_" + ax)
            if not self.settings:
                rows.append(("Shaper " + ax.upper(), "reading...", "muted"))
                continue
            if not kind or not freq:
                rows.append(("Shaper " + ax.upper(), "off", "warn"))
                continue
            rec = shaper_max_accel(kind, freq,
                                   ish.get("damping_ratio_" + ax, 0.1), scv)
            recs.append(rec)
            rows.append(("Shaper " + ax.upper(), "%s %.1f Hz%s" % (
                kind, float(freq),
                "   up to %d" % (rec // 100 * 100) if rec else ""),
                "text"))
        acc = th.get("max_accel")
        if acc:
            pr = cfg.get("printer") or {}
            caps = ["%s cap %d" % (a.upper(), pr["max_%s_accel" % a])
                    for a in "xy" if pr.get("max_%s_accel" % a)
                    and pr["max_%s_accel" % a] < acc]
            rows.append(("Accel", "%d%s" % (acc, ("   " + ", ".join(caps))
                                           if caps else ""), "text"))
        bm = st.get("bed_mesh", {})
        rng = mesh_range(bm)
        if rng is None:
            rows.append(("Bed mesh", "none loaded", "muted"))
        else:
            rows.append(("Bed mesh", "%.3f mm  %s" % (
                rng, bm.get("profile_name") or ""),
                "warn" if rng > 0.3 else "text"))
        if "z_tilt" in st:
            zt = st["z_tilt"].get("applied")
            rows.append(("Z tilt", "applied" if zt else "not applied",
                         "ok" if zt else "muted"))
        pa = st.get("extruder", {}).get("pressure_advance")
        if pa is not None:
            rows.append(("PA now", "%.4f" % pa, "text"))
        last = st.get("gcode_macro _PA_STATIC_SAVE", {}).get("last") or {}
        if last.get("slot"):
            if last.get("saved"):
                rows.append(("Last PA", "%s %.4f saved" % (
                    last["slot"], last.get("pa") or 0), "ok"))
            else:
                rows.append(("Last PA", "%s not saved (%s)" % (
                    last["slot"], last.get("reason") or "?"), "warn"))
        return rows

    def draw_cal(self, d, st, err=None):
        self.head(d, "Values", ("sub", "printer"))
        x0, y0, x1, y1 = BODY
        self.box(d, BODY)
        for i, (k, v, colour) in enumerate(self.cal_rows(st)):
            y = y0 + 16 + i * 21
            self.text(d, (x0 + 10, y), k, "s", "muted", "lm")
            self.text(d, (x0 + 82, y), v, "s", colour, "lm", x1 - x0 - 88)

    def draw_wifi(self, d, st, err=None, page="0"):
        self.head(d, "Wi-Fi", ("sub", None), "")
        x0, y0, x1, y1 = BODY
        ws, w = self.wifi_status, self.wifi
        self.box(d, (x0, y0, x1, y0 + 44))
        self.icon("wifi", x0 + 20, y0 + 22, 24, "ok" if ws.get("ssid")
                  else "muted")
        self.text(d, (x0 + 40, y0 + 13), ws.get("ssid") or "Not connected",
                  "s", "text", "lm", 134)
        self.text(d, (x0 + 40, y0 + 31), w.message if w.busy or not
                  ws.get("ip_address") else ws["ip_address"], "s",
                  "warn" if w.busy else "muted", "lm", 134)
        self.button(d, (x1 - 84, y0 + 4, x1 - 4, y0 + 40), "Scan",
                    ("wifi_scan",), "go", enabled=bool(ws) and not w.busy)
        nets = [n for n in w.networks if n[0] != ws.get("ssid")]
        page, pages = int(page), max(1, (len(nets) + 2) // 3)
        page = min(page, pages - 1)
        if not nets:
            self.paragraph(d, x0 + 6, y0 + 66, w.message or (
                "Press Scan to look for other networks." if ws else
                "The Wi-Fi control does not answer."), x1 - x0 - 12, 4,
                "muted")
        x = x1
        if pages > 1:
            x = x1 - 50
            mid = (y0 + 50 + y1) // 2
            self.button(d, (x1 - 44, y0 + 50, x1, mid - 3), "", (
                "sub", "wifi:%d" % (page - 1)), icon="up", enabled=page > 0)
            self.button(d, (x1 - 44, mid + 3, x1, y1), "", (
                "sub", "wifi:%d" % (page + 1)), icon="down",
                enabled=page + 1 < pages)
        for rect, (ssid, dbm, secured) in zip(self.cells(
                (x0, y0 + 50, x, y1), 1, 3, 5), nets[page * 3:]):
            self.row(d, rect, ssid, ("wifi_pick", ssid) if secured else (
                "confirm", "Join the open network %s?" % ssid,
                ("wifi_join", ssid, ""), "Join"), value="strong"
                if dbm > -60 else "good" if dbm > -72 else "weak",
                enabled=not w.busy)

    KEYS = ("1234567890", "qwertyuiop", "asdfghjkl", "zxcvbnm")
    SIGNS = ("1234567890", "!@#$%^&*()", "-_=+[]{};:", "'\\|,.<>/?~\"`")

    def draw_keyboard(self, d):
        """The whole panel, so that the keys are as big as they can be."""
        kb = self.kb
        d.rectangle((0, 0, W, H), fill=self.col["background"])
        self.buttons = []
        self.text(d, (6, 11), "Password for %s" % kb["ssid"], "s", "muted",
                  "lm", W - 12)
        self.box(d, (3, 22, W - 58, 52))
        shown = kb["text"] if kb["show"] else "\u2022" * len(kb["text"])
        while self.length("m", shown) > W - 80:
            shown = shown[1:]
        self.text(d, (10, 37), shown + "|", "m", "text", "lm")
        self.button(d, (W - 54, 22, W - 3, 52), "Hide" if kb["show"] else
                    "Show", ("kb", "show"), "flat")
        y = 56
        for r, row in enumerate(self.SIGNS if kb["signs"] else self.KEYS):
            step = 32 if len(row) <= 10 else 320 / len(row)
            x = (W - step * len(row)) / 2
            for i, ch in enumerate(row):
                if kb["shift"] and not kb["signs"]:
                    ch = ch.upper()
                rect = (int(x + i * step) + 1, y, int(x + (i + 1) * step) - 1,
                        y + 33)
                self.box(d, rect, ("kb", "key", ch), "button", radius=6)
                self.text(d, ((rect[0] + rect[2]) // 2, y + 17), ch, "m",
                          "text", "mm")
            y += 36
        x = 3
        for label, name, act, w, kind, ok in (
                ("Shift", None, ("kb", "shift"), 46, "go" if kb["shift"]
                 else "flat", not kb["signs"]),
                ("abc" if kb["signs"] else "#+=", None, ("kb", "signs"), 40,
                 "flat", True),
                ("Space", None, ("kb", "key", " "), 60, "panel", True),
                ("Del", None, ("kb", "back"), 40, "flat", True),
                ("Cancel", None, ("kb", "cancel"), 58, "panel", True),
                ("Join", None, ("kb", "join"), 50, "ok",
                 8 <= len(kb["text"]) <= 63)):
            self.button(d, (x, 201, x + w, H - 3), label, act, kind,
                        enabled=ok)
            x += w + 4

    # --- boxes over the page ----------------------------------------------
    def dim(self, img, rect):
        img.paste(Image.blend(img, Image.new("RGB", img.size, (0, 0, 0)),
                              .62))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle(rect, 12, fill=self.col["panel"],
                            outline=self.col["panel_edge"])
        self.buttons = []
        return d

    def draw_confirm(self, img):
        rect = (12, 34, W - 12, H - 34)
        d = self.dim(img, rect)
        lines = self.wrap(self.confirm[0], "m", rect[2] - rect[0] - 24)
        font, step = "m", 20
        if len(lines) > 4:
            lines = self.wrap(self.confirm[0], "s", rect[2] - rect[0] - 24)[
                :6]
            font, step = "s", 17
        y0, y1 = rect[3] - 58, rect[3] - 10
        mid = (rect[1] + y0) // 2 - (len(lines) - 1) * step // 2
        for i, line in enumerate(lines):
            self.text(d, (W // 2, mid + i * step), line, font, "text", "mm")
        a, b = self.cells((rect[0] + 10, y0, rect[2] - 10, y1), 2, 1, 10)
        act = self.confirm[1]
        self.button(d, a, "No", ("confirm_no",))
        self.button(d, b, self.confirm[2] or "Yes", ("confirm_yes",),
                    "danger" if act[0] in ("stop", "stock", "delete") or
                    "CANCEL_PRINT" in str(act) or "EXCLUDE" in str(act)
                    else "go")

    def draw_edit(self, img):
        """One value, with - and + around it, and nothing sent until Save."""
        e = self.edit
        rect = (10, 18, W - 10, H - 18)
        d = self.dim(img, rect)
        x0, x1, y = rect[0] + 10, rect[2] - 10, rect[1]
        self.text(d, (W // 2, y + 17), e["title"], "m", "text", "mm",
                  x1 - x0)
        self.text(d, (W // 2, y + 37), e["note"], "s", "muted", "mm",
                  x1 - x0)
        v, own = e["value"], e.get("begin") is not None
        low = 0 if own else e["low"]
        self.button(d, (x0, y + 50, x0 + 66, y + 104), "", ("edit_by", -1),
                    icon="minus", enabled=v > low + 1e-9)
        self.button(d, (x1 - 66, y + 50, x1, y + 104), "", ("edit_by", 1),
                    icon="plus", enabled=v < e["high"] - 1e-9)
        words, _, long = (e["fmt"] % v).partition(" ")
        if own and not v:
            self.text(d, (W // 2, y + 77), "as in the file", "m", "muted",
                      "mm")
        else:
            self.text(d, (W // 2, y + (69 if long else 77)), words, "xxl",
                      "text", "mm")
            self.text(d, (W // 2, y + 98), long, "s", "muted", "mm")
        unit = e["fmt"].partition("%")[2].lstrip("+.0123456789dfg")
        unit = unit.replace("%%", "%") if len(unit) < 4 else ""
        for cell, step in zip(self.cells((x0, y + 112, x1, y + 146), 3, 1),
                              e["steps"]):
            self.button(d, cell, "%g%s" % (step, unit), ("edit_step", step),
                        "go" if step == e["step"] else "flat")
        a, b = self.cells((x0, y + 154, x1, rect[3] - 8), 2, 1, 8)
        self.button(d, a, "Cancel", ("edit_no",))
        self.button(d, b, "Save", ("edit_save",), "go", "check",
                    enabled=abs(v - e["was"]) > 1e-9)

    def draw_calib_pick(self, img, pick):
        """One button per tested value; the pick is saved to the slot."""
        rect = (6, 6, W - 6, H - 6)
        d = self.dim(img, rect)
        kind, slot = pick.get("kind"), pick.get("slot", "?")
        flow = kind == "flow"
        self.text(d, (W // 2, 20), "Best flow pad?" if flow else
                  "Best retraction?", "m", "text", "mm")
        self.text(d, (W // 2, 40), "Lowest number with the top lines closed "
                  "up" if flow else "Shortest with no strings between the "
                  "pillars", "s", "muted", "mm", W - 24)
        for cell, v in zip(self.cells((14, 54, W - 14, H - 58), 3, 3),
                           (pick.get("values") or [])[:9]):
            self.button(d, cell, "%d" % round(v * 100) if flow else
                        "%.1f" % v, ("gcode", "CALIB_SET KIND=%s SLOT=%s "
                                     "VALUE=%s" % (kind, slot, v),
                                     "Saved for this spool"))
        self.button(d, (14, H - 52, W - 14, H - 12), "Keep the old value",
                    ("gcode", "CALIB_SKIP", "Kept the old value"), "flat")

    # --- output ----------------------------------------------------------
    def show(self, img):
        rot = int(self.cfg.num("screen", "rotate")) % 360
        t = {90: Image.ROTATE_270, 270: Image.ROTATE_90,
             180: Image.ROTATE_180}.get(rot)
        if t is not None:
            img = img.transpose(t)
        os.pwrite(self.fb, img.convert("RGBA").tobytes("raw", "BGRA"), 0)

    def set_sleep(self, asleep):
        if asleep != self.asleep:
            try:
                subprocess.call(["/usr/bin/screen.sh",
                                 "off" if asleep else "on"])
            except OSError as e:
                print("screen.sh: %s" % e, flush=True)
            if not asleep and "brightness" in self.prefs:
                hs.set_brightness(self.prefs["brightness"])
            self.asleep = asleep
            self.dirty = True

    # --- input -----------------------------------------------------------
    def map_touch(self, x, y):
        c = self.cfg
        if c.flag("screen", "touch_swap_xy"):
            x, y = y, x
        x = x * FB_W / c.num("screen", "touch_max_x")
        y = y * FB_H / c.num("screen", "touch_max_y")
        if c.flag("screen", "touch_invert_x"):
            x = FB_W - x
        if c.flag("screen", "touch_invert_y"):
            y = FB_H - y
        rot = int(c.num("screen", "rotate")) % 360
        if rot == 90:
            return y, FB_W - x
        if rot == 270:
            return FB_H - y, x
        if rot == 180:
            return FB_W - x, FB_H - y
        return x, y

    def settle(self, st, now=None):
        """Before drawing: a page that changed under the finger does not
        take the tap meant for the old one (Pause is where Resume comes),
        and a question goes when its print does, or after a minute."""
        now = now or time.time()
        state = self.state(st) if st else None
        if state != self.shown_state:
            if self.shown_state is not None:
                self.lock_until = max(self.lock_until, now + STATE_LOCK)
                self.confirm = self.edit = None
                self.dirty = True
            self.shown_state = state
        if (self.confirm or self.edit) and now - self.confirm_at \
                > CONFIRM_TIME:
            self.confirm = self.edit = None
            self.dirty = True

    def tap(self, x, y):
        # Every release is queued and the loop plays them all back, so the
        # second half of a quick double tap would land on the page the
        # first one opened: ignore taps for a moment after a page change.
        if time.time() < self.lock_until:
            return
        x, y = self.map_touch(x, y)
        # Nearest button within a few pixels (fingers on a small panel)
        best = None
        for rect, action in self.buttons:
            x0, y0, x1, y1 = rect
            dx = max(x0 - x, 0, x - x1)
            dy = max(y0 - y, 0, y - y1)
            dist = dx * dx + dy * dy
            if dist <= 64 and (best is None or dist < best[0]):
                best = (dist, rect, action)
        if best is None:
            return
        _, rect, action = best
        self.flash = (rect, time.time())
        self.dirty = True
        self.act(action)

    LOCKS = ("page", "goto", "sub", "file", "confirm", "confirm_yes",
             "confirm_no", "edit", "edit_no", "edit_save", "draft", "colour",
             "spool_save", "wifi_pick", "wifi_join")

    def act(self, action):
        kind = action[0]
        if kind in self.LOCKS or kind == "kb" and action[1] in (
                "cancel", "join"):
            self.lock_until = time.time() + TAP_LOCK
        if kind in ("page", "goto"):
            self.page, self.confirm, self.edit = action[1], None, None
            self.sub = action[2] if kind == "goto" else None
            self.draft = self.picked = self.part = None
            if action[1] == "files":
                self.file_page = 0
        elif kind == "sub":
            # The spool holder's own page is the filament page
            self.sub = None if action[1] == "slot:E" else action[1]
            if action[1] == "tune":
                self.part, self.objects = None, {}
        elif kind == "file":
            self.sub = action[1]
        elif kind == "files_page":
            self.file_page = max(0, self.file_page + action[1])
        elif kind == "confirm":
            self.confirm = (action[1], action[2],
                            action[3] if len(action) > 3 else "Yes")
            self.confirm_at = time.time()
        elif kind == "confirm_no":
            self.confirm = None
        elif kind == "confirm_yes":
            then, self.confirm = self.confirm[1], None
            self.act(then)
        elif kind == "gcode":
            script = action[1]
            if script == "PAUSE":
                self.paused_here = time.time()
            self.run(script, action[2], job=None if script.startswith(
                ANYTIME) else job_name(script))
        elif kind == "quick":
            # a setting: nothing to wait for, and it may go between moves
            if len(action) > 3:
                self.act(("sub", action[3]))
            self.say("Saving..." if action[1].startswith("CFS_SLOT") else
                     "Sent...", "muted", 2.)
            self.run(action[1], action[2], timeout=30)
        elif kind == "gcode_post":
            self.post(action[1], "Restarting firmware...")
        elif kind == "stop":
            self.post("/printer/emergency_stop", "Stopped")
        elif kind == "close_notice":
            self.notice = None
        elif kind == "error_ok":
            self.error_ack = action[1]
        elif kind == "jog":
            self.jog(action[1], action[2])
        elif kind == "step":
            self.step = action[1]
        elif kind == "part":
            self.part = action[1]
        elif kind.startswith("edit"):
            self.act_edit(action)
        elif kind == "draft":
            self.draft = (action[1], action[2], action[3], self.sub)
            self.picked, self.sub = None, "colour:%s:0" % action[1]
        elif kind == "colour":
            self.draft = self.picked = None
            self.sub = "colour:%s:0" % action[1]
        elif kind == "pick":
            self.picked = action[1]
        elif kind == "spool_save":
            self.spool_save(action[1], action[2])
        elif kind == "brightness":
            hs.set_brightness(action[1])
            self.save_pref("brightness", action[1])
        elif kind == "sleep":
            self.save_pref("sleep_after", action[1])
        elif kind == "tilt":
            self.start_pref("z_tilt", int(action[1]), "Levelling before "
                            "every print: %s" % ("on" if action[1] else
                                                 "off"))
        elif kind == "start":
            self.start(action[1])
        elif kind == "delete":
            self.delete(action[1])
        elif kind == "z_step":
            self.z_step(action[1])
        elif kind == "z_save":
            self.z_save()
        elif kind == "z_set":
            self.start_pref("z_offset", round(action[1], 3), "Z offset %+.3f "
                            "saved for every print" % action[1])
        elif kind == "stock":
            self.back_to_stock()
        elif kind == "wifi_scan":
            self.wifi.scan()
        elif kind == "wifi_pick":
            self.kb = {"ssid": action[1], "text": "", "shift": False,
                       "signs": False, "show": True}
        elif kind == "wifi_join":
            self.wifi_join(action[1], action[2])
        elif kind == "kb":
            self.act_keyboard(*action[1:])

    def act_edit(self, action):
        """The box that changes one value; only Save sends it."""
        kind, e = action[0], self.edit
        if kind == "edit":
            e = dict(action[1])
            e["was"], e["step"] = e["value"], e["steps"][0]
            self.edit, self.confirm_at = e, time.time()
        elif not e:
            return
        elif kind == "edit_step":
            e["step"], self.confirm_at = action[1], time.time()
        elif kind == "edit_by":
            self.confirm_at = time.time()
            v, first = e["value"], e.get("begin") or e.get("from")
            if not v and action[1] > 0 and first:
                v = first          # from "off" to something sensible
            else:
                v = round(v + action[1] * e["step"], 4)
                if v < e["low"]:
                    v = e["low"] if e.get("begin") is None else 0
            e["value"] = min(v, e["high"])
        elif kind == "edit_no":
            self.edit = None
        elif kind == "edit_save":
            self.edit = None
            if abs(e["value"] - e["was"]) > 1e-9:
                self.act(e["make"](e["value"]))

    def act_keyboard(self, what, char=""):
        kb = self.kb
        if not kb:
            return
        if what == "key":
            kb["text"] += char
            kb["shift"] = False
        elif what == "back":
            kb["text"] = kb["text"][:-1]
        elif what in ("shift", "signs", "show"):
            kb[what] = not kb[what]
        elif what == "cancel":
            self.kb = None
        elif what == "join":
            self.kb = None
            self.wifi_join(kb["ssid"], kb["text"])

    def wifi_join(self, ssid, password):
        """Back on the old network by itself when it does not work."""
        def done(ok):
            self.ip = hs.local_ip()
            self.say(self.wifi.message, "ok" if ok else "error",
                     8. if ok else 20.)
        self.say("Joining %s..." % ssid, "muted", 30.)
        self.wifi.connect(ssid, password, done)

    def spool_save(self, slot, colour):
        """The new spool (profile and colour), or just another colour."""
        if not colour:
            return
        draft = self.draft if self.draft and self.draft[0] == slot else None
        name = self.colour_word(colour) or "#" + colour
        script = "CFS_SLOT_SET SLOT=%s" % slot
        if draft:
            script += " FILAMENT=%s" % draft[1]
            name = "%s, %s" % (next((f.get("name") for f in self.library
                                     if f.get("id") == draft[1]), draft[1]),
                               name.lower())
            used = [[draft[1], colour]] + [
                s for s in self.prefs.get("spools") or []
                if list(s) != [draft[1], colour]]
            self.save_pref("spools", used[:8])
        self.draft = self.picked = None
        self.act(("quick", script + " COLOR=%s" % colour, "Saved: " + name,
                  "slot:" + slot if draft else "set:%s:0" % slot))

    def delete(self, path):
        def go():
            try:
                Mr(self.cfg.get("screen", "moonraker")).delete_file(path)
                self.files = [f for f in self.files if f[0] != path]
                if (self.page, self.sub) == ("files", path):
                    self.sub = None
                    self.lock_until = time.time() + TAP_LOCK
                self.say("File deleted", "ok")
            except Exception as e:
                self.say("Not deleted: " + self.why(e), "error", 20.)
        threading.Thread(target=go, daemon=True).start()

    def start_pref(self, name, value, done):
        """A START_PRINT variable, kept here because Klipper forgets it:
        Data.reapply() sends it again after every restart."""
        def go():
            try:
                Mr(self.cfg.get("screen", "moonraker")).run_gcode(
                    "SET_GCODE_VARIABLE MACRO=START_PRINT VARIABLE=%s "
                    "VALUE=%s" % (name, value), timeout=30)
                self.save_pref(name, value)
                self.say(done, "ok")
            except Exception as e:
                self.say(self.why(e), "error", 20.)
        threading.Thread(target=go, daemon=True).start()

    def start(self, path):
        with self.job_lock:
            if self.job:
                return
            self.job, self.job_at = ("Starting print", path), time.time()

        def go():
            try:
                Mr(self.cfg.get("screen", "moonraker")).start_print(path)
                if (self.page, self.sub) == ("files", path):
                    self.page, self.sub = "status", None
                    self.lock_until = time.time() + TAP_LOCK
                self.say("Print started", "ok")
            except (TimeoutError, OSError) as e:
                timed_out = "timed out" in str(e)
                self.say("The printer is still busy. The print starts when "
                         "that is done." if timed_out else self.why(e),
                         "warn" if timed_out else "error", 20.)
            except Exception as e:
                self.say(self.why(e), "error", 20.)
            finally:
                with self.job_lock:
                    self.job = None
                self.dirty = True
        threading.Thread(target=go, daemon=True).start()

    def z_step(self, step):
        """Every tap counts, also two quick ones on the same button."""
        def go():
            try:
                Mr(self.cfg.get("screen", "moonraker")).run_gcode(
                    "SET_GCODE_OFFSET Z_ADJUST=%.3f MOVE=1" % step,
                    timeout=30)
            except Exception as e:
                self.say(self.why(e), "error", 20.)
        threading.Thread(target=go, daemon=True).start()

    def back_to_stock(self):
        """Restarts the printer on Creality's firmware, or says why not."""
        def go():
            try:
                res = subprocess.run(
                    ["sh", os.path.join(OKL_DIR, "hi", "back-to-stock.sh")],
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    universal_newlines=True, timeout=20)
                if res.returncode:
                    raise RuntimeError(res.stdout.strip() or "it did not work")
                self.say("Restarting on Creality's firmware...", "warn", 60.)
            except (OSError, RuntimeError, subprocess.SubprocessError) as e:
                self.say(str(e).replace("\n", " "), "error", 10.)
        threading.Thread(target=go, daemon=True).start()

    def z_save(self):
        """Keep the live Z offset for future prints. START_PRINT applies
        Z = -hot_z_comp + z_offset, so z_offset = live + hot_z_comp. Read
        fresh (a step just tapped may not be in the last poll); the value
        also goes in the screen's settings file and Data.reapply() sends it
        again whenever Klipper restarts."""
        def go():
            mr = Mr(self.cfg.get("screen", "moonraker"))
            try:
                new = self.z_values(mr.query())[3]
                if new is None:
                    raise RuntimeError("Not saved: the file's filament type "
                                       "is not known yet, try again")
                mr.run_gcode("SET_GCODE_VARIABLE MACRO=START_PRINT "
                             "VARIABLE=z_offset VALUE=%.3f" % new, timeout=10)
                self.save_pref("z_offset", new)
                self.say("Z offset %+.3f saved for future prints" % new, "ok")
            except Exception as e:
                self.say(self.why(e), "error", 20.)
        threading.Thread(target=go, daemon=True).start()

    def save_pref(self, key, value):
        self.prefs[key] = value
        try:
            with self.pref_lock:
                hs.save_prefs(self.prefs)
        except Exception as e:
            print("prefs: %s" % e, flush=True)


class Sleeper:
    """Whether the panel is off. Work keeps it on; a new problem wakes it
    once, and then it may go off again while the problem lasts."""
    def __init__(self):
        self.asleep, self.awake_at, self.problem = False, time.time(), None

    def update(self, now, touched, after, tapped, work, problem):
        if work or tapped or (problem and problem != self.problem):
            self.awake_at = now
        self.problem = problem
        self.asleep = after > 0 and now - max(self.awake_at, touched) > after
        return self.asleep


def main():
    subprocess.call(["killall", "boot-play"], stderr=subprocess.DEVNULL)
    cfg = hs.Config(hs.CFG_PATH)
    screen = Screen(cfg)
    screen.ip = hs.local_ip()
    data = Data(screen)
    data.start()
    screen.thumbs.start()
    touch = hs.Touch()
    touch.start()
    screen.set_sleep(False)
    if "brightness" in screen.prefs:
        hs.set_brightness(screen.prefs["brightness"])
    last_draw, ip_at, cfg_at = 0., time.time(), 0.
    sleeper = Sleeper()
    while True:
        now = time.time()
        if now - cfg_at > 1:
            cfg_at = now
            if cfg.changed():
                cfg.reload()
                screen.apply_config()
        if now - ip_at > 30:
            ip, ip_at = hs.local_ip(), now
            if ip != screen.ip:
                screen.ip, screen.dirty = ip, True
        st, err = data.st, data.err
        screen.settle(st, now)
        taps = touch.pop()
        sleep_after = float(screen.prefs.get(
            "sleep_after", cfg.num("screen", "sleep_after")))
        was_asleep = screen.asleep
        screen.set_sleep(sleeper.update(
            now, touch.last_activity, sleep_after, bool(taps),
            bool(screen.printing(st) or screen.doing(st) or screen.confirm
                 or screen.edit),
            err or screen.print_error(st)))
        if was_asleep:
            taps = []
        for x, y in taps:
            try:
                screen.tap(x, y)
            except Exception:
                import traceback
                traceback.print_exc()
        if screen.notice and now > screen.notice[2]:
            screen.notice, screen.dirty = None, True
        if screen.flash and now - screen.flash[1] > .25:
            screen.flash, screen.dirty = None, True
        if not screen.asleep and (screen.dirty or now - last_draw > (
                5 if screen.printing(st) else 30)):
            screen.dirty = False
            st, err = data.st, data.err
            screen.settle(st, now)
            try:
                screen.show(screen.frame(st, err))
            except Exception:
                import traceback
                traceback.print_exc()
            last_draw = now
        time.sleep(0.05)


if __name__ == "__main__":
    main()
