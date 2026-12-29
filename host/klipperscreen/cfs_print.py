# KlipperScreen panel: choose the CFS slot for each colour of a print file,
# then start it. Opened by the cfs_print_map add-on when Print is pressed on
# a printer with a CFS (see cfs_print_map.py for the install steps).
#
# One row per filament the file uses: the slicer's colour and material, then
# the CFS slots A-D (and the external spool when one is loaded), the chosen
# one highlighted. The first choice is the closest loaded slot of the same
# material, as Hark Screen does on the K2. Print sends CFS_TOOL_MAP for this
# file and starts it; Cancel goes back without printing.
import logging
import os
import sys

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk, Pango

from ks_includes.screen_panel import ScreenPanel

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import cfs_print_map as pm  # noqa: E402

try:
    from panels.cfs import Swatch, colour_name, hex_to_rgb
except Exception:  # the CFS panel is not installed: plain colour blocks
    Swatch = None

    def hex_to_rgb(text):
        text = (text or "").strip().lstrip("#")
        try:
            return tuple(int(text[i:i + 2], 16) / 255. for i in (0, 2, 4))
        except ValueError:
            return None

    def colour_name(hexval):
        return ("#" + hexval) if hexval else ""

POLL_SECONDS = 3
# nearest names for a slicer colour, which is rarely one of the shop's
NAMES = (
    ("Black", "000000"), ("White", "FFFFFF"), ("Grey", "808080"),
    ("Silver", "C0C0C0"), ("Red", "E53935"), ("Orange", "FB8C00"),
    ("Yellow", "FDD835"), ("Gold", "FFC107"), ("Green", "43A047"),
    ("Lime", "C0CA33"), ("Cyan", "26EEEE"), ("Blue", "1E88E5"),
    ("Navy", "1A237E"), ("Purple", "8E24AA"), ("Pink", "EC407A"),
    ("Brown", "6D4C41"), ("Beige", "D7CCC8"), ("Terracotta", "C2643F"),
    ("Slate", "6E747A"),
)


def nearest_name(hexval):
    if not hexval:
        return ""
    return min(NAMES, key=lambda n: pm.colour_distance(hexval, n[1]))[0]


class Panel(ScreenPanel):
    def __init__(self, screen, title):
        super().__init__(screen, title or "Choose CFS colours")
        self.filename = None
        self.meta = None
        self.cfs = {}
        self.slot_data = {}
        self.filaments = []
        self.mapping = {}
        self.fallback = {}
        self.targets = list(pm.SLOT_IDS)
        self.ntools = 4
        self.poll = None
        self.starting = False
        self.slot_buttons = {}
        self.warn_labels = {}
        self.shown_key = None

        self.header = Gtk.Label(hexpand=True, halign=Gtk.Align.START,
                                xalign=0, wrap=True,
                                ellipsize=Pango.EllipsizeMode.END, lines=2)
        self.header.set_margin_start(10)
        self.header.set_margin_top(6)
        self.rows = Gtk.Grid(row_spacing=4, column_spacing=6,
                             hexpand=True, vexpand=False,
                             valign=Gtk.Align.START)
        self.rows.set_margin_start(6)
        self.rows.set_margin_end(6)
        scroll = self._gtk.ScrolledWindow()
        scroll.add(self.rows)
        self.note = Gtk.Label(hexpand=True, wrap=True, xalign=0)
        self.note.set_margin_start(10)
        self.note.set_margin_bottom(4)

        self.btn_cancel = self._gtk.Button("cancel", "Cancel", "color2")
        self.btn_cancel.connect("clicked", self.cancel)
        self.btn_print = self._gtk.Button("resume", "Print", "color3")
        self.btn_print.connect("clicked", self.start)
        actions = Gtk.Grid(column_homogeneous=True, hexpand=True)
        actions.attach(self.btn_cancel, 0, 0, 1, 1)
        actions.attach(self.btn_print, 1, 0, 1, 1)
        for b in (self.btn_cancel, self.btn_print):
            b.set_vexpand(False)
            b.set_size_request(-1, self._gtk.font_size * 4)
        actions.set_vexpand(False)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,
                      hexpand=True, vexpand=True, spacing=4)
        box.add(self.header)
        box.pack_start(scroll, True, True, 0)
        box.add(self.note)
        box.add(actions)
        self.content.add(box)

    # --- lifecycle -----------------------------------------------------
    def activate(self):
        filename = getattr(self._screen, "_hark_print_map_file", None)
        if filename != self.filename or not self.starting:
            self.filename = filename
            self.meta = None
            self.filaments = []
            self.mapping = {}
            self.shown_key = None
            self.starting = False
        self.header.set_markup("<b>%s</b>\n<small>%s</small>" % (
            GLib.markup_escape_text(self.filename or "?"),
            "Tap a slot to change which colour prints from it"))
        self._set_note("Reading the file and the CFS…")
        self.btn_print.set_sensitive(False)
        self._clear_rows()
        if self.filename:
            self._screen._ws.api.get_file_metadata(self.filename,
                                                   self._on_meta)
        self.refresh()
        if self.poll is None:
            self.poll = GLib.timeout_add_seconds(POLL_SECONDS, self.refresh)

    def deactivate(self):
        if self.poll is not None:
            GLib.source_remove(self.poll)
            self.poll = None

    def refresh(self, *args):
        try:
            self._screen._ws.api.query_objects(
                {"k2_cfs": ["fitted", "online", "slots_loaded",
                            "active_slot", "feed_slot"],
                 "hark_cfs_slots": ["slots", "tool_map_set", "tool_map_file",
                                    "map_tools", "map_targets"]},
                self._on_status)
        except Exception:
            logging.exception("cfs print: query failed")
        return True

    # --- data ----------------------------------------------------------
    def _on_meta(self, data, method=None, params=None):
        if (params or {}).get("filename") != self.filename:
            return
        if not isinstance(data, dict) or "result" not in data:
            # no details (an odd file): one unknown colour on T0
            self.meta = {}
        else:
            self.meta = data["result"]
        self._update()

    def _on_status(self, data, method=None, params=None):
        if not isinstance(data, dict) or "result" not in data:
            self._set_note("No answer from the printer")
            return
        status = data["result"].get("status", {})
        self.cfs = status.get("k2_cfs") or {}
        self.slot_data = status.get("hark_cfs_slots") or {}
        self._update()

    def _records(self):
        """Slot records, with 'loaded' from the CFS's own sensors when it
        has reported them (the record keeps what was last set)."""
        records = {k: dict(v) for k, v in
                   (self.slot_data.get("slots") or {}).items()}
        loaded = self.cfs.get("slots_loaded")
        if isinstance(loaded, list):
            for i, s in enumerate(pm.SLOT_IDS):
                if i < len(loaded) and s in records:
                    records[s]["loaded"] = bool(loaded[i])
        return records

    def _fitted(self):
        return self.cfs.get("fitted") is not False

    def _update(self):
        if self.meta is None or not self.slot_data or self.starting:
            return
        records = self._records()
        if not self.mapping:
            self.ntools = len(self.slot_data.get("map_tools") or "1234")
            targets = [t for t in self.slot_data.get("map_targets") or
                       pm.SLOT_IDS if t != pm.EXTERNAL]
            self.targets = targets or list(pm.SLOT_IDS)
            self.filaments = pm.file_filaments(self.meta)
            usable = [f for f in self.filaments if f["tool"] < self.ntools]
            explicit = self.slot_data.get("tool_map_set") or {}
            if self.slot_data.get("tool_map_file") not in ("", None,
                                                          self.filename):
                explicit = {}
            fitted = self._fitted()
            self.mapping = pm.guess_tool_map(usable, records, fitted,
                                             explicit, self.targets)
            self.fallback = pm.guess_tool_map(usable, records, fitted, None,
                                              self.targets) if fitted else {}
            if pm.EXTERNAL in self.fallback.values():
                self.fallback = {f["tool"]: pm.default_slot(f["tool"],
                                                            self.targets)
                                 for f in usable}
        # rebuild only when what is shown changes
        key = repr((sorted(self.mapping.items()), [
            (s, r.get("loaded"), r.get("color"), r.get("type"),
             r.get("name")) for s, r in sorted(records.items())],
            self.cfs.get("online")))
        if key != self.shown_key:
            self.shown_key = key
            self._build_rows(records)
        self._render_status(records)

    # --- drawing -------------------------------------------------------
    def _clear_rows(self):
        for child in self.rows.get_children():
            self.rows.remove(child)
        self.slot_buttons = {}
        self.warn_labels = {}

    def _swatch(self, hexval, size):
        if Swatch is not None:
            sw = Swatch(size)
            sw.set_rgb(hex_to_rgb(hexval) if hexval else None)
            sw.set_hexpand(False)
            sw.set_vexpand(False)
            return sw
        return Gtk.Label(label="■")

    def _targets_shown(self, records):
        shown = list(self.targets) if self._fitted() else []
        ext = records.get(pm.EXTERNAL) or {}
        if ext.get("loaded") or not self._fitted():
            shown.append(pm.EXTERNAL)
        return shown

    def _build_rows(self, records):
        self._clear_rows()
        size = int(self._gtk.font_size * 1.8)
        targets = self._targets_shown(records)
        row = 0
        for f in self.filaments:
            t = f["tool"]
            head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6,
                           valign=Gtk.Align.CENTER)
            head.add(self._swatch(f["colour"], size))
            text = Gtk.Label(xalign=0, wrap=True)
            colour = nearest_name(f["colour"])
            text.set_markup("<b>Colour %d</b>\n<small>%s</small>" % (
                t + 1, GLib.markup_escape_text(
                    " · ".join(x for x in (f["type"], colour) if x)
                    or "no details in the file")))
            head.add(text)
            head.set_size_request(self._gtk.font_size * 9, -1)
            self.rows.attach(head, 0, row, 1, 1)
            if t >= self.ntools:
                lab = Gtk.Label(label="Only T0-T%d can be mapped: this colour "
                                "cannot print" % (self.ntools - 1), xalign=0,
                                wrap=True)
                self.rows.attach(lab, 1, row, len(targets) or 1, 1)
                row += 1
                continue
            for i, slot in enumerate(targets):
                btn = self._slot_button(slot, records.get(slot) or {}, size)
                btn.connect("clicked", self.pick, t, slot)
                self.rows.attach(btn, 1 + i, row, 1, 1)
                self.slot_buttons[(t, slot)] = btn
            warn = Gtk.Label(xalign=0, wrap=True)
            self.rows.attach(warn, 1, row + 1, len(targets) or 1, 1)
            self.warn_labels[t] = warn
            row += 2
        self.rows.show_all()

    def _slot_button(self, slot, rec, size):
        btn = Gtk.Button(hexpand=True, valign=Gtk.Align.CENTER)
        btn.get_style_context().add_class("frame-item")
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        head = Gtk.Label()
        head.set_markup("<big><b>%s</b></big>" % (
            "Spool" if slot == pm.EXTERNAL else slot))
        box.add(head)
        loaded = bool(rec.get("loaded"))
        box.add(self._swatch(rec.get("color") if loaded else "", size))
        name = Gtk.Label(ellipsize=Pango.EllipsizeMode.END, xalign=0,
                         hexpand=True, wrap=True, lines=3,
                         wrap_mode=Pango.WrapMode.WORD_CHAR,
                         max_width_chars=12)
        if loaded:
            detail = rec.get("name") or rec.get("type") or "unknown"
            cname = colour_name(rec.get("color") or "")
            name.set_markup("<small>%s</small>" % GLib.markup_escape_text(
                detail + ("\n" + cname if cname else "")))
        else:
            name.set_markup("<small>empty</small>")
        box.add(name)
        btn.add(box)
        return btn

    def _render_status(self, records):
        for (t, slot), btn in self.slot_buttons.items():
            ctx = btn.get_style_context()
            if self.mapping.get(t) == slot:
                ctx.add_class("button_active")
            else:
                ctx.remove_class("button_active")
        issues = pm.problems([f for f in self.filaments
                              if f["tool"] < self.ntools], self.mapping,
                             records)
        for t, lab in self.warn_labels.items():
            text = issues.get(t, "")
            lab.set_markup("<span foreground='#FB8C00'><small>⚠ %s</small>"
                           "</span>" % GLib.markup_escape_text(text)
                           if text else "")
        empty = [t for t, txt in issues.items() if "empty" in txt]
        if self._fitted() and self.cfs.get("online") is False:
            self._set_note("The CFS is not answering: check its cable and "
                           "power")
            self.btn_print.set_sensitive(False)
        elif empty:
            self._set_note("Choose a loaded slot for every colour")
            self.btn_print.set_sensitive(False)
        else:
            used = sorted(set(self.mapping.values()))
            self._set_note("Prints from %s" % ", ".join(
                "the spool" if s == pm.EXTERNAL else "slot " + s
                for s in used))
            self.btn_print.set_sensitive(True)

    def _set_note(self, text):
        self.note.set_markup(GLib.markup_escape_text(text))

    # --- actions -------------------------------------------------------
    def pick(self, widget, tool, slot):
        if self.starting:
            return
        self.mapping = pm.choose(self.mapping, tool, slot, self.fallback)
        self.shown_key = None
        self._update()

    def cancel(self, widget=None):
        panels = self._screen._cur_panels
        home = len(panels) > 1 and panels[-2] == "job_status"
        self._screen._menu_go_back(home=home)

    def start(self, widget=None):
        if self.starting or not self.filename:
            return
        self.starting = True
        self.btn_print.set_sensitive(False)
        self.btn_cancel.set_sensitive(False)
        self._set_note("Starting the print…")
        script = pm.tool_map_script(self.filename, self.mapping)
        logging.info(f"cfs print: {script}")
        self._screen._ws.api.gcode_script(script, self._on_mapped)

    def _on_mapped(self, data, method=None, params=None):
        error = (data or {}).get("error") if isinstance(data, dict) else None
        if error:
            msg = str(error.get("message", error)) if isinstance(
                error, dict) else str(error)
            default = all(s == pm.default_slot(t, self.targets)
                          for t, s in self.mapping.items())
            # a Klipper from before CFS_TOOL_MAP prints A-D as T0-T3
            if not (default and "Unknown command" in msg):
                self._failed("Could not set the slots: %s" % msg)
                return
        api = self._screen._ws.api
        if getattr(api.print_start, "_hark_print_map", False):
            api.print_start(self.filename, self._on_started, hark_mapped=True)
        else:
            api.print_start(self.filename, self._on_started)

    def _on_started(self, data, method=None, params=None):
        error = (data or {}).get("error") if isinstance(data, dict) else None
        if error:
            self._screen._ws.api.gcode_script("CFS_TOOL_MAP RESET=1 QUIET=1")
            msg = str(error.get("message", error)) if isinstance(
                error, dict) else str(error)
            self._failed("Did not start: %s" % msg)
            return
        # KlipperScreen opens the job page by itself once printing starts;
        # a file that ends at once never shows as printing, so leave anyway
        GLib.timeout_add_seconds(5, self._leave_if_shown)

    def _leave_if_shown(self):
        self.starting = False
        self.btn_cancel.set_sensitive(True)
        panels = self._screen._cur_panels
        if panels and panels[-1] == pm.PANEL:
            self._screen._menu_go_back(home=True)
        return False

    def _failed(self, text):
        logging.warning(f"cfs print: {text}")
        self.starting = False
        self.btn_cancel.set_sensitive(True)
        self._set_note(text)
        self.shown_key = None
        self._update()
