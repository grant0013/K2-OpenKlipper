# KlipperScreen add-on: choose the CFS slot for each colour before a print
# starts, like Hark Screen's print page on the K2.
#
# Print from the file list (or Restart on the job page) on a printer with a
# CFS opens the "cfs_print" panel instead of starting at once. It lists the
# file's filaments (colour and material from the slicer) beside the CFS
# slots, picks the closest loaded slot for each, and lets a tap change it.
# Print sends CFS_TOOL_MAP RESET=1 FILE=... T0=.. T1=.. for that file, then
# starts it; START_PRINT and T0-T3 then load the mapped slots. A printer
# without k2_cfs / hark_cfs_slots (the Ender 5 Plus on the same host)
# starts as before.
#
# Install (KlipperScreen on the Hi's host PC):
#   ln -s ~/okl-hi/host/klipperscreen/cfs_print_map.py ~/KlipperScreen/addons/hark_cfs_print_map.py
#   ln -s ~/okl-hi/host/klipperscreen/cfs_print.py ~/KlipperScreen/panels/cfs_print.py
#   KlipperScreen.conf [main]: enable_addons: True
#
# The helpers below are plain Python (no Gtk) so they can be tested off the
# host; they match harkscreen/harkscreen.py's file_filaments /
# guess_tool_map / tool_map_script.
import json
import logging
import re

SLOT_IDS = "ABCD"
EXTERNAL = "E"
PANEL = "cfs_print"


# --- file and slot helpers -----------------------------------------------
def file_filaments(meta):
    """The filaments a print file uses, from Moonraker's metadata, as
    [{"tool": n, "colour": "RRGGBB" or "", "type": "PLA" or ""}]. OrcaSlicer
    lists every filament of the project; the ones with no weight in
    filament_weights are not printed and left out. A file with no filament
    details at all is one unknown filament on T0."""
    def as_list(value):
        if isinstance(value, (list, tuple)):
            return [str(v) for v in value]
        value = str(value or "").strip()
        if value.startswith("["):
            try:
                return [str(v) for v in json.loads(value)]
            except ValueError:
                value = value.strip("[]")
        return [v.strip(" \"'") for v in re.split(r"[;,]", value)]
    meta = meta or {}
    colours = [c.strip().lstrip("#")[:6].upper() for c in as_list(
        meta.get("filament_colors") or meta.get("extruder_colors"))]
    colours = [c if re.fullmatch(r"[0-9A-F]{6}", c) else "" for c in colours]
    kinds = [k.strip().upper() for k in as_list(meta.get("filament_type"))]
    while colours and not colours[-1]:
        colours.pop()
    while kinds and not kinds[-1]:
        kinds.pop()
    count = max(len(colours), len(kinds))
    if not count:
        return [{"tool": 0, "colour": "", "type": ""}]
    weights = meta.get("filament_weights")
    used = list(range(count))
    if isinstance(weights, (list, tuple)) and len(weights) == count:
        try:
            picked = [i for i in used if float(weights[i] or 0) > 0]
        except (TypeError, ValueError):
            picked = []
        used = picked or used
    return [{"tool": i, "colour": colours[i] if i < len(colours) else "",
             "type": kinds[i] if i < len(kinds) else ""} for i in used]


def hex_rgb(value):
    value = (value or "").strip().lstrip("#")
    try:
        return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError:
        return (0, 0, 0)


def colour_distance(a, b):
    if not a or not b:
        return 0
    return sum((x - y) ** 2 for x, y in zip(hex_rgb(a), hex_rgb(b)))


def default_slot(tool, targets):
    """The slot a tool prints from with no map: T0 the first slot, ..."""
    return targets[tool % len(targets)]


def guess_tool_map(filaments, records, fitted=True, explicit=None,
                   targets=SLOT_IDS):
    """A slot for each filament: a loaded slot of the same material and the
    nearest colour, a free slot before one already chosen when they are as
    close; the external spool (E) for a one-filament file whose material
    only it has. explicit (CFS_TOOL_MAP's entries for this file) wins where
    it names a tool. Without a CFS everything prints from the external
    spool."""
    tools = [f["tool"] for f in filaments]
    if not fitted:
        return {t: EXTERNAL for t in tools}
    explicit = explicit or {}
    targets = list(targets or SLOT_IDS)
    loaded = [s for s in targets if (records.get(s) or {}).get("loaded")]
    out = {}
    f = None
    for f in filaments:
        t = f["tool"]
        if explicit.get("T%d" % t) in targets + [EXTERNAL]:
            out[t] = explicit["T%d" % t]
            continue
        best = None
        for s in loaded:
            rec = records[s]
            kind = (rec.get("type") or "").strip().upper()
            score = (bool(f["type"]) and kind != f["type"],
                     colour_distance(f["colour"], rec.get("color")),
                     s in out.values(), s != default_slot(t, targets),
                     targets.index(s))
            if best is None or score < best[0]:
                best = (score, s)
        out[t] = best[1] if best else default_slot(t, targets)
    if EXTERNAL in out.values():
        out = {t: EXTERNAL for t in tools}
    elif len(filaments) == 1 and f["type"] and not explicit:
        ext = records.get(EXTERNAL) or {}
        same = [s for s in loaded if (records[s].get("type") or "")
                .strip().upper() == f["type"]]
        if (not same and ext.get("loaded")
                and (ext.get("type") or "").strip().upper() == f["type"]):
            out = {tools[0]: EXTERNAL}
    return out


def choose(mapping, tool, slot, fallback):
    """A tap on a slot for one filament. The external spool prints every
    filament (the CFS cannot feed alongside it); leaving it, the others go
    back to their CFS guess (fallback)."""
    mapping = dict(mapping)
    if slot == EXTERNAL:
        return {t: EXTERNAL for t in mapping}
    if EXTERNAL in mapping.values():
        mapping = {t: fallback.get(t, SLOT_IDS[t % 4]) for t in mapping}
    mapping[tool] = slot
    return mapping


def problems(filaments, mapping, records):
    """{tool: text} for choices that will not print as sliced: an empty
    slot, or a different material from the file's."""
    out = {}
    for f in filaments:
        slot = mapping.get(f["tool"])
        rec = records.get(slot) or {}
        if not rec.get("loaded"):
            out[f["tool"]] = "slot %s is empty" % slot
            continue
        kind = (rec.get("type") or "").strip().upper()
        if f["type"] and kind and kind != f["type"]:
            out[f["tool"]] = "file is %s, slot %s has %s" % (
                f["type"], slot, kind)
    return out


def tool_map_script(path, mapping):
    """CFS_TOOL_MAP for the print about to start."""
    line = 'CFS_TOOL_MAP RESET=1 FILE="%s"' % path.replace('"', "")
    for t in sorted(mapping):
        line += " T%d=%s" % (t, mapping[t])
    return line


# --- the hook ------------------------------------------------------------
def printer_has_cfs(printer):
    try:
        sections = printer.get_config_section_list()
    except Exception:
        return False
    if "k2_cfs" not in sections or "hark_cfs_slots" not in sections:
        return False
    # cfs_fitted: False (the Hi since 11 Dec 2026): only the spool holder,
    # every colour prints from it, so there is nothing to choose. The page
    # could also block the print when the spool was marked empty.
    try:
        cfg = printer.get_config_section("k2_cfs") or {}
    except Exception:
        cfg = {}
    fitted = str(cfg.get("cfs_fitted", "auto")).strip().lower()
    return fitted not in ("false", "no", "off", "0")


def init(screen):
    """Wrap MoonrakerApi.print_start: on a CFS printer, show the slot page
    first. The page starts the print itself with hark_mapped=True."""
    from gi.repository import GLib
    from ks_includes.MoonrakerApi import MoonrakerApi

    original = MoonrakerApi.print_start
    if getattr(original, "_hark_print_map", False):
        return

    def print_start(api, filename, callback=None, *args, hark_mapped=False):
        try:
            wanted = (not hark_mapped and printer_has_cfs(screen.printer)
                      and screen.printer.state not in ("printing", "paused"))
        except Exception:
            logging.exception("cfs print map: check failed")
            wanted = False
        if not wanted:
            return original(api, filename, callback, *args)
        logging.info(f"cfs print map: choose slots for {filename}")
        screen._hark_print_map_file = filename

        def show():
            screen.show_panel(PANEL, "Choose CFS colours")
            return False
        GLib.idle_add(show)
        return None

    print_start._hark_print_map = True
    MoonrakerApi.print_start = print_start
