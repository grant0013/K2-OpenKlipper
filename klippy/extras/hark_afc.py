# The CFS as an AFC unit, for web interfaces that have an AFC panel.
#
# Upstream Fluidd has no CFS panel, but it has one for AFC (Armored
# Turtle's Box Turtle add-on). This module publishes the CFS slots as AFC
# objects (AFC, AFC_CFS CFS, AFC_lane A-D, AFC_extruder extruder) and
# answers the commands that panel sends (CHANGE_TOOL, TOOL_UNLOAD,
# SET_COLOR, SET_MATERIAL, ...) with the printer's own CFS commands, so
# Fluidd shows the four slots with their filament and can load, unload and
# edit them. Without a CFS the external spool is shown as one lane, E.
#
# The data stays in hark_cfs_slots (the slot records); nothing here is
# saved. The Hark edition of Mainsail has its own CFS panel and hides its
# AFC panel when hark_cfs_slots is present.
#
# Copyright (C) 2026 Grant Harkness (Hark Tech)
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import logging

CFS_LANES = ('A', 'B', 'C', 'D')
EXTERNAL = 'E'
UNIT_CFS = 'CFS CFS'
UNIT_EXTERNAL = 'External External_spool'
EXTRUDER = 'extruder'
# AFC's own full-spool weight when a lane's weight is not known. The
# printer does not count filament down: the weight is what was typed in.
DEFAULT_WEIGHT = 1000.
FIXED_MAP = ("On the K2, T0-T3 are slots A-D and cannot be remapped: pick"
             " the slot for each filament in the slicer")
NO_RUNOUT = ("The CFS refills from another slot with the same filament by"
             " itself when a reel runs out")
NO_EJECT = ("The CFS has no eject: unload the slot if it is in the nozzle,"
            " then lift the reel out")
NO_SPOOLMAN = "Spoolman is not used on this printer: set the filament instead"
# Commands Fluidd's AFC panel sends, with their help text
COMMANDS = (
    ('CHANGE_TOOL', "Load a CFS slot (AFC panel): LANE=A-D or E"),
    ('TOOL_UNLOAD', "Unload the CFS slot in the nozzle (AFC panel): [LANE=]"),
    ('LANE_UNLOAD', "Eject a lane (AFC panel; the CFS has no eject)"),
    ('SET_COLOR', "Set a CFS slot's colour (AFC panel): LANE= COLOR=RRGGBB"),
    ('SET_MATERIAL', "Set a CFS slot's filament (AFC panel): LANE= "
                     "MATERIAL=type or filament name"),
    ('SET_WEIGHT', "Set a CFS slot's spool weight (AFC panel): LANE= "
                   "WEIGHT=grams"),
    ('AFC_SET_SPOOL_TEMP', "Set a CFS slot's temperatures (AFC panel): "
                           "LANE= EXTRUDER_TEMP= [BED_TEMP=]"),
    ('SET_MAP', "Tool mapping (AFC panel; fixed on the K2: T0-T3 = A-D)"),
    ('SET_RUNOUT', "Runout lane (AFC panel; the CFS refills by itself)"),
    ('SET_SPOOL_ID', "Spoolman spool (AFC panel; not used on this printer)"),
    ('AFC_CLEAR_MESSAGE', "Clear the AFC panel message"),
    ('AFC_CALIBRATION', "Calibrate a CFS slot: opens the CFS slot dialog"),
)


class StatusObject:
    """A printer object whose status comes from a function."""
    def __init__(self, func):
        self.func = func

    def get_status(self, eventtime):
        return self.func(eventtime)


class HarkAfc:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.gcode = self.printer.lookup_object('gcode')
        self.state = 'Idle'
        self.message = None          # (text, type) set by our commands
        self.cleared = set()         # CFS messages the user closed
        self.registered = []
        add = self.printer.add_object
        add('AFC', StatusObject(self._afc_status))
        add('AFC_CFS CFS',
            StatusObject(lambda e: self._unit_status(CFS_LANES)))
        add('AFC_External External_spool',
            StatusObject(lambda e: self._unit_status((EXTERNAL,))))
        for lane in CFS_LANES + (EXTERNAL,):
            add('AFC_lane %s' % lane,
                StatusObject(lambda e, lane=lane: self._lane_status(lane)))
        add('AFC_extruder %s' % EXTRUDER,
            StatusObject(self._extruder_status))
        # After the config is read, so a macro of the same name in
        # printer-overrides.cfg wins instead of stopping Klipper
        self.printer.register_event_handler('klippy:connect',
                                            self._register_commands)

    def _register_commands(self):
        taken = getattr(self.gcode, 'ready_gcode_handlers', {})
        for cmd, desc in COMMANDS:
            if cmd in taken:
                logging.info("hark_afc: %s is already defined, not taken"
                             " over", cmd)
                continue
            self.gcode.register_command(cmd, getattr(self, 'cmd_' + cmd),
                                        desc=desc)
            self.registered.append(cmd)

    # --- state --------------------------------------------------------
    def _slots(self):
        return self.printer.lookup_object('hark_cfs_slots')

    def _cfs_status(self):
        cfs = self.printer.lookup_object('k2_cfs', None)
        return getattr(cfs, 'status', {}) if cfs is not None else {}

    def _lanes(self):
        return CFS_LANES if self._slots().cfs_fitted() else (EXTERNAL,)

    def _cfs_message(self):
        st = self._cfs_status()
        for key, kind in (('last_change_error', 'error'),
                          ('runout_warning', 'warning')):
            text = st.get(key) or ''
            if text and (key, text) not in self.cleared:
                return key, text, kind
        return None

    def _current_message(self):
        if self.message is not None:
            return self.message
        found = self._cfs_message()
        return (found[1], found[2]) if found else (None, None)

    def _afc_status(self, eventtime):
        fitted = self._slots().cfs_fitted()
        current = self._slots().nozzle_slot()
        text, kind = self._current_message()
        return {
            'current_load': current, 'current_lane': current,
            'next_lane': None, 'current_state': self.state,
            'current_toolchange': 0, 'number_of_toolchanges': 0,
            'spoolman': None, 'td1_present': False,
            'lane_data_enabled': True, 'error_state': kind == 'error',
            'bypass_state': False, 'quiet_mode': False,
            'position_saved': False, 'extruders': [EXTRUDER], 'hubs': [],
            'units': [UNIT_CFS if fitted else UNIT_EXTERNAL],
            'lanes': list(self._lanes()), 'buffers': [],
            'message': {'message': text, 'type': kind},
            'led_state': False}

    def _unit_status(self, lanes):
        return {'lanes': list(lanes), 'extruders': [EXTRUDER], 'hubs': [],
                'buffers': []}

    def _lane_status(self, lane):
        slots = self._slots()
        rec = slots.slots.get(lane, {})
        info = bool(rec.get('loaded'))
        present = slots.slot_present(lane)
        in_tool = slots.nozzle_slot() == lane
        index = 0 if lane == EXTERNAL else CFS_LANES.index(lane)
        weight = float(rec.get('weight') or DEFAULT_WEIGHT)
        return {
            'name': lane,
            'unit': UNIT_EXTERNAL if lane == EXTERNAL else UNIT_CFS,
            'hub': None, 'extruder': EXTRUDER, 'buffer': None,
            'buffer_status': None, 'lane': index + 1,
            'map': 'T%d' % index, 'load': present, 'prep': present,
            'tool_loaded': in_tool, 'loaded_to_hub': in_tool,
            'material': (rec.get('type') or None) if info else None,
            'diameter': 1.75, 'spool_id': None,
            'color': '#' + rec['color'] if rec.get('color') else None,
            'weight': weight, 'initial_weight': max(DEFAULT_WEIGHT, weight),
            'filament_name': (rec.get('name') or None) if info else None,
            'extruder_temp': (rec.get('nozzle_temp') or None) if info
            else None,
            'bed_temp': (rec.get('bed_temp') or None) if info else None,
            'runout_lane': None,
            'filament_status': 'In Tool' if in_tool
            else ('Ready' if present else 'Not Ready'),
            'filament_status_led': '',
            'status': 'Tool Loaded' if in_tool
            else ('Loaded' if present else 'None'),
            'dist_hub': 0}

    def _extruder_status(self, eventtime):
        slots = self._slots()
        return {
            'tool_stn': 0, 'tool_stn_unload': 0,
            'tool_sensor_after_extruder': 0, 'tool_unload_speed': 0,
            'tool_load_speed': 0, 'buffer': None,
            'lane_loaded': slots.nozzle_slot(),
            'tool_start': 'filament_sensor',
            'tool_start_status': slots.sensor_detected(),
            'tool_end': None, 'tool_end_status': False,
            'lanes': list(self._lanes())}

    # --- commands -----------------------------------------------------
    def _lane(self, gcmd, required=True):
        lane = gcmd.get('LANE') if required else gcmd.get('LANE', None)
        if lane is None:
            return None
        lane = lane.strip().upper()
        if lane not in self._lanes():
            raise gcmd.error("LANE must be one of %s"
                             % ', '.join(self._lanes()))
        return lane

    def _not_printing(self, gcmd, what):
        stats = self.printer.lookup_object('print_stats', None)
        state = (stats.get_status(self.printer.get_reactor().monotonic())
                 .get('state') if stats else '')
        if state in ('printing', 'paused'):
            raise gcmd.error("%s is only for when nothing is printing (the"
                             " slicer's T0-T3 change slots in a print)"
                             % what)

    def _say(self, gcmd, text, kind='info'):
        self.message = (text, kind)
        gcmd.respond_info(text)

    def _run(self, gcmd, lane, key, state):
        slots = self._slots()
        found = [a for a in slots.slot_actions(lane) if a[0] == key]
        if not found:
            if not slots.slots[lane].get('loaded'):
                raise gcmd.error("Set the filament in slot %s first (click"
                                 " the spool)" % lane)
            raise gcmd.error("Slot %s cannot do that now" % lane)
        self.message = None
        self.state = state
        try:
            self.gcode.run_script_from_command(found[0][3])
        finally:
            self.state = 'Idle'

    def cmd_CHANGE_TOOL(self, gcmd):
        lane = self._lane(gcmd)
        self._not_printing(gcmd, "Loading from the AFC panel")
        self._run(gcmd, lane, 'load', 'Loading')

    def cmd_TOOL_UNLOAD(self, gcmd):
        current = self._slots().nozzle_slot()
        lane = self._lane(gcmd, required=False) or current
        self._not_printing(gcmd, "Unloading from the AFC panel")
        if lane is None or lane != current:
            raise gcmd.error("Slot %s is not in the nozzle" % lane
                             if lane else "Nothing is loaded")
        self._run(gcmd, lane, 'unload', 'Unloading')

    def cmd_LANE_UNLOAD(self, gcmd):
        self._say(gcmd, NO_EJECT)

    def _update(self, gcmd, **fields):
        lane = self._lane(gcmd)
        try:
            text = self._slots().update_slot(lane, **fields)
        except ValueError as e:
            raise gcmd.error(str(e))
        self.message = None
        gcmd.respond_info("Slot updated: %s" % text)

    def cmd_SET_COLOR(self, gcmd):
        self._update(gcmd, colour=gcmd.get('COLOR'))

    def cmd_SET_MATERIAL(self, gcmd):
        self._update(gcmd, material=gcmd.get('MATERIAL'))

    def cmd_SET_WEIGHT(self, gcmd):
        self._update(gcmd, weight=gcmd.get_float('WEIGHT', minval=0.))

    def cmd_AFC_SET_SPOOL_TEMP(self, gcmd):
        self._update(
            gcmd,
            nozzle=gcmd.get_int('EXTRUDER_TEMP', None, minval=0, maxval=350),
            bed=gcmd.get_int('BED_TEMP', None, minval=0, maxval=120))

    def cmd_SET_MAP(self, gcmd):
        lane = self._lane(gcmd)
        index = 0 if lane == EXTERNAL else CFS_LANES.index(lane)
        if gcmd.get('MAP', '').strip().upper() == 'T%d' % index:
            return
        self._say(gcmd, FIXED_MAP, 'warning')

    def cmd_SET_RUNOUT(self, gcmd):
        self._say(gcmd, NO_RUNOUT)

    def cmd_SET_SPOOL_ID(self, gcmd):
        if gcmd.get('SPOOL_ID', '').strip():
            self._say(gcmd, NO_SPOOLMAN, 'warning')

    def cmd_AFC_CLEAR_MESSAGE(self, gcmd):
        self.message = None
        found = self._cfs_message()
        while found is not None:
            self.cleared.add(found[:2])
            found = self._cfs_message()

    def cmd_AFC_CALIBRATION(self, gcmd):
        self.gcode.run_script_from_command('CFS_SLOTS')


def load_config(config):
    return HarkAfc(config)
