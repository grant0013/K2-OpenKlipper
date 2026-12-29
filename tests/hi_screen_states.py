# Made-up printer states for the Hi's touchscreen: used by test_hi_screen*.py
# and, run by itself, to draw every page as a picture:
#   python tests/hi_screen_states.py OUT_FOLDER [FONT.otf] [harkscreen folder]
import copy
import os
import sys
import time

LONG = ("Bracket_left_PETG_0.20mm_Standard_4h12m_plate_3_of_7_final_v2"
        "_REPRINT.gcode")
NO_BREAK = "Gehaeuseunterteil-Verstaerkungsrippe-Links-0.2mm-PETG-3h51m.gcode"
SHUTDOWN = ("MCU 'nozzle_mcu' shutdown: ADC out of range\nThis generally "
            "occurs when a heater temperature exceeds\nits configured "
            "min_temp or max_temp.\nOnce the underlying issue is corrected, "
            "use the\n\"FIRMWARE_RESTART\" command to reset the firmware, "
            "reload the\nconfig, and restart the host software.\nPrinter is "
            "shutdown\n")
CONFIG = ("Option 'position_endstop' in section 'k2_z_align' must be "
          "specified\nOnce the underlying issue is corrected, use the "
          "\"RESTART\"\ncommand to reload the config and restart the host "
          "software.\nPrinter is halted\n")

SPOOL = {"name": "Black CR-PETG", "type": "PETG", "color": "101010",
         "nozzle_temp": 250, "nozzle_first": 255, "bed_temp": 70,
         "pressure_advance": 0.0743, "flow_ratio": .97, "max_flow": 10,
         "min_temp": 230, "max_temp": 260, "retract_length": .5,
         "retract_speed": 40, "fan_max": 80, "brand": "Creality",
         "filament": "f1", "loaded": True}
SLOTS = {
    "A": {"loaded": True, "type": "PLA", "name": "Elegoo PLA Matte",
          "color": "000000", "nozzle_temp": 220, "bed_temp": 60,
          "pressure_advance": 0.0561},
    "B": {"loaded": True, "type": "PETG", "name": "eSUN PETG",
          "color": "FFFFFF", "nozzle_temp": 240, "bed_temp": 65,
          "pressure_advance": 0.0881, "flow_ratio": 0.98},
    "C": {"loaded": True, "type": "PLA", "name": "Elegoo PLA",
          "color": "E53935", "nozzle_temp": 210, "bed_temp": 60},
    "D": {"loaded": False},
    "E": SPOOL,
}


def state(**kw):
    st = {
        "print_stats": {"state": "standby", "filename": "", "message": "",
                        "print_duration": 0, "info": {}},
        "virtual_sdcard": {"progress": 0, "file_position": 0,
                           "file_size": 0},
        "display_status": {"progress": 0, "message": None},
        "toolhead": {"homed_axes": "xyz", "position": [130, 130, 10, 0],
                     "axis_minimum": [-19, -7, -5, 0],
                     "axis_maximum": [285, 273, 305, 0],
                     "max_accel": 12000, "square_corner_velocity": 8},
        "extruder": {"temperature": 25.2, "target": 0,
                     "pressure_advance": 0.0743},
        "heater_bed": {"temperature": 24.6, "target": 0},
        "fan": {"speed": 0}, "idle_timeout": {"state": "Ready"},
        "gcode_move": {"speed_factor": 1, "extrude_factor": .97,
                       "homing_origin": [0, 0, 0, 0]},
        "output_pin LED": {"value": 1},
        "hark_filament_override": {"enabled": True, "fan_cap_materials": [
            "ASA", "ABS", "PC"]},
        "gcode_macro _FLOW_AUTO": {"on_print_start": 0},
        "webhooks": {"state": "ready", "state_message": "Printer is ready"},
        "k2_motor_bus": {"motors_ready": True},
        "pause_resume": {"is_paused": False},
        "k2_cfs": {"fitted": False, "online": False},
        "hark_cfs_slots": {"slots": copy.deepcopy(SLOTS)},
        "hark_flow_cal": {"pa_auto": True, "auto": 1, "last": {
            "cap": 15., "readings": [18.2, 18.4, 18.1], "stamp": 814.9}},
        "gcode_macro _PA_AUTO": {"on_print_start": 1},
        "gcode_macro _PA_STATIC_SAVE": {"last": {
            "slot": "E", "saved": 1, "pa": 0.0743}},
        "gcode_macro _HI_RUNOUT": {"hand_load": 0},
        "gcode_macro PAUSE": {"extruder_target": 0},
        "gcode_macro START_PRINT": {"hot_z_comp": 0.02, "z_offset": -0.03,
                                    "hot_z_material": {}, "z_tilt": 1},
        "filament_switch_sensor filament_sensor": {
            "filament_detected": True},
        "hark_calib": {"pending": {}},
        "bed_mesh": {"profile_name": "adaptive-1",
                     "probed_matrix": [
                         [.05, -.02, .0, .22, .21], [.06, .03, .08, .27, .24],
                         [.11, .07, .11, .18, .15]]},
        "z_tilt": {"applied": True},
    }
    st.update(copy.deepcopy(kw))
    return st


def job(name="printing", filename=LONG, progress=.47, hot=250., **kw):
    d = dict(
        print_stats={"state": name, "filename": filename, "message": "",
                     "print_duration": 7300,
                     "info": {"current_layer": 88, "total_layer": 187}},
        virtual_sdcard={"progress": progress, "file_position": 12345,
                        "file_size": 99999},
        display_status={"progress": progress},
        extruder={"temperature": hot - .3, "target": hot,
                  "pressure_advance": 0.0743},
        heater_bed={"temperature": 69.8, "target": 70},
        idle_timeout={"state": "Printing"},
        pause_resume={"is_paused": name == "paused"},
        gcode_move={"speed_factor": 1, "extrude_factor": .97,
                    "homing_origin": [0, 0, -.05, 0]}, fan={"speed": .4})
    d.update(kw)
    return state(**d)


CFS = {"fitted": True, "online": True, "active_slot": "B"}
COLD = {"homed_axes": "", "position": [0, 0, 0, 0],
        "axis_minimum": [-19, -7, -5, 0], "axis_maximum": [285, 273, 305, 0]}
HEATING = dict(extruder={"temperature": 148, "target": 250},
               heater_bed={"temperature": 41, "target": 70},
               idle_timeout={"state": "Printing"})
LOST = "The printer's web service (Moonraker) does not answer"

# (name, page, sub, state, err, extra attributes of the screen)
RUNOUT = {"gcode_macro _HI_RUNOUT": {"hand_load": 1},
          "filament_switch_sensor filament_sensor": {
              "filament_detected": False}}
NETS = [("Workshop", -48, True), ("BT-FHC7QK", -61, True),
        ("BTWi-fi", -66, False), ("A neighbour with a long name", -79, True),
        ("Printer room", -80, True)]
PARTS = {"objects": [
    {"name": "Bracket_left_id_%d_copy_0" % i, "center": [60 + 70 * (i % 3),
                                                        70 + 90 * (i // 3)],
     "polygon": [[35 + 70 * (i % 3), 40 + 90 * (i // 3)],
                 [85 + 70 * (i % 3), 40 + 90 * (i // 3)],
                 [85 + 70 * (i % 3), 100 + 90 * (i // 3)],
                 [35 + 70 * (i % 3), 100 + 90 * (i // 3)]]}
    for i in range(6)], "excluded_objects": ["Bracket_left_id_1_copy_0"],
    "current_object": "Bracket_left_id_2_copy_0"}
MESSAGES = [(1766480000. + 30 * i, line) for i, line in enumerate((
    "Heating the bed", "Mesh covers the model: X85.0-205.0 Y125.0-175.0",
    "Heating the nozzle to 250 C", "Measuring pressure advance (slot E)",
    "Pressure advance for slot E: 0.0743 saved",
    "Flow calibration: force leaves the line by 4% at 18.2 mm^3/s; max flow "
    "15.0 mm^3/s (3.2 under)",
    "!! Move out of range: 130.000 281.200 4.200 [1183.112]"))]


def value_box(key, st=None):
    """The box to change one of the spool's settings."""
    def make(s):
        st_ = st or state()
        s.act(("edit", s.slot_spec("E", key, s.record(st_, "E"), st_)))
    return make


def live_box(key):
    return lambda s: s.act(("edit", s.live_spec(key, job())))


# (name, page, sub, state, err, extra): extra is attributes of the screen, or
# something to do with it before drawing
PAGES = [
    ("01-home", "status", None, state(), None, {}),
    ("02-home-no-spool", "status", None, state(
        toolhead=COLD, hark_cfs_slots={"slots": {"E": {"loaded": False}}}),
     None, {}),
    ("03-working", "status", None, state(**HEATING), None,
     {"job": ("Loading filament", "LOAD_FILAMENT"),
      "busy_line": "Loading PETG at 250 C, feeding at 5.0 mm/s"}),
    ("04-finished", "status", None, state(print_stats={
        "state": "complete", "filename": LONG}), None, {}),
    ("05-print-error", "status", None, state(print_stats={
        "state": "error", "filename": LONG,
        "message": "Move out of range: 130.000 281.200 4.200 [1183.112] "
                   "while printing layer 21"}), None, {}),
    ("06-printing", "status", None, job(), None, {}),
    ("07-printing-name-without-gaps", "status", None,
     job(filename=NO_BREAK), None, {}),
    ("08-paused", "status", None, job("paused", hot=140.), None, {}),
    ("09-runout", "status", None, job("paused", hot=140., **RUNOUT), None,
     {"alert": "Filament ran out: print paused."}),
    ("10-runout-new-filament-in", "status", None, job(
        "paused", hot=140., **{"gcode_macro _HI_RUNOUT": {"hand_load": 1}}),
     None, {}),
    ("11-runout-look", "status", None, job("paused", hot=250.), None,
     {"alert": "New filament loaded and purged, the print is still paused."}),
    ("12-tune", "status", "tune", job(), None, {}),
    ("13-tune-value", "status", "tune", job(), None, live_box("speed")),
    ("14-z-height", "status", "zadjust", job(), None, {}),
    ("15-skip-part", "status", "skip", job(), None,
     {"objects": PARTS, "part": "Bracket_left_id_4_copy_0"}),
    ("16-no-klipper", "status", None, {}, LOST, {}),
    ("17-shutdown", "status", None, state(
        webhooks={"state": "shutdown", "state_message": SHUTDOWN}),
     SHUTDOWN, {}),
    ("18-starting", "status", None, {}, "Starting", {}),
    ("20-files", "files", None, state(), None, {}),
    ("21-file", "files", LONG, state(), None, {}),
    ("22-file-wrong-filament", "files", LONG, state(hark_cfs_slots={
        "slots": {"E": dict(SPOOL, type="PLA", name="Hyper PLA")}}), None,
     {}),
    ("23-start-question", "files", LONG, state(), None, {"confirm": (
        "Bed clear? Start this print? It takes 4h 12m.", ("start", LONG),
        "Start")}),
    ("30-filament", "filament", None, state(), None, {}),
    ("31-filament-paused", "filament", None, job("paused", hot=140., **{
        "gcode_macro PAUSE": {"extruder_target": 250}}), None, {}),
    ("32-new-spool-type", "filament", "types:E:0", state(), None, {}),
    ("33-used-before", "filament", "recent:E:0", state(), None, {}),
    ("34-new-spool-brand", "filament", "brands:E:PETG:0", state(), None, {}),
    ("35-new-spool-profile", "filament", "prof:E:PETG:Creality:0", state(),
     None, {}),
    ("36-new-spool-colour", "filament", "colour:E:0", state(), None,
     {"draft": ("E", "f1", "1E88E5", "prof:E:PETG:Creality:0")}),
    ("37-spool-settings", "filament", "set:E:0", state(), None, {}),
    ("38-spool-settings-2", "filament", "set:E:1", state(), None, {}),
    ("39-value", "filament", "set:E:0", state(), None,
     value_box("nozzle_temp")),
    ("40-value-pa", "filament", "set:E:0", state(), None,
     value_box("pressure_advance")),
    ("41-value-max-flow", "filament", "set:E:0", state(), None,
     value_box("max_flow")),
    ("42-value-not-set", "filament", "set:E:1", state(), None,
     value_box("fan_min")),
    ("43-saved", "filament", "set:E:0", state(), None, {"notice": (
        "Saved: nozzle 255\u00b0. The next print measures PA again", "ok",
        time.time() + 1e6)}),
    ("44-measure", "filament", "measure:E", state(), None, {
        "flow_of": [814.9, "E", "f1", "101010"]}),
    ("45-measure-nothing-yet", "filament", "measure:E", state(
        hark_flow_cal={"last": {}}, hark_cfs_slots={"slots": {"E": {
            "name": "Elegoo Rapid PETG", "type": "PETG", "loaded": True,
            "nozzle_temp": 240}}}), None, {}),
    ("46-print-tests", "filament", "calib:E", state(), None, {}),
    ("47-best-flow-pad", "status", None, state(hark_calib={"pending": {
        "kind": "flow", "slot": "E",
        "values": [.92, .94, .96, .98, 1., 1.02, 1.04, 1.06, 1.08]}}), None,
     {}),
    ("50-cfs", "filament", None, state(k2_cfs=CFS), None, {}),
    ("51-cfs-slot", "filament", "slot:A", state(k2_cfs=CFS), None, {}),
    ("52-cfs-loading", "filament", None, state(
        k2_cfs=dict(CFS, active_slot=None, feed_slot="A"), **HEATING), None,
     {}),
    ("60-control", "control", None, state(), None, {}),
    ("61-control-printing", "control", None, job(), None, {}),
    ("62-move", "control", "move", state(), None, {}),
    ("63-move-not-homed", "control", "move", state(toolhead=COLD), None, {}),
    ("64-heat", "control", "heat", state(extruder={
        "temperature": 148.2, "target": 250}), None, {}),
    ("65-fan-and-light", "control", "fan", state(fan={"speed": .5}), None,
     {}),
    ("66-bed", "control", "bed", state(), None, {}),
    ("67-bed-no-map", "control", "bed", state(bed_mesh={}, z_tilt={
        "applied": False}), None, {}),
    ("68-long-error", "control", None, state(), None, {"notice": (
        "PA_CAL_STATIC: the extruder was not hot enough for the test: 168 C, "
        "and it needs 200 C or more. Load filament first, then try again.",
        "error", time.time() + 1e6)}),
    ("70-setup", "machine", None, state(), None, {}),
    ("71-print-options", "machine", "options", state(), None, {}),
    ("72-wifi", "machine", "wifi", state(), None, {}),
    ("73-wifi-password", "machine", "wifi", state(), None, {"kb": {
        "ssid": "BT-FHC7QK", "text": "correct horse", "shift": False,
        "signs": False, "show": True}}),
    ("74-screen", "machine", "screen", state(), None, {}),
    ("75-printer", "machine", "printer", state(), None, {}),
    ("76-messages", "machine", "messages:0", state(), None, {}),
    ("77-values", "machine", "cal", state(), None, {}),
    ("78-setup-config-error", "machine", None, {}, CONFIG, {}),
]
FILES = [(LONG, time.time() - 1500, 1), (NO_BREAK, time.time() - 9000, 1),
         ("batch/Plate_12_white_CR-PETG_left_right.gcode", time.time() - 2e5, 1),
         ("Benchy.gcode", time.time() - 4e5, 1), ("a.gcode", 1e9, 1)]
META = {"estimated_time": 15120, "filament_weight_total": 84.2,
        "filament_type": "PETG", "layer_height": .2, "first_layer_bed_temp":
        70, "first_layer_extr_temp": 250}
LIBRARY = [{"id": "f%d" % i, "brand": b, "name": n, "type": t,
            "nozzle_temp": 240, "bed_temp": 70, "pressure_advance":
            .04 if i % 2 else 0} for i, (b, n, t) in enumerate((
    ("eSUN", "eSUN PETG", "PETG"), ("Creality", "Black CR-PETG", "PETG"),
    ("Elegoo", "Elegoo Rapid PETG", "PETG"),
    ("Sunlu", "Sunlu PETG High Speed", "PETG"),
    ("Creality", "Creality Hyper PETG", "PETG"),
    ("Generic", "Generic PETG", "PETG"), ("Polymaker", "PolyLite PETG",
                                          "PETG"),
    ("Creality", "Creality CR-PETG Matte", "PETG"),
    ("Creality", "Creality Ender-PETG", "PETG"),
    ("Creality", "Creality PETG Translucent", "PETG"),
    ("Bambu Lab", "Bambu PETG Basic", "PETG"), ("Overture", "PETG", "PETG"),
    ("Jayo", "PETG", "PETG"), ("Creality", "Hyper PLA", "PLA"),
    ("Creality", "Hyper ABS", "ABS"), ("Creality", "ASA", "ASA"),
    ("Creality", "TPU 95A", "TPU"), ("Creality", "PLA-CF", "PLA-CF"),
    ("Creality", "PETG-CF", "PETG-CF"), ("Creality", "PC", "PC"),
    ("Creality", "PA12-CF", "PA12-CF"), ("Creality", "PVA", "PVA")))]
PALETTE = [{"name": n, "hex": h} for n, h in (
    ("Black", "000000"), ("White", "FFFFFF"), ("Grey", "808080"),
    ("Silver", "C0C0C0"), ("Red", "E53935"), ("Orange", "FB8C00"),
    ("Yellow", "FDD835"), ("Gold", "FFC107"), ("Green", "43A047"),
    ("Lime", "C0CA33"), ("Cyan", "26EEEE"), ("Blue", "1E88E5"),
    ("Navy", "1A237E"), ("Purple", "8E24AA"), ("Pink", "EC407A"),
    ("Brown", "6D4C41"), ("Beige", "D7CCC8"), ("Light Grey", "B8BCC2"),
    ("Dark Green", "1B5E20"), ("Coal", "101010"))]
TUNED = {"f1": {"101010": {"pressure_advance": .0743}, "*": {}},
         "f13": {"FFFFFF": {"pressure_advance": .0482, "nozzle_temp": 220}}}
SETTINGS = {"input_shaper": {
    "shaper_type_x": "mzv", "shaper_freq_x": 52.4, "shaper_type_y": "ei",
    "shaper_freq_y": 38.2}, "printer": {"max_y_accel": 2500}}


def picture(size):
    """A stand-in for a slicer's preview."""
    from PIL import Image, ImageDraw
    im = Image.new("RGBA", (200, 200), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.polygon([(30, 140), (100, 175), (175, 135), (100, 105)], (60, 120, 200))
    d.polygon([(30, 140), (30, 80), (100, 110), (100, 175)], (40, 90, 160))
    d.polygon([(175, 135), (175, 75), (100, 110), (100, 175)], (80, 150, 230))
    d.polygon([(30, 80), (105, 45), (175, 75), (100, 110)], (130, 190, 250))
    im.thumbnail((size, size))
    return im


def make(hi, font=None):
    """A Screen that draws off the printer."""
    hi.hs.FB = os.devnull
    cfg = hi.hs.Config("/nonexistent/harkscreen.cfg")
    if font:
        cfg.cp.set("theme", "font", font)
    s = hi.Screen(cfg)
    s.ip = "192.168.1.50"
    s.files, s.library, s.settings = list(FILES), LIBRARY, SETTINGS
    s.files_known = True
    s.palette, s.tuned, s.messages = PALETTE, TUNED, MESSAGES
    s.wifi_status = {"ssid": "Workshop", "ip_address": "192.168.1.50"}
    s.wifi.networks = NETS
    s.save_pref = lambda key, value: s.prefs.__setitem__(key, value)
    s.thumbs.get = lambda name, size: picture(size)
    s.thumbs.metadata = lambda name: META
    s.eta.remaining_min = lambda *a: 134
    return s


def prepare(s, page, sub, extra):
    """The screen as one entry of PAGES wants it."""
    s.page, s.sub = page, sub
    s.confirm = s.edit = s.kb = s.notice = s.alert = s.job = None
    s.draft = s.picked = s.part = None
    if callable(extra):
        extra(s)
    else:
        for k, v in extra.items():
            setattr(s, k, v)


def draw_all(hi, font=None):
    for name, page, sub, st, err, extra in PAGES:
        s = make(hi, font)
        prepare(s, page, sub, extra)
        yield name, s.frame(st, err), s


if __name__ == "__main__":
    out = sys.argv[1]
    font = sys.argv[2] if len(sys.argv) > 2 else None
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, sys.argv[3] if len(sys.argv) > 3
                    else os.path.join(here, "..", "harkscreen"))
    sys.argv = sys.argv[:1]
    import harkscreen_hi
    os.makedirs(out, exist_ok=True)
    for name, img, _ in draw_all(harkscreen_hi, font):
        img.save(os.path.join(out, name + ".png"))
        print(name)
