# CFS slot filament records and filament library for the K2 open stack.
#
# Stores what is loaded in each CFS slot and a library of user filament
# profiles in a JSON file, exposes both through get_status for Moonraker
# clients (Mainsail/Fluidd panels, the K2 Companion app), publishes the slots
# to Moonraker's lane_data namespace so OrcaSlicer can sync them, applies a
# slot's pressure advance when it is armed for a print, and keeps the
# button-driven prompt editor for UIs without the CFS panel.
#
# Copyright (C) 2026 Grant Harkness (Hark Tech)
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import json, logging, os, re, threading, time, urllib.request

# A-D are the CFS slots; E is the external spool on the rear holder, used
# when the printer has no CFS (k2_cfs fitted False)
CFS_SLOTS = ('A', 'B', 'C', 'D')
EXTERNAL = 'E'
SLOTS = CFS_SLOTS + (EXTERNAL,)
# The print file's filaments (tools T0-T3). By default T0-T3 print from
# slots A-D; CFS_TOOL_MAP points them at other slots, or at the external
# spool, for the next print, like the mapping step of Creality's screen.
TOOLS = ('T0', 'T1', 'T2', 'T3')
# A map target is a slot id. CFS boxes chain on the bus at 0x01-0x04
# (Creality numbers their slots T1A..T4D); box 1's slots are plain A-D, a
# later box's carry its number ("2A".."4D"), E is the external spool. The
# driver addresses box 1 only (k2_motor_bus cfs_addr), so only box 1's ids
# are accepted today; the others are recognised and refused.
CFS_BOXES = 1
MAX_CFS_BOXES = 4
SLOT_ID_RE = re.compile(r'^([1-9])?([A-D])$')


def slot_id(box, letter):
    return letter if box == 1 else '%d%s' % (box, letter)


def map_targets(boxes=CFS_BOXES):
    """Slot ids a tool can be mapped to, in order, the external spool last."""
    return [slot_id(b, l) for b in range(1, boxes + 1)
            for l in CFS_SLOTS] + [EXTERNAL]
# A map is checked once a second while one is set: kept while its print
# runs, cleared when that print ends (complete, cancelled or an error)
MAP_POLL = 1.0
TYPE_ORDER = ('PLA', 'PETG', 'ABS', 'ASA', 'TPU', 'PLA-CF', 'PETG-CF')
COLOURS = (
    ('Black', '000000'), ('White', 'FFFFFF'), ('Grey', '808080'),
    ('Silver', 'C0C0C0'), ('Red', 'E53935'), ('Orange', 'FB8C00'),
    ('Yellow', 'FDD835'), ('Gold', 'FFC107'), ('Green', '43A047'),
    ('Lime', 'C0CA33'), ('Cyan', '26EEEE'), ('Blue', '1E88E5'),
    ('Navy', '1A237E'), ('Purple', '8E24AA'), ('Pink', 'EC407A'),
    ('Brown', '6D4C41'), ('Beige', 'D7CCC8'),
)
# The fuller palette for touchscreens and colour names: the 17 above plus
# Hark Tech's stocked filament colours, grouped Solid / Matte / Silk / Multi /
# Carbon fibre (hark_colours.json; names are unique, so COLOR=Matte Navy
# works). The Mainsail prompt editor keeps the 17 buttons.
COLOURS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            'hark_colours.json')


def load_palette(path=COLOURS_FILE):
    palette = [{'group': 'Solid', 'name': n, 'hex': h} for n, h in COLOURS]
    try:
        with open(path, encoding='utf-8') as f:
            extra = json.load(f)['colours']
    except Exception:
        logging.exception("hark_cfs_slots: no colour palette (%s)", path)
        return palette
    names = set(c['name'].lower() for c in palette)
    for c in extra:
        try:
            entry = {'group': str(c.get('group') or 'Solid'),
                     'name': str(c['name']),
                     'hex': str(c['hex']).lstrip('#').upper()[:6]}
            int(entry['hex'], 16)
        except (KeyError, TypeError, ValueError):
            continue
        if len(entry['hex']) == 6 and entry['name'].lower() not in names:
            names.add(entry['name'].lower())
            palette.append(entry)
    return palette


PALETTE = load_palette()
# Settings a calibration or an edit tunes for one filament (and colour):
# remembered per filament profile, so the same filament loaded again later,
# in any slot, comes back with them (CFS_SLOT_SET FILAMENT=)
TUNED_KEYS = ('nozzle_temp', 'nozzle_first', 'bed_temp', 'pressure_advance',
              'flow_ratio', 'retract_length', 'retract_speed', 'fan_min',
              'fan_max')
# Filament settings: (key, gcode parameter, type, OrcaSlicer preset key).
# Keys follow the K2/Orca preset fields so profiles move between them as is.
SETTINGS = (
    ('nozzle_temp', 'NOZZLE', int, 'nozzle_temperature'),
    ('nozzle_first', 'NOZZLE_FIRST', int, 'nozzle_temperature_initial_layer'),
    ('min_temp', 'MIN_TEMP', int, 'nozzle_temperature_range_low'),
    ('max_temp', 'MAX_TEMP', int, 'nozzle_temperature_range_high'),
    ('bed_temp', 'BED', int, 'hot_plate_temp'),
    ('pressure_advance', 'PA', float, 'pressure_advance'),
    ('flow_ratio', 'FLOW', float, 'filament_flow_ratio'),
    ('retract_length', 'RETRACT', float, 'filament_retraction_length'),
    ('retract_speed', 'RETRACT_SPEED', float, 'filament_retraction_speed'),
    ('fan_min', 'FAN_MIN', int, 'fan_min_speed'),
    ('fan_max', 'FAN_MAX', int, 'fan_max_speed'),
    # mm^3/s; k2_cfs purges at a share of it (purge_flow_fraction)
    ('max_flow', 'MAX_FLOW', float, 'filament_max_volumetric_speed'),
)
SETTING_KEYS = tuple(s[0] for s in SETTINGS)
# Upper limit of a float setting's gcode parameter (default 10). Retraction
# speed is mm/s as in Orca (40 typical): Mainsail's profile save of
# RETRACT_SPEED=40 was refused by the default 10 (Hi, 2 Dec 2026).
SETTING_MAX = {'max_flow': 100., 'retract_speed': 150.}
# Fluidd closes a prompt when the command behind a prompt button completes,
# which would also close a prompt sent by that command. Send the next dialog
# just after the command has finished.
PROMPT_DELAY = 0.4
# More filaments of one type than this in the prompt editor: pick the brand
# first (the Hi's library has 130+ PLAs)
PROMPT_MAX_BUTTONS = 24
# Creality filament name -> the filament_id of OrcaSlicer's own Creality K2
# preset (tools/orca/make_orca_filament_ids.py). Orca 2.5.0-beta and later
# pick the preset carrying a lane's filament_id, so a slot of Hyper PLA syncs
# as "Hyper PLA @K2-all" instead of "Generic PLA".
ORCA_IDS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             'hark_orca_ids.json')


def load_orca_ids(path=ORCA_IDS_FILE):
    try:
        with open(path, encoding='utf-8') as f:
            return dict(json.load(f)['ids'])
    except Exception:
        logging.exception("hark_cfs_slots: no OrcaSlicer filament ids (%s)",
                          path)
        return {}


EMPTY = dict({'loaded': False, 'filament': '', 'type': '', 'name': '',
              'brand': '', 'color': '', 'filament_id': '',
              'source': 'empty'}, **{k: 0 for k in SETTING_KEYS})


def _norm_colour(value):
    """Accept a colour name, RRGGBB, #RRGGBB or Creality's #0RRGGBB."""
    value = value.strip()
    for c in PALETTE:
        if value.lower() == c['name'].lower():
            return c['hex']
    value = value.lstrip('#')
    if len(value) == 7 and value[0] == '0':
        value = value[1:]
    if len(value) == 8:
        value = value[:6]
    if len(value) != 6:
        raise ValueError("colour must be a name or RRGGBB")
    int(value, 16)
    return value.upper()


def _colour_name(hexval):
    if not hexval:
        return ''
    for c in PALETTE:
        if c['hex'] == hexval.upper():
            return c['name']
    return '#' + hexval.upper()


def _quote(value):
    return '"%s"' % value.replace('"', '')


def _cast(cast, value):
    if isinstance(value, list):
        value = value[0] if value else None
    if value in (None, '', 'nil'):
        return 0
    try:
        return cast(float(value)) if cast is int else cast(value)
    except (TypeError, ValueError):
        return 0


class SharedList(list):
    """A list macros may read but not change. Klipper deep-copies the whole
    status of an object each time a macro names it; the filament library
    (about 250 KB) took 0.24 s per copy on the K2's own computer, twice for
    every M106, and the print ran out of queued moves ("Stepper too far in
    past", 2026-12-17). get_status makes a new one each time, so a change is
    still seen by subscribers."""
    def __deepcopy__(self, memo):
        return self

class HarkCfsSlots:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.gcode = self.printer.lookup_object('gcode')
        self.reactor = self.printer.get_reactor()
        self.store_path = config.get(
            'store_path',
            '/mnt/UDISK/printer_data_mainline/config/hark_cfs_slots.json')
        self.creality_dir = config.get(
            'creality_dir', '/mnt/UDISK/creality/userdata/box')
        self.moonraker_url = config.get(
            'moonraker_url', 'http://127.0.0.1:7126').rstrip('/')
        self.materials = []
        self.library = {}
        # filament id -> {'*': settings, 'RRGGBB': settings}: what was last
        # tuned for that filament, and for that filament in that colour
        self.tuned = {}
        self.slots = {}
        self.revision = 0
        # CFS_TOOL_MAP: tool -> slot set for the next print, and the file it
        # was set for ('' = whatever prints next)
        self.tool_map = {}
        self.tool_map_file = ''
        self.tool_map_used = False
        self._map_timer = None
        self.orca_ids = load_orca_ids()
        self._orca_ids_lower = dict((k.lower(), v)
                                    for k, v in self.orca_ids.items())
        # One poster thread; it always sends the newest lanes
        self._lanes_pending = None
        self._lanes_lock = threading.Lock()
        self._lanes_thread = None
        self._load_database()
        self._load_store()
        self.printer.register_event_handler('klippy:ready',
                                            self._publish_lanes)
        self.printer.register_event_handler('klippy:ready',
                                            self._ready_tool_map)
        for cmd, desc in (
                ('CFS_SLOTS', "Show the CFS slots and edit what is loaded"),
                ('CFS_SLOT_EDIT', "Step through the CFS slot editor"),
                ('CFS_SLOT_SET', "Set a CFS slot: SLOT= FILAMENT= or NAME=, "
                                 "COLOR=, setting overrides"),
                ('CFS_SLOT_CLEAR', "Mark a CFS slot as empty: SLOT="),
                ('CFS_SLOT_APPLY', "Apply a slot's pressure advance: SLOT="),
                ('CFS_SLOTS_CLOSE', "Close the CFS slot dialog"),
                ('CFS_FILAMENT_SAVE', "Create or update a filament profile: "
                                      "[ID=] [BASE=] NAME= TYPE= BRAND= "
                                      "COLOR= NOZZLE= BED= PA= FLOW= ..."),
                ('CFS_FILAMENT_DELETE', "Delete a custom filament: ID="),
                ('CFS_TOOL_MAP', "Choose the slot each filament of the next "
                                 "print uses: T0=A-E .. T3=A-E (E = external "
                                 "spool), [FILE=], RESET=1; no arguments "
                                 "shows the map")):
            self.gcode.register_command(
                cmd, getattr(self, 'cmd_' + cmd), desc=desc)

    # --- persistence ---------------------------------------------------
    def _load_database(self):
        path = os.path.join(self.creality_dir, 'material_database.json')
        try:
            with open(path, encoding='utf-8') as f:
                data = json.load(f)
            seen = set()
            for entry in data['result']['list']:
                base = entry.get('base', entry)
                kv = entry.get('kvParam', {})
                if not base.get('name') or base['name'] in seen:
                    continue
                seen.add(base['name'])
                mat = {
                    'id': 'cr-' + str(base.get('id', '')),
                    'source': 'creality',
                    'filament_id': base.get('id', ''),
                    'name': base.get('name', ''),
                    'brand': base.get('brand', ''),
                    'type': base.get('meterialType', ''),
                    'color': '',
                }
                for key, _, cast, orca in SETTINGS:
                    mat[key] = _cast(cast, kv.get(orca))
                mat['min_temp'] = mat['min_temp'] or _cast(
                    int, base.get('minTemp'))
                mat['max_temp'] = mat['max_temp'] or _cast(
                    int, base.get('maxTemp'))
                self.materials.append(mat)
        except Exception:
            logging.exception("hark_cfs_slots: material database not loaded")

    def _seed_from_creality(self):
        path = os.path.join(self.creality_dir, 'material_box_info.json')
        slots = {s: dict(EMPTY) for s in SLOTS}
        try:
            with open(path, encoding='utf-8') as f:
                info = json.load(f)['Material']['info'][0]['list']
            for item in info:
                slot = item.get('materialId')
                if slot in slots:
                    slots[slot] = self._slot_record(
                        self._find_filament(item.get('name', '')),
                        name=item.get('name', ''),
                        colour=_norm_colour(item.get('color', '#0000000')),
                        source='creality_rfid' if item.get('rfid')
                        else 'creality')
        except Exception:
            logging.exception("hark_cfs_slots: Creality slot seed failed")
        return slots

    def _load_store(self):
        try:
            with open(self.store_path, encoding='utf-8') as f:
                data = json.load(f)
            self.slots = {s: dict(EMPTY, **data['slots'].get(s, {}))
                          for s in SLOTS}
            self.library = {f['id']: f for f in data.get('library', [])}
            self.tuned = {k: v for k, v in (data.get('tuned') or {}).items()
                          if isinstance(v, dict)}
            self.revision = int(data.get('revision', 0))
            tm = data.get('tool_map') or {}
            self.tool_map = {t: v for t, v in (tm.get('map') or {}).items()
                             if t in TOOLS and v in map_targets()}
            self.tool_map_file = str(tm.get('file') or '')
        except (IOError, OSError, ValueError, KeyError):
            self.slots = self._seed_from_creality()
            self._save()
            return
        # Slots saved before filament settings existed: fill them in from
        # the matching profile once.
        upgraded = False
        for slot, rec in self.slots.items():
            if rec['loaded'] and not rec.get('filament'):
                fil = self._find_filament(rec['name'])
                if fil:
                    self.slots[slot] = self._slot_record(
                        fil, colour=rec['color'], source=rec['source'])
                    upgraded = True
            elif rec['loaded']:
                # A setting added since the slot was saved (max_flow):
                # take it from the slot's profile, keep everything else
                saved = data['slots'].get(slot, {})
                missing = [k for k in SETTING_KEYS if k not in saved]
                fil = self._find_filament(rec['filament']) if missing \
                    else None
                if fil:
                    for key in missing:
                        rec[key] = fil.get(key, 0)
                    upgraded = True
        if upgraded:
            self._save()

    def _save(self, slots_changed=True):
        # slots_changed False: only the tool map changed, so the slot
        # revision stays and OrcaSlicer's lanes are not posted again
        if slots_changed:
            self.revision += 1
        tmp = self.store_path + '.tmp'
        try:
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump({'revision': self.revision, 'slots': self.slots,
                           'library': list(self.library.values()),
                           'tuned': self.tuned,
                           'tool_map': {'map': self.tool_map,
                                        'file': self.tool_map_file}},
                          f, indent=2, sort_keys=True)
            os.replace(tmp, self.store_path)
        except OSError as exc:
            # A full or read-only disk must not shut Klipper down (this also
            # runs from timers and mid-print commands)
            logging.exception("hark_cfs_slots: could not save %s",
                              self.store_path)
            self.gcode.respond_raw(
                "!! Could not save the CFS slot records (%s): this change"
                " is lost at the next restart" % (exc,))
        if slots_changed:
            self._publish_lanes()

    def get_status(self, eventtime):
        # Klipper sends subscribers only the fields whose value changed since
        # the last report, comparing against the object it was given before.
        # Return copies so in-place edits are seen as changes. The static
        # 'materials' list is therefore sent once.
        tools = self.tool_slots(eventtime)
        return {'slots': {k: dict(v) for k, v in self.slots.items()},
                'library': SharedList(dict(f) for f in self.library.values()),
                'revision': self.revision,
                'materials': SharedList(self.materials),
                # static: the touchscreen's colour choices
                'colours': PALETTE,
                # what was tuned per filament (and colour), see tuned_for()
                'tuned': {k: dict(v) for k, v in self.tuned.items()},
                # the slot each tool prints from now ('' = it cannot print)
                'tool_map': tools,
                # what CFS_TOOL_MAP set, and for which file
                'tool_map_set': dict(self.tool_map),
                'tool_map_file': self.tool_map_file,
                # True when the print runs from the external spool alone
                'tool_map_external': self.map_external(tools),
                # the tools a file can use and the slot ids they can map to
                'map_tools': list(TOOLS),
                'map_targets': map_targets() if self.cfs_fitted()
                               else [EXTERNAL]}

    def cfs_fitted(self):
        cfs = self.printer.lookup_object('k2_cfs', None)
        return cfs is None or cfs.fitted

    def visible_slots(self):
        return CFS_SLOTS if self.cfs_fitted() else (EXTERNAL,)

    # --- tool map (CFS_TOOL_MAP) ---------------------------------------
    def _print_state(self, eventtime=None):
        ps = self.printer.lookup_object('print_stats', None)
        if ps is None:
            return '', ''
        st = ps.get_status(self.reactor.monotonic()
                           if eventtime is None else eventtime)
        return st.get('state', ''), st.get('filename', '')

    def _map_in_force(self, eventtime=None):
        """The CFS_TOOL_MAP entries that apply: all of them, unless the map
        was set for one file and a different file is printing."""
        if not self.tool_map:
            return {}
        if self.tool_map_file:
            state, filename = self._print_state(eventtime)
            if (state in ('printing', 'paused')
                    and filename.lstrip('/') != self.tool_map_file):
                return {}
        return self.tool_map

    def tool_slots(self, eventtime=None):
        """Slot for each tool. With a CFS: the map's entries, the rest A-D,
        or all the external spool when the map uses it (the CFS cannot feed
        while the rear spool is in the toolhead, so a print uses one or the
        other, as on Creality's firmware). Without a CFS: T0, and any tool
        mapped to E, print from the rear spool; the others cannot."""
        explicit = self._map_in_force(eventtime)
        if not self.cfs_fitted():
            return {t: EXTERNAL if (i == 0 or explicit.get(t) == EXTERNAL)
                    else '' for i, t in enumerate(TOOLS)}
        external = EXTERNAL in explicit.values()
        return {t: explicit.get(t) or (EXTERNAL if external
                                       else CFS_SLOTS[i])
                for i, t in enumerate(TOOLS)}

    def map_external(self, tools):
        used = [s for s in tools.values() if s]
        return bool(used) and all(s == EXTERNAL for s in used)

    def _describe_map(self):
        tools = self.tool_slots()
        out = ', '.join('%s %s' % (t, 'external spool' if s == EXTERNAL
                                   else (s or '-'))
                        for t, s in tools.items())
        if self.tool_map_file:
            out += ' (for %s)' % self.tool_map_file
        if not self.tool_map:
            out += ' (default)'
        return out

    def _set_tool_map(self, mapping, filename):
        self.tool_map = mapping
        self.tool_map_file = filename
        self.tool_map_used = False
        self._save(slots_changed=False)
        if mapping and self._map_timer is None:
            self._map_timer = self.reactor.register_timer(
                self._watch_tool_map, self.reactor.monotonic() + MAP_POLL)

    def clear_tool_map(self):
        if self.tool_map or self.tool_map_file:
            self._set_tool_map({}, '')

    def _watch_tool_map(self, eventtime):
        # Kept while its print runs; cleared once that print is over, also
        # when it ends in an error (no END_PRINT then)
        if not self.tool_map:
            self._map_timer = None
            return self.reactor.NEVER
        state, _ = self._print_state(eventtime)
        if state in ('printing', 'paused'):
            self.tool_map_used = True
        elif self.tool_map_used:
            self.clear_tool_map()
            self.gcode.respond_info("Tool map cleared: the print is over")
            self._map_timer = None
            return self.reactor.NEVER
        return eventtime + MAP_POLL

    def _ready_tool_map(self):
        # A map saved before a restart is kept only for a power-loss resume
        # of its print (hark_plr reads its journal at ready too: look a
        # moment later)
        if not self.tool_map:
            return

        def check(eventtime):
            plr = self.printer.lookup_object('hark_plr', None)
            pending = plr is not None and plr.get_status(
                eventtime).get('available')
            if pending:
                self._map_timer = self.reactor.register_timer(
                    self._watch_tool_map, eventtime + MAP_POLL)
                logging.info("hark_cfs_slots: tool map kept for the "
                             "power-loss resume: %s", self.tool_map)
            else:
                logging.info("hark_cfs_slots: tool map from before the "
                             "restart cleared: %s", self.tool_map)
                self.clear_tool_map()
        self.reactor.register_callback(
            check, self.reactor.monotonic() + 2.)

    def _tool_map_value(self, gcmd, tool, value):
        """A slot id from A-D, 1A-4D (box and slot), 1-16 (Creality's
        slot numbers) or E/EXT/SPOOL; '' for AUTO."""
        value = value.strip().upper()
        if value in ('', '-', 'AUTO', 'DEFAULT'):
            return ''
        if value in ('EXT', 'EXTERNAL', 'SPOOL', EXTERNAL):
            return EXTERNAL
        box, letter = None, None
        if value.isdigit() and 1 <= int(value) <= 4 * MAX_CFS_BOXES:
            box, letter = divmod(int(value) - 1, 4)
            box, letter = box + 1, CFS_SLOTS[letter]
        else:
            m = SLOT_ID_RE.match(value)
            if m:
                box, letter = int(m.group(1) or 1), m.group(2)
        if box is None or box > MAX_CFS_BOXES:
            raise gcmd.error("%s must be a slot: %s, or E for the external "
                             "spool" % (tool, ', '.join(map_targets()[:-1])))
        if box > CFS_BOXES:
            raise gcmd.error("%s=%s: only CFS box 1 is supported so far "
                             "(slots %s)" % (tool, value, ', '.join(
                                 map_targets()[:-1])))
        return slot_id(box, letter)

    def cmd_CFS_TOOL_MAP(self, gcmd):
        params = gcmd.get_command_parameters()
        reset = gcmd.get_int('RESET', 0, minval=0, maxval=1)
        quiet = gcmd.get_int('QUIET', 0, minval=0, maxval=1)
        given = {}
        for key, value in params.items():
            if re.match(r'^T\d+$', key):
                if key not in TOOLS:
                    raise gcmd.error("This printer has tools %s-%s"
                                     % (TOOLS[0], TOOLS[-1]))
                given[key] = value
        filename = gcmd.get('FILE', None)
        if not given and filename is None and not reset:
            gcmd.respond_info("Tool map: %s" % self._describe_map())
            return
        state, printing = self._print_state()
        if (given or filename is not None) and state in ('printing',
                                                         'paused'):
            raise gcmd.error("CFS_TOOL_MAP: the map is set before a print "
                             "starts (%s is printing)" % printing)
        mapping = {} if reset else dict(self.tool_map)
        for tool, value in given.items():
            slot = self._tool_map_value(gcmd, tool, value)
            if slot:
                mapping[tool] = slot
            else:
                mapping.pop(tool, None)
        fitted = self.cfs_fitted()
        used = set(mapping.values())
        if not fitted and used - {EXTERNAL}:
            raise gcmd.error("This printer has no CFS: filaments can only "
                             "print from the external spool (E)")
        if fitted and EXTERNAL in used and used - {EXTERNAL}:
            raise gcmd.error(
                "A print uses the external spool or the CFS, not both: the "
                "CFS cannot feed while the rear spool is in the toolhead. "
                "Map every filament to E, or none.")
        if filename is None:
            filename = '' if reset else self.tool_map_file
        if not mapping:
            filename = ''
        self._set_tool_map(mapping, filename.strip().lstrip('/'))
        if quiet:
            return
        msg = "Tool map: %s" % self._describe_map()
        empty = sorted(s for s in used
                       if not self.slots.get(s, {}).get('loaded'))
        if empty:
            msg += ("\nNote: no filament recorded in %s"
                    % ', '.join('the external spool' if s == EXTERNAL
                                else 'slot ' + s for s in empty))
        if fitted and EXTERNAL in used:
            msg += ("\nThe print runs from the external spool: unload the "
                    "CFS slot and load the rear spool first "
                    "(LOAD_FILAMENT SLOT=E)")
        gcmd.respond_info(msg)

    # --- OrcaSlicer sync through Moonraker ------------------------------
    def _lane_values(self):
        # Orca's lanes follow the printer's tools: the four CFS slots, or the
        # external spool alone as T0 without a CFS
        lanes = {}
        visible = self.visible_slots()
        for index in range(len(CFS_SLOTS)):
            slot = visible[index] if index < len(visible) else None
            rec = self.slots[slot] if slot else EMPTY
            loaded = rec.get('loaded')
            lanes['lane%d' % (index + 1)] = {
                'lane': str(index),
                'name': rec['name'] if loaded else '',
                'material': rec['type'] if loaded else '',
                'vendor': rec['brand'] if loaded else '',
                'color': '#' + rec['color'] if loaded and rec['color']
                         else '',
                'nozzle_temp': rec.get('nozzle_temp', 0) if loaded else 0,
                'bed_temp': rec.get('bed_temp', 0) if loaded else 0,
                'pressure_advance': rec.get('pressure_advance', 0)
                                    if loaded else 0,
                'flow_ratio': rec.get('flow_ratio', 0) if loaded else 0,
                # OrcaSlicer's id for this filament ('' = Orca matches by
                # material); k2_filament is our own library id
                'filament_id': self.orca_filament_id(rec) if loaded else '',
                'k2_filament': rec.get('filament', '') if loaded else '',
            }
        return lanes

    def orca_filament_id(self, rec):
        """OrcaSlicer filament_id for a slot record: by its name, else by
        the Creality profile a custom filament is based on."""
        names = [rec.get('name', '')]
        fil = self.library.get(rec.get('filament', ''))
        if fil and fil.get('based_on'):
            names.append(fil['based_on'])
        for name in names:
            name = (name or '').split(' @')[0].strip()
            fid = (self.orca_ids.get(name)
                   or self._orca_ids_lower.get(name.lower()))
            if fid:
                return fid
        return ''

    def _publish_lanes(self, *args):
        # Moonraker's lane_data namespace is read by OrcaSlicer's Klipper
        # agent. Post from a thread so Klipper's reactor never waits on HTTP.
        # One thread at a time, always sending the newest lanes: two posters
        # racing at start-up (CFS not found yet, then found) once left the
        # older, empty lanes in Moonraker.
        # Never from an offline run (klippy.py -o, a config check): its empty
        # slots would replace the real ones of the printer on this computer.
        if self.printer.get_start_args().get('debugoutput') is not None:
            return
        with self._lanes_lock:
            self._lanes_pending = self._lane_values()
            if self._lanes_thread is not None:
                return
            self._lanes_thread = threading.Thread(target=self._post_lanes,
                                                  daemon=True)
            self._lanes_thread.start()

    def _post_lanes(self):
        url = self.moonraker_url + '/server/database/item'
        while True:
            with self._lanes_lock:
                lanes = self._lanes_pending
                self._lanes_pending = None
                if lanes is None:
                    self._lanes_thread = None
                    return
            for key, value in lanes.items():
                body = json.dumps({'namespace': 'lane_data', 'key': key,
                                   'value': value}).encode()
                req = urllib.request.Request(
                    url, data=body, method='POST',
                    headers={'Content-Type': 'application/json'})
                for attempt in range(10):
                    try:
                        urllib.request.urlopen(req, timeout=3).read()
                        break
                    except Exception as e:
                        if attempt == 9:
                            logging.info("hark_cfs_slots: lane_data %s not "
                                         "published: %s", key, e)
                        time.sleep(3)
                with self._lanes_lock:
                    if self._lanes_pending is not None:
                        break   # newer lanes waiting: send those instead

    # --- helpers -------------------------------------------------------
    def _slot_param(self, gcmd):
        slot = gcmd.get('SLOT').upper()
        if slot in ('0', '1', '2', '3'):
            slot = SLOTS[int(slot)]
        if slot in ('EXT', 'EXTERNAL'):
            slot = EXTERNAL
        if slot not in SLOTS:
            raise gcmd.error("SLOT must be A, B, C, D or E (external spool)")
        return slot

    def _all_filaments(self):
        return list(self.library.values()) + self.materials

    def _find_filament(self, key):
        if not key:
            return None
        for fil in self._all_filaments():
            if fil['id'] == key:
                return fil
        for fil in self._all_filaments():
            if fil['name'].lower() == key.lower():
                return fil
        return None

    def _slot_record(self, fil, name='', colour='', source='manual'):
        rec = dict(EMPTY)
        if fil:
            rec.update({k: fil.get(k, 0) for k in SETTING_KEYS})
            rec.update({'filament': fil['id'], 'name': fil['name'],
                        'type': fil['type'], 'brand': fil['brand'],
                        'filament_id': fil.get('filament_id', '')})
            colour = colour or fil.get('color', '')
            rec.update(self.tuned_for(fil['id'], colour))
        else:
            rec['name'] = name
        rec.update({'loaded': True, 'color': colour or 'FFFFFF',
                    'source': source})
        return rec

    def _apply_setting_params(self, gcmd, rec):
        given = {}
        for key, param, cast, _ in SETTINGS:
            if cast is int:
                value = gcmd.get_int(param, None, minval=0, maxval=500)
            else:
                value = gcmd.get_float(param, None, minval=0.,
                                       maxval=SETTING_MAX.get(key, 10.))
            if value is not None:
                rec[key] = value
                given[key] = value
        return given

    # --- tuned values per filament ------------------------------------
    def tuned_for(self, fid, colour=''):
        """Settings last tuned for this filament and colour. A colour that
        was tuned keeps its own values only; the filament's latest ('*')
        is the starting point for a colour never tuned. (2 Dec 2026: '*'
        filled gaps in tuned colours too, so black PETG's retraction
        turned up on the blue and green spools of the same filament.)"""
        entry = self.tuned.get(fid) or {}
        own = entry.get(colour.upper()) if colour else None
        out = dict(own if own is not None else (entry.get('*') or {}))
        return {k: v for k, v in out.items() if k in TUNED_KEYS}

    def _remember(self, rec, given):
        fid = rec.get('filament')
        given = {k: v for k, v in given.items() if k in TUNED_KEYS}
        if not fid or not given:
            return
        # 0 means "not set" (the file's or the profile's value is used):
        # an edit to 0 forgets that setting instead of being ignored
        values = {k: v for k, v in given.items() if v}
        cleared = [k for k, v in given.items() if not v]
        entry = self.tuned.get(fid)
        if entry is None:
            if not values:
                return
            entry = self.tuned.setdefault(fid, {})
        for key in ('*', (rec.get('color') or '').upper()):
            if not key:
                continue
            if values:
                entry.setdefault(key, {}).update(values)
            for k in cleared:
                (entry.get(key) or {}).pop(k, None)
        for key in [k for k, v in entry.items() if not v]:
            del entry[key]
        if not entry:
            del self.tuned[fid]

    def _profile_edit_to_tuned(self, fid, old, given):
        """A profile setting changed on purpose (Mainsail's filament editor
        sends every field, so unchanged ones are left alone) applies to
        every spool of that filament: it replaces what was tuned for it,
        so the slots show the new value. Calibrated values that were not
        changed (PA, flow per colour) stay."""
        entry = self.tuned.get(fid)
        if not entry:
            return
        changed = {k: v for k, v in given.items() if k in TUNED_KEYS
                   and abs(float(v) - float(old.get(k) or 0)) > 1e-9}
        for values in entry.values():
            for k, v in changed.items():
                if v:
                    values[k] = v
                else:
                    values.pop(k, None)

    def _types(self):
        present = sorted({m['type'] for m in self._all_filaments()
                          if m['type']})
        ordered = [t for t in TYPE_ORDER if t in present]
        return ordered + [t for t in present if t not in ordered]

    def _describe(self, slot):
        rec = self.slots[slot]
        label = 'External spool' if slot == EXTERNAL else slot
        if not rec.get('loaded'):
            return "%s: empty" % label
        out = "%s: %s %s (%s" % (label, _colour_name(rec['color']),
                                 rec['name'], rec['type'])
        if rec.get('nozzle_temp'):
            out += ", %dC" % rec['nozzle_temp']
        if rec.get('pressure_advance'):
            out += ", PA %.3f" % rec['pressure_advance']
        return out + ")"

    def _prompt(self, title, lines, buttons, footer):
        out = ['action:prompt_end', 'action:prompt_begin %s' % title]
        out += ['action:prompt_text %s' % l for l in lines]
        if buttons:
            out.append('action:prompt_button_group_start')
            for i, (label, gcode, style) in enumerate(buttons):
                if i and i % 3 == 0:
                    out.append('action:prompt_button_group_end')
                    out.append('action:prompt_button_group_start')
                out.append('action:prompt_button %s|%s|%s'
                           % (label, gcode, style))
            out.append('action:prompt_button_group_end')
        for label, gcode, style in footer:
            out.append('action:prompt_footer_button %s|%s|%s'
                       % (label, gcode, style))
        out.append('action:prompt_show')
        def emit(eventtime):
            for line in out:
                self.gcode.respond_raw('// ' + line)
        self.reactor.register_callback(
            emit, self.reactor.monotonic() + PROMPT_DELAY)

    # --- slot commands -------------------------------------------------
    def cmd_CFS_SLOT_SET(self, gcmd):
        slot = self._slot_param(gcmd)
        rec = dict(self.slots[slot])
        key = gcmd.get('FILAMENT', None) or gcmd.get('NAME', None)
        colour = gcmd.get('COLOR', None)
        try:
            colour = _norm_colour(colour) if colour is not None else ''
        except ValueError as e:
            raise gcmd.error(str(e))
        if key is not None:
            fil = self._find_filament(key)
            if fil is None and gcmd.get('FILAMENT', None):
                raise gcmd.error("Unknown filament '%s'" % key)
            rec = self._slot_record(fil, name=key,
                                    colour=colour or rec.get('color', ''))
        elif colour:
            rec['color'] = colour
        for param, field in (('TYPE', 'type'), ('BRAND', 'brand')):
            value = gcmd.get(param, None)
            if value is not None:
                rec[field] = value
        given = self._apply_setting_params(gcmd, rec)
        if not rec.get('name') or not rec.get('type'):
            raise gcmd.error("Slot %s needs a filament, or NAME and TYPE"
                             % slot)
        rec['loaded'] = True
        rec['source'] = 'manual'
        self.slots[slot] = rec
        # REMEMBER=0: set the slot only (a one-off), not the filament
        if gcmd.get_int('REMEMBER', 1):
            self._remember(rec, given)
        self._save()
        gcmd.respond_info("Slot updated: %s" % self._describe(slot))
        if gcmd.get_int('MENU', 0):
            self.cmd_CFS_SLOTS(gcmd)

    def cmd_CFS_SLOT_CLEAR(self, gcmd):
        slot = self._slot_param(gcmd)
        self.slots[slot] = dict(EMPTY, source='manual')
        self._save()
        gcmd.respond_info("CFS slot %s marked empty" % slot)
        if gcmd.get_int('MENU', 0):
            self.cmd_CFS_SLOTS(gcmd)

    def cmd_CFS_SLOT_APPLY(self, gcmd):
        # Called when a slot is armed for printing. A pressure advance set
        # later by the sliced G-code still takes precedence.
        slot = self._slot_param(gcmd)
        rec = self.slots[slot]
        pa = rec.get('pressure_advance') or 0
        if rec.get('loaded') and pa > 0:
            self.gcode.run_script_from_command(
                "SET_PRESSURE_ADVANCE ADVANCE=%.4f" % pa)
            gcmd.respond_info("CFS slot %s: pressure advance %.4f (%s)"
                              % (slot, pa, rec['name']))
        # Same for G10/G11 firmware retraction; 0 means "not set", which
        # keeps the [firmware_retraction] defaults.
        length = rec.get('retract_length') or 0
        speed = rec.get('retract_speed') or 0
        fwr = self.printer.lookup_object('firmware_retraction', None)
        if rec.get('loaded') and length > 0 and fwr is not None:
            cmd = "SET_RETRACTION RETRACT_LENGTH=%.3f" % length
            if speed > 0:
                cmd += " RETRACT_SPEED=%.1f" % speed
            # SET_RETRACTION clears the retracted flag. A T command arrives
            # with the slicer's G10 still in force, so undo it at the old
            # length and redo it at the new one, keeping G11 balanced.
            if getattr(fwr, 'is_retracted', False):
                cmd = "G11\n%s\nG10" % cmd
            self.gcode.run_script_from_command(cmd)
            gcmd.respond_info("CFS slot %s: retraction %.2fmm%s (%s)"
                              % (slot, length,
                                 " at %.0fmm/s" % speed if speed > 0 else "",
                                 rec['name']))
        # Hotend PID tuned for this material, if a profile exists for it
        # (hark_pid_profiles; otherwise the config's default PID)
        pid = self.printer.lookup_object('hark_pid_profiles', None)
        if rec.get('loaded') and pid is not None:
            msg = pid.apply_material(rec.get('type', ''))
            if msg:
                gcmd.respond_info("CFS slot %s: %s" % (slot, msg))

    # --- filament library ---------------------------------------------
    def _new_id(self, name):
        slug = re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')[:24]
        base = 'u-' + (slug or 'filament')
        fid, n = base, 2
        while fid in self.library:
            fid, n = '%s-%d' % (base, n), n + 1
        return fid

    def cmd_CFS_FILAMENT_SAVE(self, gcmd):
        fid = gcmd.get('ID', None)
        existing = self.library.get(fid) if fid else None
        base = self._find_filament(gcmd.get('BASE', '')) or \
            (self._find_filament(fid) if fid and not existing else None)
        fil = dict(existing or base or {})
        name = gcmd.get('NAME', fil.get('name', ''))
        if not name:
            raise gcmd.error("NAME is required")
        if existing is None:
            fid = self._new_id(name)
        fil.update({'id': fid, 'name': name, 'source': fil.get(
            'source') if existing else 'custom', 'filament_id': ''})
        if existing is None and base is not None:
            fil['based_on'] = base['name']
        for param, field in (('TYPE', 'type'), ('BRAND', 'brand')):
            fil[field] = gcmd.get(param, fil.get(field, ''))
        colour = gcmd.get('COLOR', None)
        if colour is not None:
            try:
                fil['color'] = _norm_colour(colour)
            except ValueError as e:
                raise gcmd.error(str(e))
        fil.setdefault('color', '')
        for key in SETTING_KEYS:
            fil.setdefault(key, 0)
        old = dict(fil)
        given = self._apply_setting_params(gcmd, fil)
        if existing is not None:
            self._profile_edit_to_tuned(fid, old, given)
        if not fil.get('type'):
            raise gcmd.error("TYPE is required")
        self.library[fid] = fil
        # Slots using this profile pick up its new settings; keep each
        # slot's own spool colour.
        for slot, rec in self.slots.items():
            if rec.get('loaded') and rec.get('filament') == fid:
                self.slots[slot] = self._slot_record(
                    fil, colour=rec['color'], source=rec['source'])
        self._save()
        gcmd.respond_info("Filament saved: %s (id %s)" % (name, fid))

    def cmd_CFS_FILAMENT_DELETE(self, gcmd):
        fid = gcmd.get('ID')
        if fid not in self.library:
            raise gcmd.error("No custom filament with id '%s'" % fid)
        name = self.library.pop(fid)['name']
        self._save()
        gcmd.respond_info("Filament deleted: %s" % name)

    # --- prompt dialogs (UIs without the CFS panel) ---------------------
    def cmd_CFS_SLOTS(self, gcmd):
        visible = self.visible_slots()
        self._prompt(
            'CFS slots' if self.cfs_fitted() else 'External spool',
            [self._describe(s) for s in visible],
            [('Edit %s' % ('spool' if s == EXTERNAL else s),
              'CFS_SLOT_EDIT SLOT=%s' % s, 'primary') for s in visible],
            [('Close', 'CFS_SLOTS_CLOSE', 'secondary')])

    def cmd_CFS_SLOTS_CLOSE(self, gcmd):
        self.gcode.respond_raw('// action:prompt_end')

    def cmd_CFS_SLOT_EDIT(self, gcmd):
        slot = self._slot_param(gcmd)
        mtype = gcmd.get('TYPE', None)
        name = gcmd.get('NAME', None)
        back = [('Back', 'CFS_SLOTS', 'secondary')]
        if mtype is None:
            buttons = [(t, 'CFS_SLOT_EDIT SLOT=%s TYPE=%s' % (slot, t),
                        'primary') for t in self._types()]
            buttons.append(('Empty', 'CFS_SLOT_CLEAR SLOT=%s MENU=1' % slot,
                            'warning'))
            self._prompt('Slot %s: material type' % slot,
                         [self._describe(slot)], buttons, back)
        elif name is None:
            mats = [m for m in self._all_filaments() if m['type'] == mtype]
            brand = gcmd.get('BRAND', None)
            brands = sorted({m.get('brand') or 'Other' for m in mats},
                            key=lambda b: (b != 'Creality', b.lower()))
            if brand is None and len(mats) > PROMPT_MAX_BUTTONS \
                    and len(brands) > 1:
                buttons = [(b, 'CFS_SLOT_EDIT SLOT=%s TYPE=%s BRAND=%s'
                            % (slot, mtype, _quote(b)), 'primary')
                           for b in brands]
                self._prompt('Slot %s: %s, which brand?' % (slot, mtype),
                             [self._describe(slot)], buttons, back)
                return
            if brand is not None:
                mats = [m for m in mats
                        if (m.get('brand') or 'Other') == brand]
            mats.sort(key=lambda m: (m['source'] == 'creality',
                                     m['brand'] != 'Creality', m['name']))
            buttons = [(m['name'], 'CFS_SLOT_EDIT SLOT=%s TYPE=%s NAME=%s'
                        % (slot, mtype, _quote(m['name'])), 'primary')
                       for m in mats]
            self._prompt('Slot %s: %s material' % (slot, mtype),
                         [self._describe(slot)], buttons, back)
        else:
            buttons = [(c, 'CFS_SLOT_SET SLOT=%s NAME=%s COLOR=%s MENU=1'
                        % (slot, _quote(name), h), 'primary')
                       for c, h in COLOURS]
            self._prompt(
                'Slot %s: %s colour' % (slot, name),
                ['Other colours: CFS_SLOT_SET SLOT=%s COLOR=RRGGBB' % slot],
                buttons, back)


def load_config(config):
    return HarkCfsSlots(config)
