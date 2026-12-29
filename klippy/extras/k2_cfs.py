# k2_cfs.py - open CFS (Creality Filament System) driver for
# MAINLINE Klipper on the K2. Shares the RS485 bus with k2_motor_bus.
#
# The CFS is a bus device at addr 0x01 on /dev/ttyS5 (0xf7-framed protocol,
# see k2_motor_bus.py for framing/CRC). Opcode map mined from 6 days of stock
# klippy logs (2026-07-02..07) by correlating Creality's named command log
# lines with the hex frames sent immediately after — see
# scratchpad/mine_cfs_protocol.py and the RUNBOOK.
#
# Separately gated commands arm/disarm normal feed, move through validated
# purge/cutter routes, and reproduce the stock cut, unload, load, and purge
# phases. The phases remain separate until each has been qualified on hardware.
#
# Config:
#   [k2_cfs]
#   #addr: 1
#   #allow_actuation: false
#   #purge_speed: 100
#   #cutter_speed: 100
#
# Gcode:
#   CFS_STATUS            - query + decode everything read-only we know
#   CFS_QUERY CMD=<name>  - fire one named read-only query (see QUERIES)
#   CFS_FEED_START SLOT=D CONFIRM=1
#   CFS_FEED_STOP
#   CFS_PURGE_POSITION CONFIRM=1
#   CFS_PURGE_RETURN CONFIRM=1
#   CFS_CUTTER_POSITION CONFIRM=1  - movement only; does not cut/retract
#   CFS_CUTTER_RETURN CONFIRM=1    - movement only; return to safe position
#   CFS_CUTTER_SENSOR               - read the nozzle-MCU PB9 hall input
#   CFS_UNLOAD                      - hard-blocked; cutting must come first
#   CFS_CUT_UNLOAD SLOT=D CONFIRM=1 - cut, release, then CFS retract
#   CFS_LOAD SLOT=D CONFIRM=1       - stock staged CFS/hotend load handshake
#   CFS_PURGE CONFIRM=1              - stock nominal-140/actual-160mm flush
#   CFS_PRINT_START SLOT=D CONFIRM=1 - select/load/purge initial print slot
#   CFS_RFID_READ [SLOT=x]           - read the RFID records (no motion)
#   T0/T1/T2/T3           - arm only the already-selected A/B/C/D slot
#
# Portions adapted from Jacob10383's K2 Plus custom firmware
# (https://github.com/Jacob10383/k2-plus-custom-firmware, extras/box.py,
# extras/box_protocol.py, extras/box_change.py, extras/box_gcode.py), GPLv3:
# the status code texts, the ff 0a slot-event/runout decode, the stall
# retry motion, the measuring-wheel clog check, the flush matrix purge and
# the RFID record decode.

import json
import math
import os
import re
import struct
import time
import logging


# Box status byte (the first payload byte of every reply): Creality's own
# name where we know it from the stock module tables, Jacob10383's name and
# his plain-English text (box_protocol.py STATUS_NAMES / STATUS_TEXT).
STATUS_OK = 0x00
STATUS_BUSY = 0x03
STATUS_ODOMETER_STALLED = 0x0c
STATUS_STAGE7_NO_MOTION = 0x0e
STATUS_UNLOAD_MOTOR_BLOCKED = 0x19
STATUS_SLOT_EVENT = 0x30
STATUS_RUNOUT = 0x50
STATUS_INFO = {
    0x01: ('PARAMS', 'INVALID_PARAM',
           "The box rejected a command as invalid."),
    0x02: ('CRC', 'BAD_CRC',
           "The box is rejecting corrupted messages. If this keeps "
           "happening, check its cable."),
    0x03: ('STATE', 'BUSY',
           "The box is still finishing another operation."),
    0x04: ('LENGTH', None, "The box rejected the message length."),
    0x05: ('EXTRUDE_ERR1', 'STAGE0_SENSOR_TIMEOUT',
           "Filament never reached the hub's sensor within 7 s. Check that "
           "it's seated in the slot gears and not tangled."),
    0x06: (None, 'BUFFER_FILL_TIMEOUT', "The buffer did not fill in time."),
    0x08: ('EXTRUDE_ERR4', 'SLOT_EMPTY',
           "There's no filament at this slot's inlet."),
    0x09: ('EXTRUDE_ERR5', 'STAGE0_ODOMETER_TIMEOUT',
           "The hub's measuring wheel didn't turn for 2 s. Check for a "
           "tangle, or that the hub is gripping the filament."),
    0x0a: ('EXTRUDE_ERR6', 'FEED_TIMEOUT',
           "The hub fed for 25 s without filament reaching the printhead."),
    0x0b: ('EXTRUDE_ERR7', 'OVERTRAVEL',
           "The hub fed 3 m, but filament never reached the printhead. "
           "Check for a disconnected PTFE tube."),
    0x0c: ('EXTRUDE_ERR8', 'ODOMETER_STALLED',
           "The hub's measuring wheel stopped while feeding. Check for a "
           "jam or resistance in the path."),
    0x0d: ('EXTRUDE_ERR10', 'BUFFER_NOT_FULL',
           "The buffer didn't report full within 3 s of feeding. Check that "
           "the PTFE tube from the CFS is pushed fully into the back of the "
           "buffer and clipped: a loose tube can come out while loading."),
    0x0e: ('EXTRUDE_ERR9', 'STAGE7_NO_MOTION',
           "The final load nudge moved under 1.5 mm."),
    0x13: ('RETRUDE_ERR1', 'UNLOAD_BUFFER_TIMEOUT',
           "The hub tried to pull back, but the buffer never released "
           "within 5 s, so the filament is likely jammed. Check for a jam "
           "between the hub and the printhead (Creality key851)."),
    0x14: (None, 'UNLOAD_HUB_PE_TIMEOUT',
           "The retract waited for the hub path to clear, and it never "
           "did. Check for filament stuck in the hub (Creality key849)."),
    0x16: (None, 'UNLOAD_NO_FILAMENT',
           "This slot shows no filament at its inlet."),
    0x17: (None, 'UNLOAD_INLET_CLEAR',
           "The slot's inlet already showed no filament when the retract "
           "started."),
    0x18: (None, 'UNLOAD_ALL_EMPTY', "No slot shows filament."),
    0x19: (None, 'UNLOAD_MOTOR_BLOCKED',
           "The hub motor stalled while pulling filament back. Check for a "
           "jam."),
    0x1a: (None, 'UNLOAD_ODOMETER_TIMEOUT',
           "The hub pulled back for 40 s without the path clearing."),
    0x30: (None, 'SLOT_EVENT', "A spool was inserted or removed."),
    0x50: (None, 'RUNOUT', "The spool ran out."),
    0x51: (None, 'BUFFER_REFILL_STALLED',
           "The hub is feeding, but the buffer stays empty. Check the PTFE "
           "from the hub into the buffer (Creality key846)."),
    0x52: (None, 'BUFFER_REFILL_NO_MOTION',
           "The hub tried to refill the buffer, but the filament moved "
           "less than 5 mm. Check for a jam, a tangle or a spool that drags "
           "(cardboard spools rub in the CFS) (Creality key847)."),
}
STATUS_BOX_SLOW = 0x51
STATUS_BOX_TANGLE = 0x52
# Box alarms that pause a print (box_alarm_pause): what stock says
# (box_wrapper key846 "empty printing: box speed < extruder speed", key847
# "material enwind") and what to do about it
BOX_ALARMS = {
    STATUS_BOX_SLOW: (
        846, "the CFS is feeding slower than the extruder uses filament",
        "check that the spool turns freely and the PTFE from the CFS to the"
        " toolhead is not pinched or kinked"),
    STATUS_BOX_TANGLE: (
        847, "the filament is not pulling off the spool (tangled, or the"
        " spool drags: cardboard spools rub in the CFS)",
        "untangle it, or fit a spool adapter ring to a cardboard spool (or"
        " print it from the spool holder) so it unwinds freely"),
}
# Cross-section of 1.75 mm filament (mm^2), when the extruder has none
FILAMENT_AREA = math.pi * .875 ** 2
# Inside a CFS sequence's SAVE/RESTORE_GCODE_STATE: the print's speed and
# flow sliders (M220/M221) must not scale the cut ram, the unload/load
# extruder moves or the purge. RESTORE brings the user's values back.
FIXED_RATE_GCODE = "M220 S100\nM221 S100"


def status_label(code):
    # "0x0c EXTRUDE_ERR8 / ODOMETER_STALLED: The hub's measuring wheel..."
    if code is None:
        return "no response: the box didn't respond."
    creality, name, text = STATUS_INFO.get(
        code, (None, None, "The box reported an unknown status."))
    names = " / ".join(n for n in (creality, name) if n)
    return "0x%02x%s: %s" % (code, " " + names if names else "", text)


class CFSStatusError(RuntimeError):
    # A reply that came back with a non-zero box status byte
    def __init__(self, message, status):
        RuntimeError.__init__(self, message)
        self.status = status


def _parse_moves(text, x_max, y_max, error):
    # "Y255, X220, Y40, X40": comma-separated absolute XY moves (Jacob10383's
    # filament_retry_moves format), kept inside the bed and in front of the
    # purge safe line
    moves = []
    for item in str(text).split(','):
        words = item.upper().split()
        move = {}
        try:
            if not words:
                raise ValueError(item)
            for word in words:
                axis, value = word[0], float(word[1:])
                if axis not in 'XY' or axis in move:
                    raise ValueError(item)
                limit = x_max if axis == 'X' else y_max
                if not 0. <= value <= limit:
                    raise ValueError(item)
                move[axis] = value
        except ValueError:
            raise error("Invalid stall_retry_moves entry %r (X 0-%.0f, "
                        "Y 0-%.0f)" % (item.strip(), x_max, y_max))
        moves.append(move)
    return moves


def read_flush_metadata(path, limit=1024 * 1024):
    # Orca/Creality Print write their settings at the end of the file:
    # "; flush_volumes_matrix = 0,280,..." (mm^3, row = from tool, column =
    # to tool) and "; flush_multiplier = 1". After Jacob10383's
    # box_gcode.read_metadata.
    with open(path, 'rb') as stream:
        offset = max(0, os.fstat(stream.fileno()).st_size - limit)
        stream.seek(offset)
        tail = stream.read(limit)
    if offset:
        tail = tail.partition(b'\n')[2]
    return parse_flush_metadata(tail.decode('utf-8', 'replace'))


def parse_flush_metadata(text):
    fields = dict(re.findall(
        r"^;[ \t]*(flush_volumes_matrix|flush_multiplier|print_sequence)"
        r"[ \t]*=[ \t]*"
        r"([^\r\n]*)", text, re.M))
    try:
        volumes = [float(v) for v in
                   fields.get('flush_volumes_matrix', '').split(',')]
    except ValueError:
        volumes = []
    size = int(math.sqrt(len(volumes)) + .5) if volumes else 0
    matrix = None
    if (size and size * size == len(volumes)
            and all(v >= 0. and not math.isinf(v) for v in volumes)):
        matrix = [volumes[i * size:(i + 1) * size] for i in range(size)]
    try:
        multiplier = float(fields.get('flush_multiplier', '1').split(',')[0])
    except ValueError:
        multiplier = 1.
    if not multiplier > 0.:
        multiplier = 1.
    by_object = fields.get('print_sequence', '').strip().lower() == 'by object'
    return {'matrix': matrix, 'multiplier': multiplier, 'by_object': by_object}


# Creality RFID record layout: (field, offset, length) in the 40-character
# record (Jacob10383's box_protocol.RFID_RECORD_FIELDS)
RFID_RECORD_FIELDS = (
    ('month', 0x00, 1), ('day', 0x01, 2), ('year', 0x03, 2),
    ('supplier', 0x05, 4), ('batch', 0x09, 2), ('mat_id', 0x0b, 6),
    ('color', 0x11, 7), ('len', 0x18, 4), ('number', 0x1c, 6),
    ('reserve', 0x22, 6),
)


def decode_rfid_records(p):
    # p = status 02 "A:<40 chars>;B:...;" (ascii)
    if len(p) < 2 or p[0] != STATUS_OK:
        return {'error': status_label(p[0] if p else None)}
    try:
        text = bytes(p[2:]).decode('ascii')
    except UnicodeDecodeError:
        return {'error': 'record is not ASCII', 'raw': bytes(p).hex(' ')}
    records = {}
    for entry in text.split(';'):
        if ':' not in entry:
            continue
        slot, record = entry.split(':', 1)
        record = record.strip('\x00')
        fields = {}
        if (len(record) == 0x28
                and record.strip().lower() not in ('busy', 'none')):
            fields = dict((name, record[o:o + n])
                          for name, o, n in RFID_RECORD_FIELDS)
        records[slot.strip()] = {'record': record, 'fields': fields}
    return {'records': records}


class K2CFS:
    # Layout defaults (K2): which way the cutter lever is rammed, how far X
    # may go that way, and how the nozzle is wiped after a flush. Set from
    # the config in __init__.
    cutter_dir = -1.
    cutter_x_limit = -11.
    wipe_style = 'brush'
    clean_passes = 3
    cutter_return_timeout = 0.
    cutter_free_push = 0.
    cutter_cut_attempts = 1
    cutter_cal_path = None
    cutter_cal_stall_mode = 0
    # Off unless the config turns them on (the K2 as before)
    purge_slow_fraction = .2
    purge_flow_fraction = 0.
    purge_speed_max = 9.58
    purge_clog_check = False
    purge_clog_min_length = 60.
    purge_clog_min_fraction = .3
    box_alarm_pause = False
    box_alarm_polls = 2
    load_stall_timeout = 0.
    wheel_read_warned = False
    WHEEL_READ_TRIES = 3
    box_alarm_seen = None
    # name -> (payload bytes, decoder method name)
    # Payload EXCLUDES addr/len/crc (k2_motor_bus builds the frame).
    # Opcode map mined 2026-07-07 from 6 days / ~205k transactions of stock
    # klippy logs (name<->hex correlation). Read-only set ONLY. Payload
    # EXCLUDES addr/len/crc (k2_motor_bus builds the frame). Actuation opcodes
    # (SET_BOX_MODE ff04, TIGHTEN_UP ff0f, SET_PRE_LOADING ff0d, EXTRUDE/
    # RETRUDE) DELIBERATELY EXCLUDED — phase 3, supervised only.
    QUERIES = {
        # CONFIRMED live (valid-CRC response captured 2026-07-07):
        'BOX_STATE':       ([0x00, 0xa2], '_dec_box_state'),   # uniid table
        'MEASURING':       ([0xff, 0x0a], '_dec_measuring'),   # hub feed encoder
        # Stock box_wrapper communication_get_box_mode, confirmed live on
        # CFS firmware 1.5.0.  This is the authoritative activity mode;
        # MEASURING's trailing selection bytes are not a live mode report.
        'BOX_MODE':        ([0xff, 0x0c], '_dec_box_mode'),
        # BUFFER_STATE ff05 CONFIRMED live 2026-07-07: byte tracks buffer arm
        # 0=slack 1=mid 2=tensioned (cycled by moving the arm by hand). This is
        # THE runout/feed signal for phase 2.
        'BUFFER_STATE':    ([0xff, 0x05], '_dec_buffer'),
        # MINED (frame uniquely correlated to named cmd; raw decode until
        # validated live):
        'REMAIN_LEN':      ([0xff, 0x03, 0x0f], '_dec_remain'),
        'FILAMENT_SENSOR': ([0xff, 0x08, 0x00], '_dec_filament'),
        'HARDWARE_STATUS': ([0xff, 0x15], '_dec_raw'),
        'VERSION_SN':      ([0xff, 0x14], '_dec_version_sn'),
        # Hub measuring wheel, big-endian float mm (Jacob10383's
        # query_encoder)
        'MEASURING_WHEEL': ([0xff, 0x0e, 0x01], '_dec_wheel'),
    }
    # ff 0a box_state byte (Jacob10383's BOX_STATE_*; the same numbering as
    # Creality's GET_BOX_MODE table)
    BOX_STATE_NAMES = {0: 'idle', 1: 'preload', 2: 'print', 3: 'reload',
                       4: 'error', 5: 'test'}
    BOX_STATE_PRINT = 2
    BOX_STATE_ERROR = 4
    # ff 0a SLOT_EVENT reply: one byte per slot
    SLOT_EVENT_NAMES = {1: 'inserted', 2: 'removed', 3: 'rfid_ready'}
    # Slot events queue in the box; read until a normal reply comes back
    STATE_EVENT_DRAIN = 4
    NUM_SLOTS = 4
    SLOT_MASKS = {'A': 0x01, 'B': 0x02, 'C': 0x04, 'D': 0x08}
    MODE_PRINT = 0x00
    MODE_IDLE = 0x01
    BOX_MODE_IDLE = 0x00
    BOX_MODE_PRELOADING = 0x01
    BOX_MODE_PRINTING = 0x02
    BOX_MODE_WRAPPERING = 0x03
    BOX_MODE_ERROR = 0x04
    BOX_MODE_TEST = 0x05
    # SET_BOX_MODE's final byte selects routing behaviour (PRINT/IDLE).
    # GET_BOX_MODE reports the separate load/unload operation engine. Stock
    # logs and a live slot-C start both show that engine returning IDLE once
    # steady print feed is armed; PRINTING is a transient operation state.
    TENSION_ENABLE = 0x00
    TENSION_DISABLE = 0x01

    def __init__(self, config):
        self.printer = config.get_printer()
        self.addr = config.getint('addr', 1, minval=1, maxval=127)
        # cfs_fitted: auto (default) works like stock: no CFS found at
        # startup means the rear spool holder (external spool), and a CFS
        # plugged in later is picked up while idle. True expects a CFS and
        # reports when it does not answer; False never talks to one. Without
        # a CFS feed/preload calls are no-ops, T0 just prints, and commands
        # that need the box say so.
        mode = config.get('cfs_fitted', 'auto').strip().lower()
        modes = {'auto': 'auto', 'true': 'yes', 'yes': 'yes', '1': 'yes',
                 'false': 'no', 'no': 'no', '0': 'no'}
        if mode not in modes:
            raise config.error("cfs_fitted must be auto, True or False")
        self.fitted_mode = modes[mode]
        self.fitted = self.fitted_mode != 'no'
        self.reprobe_interval = config.getfloat(
            'cfs_reprobe_interval', 15., minval=5.)
        self.reprobe_timer = None
        self.ready_time = 0.
        self.allow_actuation = config.getboolean('allow_actuation', False)
        self.purge_safe_y = config.getfloat('purge_safe_y', 261.)
        self.purge_entry_x = config.getfloat('purge_entry_x', 131.)
        self.purge_gate_x = config.getfloat('purge_gate_x', 127.)
        self.purge_x = config.getfloat('purge_x', 115.)
        self.purge_y = config.getfloat('purge_y', 291.5)
        self.purge_return_x = config.getfloat('purge_return_x', 205.)
        self.purge_position_tolerance = config.getfloat(
            'purge_position_tolerance', 2., minval=0., maxval=10.)
        self.purge_speed = config.getfloat(
            'purge_speed', 100., above=0.)
        self.purge_min_z = config.getfloat('purge_min_z', 5.)
        # Height added above the print before a mid-print tool change moves
        self.toolchange_lift = config.getfloat(
            'toolchange_lift', 2., minval=0.)
        # How far below the flush temperature a tool change may start
        # loading (the nozzle finishes heating during the CFS feed)
        self.toolchange_temp_margin = config.getfloat(
            'toolchange_temp_margin', 3., minval=0., maxval=10.)
        # Pull back right after the flush so the melt chamber is not left
        # pressurised (Bambu and stock both retract after flushing). A tool
        # change pushes it back in over the print before resuming.
        self.purge_retract_length = config.getfloat(
            'purge_retract_length', 1.5, minval=0., maxval=5.)
        self.purge_retract_speed = config.getfloat(
            'purge_retract_speed', 30., above=0., maxval=60.)
        # Stock blasts the part fan before the post-purge wipe: the strand
        # sets and snaps off at the nozzle instead of stretching into a
        # string. 0 disables.
        self.purge_cool_time = config.getfloat(
            'purge_cool_time', 5., minval=0., maxval=10.)
        self.purge_cool_fan = config.getfloat(
            'purge_cool_fan', 1., minval=0., maxval=1.)
        # Fans stopped for a mid-print change, like stock BOX_SAVE_FAN: with
        # the part and side fans blowing the purge sets into a long string
        # instead of dropping into the bucket.
        self.purge_fans = config.getlist(
            'purge_fans', ('fan', 'fan_generic auxiliary_fan'))
        self.purge_extrude_length = config.getfloat(
            'purge_extrude_length', 140., above=0., maxval=240.)
        self.purge_extrude_speed = config.getfloat(
            'purge_extrude_speed', 6., above=0., maxval=9.58)
        self.purge_chunk_length = config.getfloat(
            'purge_chunk_length', 90., above=0., maxval=90.)
        # The 1 mm/s pushes between the fast ones that make the strand come
        # out in pieces. 0.2 = Creality Print's K2 FLUSH (after each of the
        # five fast pushes, 2 % of the block slowly: 10 % in all); 0.1 =
        # half as much slow pushing, 0 = one steady push per block. Each
        # block's length is the same whatever the setting.
        self.purge_slow_fraction = config.getfloat(
            'purge_slow_fraction', .2, minval=0., maxval=.5)
        # Purge speed from the slot's filament max volumetric speed
        # (filament_max_volumetric_speed, the slot record's max_flow):
        # purge_flow_fraction of it, at most purge_speed_max mm/s, so TPU or
        # PVA purge slower than PLA. 0 = purge_extrude_speed for everything.
        self.purge_flow_fraction = config.getfloat(
            'purge_flow_fraction', 0., minval=0., maxval=1.)
        self.purge_speed_max = config.getfloat(
            'purge_speed_max', 9.58, above=0., maxval=9.58)
        # Stock's flush watchdog (key845 "the nozzle is blocked"): the hub
        # measuring wheel must turn by purge_clog_min_fraction of each purge
        # block of at least purge_clog_min_length mm, or the purge stops
        # with an error (a colour change then pauses).
        self.purge_clog_check = config.getboolean('purge_clog_check', False)
        self.purge_clog_min_length = config.getfloat(
            'purge_clog_min_length', 60., minval=20.)
        self.purge_clog_min_fraction = config.getfloat(
            'purge_clog_min_fraction', .3, above=0., maxval=1.)
        self.purge_fast_multiplier = config.getfloat(
            'purge_fast_multiplier', 1.2, minval=1., maxval=1.2)
        self.purge_followup_chunk_length = config.getfloat(
            'purge_followup_chunk_length', 70., above=0., maxval=70.)
        self.purge_minimum_actual_length = config.getfloat(
            'purge_minimum_actual_length', 160.,
            minval=100., maxval=160.)
        # brush: the K2's silicone brush behind the bed (swing, two circles,
        # passes). strip: a PTFE strip beside the chute (Creality Hi), plain
        # passes between purge_x and clean_right_x.
        self.wipe_style = config.get('wipe_style', 'brush').strip().lower()
        if self.wipe_style not in ('brush', 'strip'):
            raise config.error("wipe_style must be brush or strip")
        self.clean_passes = config.getint(
            'clean_passes', 3, minval=1, maxval=20)
        self.clean_plate_x = config.getfloat('clean_plate_x', 155.)
        self.clean_left_x = config.getfloat('clean_left_x', 127.)
        self.clean_right_x = config.getfloat('clean_right_x', 137.)
        self.clean_circle_left_x = config.getfloat(
            'clean_circle_left_x', 146.)
        self.clean_circle_right_x = config.getfloat(
            'clean_circle_right_x', 154.)
        self.clean_y = config.getfloat('clean_y', 291.5)
        # Defaults are Creality Print's wipe; faster is allowed (the stock
        # wipe was never very effective)
        self.clean_speed = config.getfloat(
            'clean_speed', 200., above=0., maxval=500.)
        self.clean_circle_speed = config.getfloat(
            'clean_circle_speed', 166.666667, above=0., maxval=500.)
        self.clean_accel = config.getfloat(
            'clean_accel', 5000., above=0., maxval=20000.)
        # Extra full-length strokes across the silicone brush after the
        # circles (0 = stock wipe). On the F021 the brush spans about
        # X144-159 at the wipe line (measured 10-28).
        self.clean_brush_strokes = config.getint(
            'clean_brush_strokes', 0, minval=0, maxval=20)
        self.clean_brush_left_x = config.getfloat('clean_brush_left_x', 146.)
        self.clean_brush_right_x = config.getfloat(
            'clean_brush_right_x', 158.)
        self.cutter_x = config.getfloat('cutter_x', 10.)
        # Runout refill: filament pushed through at the chute before the
        # new slot loads (stock runout_gcode pushes E30)
        self.runout_push_length = config.getfloat(
            'runout_push_length', 30., minval=0., maxval=60.)
        # Runout refill purge (mm). Both slots hold the same material and
        # colour, so only the butt joint with the old tail and the air gap
        # have to clear: the load already feeds 14 mm, then this short
        # purge (Jacob10383's runout primes 20 mm). 0 = the full stock
        # purge, as before.
        self.runout_purge_length = config.getfloat(
            'runout_purge_length', 40., minval=0., maxval=240.)
        if 0. < self.runout_purge_length < 30.:
            raise config.error(
                "runout_purge_length must be 0 or 30-240 (CFS_PURGE SHORT)")
        self.cutter_y = config.getfloat('cutter_y', 150.)
        self.cutter_speed = config.getfloat(
            'cutter_speed', 100., above=0.)
        # Which way the head rams the cutter lever from its staging point:
        # left (K2: towards X min, the cut position is a small negative X)
        # or right (Creality Hi: towards X max).
        side = config.get('cutter_side', 'left').strip().lower()
        if side not in ('left', 'right'):
            raise config.error("cutter_side must be left or right")
        self.cutter_dir = -1. if side == 'left' else 1.
        self.cutter_x_limit = -11.
        if side == 'left':
            self.cutter_cut_x = config.getfloat(
                'cutter_cut_x', -7.2, minval=-10., maxval=-5.)
            self.cutter_release_x = config.getfloat(
                'cutter_release_x', -1.7,
                minval=self.cutter_cut_x, maxval=0.)
        else:
            # No default: the cut position is this printer's own calibration
            # (stock [box] cut_pos_x). It can never pass the X travel.
            self.cutter_x_limit = config.getsection('stepper_x').getfloat(
                'position_max', note_valid=False)
            self.cutter_cut_x = config.getfloat(
                'cutter_cut_x', above=self.cutter_x,
                maxval=self.cutter_x_limit)
            self.cutter_release_x = config.getfloat(
                'cutter_release_x', self.cutter_x,
                minval=self.cutter_x, maxval=self.cutter_cut_x)
        self.cutter_ram_speed = config.getfloat(
            'cutter_ram_speed', 500., above=0., maxval=500.)
        self.cutter_release_speed = config.getfloat(
            'cutter_release_speed', 150., above=0., maxval=150.)
        self.cutter_ram_accel = config.getfloat(
            'cutter_ram_accel', 3000., above=0., maxval=5000.)
        # 0 = no retract around the cut (stock Hi retract_len_before_cut 0)
        self.cutter_retract_length = config.getfloat(
            'cutter_retract_length', 2., minval=0., maxval=2.)
        self.cutter_retract_speed = config.getfloat(
            'cutter_retract_speed', 6., above=0., maxval=6.)
        # 0 = no tip-shaping push/pull after the cut
        self.cutter_tip_length = config.getfloat(
            'cutter_tip_length', 7., minval=0., maxval=7.)
        self.cutter_tip_push_speed = config.getfloat(
            'cutter_tip_push_speed', 9., above=0., maxval=9.)
        self.cutter_tip_pull_speed = config.getfloat(
            'cutter_tip_pull_speed', 5., above=0., maxval=5.)
        # How long the knife may take to spring back after the release
        # before the cut counts as failed. On the Hi it returns seconds
        # after the head backs off (stock logged "cut sensor detected",
        # then "cut to return OK" 4 s later; 11-16 bench: not back 0.2 s
        # after the release, back a few seconds later).
        self.cutter_return_timeout = config.getfloat(
            'cutter_return_timeout', 0., minval=0., maxval=15.)
        # A knife that stays in is pinched by the filament (11-16, the Hi's
        # first colour change in a print: nozzle still under pressure, the
        # blade stayed in; pushing the stub down 1.5 mm let it spring back).
        # Stock jogs the extruder and cuts again ("cut_extrude and retrude",
        # "cut to return failed index"), and Jacob10383's K2 firmware does
        # three cuts with a retract after each. Here: after each cut wait
        # cutter_return_timeout; still in -> push the stub down
        # cutter_free_push mm and wait; still in -> pull it back past where
        # it was and wait; still in -> cut again, up to cutter_cut_attempts
        # cuts. 0 / 1 = one cut and no jogs (the K2 as before).
        self.cutter_free_push = config.getfloat(
            'cutter_free_push', 0., minval=0., maxval=3.)
        self.cutter_cut_attempts = config.getint(
            'cutter_cut_attempts', 1, minval=1, maxval=5)
        # Motor stall mode for the rams of CFS_CUTTER_CALIBRATE METHOD=STALL
        # (0 = leave the motors as they are, in print protection). Stock Hi
        # CALIBRATE_CUT_POS sets the X motor to mode 3 first and back to 2
        # after (klippy.log 11-16); in mode 2 the Hi's motors reported no
        # stall on rams up to X280.4 where stock's calibration found one at
        # X280.0.
        self.cutter_cal_stall_mode = config.getint(
            'cutter_cal_stall_mode', 0, minval=0, maxval=3)
        self.cutter_switch_pin = config.get(
            'cutter_switch_pin', '!nozzle_mcu:PB9')
        self.unload_fast_pulls = config.getint(
            'unload_fast_pulls', 3, minval=1, maxval=3)
        self.unload_pull_length = config.getfloat(
            'unload_pull_length', 10., above=0., maxval=20.)
        self.unload_pull_speed = config.getfloat(
            'unload_pull_speed', 6., above=0., maxval=6.)
        # 0 = no slow final pull (stock Hi: one 15 mm pull, then the rewind)
        self.unload_final_length = config.getfloat(
            'unload_final_length', 10., minval=0., maxval=10.)
        self.unload_final_speed = config.getfloat(
            'unload_final_speed', 1., above=0., maxval=1.)
        self.unload_rewind_pause_ms = config.getint(
            'unload_rewind_pause_ms', 0, minval=0, maxval=1000)
        self.unload_bus_timeout = config.getfloat(
            'unload_bus_timeout', 30., above=0., maxval=150.)
        self.unload_sensor_timeout = config.getfloat(
            'unload_sensor_timeout', 10., above=0., maxval=15.)
        # Pushes through the nozzle to clear a snapped piece left under the
        # sensor after an unload (0 tries = stop the print as before)
        self.unload_clear_tries = config.getint(
            'unload_clear_tries', 3, minval=0, maxval=5)
        self.unload_clear_length = config.getfloat(
            'unload_clear_length', 30., above=0., maxval=60.)
        self.unload_clear_speed = config.getfloat(
            'unload_clear_speed', 3., above=0., maxval=6.)
        # Quick swings over the chute to free a filament sensor pin that a
        # weak spring leaves in (DXC2, 11-02) before pushing a loose piece
        # through (0 = off)
        self.unload_shake_moves = config.getint(
            'unload_shake_moves', 6, minval=0, maxval=20)
        self.unload_shake_distance = config.getfloat(
            'unload_shake_distance', 8., above=0., maxval=20.)
        self.sensor_poll_interval = config.getfloat(
            'sensor_poll_interval', .1, minval=.05, maxval=1.)
        self.load_bus_timeout = config.getfloat(
            'load_bus_timeout', 15., above=0., maxval=30.)
        self.load_timeout = config.getfloat(
            'load_timeout', 90., above=0., maxval=150.)
        self.load_sensor_grace = config.getfloat(
            'load_sensor_grace', 3., minval=0.)
        self.load_poll_interval = config.getfloat(
            'load_poll_interval', 1., minval=0.1, maxval=5.)
        # How long one stage-5 send waits for a reply. CFS firmware 1.5.0
        # does not answer stage 5 while it feeds (11-01: no reply in 15 s on
        # every change), so a long wait only delays the load after the
        # filament has arrived. Jacob10383 waits 1 s and sends again.
        self.load_stage5_timeout = config.getfloat(
            'load_stage5_timeout', 1., minval=.2, maxval=30.)
        # A load that fails (a snag, a missed grip, the hub wheel not
        # turning) is rewound and tried again this many times before a
        # colour change pauses the print, as Prusa's MMU3 retries silently
        self.load_retries = config.getint(
            'load_retries', 2, minval=0, maxval=5)
        # End a load attempt early when the hub measuring wheel has not
        # moved for this long and the nozzle sensor is still clear (the
        # retries above then take over). 0 = wait out load_timeout.
        self.load_stall_timeout = config.getfloat(
            'load_stall_timeout', 0., minval=0., maxval=60.)
        # Raw bus frames in console messages (they always go to klippy.log)
        self.console_frames = config.getboolean('console_frames', False)
        # Per-slot counts (loads, failed attempts, paused changes, clogs,
        # runouts, cut misses), kept across restarts
        config_file = self.printer.get_start_args().get('config_file', '')
        self.stats_path = config.get(
            'stats_path',
            os.path.join(os.path.dirname(config_file)
                         or '/mnt/UDISK/printer_data_mainline/config',
                         'hark_cfs_stats.json'))
        self.slot_stats = self._load_stats()
        # Between stage-5 sends, check the nozzle sensor this often. The
        # sensor is local (no bus traffic), so the stage-5 rate is
        # unchanged; stock reacts on the sensor callback, Jacob10383 polls
        # every 0.1 s. Set it equal to load_poll_interval for the old
        # check-once-per-send behaviour.
        self.load_arrival_poll_interval = config.getfloat(
            'load_arrival_poll_interval', .1, minval=.05, maxval=5.)
        # A box BUSY (0x03) reply is not a fault: wait and send again
        self.busy_retries = config.getint(
            'busy_retries', 2, minval=0, maxval=10)
        self.busy_retry_delay = config.getfloat(
            'busy_retry_delay', 1., minval=.1, maxval=5.)
        # EXTRUDE_ERR8 (hub wheel stopped) on a load or UNLOAD_MOTOR_BLOCKED
        # (0x19) on a rewind: flex the PTFE path with a toolhead move before
        # retrying, like Jacob10383's filament_retry_motion. Off = only the
        # plain retries, as before.
        self.stall_retry_motion = config.getboolean(
            'stall_retry_motion', False)
        x_max = 262.
        try:
            x_max = config.getsection('stepper_x').getfloat(
                'position_max', x_max, note_valid=False)
        except Exception:
            pass
        self.stall_retry_z_lift = config.getfloat(
            'stall_retry_z_lift', 10., minval=0., maxval=50.)
        self.stall_retry_moves = _parse_moves(
            config.get('stall_retry_moves', 'Y255, X220, Y40, X40'),
            x_max, self.purge_safe_y, config.error)
        # The box can report active mask 0 while it follows the extruder.
        # Accept feed_slot as the owner of the toolhead path when the nozzle
        # sensor sees filament and the hub sensor shows that slot.
        self.path_owner_from_feed_slot = config.getboolean(
            'path_owner_from_feed_slot', True)
        # Tool change purge from the print file's flush_volumes_matrix when
        # the slicer did not pass one (no PURGE=), like Jacob10383's
        # _purge_plan. On by default since 11-01: an Orca preset without the
        # next_purge line purged a fixed 70 mm on every PLA change where its
        # matrix asked for up to 309 mm (black to white), and colours bled.
        # False = the fixed fallbacks.
        self.toolchange_purge_from_file = config.getboolean(
            'toolchange_purge_from_file', True)
        self.flush_cache = None
        # Clog check from the hub measuring wheel (Jacob10383's _check_clog):
        # pause when the extruder has fed clog_extruder_length while the
        # wheel moved less than clog_wheel_reset_length
        self.clog_detection = config.getboolean('clog_detection', False)
        self.clog_extruder_length = config.getfloat(
            'clog_extruder_length', 80., minval=30.)
        # The box refills the buffer in ~25-30 mm chunks
        self.clog_wheel_reset_length = config.getfloat(
            'clog_wheel_reset_length', 18., above=0.)
        self.clog_baseline = None
        # Pause a print when the box raises 0x51 (feeding slower than the
        # extruder, Creality key846) or 0x52 (tangled, key847) on
        # box_alarm_polls polls in a row, as stock does
        self.box_alarm_pause = config.getboolean('box_alarm_pause', False)
        self.box_alarm_polls = config.getint(
            'box_alarm_polls', 2, minval=1, maxval=10)
        self.box_alarm_seen = None
        self.load_engage_length = config.getfloat(
            'load_engage_length', 5., above=0., maxval=5.)
        self.load_engage_speed = config.getfloat(
            'load_engage_speed', 1., above=0., maxval=1.)
        self.load_extrude_length = config.getfloat(
            'load_extrude_length', 9., above=0., maxval=9.)
        self.load_extrude_speed = config.getfloat(
            'load_extrude_speed', 3., above=0., maxval=3.)
        self.load_box_finish_length = config.getint(
            'load_box_finish_length', 3, minval=1, maxval=3)
        self.filament_sensor_name = config.get(
            'filament_sensor_name', 'filament_sensor')
        self.manage_runout_sensor = config.getboolean(
            'manage_runout_sensor', True)
        self.print_start_transaction = False
        # A colour change that failed mid-print: what RESUME retries
        self.pending_change = None
        # Background environment poll (temperature/humidity + selected slot).
        # Stock master-server polls the same query every ~4 s; we poll less
        # often and stay quiet while an actuation sequence is in progress.
        # The CFS shows red (not connected) when the host is quiet for a
        # while: at 10 s it went red in the quiet stretches of a print start,
        # at 2 s it stays white (10-28)
        self.env_poll_interval = config.getfloat(
            'env_poll_interval', 2., minval=0.)
        # Poll interval while printing (0 = env_poll_interval)
        self.print_poll_interval = config.getfloat(
            'print_poll_interval', 0., minval=0.)
        self.last_actuation_time = 0.
        self.env_poll_failures = 0
        self.cutter_switch_state = None
        # Knife-sensor changes recorded during a cut, to tell whether the
        # blade went all the way through (None = not recording)
        self.cutter_events = None
        # Stock box.cfg calibration window (pre_cut_cal_pos_x and
        # check_cut_pos_x_min/max)
        if self.cutter_dir < 0.:
            self.cutter_cal_start_x = config.getfloat(
                'cutter_cal_start_x', -5., maxval=0.)
        else:
            self.cutter_cal_start_x = config.getfloat(
                'cutter_cal_start_x',
                max(self.cutter_x, self.cutter_cut_x - 10.),
                minval=self.cutter_x, maxval=self.cutter_x_limit)
        # METHOD=STALL (toolheads whose knife sensor never trips, e.g. a
        # Phaetus DXC2): the cut position is this far short of where the X
        # motor first reports hitting the cutter's end stop twice running
        # (stock motor_control cut_pos_offset, Jacob10383's
        # CALIBRATE_CUT_POS)
        self.cutter_stall_offset = config.getfloat(
            'cutter_stall_offset', .4, minval=0., maxval=2.)
        # Where a calibration result is believable. The sensor method pushes
        # as far as the end of this window that lies in the ram direction.
        if self.cutter_dir < 0.:
            self.cutter_cal_min_x = config.getfloat(
                'cutter_cal_min_x', -9.5, minval=-11.)
            self.cutter_cal_max_x = config.getfloat(
                'cutter_cal_max_x', -5.5, maxval=0.)
        else:
            self.cutter_cal_min_x = config.getfloat(
                'cutter_cal_min_x', self.cutter_cal_start_x,
                minval=self.cutter_x)
            self.cutter_cal_max_x = config.getfloat(
                'cutter_cal_max_x',
                min(self.cutter_cut_x + 1.5, self.cutter_x_limit),
                above=self.cutter_cal_min_x, maxval=self.cutter_x_limit)
        self.bus = None
        self.status = {'fitted': self.fitted,
                       'fitted_setting': self.fitted_mode, 'detected': None,
                       'online': None if self.fitted else False,
                       'feed_enabled': None,
                       'feed_slot': None, 'last_loaded_slot': None,
                       'running_out': None, 'runout_next': '',
                       'runout_warning': '', 'change_pending': None,
                       'last_change_error': ''}
        self.status['slot_stats'] = self._stats_summary()
        # CFS_CUTTER_CALIBRATE METHOD=STALL SAVE=1 keeps this printer's cut
        # position in a file beside the config; it is used in place of
        # cutter_cut_x from then on (an update replaces the managed config,
        # and SAVE_CONFIG cannot override an included file's option).
        self.cutter_cut_x_config = self.cutter_cut_x
        self.cutter_cal_path = config.get(
            'cutter_cal_path',
            os.path.join(os.path.dirname(self.stats_path),
                         'hark_cfs_cutter.json'))
        self._load_cutter_cal()
        buttons = self.printer.load_object(config, 'buttons')
        buttons.register_buttons(
            [self.cutter_switch_pin], self._handle_cutter_switch)
        self.printer.register_event_handler("klippy:connect",
                                            self._handle_connect)
        self.printer.register_event_handler("klippy:ready",
                                            self._handle_ready)
        self.gcode = self.printer.lookup_object('gcode')
        self.gcode.register_command(
            'CFS_STATUS', self.cmd_CFS_STATUS,
            desc="Query CFS state (read-only)")
        self.gcode.register_command(
            'CFS_QUERY', self.cmd_CFS_QUERY,
            desc="Fire one named read-only CFS query")
        self.gcode.register_command(
            'CFS_FEED_START', self.cmd_CFS_FEED_START,
            desc="Arm buffer-controlled CFS feed for loaded filament")
        self.gcode.register_command(
            'CFS_FEED_STOP', self.cmd_CFS_FEED_STOP,
            desc="Disarm buffer-controlled CFS feed")
        self.gcode.register_command(
            'CFS_PURGE_POSITION', self.cmd_CFS_PURGE_POSITION,
            desc="Move to the purge chute using the stock safe route")
        self.gcode.register_command(
            'CFS_PURGE_RETURN', self.cmd_CFS_PURGE_RETURN,
            desc="Leave the purge chute using the stock safe route")
        self.gcode.register_command(
            'NOZZLE_WIPE', self.cmd_NOZZLE_WIPE,
            desc="Wipe the nozzle on the nozzle wiper")
        self.gcode.register_command(
            'CFS_CUTTER_POSITION', self.cmd_CFS_CUTTER_POSITION,
            desc="Move to the cutter staging point without cutting")
        self.gcode.register_command(
            'CFS_CUTTER_RETURN', self.cmd_CFS_CUTTER_RETURN,
            desc="Leave the cutter staging point without cutting")
        self.gcode.register_command(
            'CFS_CUTTER_CALIBRATE', self.cmd_CFS_CUTTER_CALIBRATE,
            desc="Find where the knife sensor trips (toolhead empty)")
        self.gcode.register_command(
            'CFS_CUTTER_SENSOR', self.cmd_CFS_CUTTER_SENSOR,
            desc="Report the cutter sensor state")
        self.gcode.register_command(
            'CFS_CUTTER_TEST', self.cmd_CFS_CUTTER_TEST,
            desc="Dry cuts with the toolhead empty: does the knife press "
                 "and spring back?")
        self.gcode.register_command(
            'CFS_UNLOAD', self.cmd_CFS_UNLOAD,
            desc="Blocked unsafe standalone CFS rewind")
        self.gcode.register_command(
            'CFS_CUT_UNLOAD', self.cmd_CFS_CUT_UNLOAD,
            desc="Cut and release filament before CFS rewind")
        self.gcode.register_command(
            'SPOOL_CUT_UNLOAD', self.cmd_SPOOL_CUT_UNLOAD,
            desc="No CFS: cut the spool holder's filament at the cutter and"
                 " back it out of the extruder (UNLOAD_FILAMENT runs it)")
        self.gcode.register_command(
            'CFS_LOAD', self.cmd_CFS_LOAD,
            desc="Load a selected CFS slot using Creality's stock handshake")
        self.gcode.register_command(
            'CFS_PURGE', self.cmd_CFS_PURGE,
            desc="Purge loaded CFS filament using Creality's stock baseline")
        self.gcode.register_command(
            'CFS_PRINT_START', self.cmd_CFS_PRINT_START,
            desc="Select, load, and purge the initial CFS print slot")
        self.gcode.register_command(
            'CFS_CHANGE_SLOT', self.cmd_CFS_CHANGE_SLOT,
            desc="While idle: cut/rewind the loaded slot, load SLOT, purge")
        self.gcode.register_command(
            'CFS_TOOLCHANGE', self.cmd_CFS_TOOLCHANGE,
            desc="Change to another CFS slot during a print")
        self.gcode.register_command(
            'CFS_SLOT_STATS', self.cmd_CFS_SLOT_STATS,
            desc="Per-slot load, failure, clog and runout counts"
                 " (RESET=<slot>|ALL)")
        self.gcode.register_command(
            'CFS_CHANGE_RETRY', self.cmd_CFS_CHANGE_RETRY,
            desc="From a failed colour change's pause: try the change again"
                 " and go back to the print (RESUME runs it)")
        self.gcode.register_command(
            'CFS_RUNOUT_REFILL', self.cmd_CFS_RUNOUT_REFILL,
            desc="From a runout pause: load SLOT (same filament) and resume")
        self.gcode.register_command(
            'CFS_PRELOAD', self.cmd_CFS_PRELOAD,
            desc="Turn CFS pre-loading and buffer tension on (idle) or off")
        self.gcode.register_command(
            'CFS_RFID_READ', self.cmd_CFS_RFID_READ,
            desc="Read the CFS RFID records and remaining (no motion)")
        for tool, slot in enumerate(('A', 'B', 'C', 'D')):
            def select_tool(gcmd, selected_slot=slot):
                self._select_tool(gcmd, selected_slot)
            self.gcode.register_command(
                'T%d' % tool, select_tool,
                desc="Arm already-selected CFS slot %s" % slot)

    def _handle_connect(self):
        self.bus = self.printer.lookup_object('k2_motor_bus')
        if self.fitted_mode == 'no':
            self.bus.cfs_detect = False

    def _handle_ready(self):
        reactor = self.printer.get_reactor()
        if self.fitted_mode == 'no':
            return
        self.ready_time = reactor.monotonic()
        reactor.register_timer(self._report_detection,
                               reactor.monotonic() + 5.)
        if self.env_poll_interval > 0.:
            reactor.register_timer(self._env_poll, reactor.monotonic() + 5.)
        # Stock idles with pre-loading on, so a spool pushed into a slot is
        # drawn in. Give k2_motor_bus time to address the CFS first.
        reactor.register_timer(self._idle_preload, reactor.monotonic() + 8.)

    def _report_detection(self, eventtime):
        # k2_motor_bus looks for the CFS at ready, after the motor wake
        reactor = self.printer.get_reactor()
        detected = getattr(self.bus, 'cfs_detected', None)
        if detected is None and eventtime - self.ready_time < 60.:
            return eventtime + 2.
        self.status['detected'] = detected
        uniid = getattr(self.bus, 'cfs_found_uniid', None)
        if uniid:
            self.status['uniid'] = uniid.hex()
        if detected or self.status.get('online'):
            return reactor.NEVER
        if self.fitted_mode == 'auto':
            self._go_external(
                "No CFS found: printing from the rear spool holder (external"
                " spool). A CFS connected later is picked up while the"
                " printer is idle.")
        else:
            self.gcode.respond_info(
                "No CFS answered at startup. Check its cable and power. If"
                " this printer has no CFS, set cfs_fitted: auto or False"
                " under [k2_cfs] in printer-overrides.cfg and restart.")
        return reactor.NEVER

    def _set_fitted(self, fitted):
        self.fitted = fitted
        self.status['fitted'] = fitted
        if not fitted:
            self.status.update({'online': False, 'feed_enabled': None,
                                'active_slot': None, 'active_mask': None})
        # Orca's lanes switch between the CFS slots and the external spool
        slots = self.printer.lookup_object('hark_cfs_slots', None)
        if slots is not None:
            slots._publish_lanes()

    def _go_external(self, msg):
        # cfs_fitted: auto and no CFS: use the rear spool holder and keep
        # looking for a CFS while idle, as stock does (no restart needed)
        if self.fitted:
            self._set_fitted(False)
            self.gcode.respond_info(msg)
        if self.reprobe_timer is None:
            reactor = self.printer.get_reactor()
            self.reprobe_timer = reactor.register_timer(
                self._reprobe, reactor.monotonic() + self.reprobe_interval)

    def _reprobe(self, eventtime):
        # cfs_fitted: auto with no CFS: look for one now and then while idle
        # (never while printing), the way stock notices a CFS plugged in
        if self.fitted:
            self.reprobe_timer = None
            return self.printer.get_reactor().NEVER
        stats = self.printer.lookup_object('print_stats', None)
        state = stats.get_status(eventtime).get('state') if stats else ''
        if state not in ('printing', 'paused'):
            try:
                found = self.bus.address_cfs()
                if found:
                    # It must also answer as the running CFS, not just its
                    # address query, or this would switch back and forth
                    m = self._measuring()
                    found = 'temperature' in m or 'box_state' in m
                    if not found:
                        logging.info("k2_cfs: CFS answers its address but"
                                     " not status queries yet: %s", m)
            except Exception:
                logging.exception("k2_cfs: CFS re-probe failed")
                found = False
            if found:
                self._set_fitted(True)
                self.status['detected'] = True
                uniid = getattr(self.bus, 'cfs_found_uniid', None)
                if uniid:
                    self.status['uniid'] = uniid.hex()
                self.env_poll_failures = 0
                self.status['online'] = True
                self.gcode.respond_info(
                    "CFS connected: the CFS feeds the printer again")
                try:
                    self._restore_idle_preload()
                except Exception:
                    logging.exception("k2_cfs: pre-loading on failed")
                self.reprobe_timer = None
                return self.printer.get_reactor().NEVER
        return eventtime + self.reprobe_interval

    def _require_cfs(self, gcmd):
        if not self.fitted:
            raise gcmd.error(
                "No CFS %s: the printer uses the rear spool holder. Use"
                " LOAD_FILAMENT / UNLOAD_FILAMENT."
                % ("found" if self.fitted_mode == 'auto'
                   else "on this printer (cfs_fitted: False)"))
        if (self.status.get('online') is False
                and getattr(self.bus, 'cfs_detected', None) is False):
            raise gcmd.error(
                "The CFS is not answering. Check its cable and power. If this"
                " printer has no CFS, set cfs_fitted: auto or False under"
                " [k2_cfs] in printer-overrides.cfg and restart.")

    def _idle_preload(self, eventtime):
        # Only once k2_motor_bus has found (and addressed) the CFS
        detected = getattr(self.bus, 'cfs_detected', None)
        if detected is None and eventtime - self.ready_time < 60.:
            return eventtime + 2.
        if not detected:
            return self.printer.get_reactor().NEVER
        try:
            self._restore_idle_preload()
        except Exception:
            logging.exception("k2_cfs: pre-loading on at ready failed")
        return self.printer.get_reactor().NEVER

    def _restore_idle_preload(self):
        self._set_preloading(True)
        self._run_actuation('TIGHTEN_UP ENABLE',
                            [0xff, 0x0f, self.TENSION_ENABLE])

    def _printing(self):
        stats = self.printer.lookup_object('print_stats', None)
        return (stats is not None and
                stats.get_status(
                    self.printer.get_reactor().monotonic()
                ).get('state') == 'printing')

    def _env_poll(self, eventtime):
        interval = self.env_poll_interval
        if not self.fitted:
            return eventtime + interval
        if self.status.get('online') and self.status.get('detected') is False:
            # Answered later than the startup check
            self.status['detected'] = True
        if self.print_poll_interval and self._printing():
            interval = self.print_poll_interval
        if (self.print_start_transaction
                or eventtime - self.last_actuation_time < 5.):
            self.clog_baseline = None
            return eventtime + interval
        try:
            m = self._measuring()
        except Exception:
            logging.exception("k2_cfs: environment poll failed")
            m = {'error': 'exception'}
        if 'temperature' in m or 'box_state' in m:
            self.env_poll_failures = 0
            self.status['online'] = True
            for key in ('temperature', 'humidity', 'active_mask',
                        'active_slots', 'active_slot', 'selection_setting'):
                if key in m:
                    self.status[key] = m[key]
        else:
            self.env_poll_failures += 1
            if self.env_poll_failures >= 3:
                self.status['online'] = False
                # Unplugged while idle (cfs_fitted: auto): switch to the
                # external spool now. Mid-print it stays a CFS fault.
                stats = self.printer.lookup_object('print_stats', None)
                state = stats.get_status(eventtime).get('state') \
                    if stats else ''
                if (self.fitted_mode == 'auto' and self.fitted
                        and self.status.get('detected')
                        and state not in ('printing', 'paused')):
                    self._go_external(
                        "CFS disconnected: printing from the rear spool"
                        " holder (external spool) until a CFS is connected"
                        " again.")
                    return eventtime + interval
        self._check_running_out()
        try:
            self._check_box_alarm(m)
        except Exception:
            logging.exception("k2_cfs: box alarm check failed")
            self.box_alarm_seen = None
        try:
            self._check_clog(eventtime)
        except Exception:
            logging.exception("k2_cfs: clog check failed")
            self.clog_baseline = None
        return eventtime + interval

    def _check_clog(self, eventtime):
        # Jacob10383's _check_clog: while the box feeds the print, the hub
        # wheel turns as the buffer is refilled in ~25-30 mm chunks. If the
        # extruder has pushed clog_extruder_length since the wheel last
        # moved, nothing is coming through from the CFS.
        # A spool that is running out stops the wheel too: leave that to
        # the runout handling.
        feeding = (self.status.get('feed_enabled')
                   or self.status.get('box_state') == self.BOX_STATE_PRINT)
        if (not self.clog_detection or not self._printing() or not feeding
                or not self.status.get('feed_slot')
                or self.status.get('running_out')
                or self.status.get('box_runout')):
            self.clog_baseline = None
            return
        wheel = self._run_query('MEASURING_WHEEL').get('wheel_mm')
        if wheel is None:
            return
        toolhead = self.printer.lookup_object('toolhead')
        mcu = self.printer.lookup_object('mcu')
        position = toolhead.get_extruder().find_past_position(
            mcu.estimated_print_time(eventtime))
        self.status['wheel_mm'] = round(wheel, 2)
        base = self.clog_baseline
        if base is None or abs(wheel - base[1]) > self.clog_wheel_reset_length:
            self.clog_baseline = (position, wheel)
            return
        extruded = position - base[0]
        if extruded <= self.clog_extruder_length:
            return
        self.clog_baseline = None
        msg = ("CFS clog check: the extruder fed %.0f mm but the CFS"
               " measuring wheel moved only %.1f mm, so filament is not"
               " coming through from slot %s. Print paused: check for a"
               " tangle or a jam between the CFS and the toolhead, then"
               " RESUME." % (extruded, abs(wheel - base[1]),
                             self.status.get('feed_slot')))
        self.status['last_clog'] = msg
        if self.status.get('feed_slot') in self.slot_stats:
            self._count(self.status['feed_slot'], 'clogs')
        logging.info("k2_cfs: %s", msg)
        self._pause_print(msg)

    def _pause_print(self, msg):
        # From a timer: stop the print now, then PAUSE (the macro parks)
        # with the message, the way a runout pauses
        pause_resume = self.printer.lookup_object('pause_resume', None)
        if pause_resume is None:
            return
        pause_resume.send_pause_command()

        def pause(eventtime):
            try:
                self.gcode.respond_raw("!! " + msg)
                self.gcode.run_script("PAUSE")
            except Exception:
                logging.exception("k2_cfs: pause failed")
        self.printer.get_reactor().register_callback(pause)

    def _check_box_alarm(self, m):
        # The box's own feed faults arrive as the status byte of the state
        # poll: 0x51 the hub cannot keep the buffer filled (stock key846),
        # 0x52 the filament is tangled (key847). The stock wrapper pauses
        # the print on both; one reply could be a moment's slip, so act on
        # the same alarm box_alarm_polls polls running.
        # Only while the feed is armed for a slot: the box keeps reporting
        # an old alarm after a cancel, and START_PRINT's own unload/load
        # then paused the next job before layer 1 (8 alarms with no slot,
        # 0544, 21 Nov 2026).
        code = m.get('status') if isinstance(m, dict) else None
        if (not self.box_alarm_pause or code not in BOX_ALARMS
                or not self._printing()
                or not self.status.get('feed_slot')):
            self.box_alarm_seen = None
            return
        seen = self.box_alarm_seen
        count = seen[1] + 1 if seen and seen[0] == code else 1
        self.box_alarm_seen = (code, count)
        if count < self.box_alarm_polls:
            logging.info("k2_cfs: box alarm 0x%02x (poll %d of %d)",
                         code, count, self.box_alarm_polls)
            return
        self.box_alarm_seen = None
        key, what, todo = BOX_ALARMS[code]
        slot = self.status.get('feed_slot')
        msg = ("CFS slot %s: %s (box alarm 0x%02x, Creality key%d). Print"
               " paused: %s, then RESUME."
               % (slot or '?', what, code, key, todo))
        self.status['last_box_alarm'] = msg
        if slot in self.slot_stats:
            self._count(slot, 'clogs')
        logging.info("k2_cfs: %s", msg)
        self._pause_print(msg)

    def _check_running_out(self):
        # Early runout warning. The end of a spool passes the slot's entry
        # sensor while about a tube's length is still on its way to the
        # nozzle, so tell the user what will happen when it gets there.
        slot = self.status.get('feed_slot')
        printing = self._printing()
        if not printing or not slot or not self.status.get('feed_enabled'):
            if self.status.get('running_out'):
                self._clear_runout_warning()
            return
        if self.status.get('running_out') == slot:
            return
        try:
            loaded = self._run_query('FILAMENT_SENSOR').get('slots_loaded')
        except Exception:
            logging.exception("k2_cfs: runout check failed")
            return
        if not loaded or len(loaded) < 4:
            return
        self.status['slots_loaded'] = loaded
        if loaded[ord(slot) - ord('A')]:
            return
        pick = self._matching_slot(slot, loaded)
        macro = self.printer.lookup_object('gcode_macro _RUNOUT_REFILL', None)
        enabled = macro is None or int(
            macro.variables.get('enabled', 1) or 0) == 1
        if pick and enabled:
            msg = ("Slot %s is running out. Slot %s (same filament) takes over"
                   " automatically when it does." % (slot, pick))
        else:
            msg = ("Slot %s is running out and no other slot has the same"
                   " filament. The print will pause when it runs out: have a"
                   " new spool ready." % slot)
        self.status['running_out'] = slot
        self.status['runout_next'] = pick if (pick and enabled) else ''
        self.status['runout_warning'] = msg
        self.gcode.respond_info(msg)
        display = self.printer.lookup_object('display_status', None)
        if display is not None:
            display.message = msg
        logging.info("k2_cfs: %s", msg)

    def _clear_runout_warning(self):
        display = self.printer.lookup_object('display_status', None)
        if (display is not None and self.status.get('runout_warning')
                and display.message == self.status['runout_warning']):
            display.message = None
        self.status['running_out'] = None
        self.status['runout_next'] = ''
        self.status['runout_warning'] = ''

    def _matching_slot(self, slot, loaded=None):
        # The slot _RUNOUT_REFILL would pick: same material type and colour,
        # with a record, and filament at its entry sensor when known
        slots = self.printer.lookup_object('hark_cfs_slots', None)
        if slots is None:
            return None
        records = slots.get_status(0.)['slots']
        old = records.get(slot, {})
        want_type = (old.get('type') or '').upper()
        want_colour = (old.get('color') or '').upper()
        if not want_type:
            return None
        for index, name in enumerate('ABCD'):
            rec = records.get(name, {})
            if (name != slot and rec.get('loaded')
                    and (rec.get('type') or '').upper() == want_type
                    and (rec.get('color') or '').upper() == want_colour
                    and (loaded is None or loaded[index])):
                return name
        return None

    def get_status(self, eventtime):
        out = dict(self.status)
        out['cutter_switch_state'] = self.cutter_switch_state
        return out

    def _handle_cutter_switch(self, eventtime, state):
        # Preserve the pin resolver's logical state exactly until physical
        # open/pressed semantics have been validated on the K2.
        self.cutter_switch_state = bool(state & 0x01)
        if self.cutter_events is not None:
            self.cutter_events.append((eventtime, self.cutter_switch_state))
        logging.info("k2_cfs: cutter sensor %s",
                     "returned" if self.cutter_switch_state else "pressed")

    # --- decoders: (payload_bytes_after_len, ) -> dict ---
    @staticmethod
    def _payload(resp):
        # resp = f7 addr len <payload...> crc ; validate shape loosely
        if len(resp) >= 5 and resp[0] == 0xf7:
            ln = resp[2]
            return bytes(resp[3:3 + ln - 1])
        return None

    def _dec_box_state(self, p):
        # observed: 00 a2 01 00 <12-byte uniid table>
        return {'echo': p[:2].hex(), 'flags': p[2:4].hex(),
                'uniid': p[4:16].hex(' ')}

    def _dec_measuring(self, p):
        # observed: <status> 0a <temp> <humidity> 00 <state> <mask> <setting>.
        # Bytes 2/3 are the CFS AHT10 reading: degrees C and relative
        # humidity % (matched against stock master-server's
        # boxTemp/dry_and_humidity over a day of stock logs, 2026-10-24).
        # Byte 5 is the box state (Jacob10383's decode: 2 = PRINT while the
        # box follows the extruder). Bytes 6/7 retain the selected-slot
        # mask (his "downstream" path mask) and selection setting (which he
        # also reads as a slot mask). They do not change when stock's
        # global IDLE command (ff 04 00 01) succeeds, so they must not be
        # used as the live CFS mode. GET_BOX_MODE (ff 0c) is authoritative
        # for that.
        # Status 0x30 (SLOT_EVENT) replaces the whole body with one event
        # byte per slot (1 inserted, 2 removed, 3 RFID ready), and status
        # 0x50 (RUNOUT) is the box's own runout flag on a normal body.
        # Before 10-27 an event reply was read as temperature/humidity.
        status = p[0] if len(p) else None
        out = {'raw': p.hex(' '), 'status': status}
        body = p[2:]
        if status == STATUS_SLOT_EVENT:
            if len(body) == self.NUM_SLOTS:
                out['slot_events'] = dict(
                    (name, self.SLOT_EVENT_NAMES.get(body[i], body[i]))
                    for i, name in enumerate('ABCD') if body[i])
            return out
        if status in (0x01, 0x02) or len(body) < 2:
            return out
        out['temperature'] = struct.unpack('b', bytes(body[:1]))[0]
        out['humidity'] = body[1]
        if len(body) >= 6:
            state, mask, selection_setting = body[3], body[4], body[5]
        elif len(body) >= 4:
            # The 4-byte reply of other box firmware (a community capture
            # of a Hi's CFS, gitstonelabs creality-cfs-klipper):
            # <temp> <humidity> <mask> <state>. Seen there: mask 08/02 while
            # slot D/B fed, state 01 preloading, 04 with status 0x0c.
            mask, state, selection_setting = body[2], body[3], None
        else:
            return out
        slots = [name for name, bit in self.SLOT_MASKS.items()
                 if mask & bit]
        out.update({
            'box_state': state,
            'box_state_name': self.BOX_STATE_NAMES.get(state, 'unknown'),
            'box_runout': status == STATUS_RUNOUT,
            'active_mask': mask,
            'active_slots': slots,
            'active_slot': slots[0] if len(slots) == 1 else None,
        })
        if selection_setting is not None:
            out['selection_setting'] = selection_setting
        if len(body) < 6:
            out['short_reply'] = True
        return out

    def _dec_wheel(self, p):
        # observed: 00 0e <4-byte big-endian float>, mm the hub wheel has
        # measured (Jacob10383's query_encoder)
        # The function echo is checked too: a late reply to another
        # command (a stage-5 send the box answers after its timeout) must
        # not read as a wheel position
        if len(p) >= 6 and p[0] == STATUS_OK and p[1] == 0x0e:
            return {'wheel_mm': struct.unpack('>f', bytes(p[2:6]))[0],
                    'raw': p.hex(' ')}
        return {'raw': p.hex(' ')}

    def _read_wheel(self):
        # Hub measuring wheel position (mm, float), or None when the box
        # does not answer or the reply is not a wheel reading; the checks
        # that need it are then skipped (said once in klippy.log)
        # A late reply to an earlier command (the box answers a stage-5
        # send after its timeout, 00 10 ...) can land on this query; asking
        # again reads past it (18 Nov 2026 bench: the first read during a
        # load came back as one)
        r = {}
        for unused in range(self.WHEEL_READ_TRIES):
            try:
                r = self._run_query('MEASURING_WHEEL')
            except Exception:
                logging.exception("k2_cfs: measuring wheel read")
                r = {}
            wheel = r.get('wheel_mm')
            if (wheel is not None and not math.isnan(wheel)
                    and not math.isinf(wheel)):
                return wheel
        if not self.wheel_read_warned:
            self.wheel_read_warned = True
            logging.info("k2_cfs: no measuring wheel reading (%s); this"
                         " purge clog or load stall check skips it",
                         r.get('raw') or r.get('resp') or 'no reply')
        return None

    def _measuring(self):
        # MEASURING with any queued slot events read off first
        m = {}
        for unused in range(self.STATE_EVENT_DRAIN):
            m = self._run_query('MEASURING')
            events = m.get('slot_events')
            if events is None:
                break
            if events:
                text = ", ".join("%s %s" % (s, e)
                                 for s, e in sorted(events.items()))
                self.status['last_slot_event'] = text
                logging.info("k2_cfs: slot event: %s", text)
        else:
            logging.info("k2_cfs: slot events did not drain after %d reads",
                         self.STATE_EVENT_DRAIN)
        if 'box_state' in m:
            if m['box_runout'] and not self.status.get('box_runout'):
                logging.info("k2_cfs: the box reports a runout (0x50)")
                if self.status.get('feed_slot') in self.slot_stats:
                    self._count(self.status['feed_slot'], 'runouts')
            for key in ('box_state', 'box_state_name', 'box_runout'):
                self.status[key] = m[key]
            self.status['box_status_code'] = m['status']
        return m

    def _path_mask(self, measuring):
        # Mask of the slot whose filament is in the toolhead path. The box
        # reports mask 0 while it just follows the extruder, which used to
        # fail tool changes. Then the slot we armed (feed_slot) owns the
        # path when the nozzle sensor sees filament and the hub sensor
        # shows that slot's filament (Jacob10383 keeps his path owner while
        # the nozzle sensor sees filament).
        mask = measuring.get('active_mask', 0)
        slot = self.status.get('feed_slot')
        if (mask or not self.path_owner_from_feed_slot
                or slot not in self.SLOT_MASKS
                or measuring.get('box_state') == self.BOX_STATE_ERROR
                or self._nozzle_has_filament() is not True):
            return mask
        try:
            hub = self._hub_mask()
        except Exception:
            logging.exception("k2_cfs: hub read for the path owner failed")
            return mask
        if hub != self.SLOT_MASKS[slot]:
            logging.info("k2_cfs: mask 0, feed slot %s, hub 0x%02x: no owner",
                         slot, hub)
            return mask
        logging.info("k2_cfs: box reports mask 0; slot %s owns the path "
                     "(nozzle sensor and hub)", slot)
        return self.SLOT_MASKS[slot]

    def _dec_box_mode(self, p):
        # observed live: 00 0c 00 after stock IDLE command.  Creality's own
        # mode table is IDLE=0, PRELOADING=1, PRINTING=2, WRAPPERING=3,
        # ERR=4, TEST=5.
        if len(p) >= 3:
            code = p[2]
            names = {
                self.BOX_MODE_IDLE: 'idle',
                self.BOX_MODE_PRELOADING: 'preloading',
                self.BOX_MODE_PRINTING: 'printing',
                self.BOX_MODE_WRAPPERING: 'wrappering',
                self.BOX_MODE_ERROR: 'error',
                self.BOX_MODE_TEST: 'test',
            }
            return {
                'box_mode_code': code,
                'box_mode': names.get(code, 'unknown'),
                'raw': p.hex(' '),
            }
        return {'raw': p.hex(' ')}

    def _dec_version_sn(self, p):
        # observed: 00 14 <ascii "142" + serial> -> fw 1.4.2, sn ...
        try:
            s = bytes(p[2:]).decode('ascii', 'replace')
        except Exception:
            return {'raw': p.hex(' ')}
        ver = '.'.join(s[:3]) if len(s) >= 3 else s
        return {'firmware': ver, 'sn': s[3:], 'raw_ascii': s}

    def _dec_filament(self, p):
        # observed: 00 08 <mask> ; mask bit i = slot i has filament
        if len(p) >= 3:
            mask = p[2]
            slots = [bool(mask >> i & 1) for i in range(self.NUM_SLOTS)]
            return {'mask': '0x%02x' % mask, 'slots_loaded': slots}
        return {'raw': p.hex(' ')}

    def _dec_buffer(self, p):
        # observed: 00 05 <state> ; state 0=slack 1=mid 2=tensioned
        if len(p) >= 3:
            names = {0: 'slack', 1: 'mid', 2: 'tensioned'}
            return {'buffer_state': p[2], 'buffer': names.get(p[2], '?')}
        return {'raw': p.hex(' ')}

    def _dec_remain(self, p):
        # observed: 00 03 <s0> <s1> <s2> <s3> ; per-slot remaining (0-100)
        vals = list(p[2:2 + self.NUM_SLOTS])
        return {'remain': vals}

    def _dec_raw(self, p):
        return {'raw': p.hex(' ')}

    def _frames_note(self, frames):
        """Raw frames for a console message: logged always, shown only with
        console_frames: True."""
        frames = [f for f in frames if f]
        if frames:
            logging.info("k2_cfs: frames %s", " | ".join(frames))
        if self.console_frames and frames:
            return "\n" + "\n".join(frames)
        return ""

    # --- gcode ---
    def _run_query(self, name):
        payload, dec = self.QUERIES[name]
        frame, resp = self.bus.xfer(self.addr, payload)
        p = self._payload(resp)
        if p is None:
            return {'error': 'no/short response',
                    'resp': resp.hex(' ') if resp else '(none)'}
        return getattr(self, dec)(p)

    def cmd_CFS_STATUS(self, gcmd):
        self._require_cfs(gcmd)
        out = []
        online = False
        results = {}
        for name in self.QUERIES:
            r = (self._measuring() if name == 'MEASURING'
                 else self._run_query(name))
            results[name] = r
            if 'error' not in r:
                online = True
            out.append("%s: %s" % (name, r))
        # surface the useful decoded fields to get_status (Fluidd/Moonraker)
        st = {'online': online}
        v = results.get('VERSION_SN', {})
        if 'firmware' in v:
            st['firmware'], st['sn'] = v['firmware'], v['sn']
        f = results.get('FILAMENT_SENSOR', {})
        if 'slots_loaded' in f:
            st['slots_loaded'] = f['slots_loaded']
        rl = results.get('REMAIN_LEN', {})
        if 'remain' in rl:
            st['remain'] = rl['remain']
        b = results.get('BUFFER_STATE', {})
        if 'buffer_state' in b:
            st['buffer_state'], st['buffer'] = b['buffer_state'], b['buffer']
        m = results.get('MEASURING', {})
        for key in ('temperature', 'humidity', 'active_mask', 'active_slots',
                    'active_slot', 'selection_setting'):
            if key in m:
                st[key] = m[key]
        bm = results.get('BOX_MODE', {})
        for key in ('box_mode_code', 'box_mode'):
            if key in bm:
                st[key] = bm[key]
        # Feed arming is a host-issued setting, not the instantaneous activity
        # returned by GET_BOX_MODE. Preserve the locally known state instead
        # of inventing it from MEASURING's stale selection bytes.
        st['feed_enabled'] = self.status.get('feed_enabled')
        # Update rather than replace: feed_slot and the load history must
        # survive a status query
        self.status.update(st)
        gcmd.respond_info("CFS addr %d\n%s" % (self.addr, "\n".join(out)))

    def cmd_CFS_QUERY(self, gcmd):
        self._require_cfs(gcmd)
        name = gcmd.get('CMD').upper()
        if name not in self.QUERIES:
            raise gcmd.error("Unknown query %s. Known: %s"
                             % (name, ", ".join(self.QUERIES)))
        gcmd.respond_info("%s: %s" % (name, self._run_query(name)))

    def _require_actuation(self, gcmd):
        if not self.allow_actuation:
            raise gcmd.error(
                "CFS actuation is disabled; set allow_actuation: true")

    def _run_actuation(self, name, payload, timeout=0.2):
        reactor = self.printer.get_reactor()
        opcode = payload[1]
        busy = 0
        while True:
            start = self.last_actuation_time = reactor.monotonic()
            frame, resp = self.bus.xfer(
                self.addr, payload, timeout=timeout)
            logging.info("k2_cfs: %s took %.2fs resp %s", name,
                         reactor.monotonic() - start,
                         resp.hex(' ') if resp else '(none)')
            self.last_resp = resp
            p = self._payload(resp)
            if p is not None and len(p) >= 2 and p[1] == opcode:
                if p[0] == STATUS_OK:
                    return frame, resp
                if p[0] == STATUS_BUSY and busy < self.busy_retries:
                    # Not a fault: the box is finishing another operation
                    busy += 1
                    logging.info("k2_cfs: %s: box busy, retry %d/%d", name,
                                 busy, self.busy_retries)
                    reactor.pause(reactor.monotonic() + self.busy_retry_delay)
                    continue
                logging.info("k2_cfs: %s failed: sent %s resp %s", name,
                             frame.hex(' '), resp.hex(' '))
                raise CFSStatusError(
                    "%s failed: box status %s%s"
                    % (name, status_label(p[0]),
                       self._frames_note([frame.hex(' '), resp.hex(' ')])),
                    p[0])
            logging.info("k2_cfs: %s: no usable reply: sent %s resp %s",
                         name, frame.hex(' '),
                         resp.hex(' ') if resp else '(none)')
            raise RuntimeError(
                "%s failed: %s%s"
                % (name, "the box did not answer" if not resp
                   else "the box's answer made no sense",
                   self._frames_note([frame.hex(' '),
                                      resp.hex(' ') if resp else '(none)'])))

    def _nozzle_has_filament(self):
        sensor = self.printer.lookup_object(
            'filament_switch_sensor %s' % self.filament_sensor_name, None)
        if sensor is None:
            return None
        return bool(sensor.get_status(0.).get('filament_detected'))

    def _set_runout_sensor_enabled(self, enabled):
        if not self.manage_runout_sensor:
            return
        self.gcode.run_script_from_command(
            "SET_FILAMENT_SENSOR SENSOR=%s ENABLE=%d"
            % (self.filament_sensor_name, int(enabled)))

    def _wait_nozzle_filament(self, expected, timeout, poll=None):
        reactor = self.printer.get_reactor()
        deadline = reactor.monotonic() + timeout
        while True:
            if self._nozzle_has_filament() is expected:
                return True
            now = reactor.monotonic()
            if now >= deadline:
                return False
            reactor.pause(
                min(deadline, now + (poll or self.sensor_poll_interval)))

    def _require_idle(self, gcmd):
        # The standalone cut/load/purge commands remain blocked once a print
        # starts. CFS_PRINT_START is the sole exception: it owns a bounded,
        # single-threaded transaction invoked by START_PRINT before model
        # extrusion begins.
        if self.print_start_transaction:
            return
        print_stats = self.printer.lookup_object('print_stats', None)
        if print_stats is None:
            return
        state = print_stats.get_status(
            self.printer.get_reactor().monotonic()).get('state', '')
        if state in ('printing', 'paused'):
            raise gcmd.error(
                "CFS operation refused while print state is %s" % state)

    def _require_print_start(self, gcmd):
        print_stats = self.printer.lookup_object('print_stats', None)
        if print_stats is None:
            raise gcmd.error(
                "CFS_PRINT_START requires virtual_sdcard print state")
        state = print_stats.get_status(
            self.printer.get_reactor().monotonic()).get('state', '')
        if state != 'printing':
            raise gcmd.error(
                "CFS_PRINT_START is only available during START_PRINT "
                "(state is %s)" % (state or "unknown"))

    def _move_to_cut_start(self):
        feedrate = self.purge_speed * 60.
        self.gcode.run_script_from_command(
            "G90\n"
            "G1 Y%.3f F%.3f\n"
            "G1 X%.3f F%.3f\n"
            "M400"
            % (self.purge_safe_y, feedrate,
               self.purge_return_x, feedrate))

    def _require_hot_extruder(self, gcmd):
        extruder = self.printer.lookup_object('extruder', None)
        if extruder is None:
            raise gcmd.error("Extruder object is unavailable")
        heater = extruder.get_heater()
        if not heater.can_extrude:
            status = heater.get_status(0.)
            raise gcmd.error(
                "CFS unload requires a preheated extruder "
                "(current %.1fC, target %.1fC)"
                % (status.get('temperature', 0.),
                   status.get('target', 0.)))

    def _best_effort_stop(self, mask):
        try:
            self._run_actuation(
                'TIGHTEN_UP DISABLE',
                [0xff, 0x0f, self.TENSION_DISABLE])
            # Stock BOX_SET_CURRENT_BOX_IDLE_MODE uses a zero selection byte.
            # A slot mask here is accepted at the transport layer but does
            # not transition firmware 1.5.0 to IDLE.
            self._run_actuation(
                'SET_BOX_MODE IDLE',
                [0xff, 0x04, 0x00, self.MODE_IDLE])
        except Exception:
            pass

    def _start_feed(self, gcmd, slot, require_confirm, require_selected):
        self._require_actuation(gcmd)
        if (require_confirm
                and gcmd.get_int(
                    'CONFIRM', 0, minval=0, maxval=1) != 1):
            raise gcmd.error(
                "CFS_FEED_START requires CONFIRM=1")
        if slot not in self.SLOT_MASKS:
            raise gcmd.error("SLOT must be one of A, B, C, D")
        mask = self.SLOT_MASKS[slot]

        filament = self._run_query('FILAMENT_SENSOR')
        slots_loaded = filament.get('slots_loaded')
        slot_index = ord(slot) - ord('A')
        if not slots_loaded or not slots_loaded[slot_index]:
            raise gcmd.error("CFS slot %s does not report filament" % slot)
        if self._nozzle_has_filament() is not True:
            raise gcmd.error(
                "No filament at nozzle; loaded-path feed only")

        measuring = self._measuring()
        old_mask = self._path_mask(measuring)
        if require_selected and old_mask != mask:
            raise gcmd.error(
                "T%d requests slot %s but CFS selected mask is 0x%02x; "
                "physical tool change is not implemented"
                % (ord(slot) - ord('A'), slot, old_mask))
        if old_mask not in (0, mask):
            raise gcmd.error(
                "CFS selected mask is 0x%02x; refusing slot %s"
                % (old_mask, slot))

        sent = []
        try:
            frame, _ = self._run_actuation(
                'SET_BOX_MODE PRINT',
                [0xff, 0x04, mask, self.MODE_PRINT])
            sent.append(frame.hex(' '))
            frame, _ = self._run_actuation(
                'TIGHTEN_UP ENABLE',
                [0xff, 0x0f, self.TENSION_ENABLE])
            sent.append(frame.hex(' '))
        except Exception as exc:
            # Best-effort fail-safe: disarm tension and return this slot idle.
            self._best_effort_stop(mask)
            raise gcmd.error(str(exc))

        verified = self._measuring()
        box_mode = self._run_query('BOX_MODE')
        if (self._path_mask(verified) != mask
                or box_mode.get('box_mode_code')
                != self.BOX_MODE_IDLE):
            self._best_effort_stop(mask)
            raise gcmd.error(
                "CFS did not arm steady slot %s feed: selection=%s "
                "operation_mode=%s"
                % (slot, verified, box_mode))
        self.status.update({
            'feed_enabled': True,
            'active_mask': mask,
            'active_slots': [slot],
            'active_slot': slot,
            'box_mode_code': box_mode.get('box_mode_code'),
            'box_mode': box_mode.get('box_mode'),
            # The slot feeding the print. Kept when the box deselects a slot
            # that ran out, so the runout refill knows what to match.
            'feed_slot': slot,
        })
        gcmd.respond_info(
            "CFS feed armed for slot %s\n%s"
            % (slot, self._frames_note(sent)))

    def cmd_CFS_FEED_START(self, gcmd):
        if not self.fitted:
            gcmd.respond_info("No CFS: the extruder feeds from the rear spool")
            return
        slot = gcmd.get('SLOT').upper()
        if slot in ('E', 'EXT', 'EXTERNAL'):
            # The external spool (CFS_TOOL_MAP ...=E): the extruder pulls it
            # from the rear holder with the box idle
            gcmd.respond_info("External spool: nothing for the CFS to feed")
            return
        self._start_feed(
            gcmd, slot, require_confirm=True, require_selected=False)

    def _select_tool(self, gcmd, slot):
        if not self.fitted:
            if slot != 'A':
                raise gcmd.error(
                    "No CFS on this printer: only T0 (the rear spool) exists")
            return
        # Same reason as cmd_CFS_TOOLCHANGE: this is the T<n> after a
        # START_PRINT with no TOOL=, and outside a print from a file
        self.gcode.run_script_from_command("M400")
        self._start_feed(
            gcmd, slot, require_confirm=False, require_selected=True)
        gcmd.respond_info(
            "T%d selected already-loaded CFS slot %s"
            % (ord(slot) - ord('A'), slot))

    def cmd_CFS_FEED_STOP(self, gcmd):
        if not self.fitted:
            return
        self._require_actuation(gcmd)
        sent = []
        try:
            frame, _ = self._run_actuation(
                'TIGHTEN_UP DISABLE',
                [0xff, 0x0f, self.TENSION_DISABLE])
            sent.append(frame.hex(' '))
            frame, _ = self._run_actuation(
                'SET_BOX_MODE IDLE',
                [0xff, 0x04, 0x00, self.MODE_IDLE])
            sent.append(frame.hex(' '))
        except Exception as exc:
            raise gcmd.error(str(exc))
        verified = self._run_query('BOX_MODE')
        if verified.get('box_mode_code') != self.BOX_MODE_IDLE:
            raise gcmd.error(
                "CFS did not enter IDLE mode: %s" % verified)
        self.status.update({
            'feed_enabled': False,
            'box_mode_code': self.BOX_MODE_IDLE,
            'box_mode': 'idle',
        })
        gcmd.respond_info(
            "CFS feed disarmed%s" % self._frames_note(sent))

    def _require_safe_motion(self, gcmd, command):
        self._require_actuation(gcmd)
        if gcmd.get_int('CONFIRM', 0, minval=0, maxval=1) != 1:
            raise gcmd.error("%s requires CONFIRM=1" % command)
        toolhead = self.printer.lookup_object('toolhead')
        homed = toolhead.get_status(0.).get('homed_axes', '')
        position = toolhead.get_position()
        if gcmd.get_int('UNHOMED_Z', 0, minval=0, maxval=1):
            # Nozzle cleaning before Z is known (G28, NOZZLE_DEEP_CLEAN),
            # like stock's BOX_NOZZLE_CLEAN. The caller has dropped the bed
            # 5 mm, so only X and Y must be homed.
            if not all(axis in homed for axis in 'xy'):
                raise gcmd.error("%s requires X and Y homed" % command)
            return position
        if not all(axis in homed for axis in 'xyz'):
            raise gcmd.error(
                "CFS move requires X, Y, and Z homed")
        if position[2] < self.purge_min_z:
            raise gcmd.error(
                "CFS move requires Z >= %.3f (current %.3f)"
                % (self.purge_min_z, position[2]))
        return position

    def cmd_CFS_PURGE_POSITION(self, gcmd):
        self._require_safe_motion(gcmd, "CFS_PURGE_POSITION")
        feedrate = self.purge_speed * 60.
        script = "\n".join((
            "G90",
            "G1 Y%.3f F%.3f" % (self.purge_safe_y, feedrate),
            "G1 X%.3f F%.3f" % (self.purge_entry_x, feedrate),
            "G1 Y%.3f F%.3f" % (self.purge_y, feedrate),
            "G1 X%.3f Y%.3f F%.3f"
            % (self.purge_gate_x, self.purge_y, feedrate),
            "G1 X%.3f Y%.3f F%.3f"
            % (self.purge_x, self.purge_y, feedrate),
            "M400",
        ))
        self.gcode.run_script_from_command(script)
        gcmd.respond_info(
            "CFS purge position reached: X%.3f Y%.3f"
            % (self.purge_x, self.purge_y))

    def _ensure_purge_position(self, gcmd):
        position = self._require_safe_motion(gcmd, "CFS_PURGE_POSITION")
        tolerance = self.purge_position_tolerance
        if (abs(position[0] - self.purge_x) <= tolerance
                and abs(position[1] - self.purge_y) <= tolerance):
            return
        self.cmd_CFS_PURGE_POSITION(gcmd)

    def cmd_CFS_PURGE_RETURN(self, gcmd):
        position = self._require_safe_motion(gcmd, "CFS_PURGE_RETURN")
        tolerance = self.purge_position_tolerance
        if (abs(position[0] - self.purge_x) > tolerance
                or abs(position[1] - self.purge_y) > tolerance):
            raise gcmd.error(
                "CFS purge return requires the toolhead at X%.3f Y%.3f "
                "within %.3fmm (current X%.3f Y%.3f)"
                % (self.purge_x, self.purge_y, tolerance,
                   position[0], position[1]))

        feedrate = self.purge_speed * 60.
        script = "\n".join((
            "G90",
            "G1 Y%.3f F%.3f" % (self.purge_safe_y, feedrate),
            "G1 X%.3f F%.3f" % (self.purge_return_x, feedrate),
            "M400",
        ))
        self.gcode.run_script_from_command(script)
        gcmd.respond_info(
            "CFS purge return reached: X%.3f Y%.3f"
            % (self.purge_return_x, self.purge_safe_y))

    def cmd_NOZZLE_WIPE(self, gcmd):
        position = self._require_safe_motion(gcmd, "NOZZLE_WIPE")
        # PARK=0 ends the wipe over the chute instead of parking at the
        # return point, for back-to-back wipes (START_PRINT's cool-wipe).
        park = gcmd.get_int('PARK', 1, minval=0, maxval=1)
        travel_rate = self.purge_speed * 60.
        entry_script = "\n".join((
            "G90",
            "G1 Y%.3f F%.3f" % (self.purge_safe_y, travel_rate),
            "G1 X%.3f F%.3f" % (self.purge_entry_x, travel_rate),
            "G1 Y%.3f F%.3f" % (self.purge_y, travel_rate),
            "G1 X%.3f Y%.3f F%.3f"
            % (self.purge_gate_x, self.purge_y, travel_rate),
            "G1 X%.3f Y%.3f F%.3f"
            % (self.purge_x, self.purge_y, travel_rate),
            "M400",
        ))
        # Already at the chute (the last wipe ended there): wipe in place
        # rather than driving out to the safe line and back in.
        tol = self.purge_position_tolerance
        if (position is not None
                and abs(position[0] - self.purge_x) <= tol
                and abs(position[1] - self.purge_y) <= tol):
            entry_script = "G90\nM400"
        toolhead = self.printer.lookup_object('toolhead')
        prior_accel = toolhead.get_status(0.).get('max_accel')
        if prior_accel is None:
            raise gcmd.error("Unable to read current acceleration limit")
        saved = False
        accel_changed = False
        try:
            self.gcode.run_script_from_command(
                "SAVE_GCODE_STATE NAME=NOZZLE_WIPE")
            saved = True
            accel_changed = True
            self.gcode.run_script_from_command(
                "SET_VELOCITY_LIMIT ACCEL=%.3f" % self.clean_accel)
            self.gcode.run_script_from_command(entry_script)
            self.gcode.run_script_from_command(
                self._purge_wipe_script(bool(park)))
        except Exception as exc:
            raise gcmd.error("Nozzle wipe failed: %s" % exc)
        finally:
            if accel_changed:
                self.gcode.run_script_from_command(
                    "SET_VELOCITY_LIMIT ACCEL=%.3f" % prior_accel)
            if saved:
                self.gcode.run_script_from_command(
                    "RESTORE_GCODE_STATE NAME=NOZZLE_WIPE")
        if park:
            gcmd.respond_info(
                "Nozzle wipe complete; parked at X%.3f Y%.3f"
                % (self.purge_return_x, self.purge_safe_y))
        else:
            gcmd.respond_info("Nozzle wipe complete; left at the chute")

    def _require_position(self, gcmd, position, expected_x, expected_y,
                          description):
        tolerance = self.purge_position_tolerance
        if (abs(position[0] - expected_x) > tolerance
                or abs(position[1] - expected_y) > tolerance):
            raise gcmd.error(
                "%s requires the toolhead at X%.3f Y%.3f within %.3fmm "
                "(current X%.3f Y%.3f)"
                % (description, expected_x, expected_y, tolerance,
                   position[0], position[1]))

    def cmd_CFS_CUTTER_POSITION(self, gcmd):
        position = self._require_safe_motion(
            gcmd, "CFS_CUTTER_POSITION")
        self._require_position(
            gcmd, position, self.purge_return_x, self.purge_safe_y,
            "CFS cutter position")
        feedrate = self.cutter_speed * 60.
        script = "\n".join((
            "G90",
            "G1 Y%.3f F%.3f" % (self.cutter_y, feedrate),
            "G1 X%.3f F%.3f" % (self.cutter_x, feedrate),
            "M400",
        ))
        self.gcode.run_script_from_command(script)
        gcmd.respond_info(
            "CFS cutter staging position reached: X%.3f Y%.3f "
            "(movement only; cutter not actuated)"
            % (self.cutter_x, self.cutter_y))

    def cmd_CFS_CUTTER_RETURN(self, gcmd):
        position = self._require_safe_motion(
            gcmd, "CFS_CUTTER_RETURN")
        self._require_position(
            gcmd, position, self.cutter_x, self.cutter_y,
            "CFS cutter return")
        feedrate = self.cutter_speed * 60.
        script = "\n".join((
            "G90",
            "G1 Y%.3f F%.3f" % (self.purge_safe_y, feedrate),
            "G1 X%.3f F%.3f" % (self.purge_return_x, feedrate),
            "M400",
        ))
        self.gcode.run_script_from_command(script)
        gcmd.respond_info(
            "CFS cutter return reached: X%.3f Y%.3f"
            % (self.purge_return_x, self.purge_safe_y))

    def cmd_CFS_CUTTER_CALIBRATE(self, gcmd):
        # Stock K2 calibrates the cut by pushing the cutter lever slowly
        # from pre_cut_cal_pos_x until the knife sensor trips, and stores
        # that X (cut_pos_x, -6.10 on this printer under stock firmware).
        # Same here, reported only: set cutter_cut_x from the result.
        # METHOD=STALL finds the cutter's end stop with the X/Y motors
        # instead.
        if gcmd.get_int('RESET', 0, minval=0, maxval=1):
            # forget the saved calibration: back to cutter_cut_x
            self._require_idle(gcmd)
            try:
                os.remove(self.cutter_cal_path)
            except OSError:
                pass
            self._apply_cut_x(self.cutter_cut_x_config, 'config')
            gcmd.respond_info(
                "CFS cutter: saved calibration removed; cut position is"
                " cutter_cut_x from the config again, X%.2f"
                % self.cutter_cut_x)
            return
        method = gcmd.get('METHOD', 'SENSOR').upper()
        if method not in ('SENSOR', 'STALL'):
            raise gcmd.error("METHOD must be SENSOR or STALL")
        if method == 'STALL':
            return self._cutter_calibrate_stall(gcmd)
        self._require_idle(gcmd)
        self._require_safe_motion(gcmd, "CFS_CUTTER_CALIBRATE")
        if (self._nozzle_has_filament() is True
                and not gcmd.get_int('FORCE', 0, minval=0, maxval=1)):
            raise gcmd.error(
                "Filament is at the nozzle: the calibration push would cut "
                "it. Unload first (or FORCE=1) (Creality key854)")
        if self.cutter_switch_state is not True:
            raise gcmd.error("The cutter is not in its returned state")
        direction = self.cutter_dir
        if direction < 0.:
            start = gcmd.get_float('START', self.cutter_cal_start_x,
                                   maxval=0.)
            stop = gcmd.get_float('STOP', self.cutter_cal_min_x, minval=-11.,
                                  below=start)
        else:
            start = gcmd.get_float('START', self.cutter_cal_start_x,
                                   minval=self.cutter_x)
            stop = gcmd.get_float('STOP', self.cutter_cal_max_x,
                                  maxval=self.cutter_x_limit, above=start)
        step = gcmd.get_float('STEP', .05, minval=.01, maxval=.5)
        push_rate = gcmd.get_float('SPEED', 5., above=0., maxval=20.) * 60.
        travel_rate = self.cutter_speed * 60.
        reactor = self.printer.get_reactor()
        trip = None
        self.gcode.run_script_from_command(
            "SAVE_GCODE_STATE NAME=K2_CUT_CAL\n" + FIXED_RATE_GCODE)
        try:
            self.gcode.run_script_from_command(
                "G90\nG1 Y%.3f F%.3f\nG1 X%.3f F%.3f\nG1 X%.3f F%.3f\nM400"
                % (self.cutter_y, travel_rate, self.cutter_x, travel_rate,
                   start, push_rate))
            reactor.pause(reactor.monotonic() + .2)
            if self.cutter_switch_state is not True:
                raise gcmd.error(
                    "Knife sensor already tripped at X%.2f; use a START "
                    "nearer %s" % (start, "0" if direction < 0.
                                   else "X%.0f" % self.cutter_x))
            x = start
            while (stop - (x + direction * step)) * direction >= -1e-6:
                x += direction * step
                self.gcode.run_script_from_command(
                    "G1 X%.3f F%.3f\nM400" % (x, push_rate))
                reactor.pause(reactor.monotonic() + .08)
                if self.cutter_switch_state is False:
                    trip = x
                    break
        finally:
            self.gcode.run_script_from_command(
                "G1 X%.3f F%.3f\nG1 X%.3f F%.3f\nM400"
                % (self.cutter_release_x, push_rate,
                   self.cutter_x, travel_rate))
            self.gcode.run_script_from_command(
                "RESTORE_GCODE_STATE NAME=K2_CUT_CAL")
        reactor.pause(reactor.monotonic() + .2)
        returned = self.cutter_switch_state is True
        self.status['cutter_cal_x'] = trip
        if trip is None:
            raise gcmd.error(
                "Knife sensor never tripped between X%.2f and X%.2f. If"
                " your toolhead's knife sensor never changes (e.g. a"
                " Phaetus DXC2), use CFS_CUTTER_CALIBRATE METHOD=STALL"
                " CONFIRM=1, which finds the cutter with the motors"
                % (start, stop))
        in_range = self.cutter_cal_min_x <= trip <= self.cutter_cal_max_x
        gcmd.respond_info(
            "CFS cutter: knife sensor trips at X%.2f (valid range "
            "%.1f to %.1f: %s). Current cut position X%.2f is %.2fmm "
            "past it. Knife %s after release."
            % (trip,
               self.cutter_cal_max_x if direction < 0.
               else self.cutter_cal_min_x,
               self.cutter_cal_min_x if direction < 0.
               else self.cutter_cal_max_x,
               "OK" if in_range else "OUT OF RANGE", self.cutter_cut_x,
               (self.cutter_cut_x - trip) * direction,
               "returned" if returned else "DID NOT RETURN"))

    def _cutter_calibrate_stall(self, gcmd):
        # Stock's cutter calibration (and Jacob10383's CALIBRATE_CUT_POS):
        # ram the cutter from its staging point at the real cut speed, a
        # little deeper each time, and read the X/Y motors' protection latch
        # after each ram. The first two rams in a row that hit the end
        # stop give the cut position, less cutter_stall_offset. A hit can
        # cost the closed-loop motor its position, so X is homed again
        # after each one. Reported only, like the sensor method.
        self._require_idle(gcmd)
        self._require_safe_motion(gcmd, "CFS_CUTTER_CALIBRATE")
        if gcmd.get_int('CONFIRM', 0, minval=0, maxval=1) != 1:
            raise gcmd.error(
                "CFS_CUTTER_CALIBRATE METHOD=STALL rams the cutter up to"
                " 60 times: stay with the printer and run it with CONFIRM=1")
        if self._nozzle_has_filament() is True:
            raise gcmd.error(
                "Filament is at the nozzle: the rams would cut it. Unload"
                " first")
        bus = self.printer.lookup_object('k2_motor_bus', None)
        if bus is None:
            raise gcmd.error("No k2_motor_bus: the X/Y motors cannot be read")
        direction = self.cutter_dir
        if direction < 0.:
            start = gcmd.get_float('START', self.cutter_cal_start_x,
                                   maxval=0.)
            stop = gcmd.get_float('STOP', -11., minval=-11., below=start)
        else:
            start = gcmd.get_float('START', self.cutter_cal_start_x,
                                   minval=self.cutter_x)
            stop = gcmd.get_float('STOP', self.cutter_x_limit,
                                  maxval=self.cutter_x_limit, above=start)
        step = gcmd.get_float('STEP', .1, minval=.05, maxval=.5)
        toolhead = self.printer.lookup_object('toolhead')
        prior_accel = toolhead.get_status(0.).get('max_accel')
        travel = self.cutter_speed * 60.
        stage = ("G90\nG1 Y%.3f F%.3f\nG1 X%.3f F%.3f\nM400"
                 % (self.cutter_y, travel, self.cutter_x, travel))

        # CoreXY: a ram along X drives both belt motors, and on a real K2
        # the stall latched on the Y motor (0x82) while X read clean
        # (11-02), so a hit is either motor stalling
        motors = ('x', 'y')

        def hit():
            for name in motors:
                detail = bus.query_protection(name)
                if detail is None:
                    raise gcmd.error("The %s motor did not answer its status"
                                     " query; calibration stopped"
                                     % name.upper())
                if detail.get('stalled') or detail.get('has_error'):
                    return True
            return False

        def clear():
            for name in motors:
                bus.clear_faults(name)

        stall_mode = gcmd.get_int('MODE', self.cutter_cal_stall_mode,
                                  minval=0, maxval=3)

        def arm():
            # homing X puts the motors back in print protection (mode 2)
            if stall_mode:
                bus.set_stall_mode(stall_mode)

        clear()
        self.gcode.run_script_from_command(
            "SAVE_GCODE_STATE NAME=K2_CUT_STALL\n" + FIXED_RATE_GCODE)
        hits = []
        previous = False
        x = start
        try:
            self.gcode.run_script_from_command(stage)
            if hit():
                raise gcmd.error(
                    "The X or Y motor reports a stall before any ram; clear"
                    " the cutter area and home X")
            arm()
            while (stop - x) * direction >= -1e-6:
                gcmd.respond_info("Cutter calibration: ram to X%.2f" % x)
                self.gcode.run_script_from_command(
                    "SET_VELOCITY_LIMIT ACCEL=%.3f\n"
                    "G1 X%.3f Y%.3f F%.3f\nM400\n"
                    "G1 X%.3f F%.3f\nM400\n"
                    "SET_VELOCITY_LIMIT ACCEL=%.3f"
                    % (self.cutter_ram_accel, x, self.cutter_y,
                       self.cutter_ram_speed * 60., self.cutter_x, travel,
                       prior_accel))
                now_hit = hit()
                if now_hit:
                    hits.append(x)
                    # back to a known X before the next ram; stall homing
                    # leaves its own stall flag, so clear after it
                    self.gcode.run_script_from_command("G28 X\n" + stage)
                    clear()
                    if previous:
                        break
                    arm()
                previous = now_hit
                x = round(x + direction * step, 4)
        finally:
            if stall_mode:
                try:
                    bus.set_stall_mode(2)
                    clear()
                except Exception:
                    logging.exception("k2_cfs: stall mode back to 2 failed")
            self.gcode.run_script_from_command(
                "SET_VELOCITY_LIMIT ACCEL=%.3f\n"
                "RESTORE_GCODE_STATE NAME=K2_CUT_STALL" % prior_accel)
        if len(hits) < 2 or hits[-1] != round(
                hits[-2] + direction * step, 4):
            self.status['cutter_cal_x'] = None
            raise gcmd.error(
                "No two rams in a row hit the cutter end stop between X%.2f"
                " and X%.2f (hits: %s). The cut position is unchanged."
                % (start, stop, ", ".join("%.2f" % h for h in hits)
                   or "none"))
        result = round(hits[-1] - direction * self.cutter_stall_offset, 2)
        self.status['cutter_cal_x'] = result
        found = ("CFS cutter (motor stall): end stop hit at X%.2f and X%.2f;"
                 " cut position X%.2f (%.1f mm short of it)."
                 % (hits[-2], hits[-1], result, self.cutter_stall_offset))
        if gcmd.get_int('SAVE', 0, minval=0, maxval=1):
            if not self._cut_x_valid(result):
                raise gcmd.error(
                    found + " That is outside what this printer allows for"
                    " a cut position, so it was NOT saved; the cut position"
                    " stays X%.2f (Creality key855)." % self.cutter_cut_x)
            was = self.cutter_cut_x
            self._save_cutter_cal(result, 'stall', {
                'hits': hits[-2:], 'offset': self.cutter_stall_offset})
            self._apply_cut_x(result, 'calibration')
            gcmd.respond_info(
                found + " Saved and in use now (was X%.2f). It is kept"
                " across restarts and updates; CFS_CUTTER_CALIBRATE RESET=1"
                " goes back to the config value." % was)
            return
        gcmd.respond_info(
            found + " Current cut position X%.2f. To use it, run this again"
            " with SAVE=1, or put in printer-overrides.cfg:\n"
            "[k2_cfs]\ncutter_cut_x: %.2f" % (self.cutter_cut_x, result))

    # --- saved cutter calibration ----------------------------------------
    def _cut_x_valid(self, x):
        if self.cutter_dir < 0.:
            return -10. <= x <= -5.
        return self.cutter_x < x <= self.cutter_x_limit

    def _apply_cut_x(self, x, source):
        self.cutter_cut_x = x
        # the release point never lies beyond the cut
        if self.cutter_dir < 0.:
            self.cutter_release_x = max(self.cutter_release_x, x)
        else:
            self.cutter_release_x = min(self.cutter_release_x, x)
        self.status['cutter_cut_x'] = x
        self.status['cutter_cut_source'] = source

    def _load_cutter_cal(self):
        self.status['cutter_cut_x'] = self.cutter_cut_x
        self.status['cutter_cut_source'] = 'config'
        if not self.cutter_cal_path:
            return
        try:
            with open(self.cutter_cal_path, encoding='utf-8') as f:
                x = float(json.load(f)['cutter_cut_x'])
        except FileNotFoundError:
            return
        except Exception:
            logging.exception("k2_cfs: unreadable cutter calibration %s",
                              self.cutter_cal_path)
            return
        if not self._cut_x_valid(x):
            logging.info("k2_cfs: saved cut position X%.2f is not possible"
                         " on this printer; using the config's X%.2f",
                         x, self.cutter_cut_x)
            return
        logging.info("k2_cfs: cut position X%.2f from the saved calibration"
                     " (config says X%.2f)", x, self.cutter_cut_x)
        self._apply_cut_x(x, 'calibration')

    def _save_cutter_cal(self, x, method, detail):
        data = {'cutter_cut_x': x, 'method': method, 'detail': detail,
                'saved': time.strftime('%Y-%m-%d %H:%M:%S')}
        tmp = self.cutter_cal_path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=1)
        os.replace(tmp, self.cutter_cal_path)

    def _cutter_ram_script(self):
        return ("SET_VELOCITY_LIMIT ACCEL=%.3f\n"
                "G90\n"
                "G1 X%.3f Y%.3f F%.3f\n"
                "G1 X%.3f Y%.3f F%.3f\n"
                "M400"
                % (self.cutter_ram_accel,
                   self.cutter_cut_x, self.cutter_y,
                   self.cutter_ram_speed * 60.,
                   self.cutter_release_x, self.cutter_y,
                   self.cutter_release_speed * 60.))

    def cmd_CFS_CUTTER_TEST(self, gcmd):
        # Dry cuts at the real cut position and speed with nothing in the
        # toolhead: does the knife sensor see the blade go in, and how long
        # does it take to spring back? A blade that is slow or stays in
        # with no filament to pinch it is a mechanical problem (dirt, a
        # weak spring), not something a retract will fix.
        self._require_idle(gcmd)
        self._require_safe_motion(gcmd, "CFS_CUTTER_TEST")
        if (self._nozzle_has_filament() is True
                and not gcmd.get_int('FORCE', 0, minval=0, maxval=1)):
            raise gcmd.error(
                "Filament is at the nozzle: the test would cut it. Unload"
                " first (or FORCE=1) (Creality key854)")
        if self.cutter_switch_state is not True:
            raise gcmd.error("The cutter is not in its returned state")
        count = gcmd.get_int('COUNT', 3, minval=1, maxval=20)
        wait = gcmd.get_float('WAIT', max(self.cutter_return_timeout, 3.),
                              minval=.5, maxval=15.)
        reactor = self.printer.get_reactor()
        toolhead = self.printer.lookup_object('toolhead')
        prior_accel = toolhead.get_status(0.).get('max_accel')
        if prior_accel is None:
            raise gcmd.error("Unable to read current acceleration limit")
        travel = self.cutter_speed * 60.
        stage = ("G90\nG1 Y%.3f F%.3f\nG1 X%.3f F%.3f\nM400"
                 % (self.cutter_y, travel, self.cutter_x, travel))
        results = []
        self.gcode.run_script_from_command(
            "SAVE_GCODE_STATE NAME=K2_CUT_TEST\n" + FIXED_RATE_GCODE)
        try:
            for index in range(count):
                self.gcode.run_script_from_command(stage)
                self.cutter_events = []
                self.gcode.run_script_from_command(self._cutter_ram_script())
                started = reactor.monotonic()
                reactor.pause(started + .2)
                pressed = any(not st for t, st in self.cutter_events)
                self.cutter_events = None
                back = self._wait_knife_return(wait)
                took = reactor.monotonic() - started
                results.append((pressed, back, took))
                gcmd.respond_info(
                    "Cutter test %d/%d at X%.2f: blade %s, %s"
                    % (index + 1, count, self.cutter_cut_x,
                       "went in" if pressed else "NOT seen going in",
                       ("back out within %.1f s" % took) if back
                       else "STILL IN after %.1f s" % took))
                if not back:
                    break
        finally:
            self.cutter_events = None
            self.gcode.run_script_from_command(
                "SET_VELOCITY_LIMIT ACCEL=%.3f\n"
                "RESTORE_GCODE_STATE NAME=K2_CUT_TEST" % prior_accel)
        slowest = max(r[2] for r in results)
        ok = all(r[0] and r[1] for r in results) and len(results) == count
        self.status['cutter_test'] = {
            'cuts': len(results), 'pressed': sum(r[0] for r in results),
            'returned': sum(r[1] for r in results),
            'slowest_return': round(slowest, 2), 'ok': ok}
        if not results[-1][1]:
            raise gcmd.error(
                "Cutter test: the blade stayed in with no filament in the"
                " toolhead. Free the cutter lever by hand and check it for"
                " debris before cutting again.")
        if not all(r[0] for r in results):
            gcmd.respond_info(
                "Cutter test: the knife sensor did not see every cut. The"
                " cut position X%.2f may be too shallow, or this toolhead's"
                " sensor never changes." % self.cutter_cut_x)
        else:
            gcmd.respond_info(
                "Cutter test passed: %d of %d cuts seen, blade back within"
                " %.1f s every time." % (len(results), count, slowest))

    def cmd_CFS_CUTTER_SENSOR(self, gcmd):
        state = ("unknown" if self.cutter_switch_state is None else
                 str(int(self.cutter_switch_state)))
        gcmd.respond_info(
            "CFS cutter sensor %s logical=%s"
            % (self.cutter_switch_pin, state))

    def _set_preloading(self, enable):
        # Stock keeps pre-loading on between prints (ff 0d 0f 01) and turns
        # it off before the first load of a print (ff 0d 0f 00).
        self._run_actuation(
            'SET_PRE_LOADING %s' % ('ON' if enable else 'OFF'),
            [0xff, 0x0d, 0x0f, 0x01 if enable else 0x00])

    def _hub_mask(self):
        # Slot whose filament is in the shared connections (hub). Stock reads
        # this (ff 08 01) before every load and expects it empty.
        frame, resp = self._run_actuation(
            'GET_CONNECTIONS_SENSOR', [0xff, 0x08, 0x01])
        p = self._payload(resp)
        return p[2] if len(p) > 2 else 0

    def _clear_hub(self, gcmd):
        # An aborted load leaves filament in the hub, and the next load of
        # any slot then fails (EXTRUDE_ERR8). The retrude finish stage alone
        # rewinds it out of the hub (verified live 10-25).
        present = self._hub_mask()
        if not present:
            return
        gcmd.respond_info(
            "CFS hub holds filament (mask 0x%02x); rewinding it" % present)
        self._run_actuation(
            'SET_BOX_MODE IDLE', [0xff, 0x04, 0x00, self.MODE_IDLE])
        self._finish_unload(present)
        still = self._hub_mask()
        if still:
            raise gcmd.error(
                "CFS hub still holds filament after rewinding (mask 0x%02x)"
                % still)

    def cmd_CFS_PRELOAD(self, gcmd):
        if not self.fitted:
            return
        # Mode change only, no motion: END_PRINT calls it while the print
        # state is still printing.
        self._require_actuation(gcmd)
        enable = gcmd.get_int('ENABLE', 1, minval=0, maxval=1)
        try:
            self._set_preloading(enable)
            self._run_actuation(
                'TIGHTEN_UP %s' % ('ENABLE' if enable else 'DISABLE'),
                [0xff, 0x0f,
                 self.TENSION_ENABLE if enable else self.TENSION_DISABLE])
        except Exception as exc:
            raise gcmd.error("CFS pre-loading change failed: %s" % exc)
        gcmd.respond_info("CFS pre-loading %s" % ("on" if enable else "off"))

    def cmd_CFS_RFID_READ(self, gcmd):
        self._require_cfs(gcmd)
        # Read-only: the box's cached RFID records (ff 02 <mask>) and
        # remaining % (ff 03 <mask>), after Jacob10383's query_rfid_records
        # and query_rfid_remaining. No forced read (ff 0d <mask> 02), which
        # spins the slot to find the tag.
        if self.print_start_transaction:
            raise gcmd.error("A CFS transaction is active")
        slot = gcmd.get('SLOT', '').upper()
        if slot and slot not in self.SLOT_MASKS:
            raise gcmd.error("SLOT must be one of A, B, C, D")
        mask = self.SLOT_MASKS[slot] if slot else 0x0f
        frame, resp = self.bus.xfer(
            self.addr, [0xff, 0x02, mask], read_len=260, timeout=.5)
        p = self._payload(resp)
        if p is None or len(p) < 2 or p[1] != 0x02:
            raise gcmd.error("CFS RFID read: no/short response %s"
                             % (resp.hex(' ') if resp else '(none)'))
        result = decode_rfid_records(p)
        if 'error' in result:
            raise gcmd.error("CFS RFID read failed: %s" % result['error'])
        remain = self._dec_remain(self._payload(self.bus.xfer(
            self.addr, [0xff, 0x03, mask], timeout=.5)[1]) or b'').get(
                'remain', [])
        lines = []
        for index, name in enumerate('ABCD'):
            if not mask & (1 << index):
                continue
            entry = result['records'].get(name)
            left = ("%d%%" % remain[index] if index < len(remain)
                    and remain[index] <= 100 else "?")
            if entry is None:
                lines.append("%s: no record" % name)
            elif entry['fields']:
                f = entry['fields']
                lines.append(
                    "%s: material %s colour %s supplier %s batch %s "
                    "length %s date %s-%s-%s serial %s reserve %s, "
                    "remaining %s"
                    % (name, f['mat_id'], f['color'], f['supplier'],
                       f['batch'], f['len'], f['year'], f['month'],
                       f['day'], f['number'], f['reserve'], left))
            else:
                lines.append("%s: %s, remaining %s"
                             % (name, entry['record'] or 'empty', left))
        self.status['rfid'] = dict(
            (name, entry['fields'] or entry['record'])
            for name, entry in result['records'].items())
        gcmd.respond_info("CFS RFID\n" + "\n".join(lines))

    def _finish_unload(self, mask, report_error=True):
        try:
            return self._run_actuation(
                'RETRUDE FINISH',
                [0xff, 0x11, mask, 0x01],
                timeout=self.unload_bus_timeout)
        except Exception:
            if report_error:
                raise
            return None

    def cmd_CFS_UNLOAD(self, gcmd):
        raise gcmd.error(
            "Standalone CFS_UNLOAD is disabled: Creality requires CUT "
            "before RETRUDE. Use CFS_CUT_UNLOAD.")

    def _cmd_CFS_UNLOAD_AFTER_CUT(self, gcmd):
        self._require_actuation(gcmd)
        self._require_idle(gcmd)
        if gcmd.get_int('CONFIRM', 0, minval=0, maxval=1) != 1:
            raise gcmd.error("CFS_UNLOAD requires CONFIRM=1")
        slot = gcmd.get('SLOT').upper()
        if slot not in self.SLOT_MASKS:
            raise gcmd.error("SLOT must be one of A, B, C, D")
        mask = self.SLOT_MASKS[slot]

        filament = self._run_query('FILAMENT_SENSOR')
        slots_loaded = filament.get('slots_loaded')
        slot_index = ord(slot) - ord('A')
        if not slots_loaded or not slots_loaded[slot_index]:
            raise gcmd.error("CFS slot %s does not report filament" % slot)
        path_mask = self._path_mask(self._measuring())
        if path_mask != mask:
            raise gcmd.error(
                "CFS_UNLOAD slot %s requires active mask 0x%02x "
                "(reported 0x%02x)"
                % (slot, mask, path_mask))
        if self._nozzle_has_filament() is not True:
            raise gcmd.error(
                "CFS unload requires filament at the nozzle sensor")
        self._require_hot_extruder(gcmd)

        saved = False
        finish_sent = False
        try:
            # The current K2 wrapper idles every slot, then issues four
            # RETRUDE stage-0 frames around 3x fast + 1x slow 10mm pulls.
            self._run_actuation(
                'SET_BOX_MODE IDLE',
                [0xff, 0x04, 0x00, self.MODE_IDLE])
            self.gcode.run_script_from_command(
                "SAVE_GCODE_STATE NAME=K2_CFS_UNLOAD\n" + FIXED_RATE_GCODE)
            saved = True
            if self.unload_rewind_pause_ms:
                self.gcode.run_script_from_command(
                    "G4 P%d" % self.unload_rewind_pause_ms)
            for _ in range(self.unload_fast_pulls):
                self._run_actuation(
                    'RETRUDE START',
                    [0xff, 0x11, mask, 0x00],
                    timeout=self.unload_bus_timeout)
                self.gcode.run_script_from_command(
                    "M83\n"
                    "G1 E0.010 F60\n"
                    "G1 E-%.3f F%.3f\n"
                    "M400"
                    % (self.unload_pull_length,
                       self.unload_pull_speed * 60.))
            if self.unload_final_length:
                self._run_actuation(
                    'RETRUDE START',
                    [0xff, 0x11, mask, 0x00],
                    timeout=self.unload_bus_timeout)
                self.gcode.run_script_from_command(
                    "M83\n"
                    "G1 E-%.3f F%.3f\n"
                    "M400"
                    % (self.unload_final_length,
                       self.unload_final_speed * 60.))
            try:
                self._finish_unload(mask)
            except CFSStatusError as exc:
                if (exc.status != STATUS_UNLOAD_MOTOR_BLOCKED
                        or not self.stall_retry_motion
                        or not self._flex_filament_path(
                            gcmd, "CFS hub motor stalled during the rewind"
                            " (UNLOAD_MOTOR_BLOCKED); moving the toolhead to"
                            " free the tube, then retrying")):
                    raise
                self._finish_unload(mask)
            finish_sent = True
        except Exception as exc:
            if not finish_sent:
                self._finish_unload(mask, report_error=False)
            raise gcmd.error("CFS unload failed: %s" % exc)
        finally:
            if saved:
                self.gcode.run_script_from_command(
                    "RESTORE_GCODE_STATE NAME=K2_CFS_UNLOAD")

        # Firmware can acknowledge RETRUDE FINISH before the nozzle-side
        # switch callback reaches Klippy. Give the physical filament time to
        # clear instead of reporting a false failure immediately.
        if not self._wait_nozzle_filament(
                False, self.unload_sensor_timeout) \
                and not self._shake_sensor_pin(gcmd) \
                and not self._clear_nozzle_stub(gcmd):
            raise gcmd.error(
                "CFS unload finished but the nozzle sensor still "
                "detects filament after %.1fs (Creality key863)"
                % self.unload_sensor_timeout)
        self.status.update({
            'feed_enabled': False,
            'active_mask': 0,
            'active_slots': [],
            'active_slot': None,
            'box_mode_code': self.BOX_MODE_IDLE,
            'box_mode': 'idle',
            'last_unloaded_slot': slot,
            'feed_slot': None,
        })
        gcmd.respond_info(
            "CFS slot %s unload complete; nozzle sensor is clear" % slot)

    def _at_chute(self):
        position = self.printer.lookup_object('toolhead').get_position()
        tolerance = self.purge_position_tolerance
        return (abs(position[0] - self.purge_x) <= tolerance
                and abs(position[1] - self.purge_y) <= tolerance)

    def _shake_sensor_pin(self, gcmd):
        # The filament is out but the sensor still reads it: on one
        # DXC2 the pin's spring is weak and the pin can stay in. Jolt it
        # with quick swings along the chute (the wipe's own path, purge_x
        # towards clean_right_x) and look again. Nothing is extruded.
        if not self.unload_shake_moves or not self._at_chute():
            return False
        far = min(self.purge_x + self.unload_shake_distance,
                  self.clean_right_x)
        if far <= self.purge_x:
            return False
        feedrate = self.clean_speed * 60.
        toolhead = self.printer.lookup_object('toolhead')
        prior_accel = toolhead.get_status(0.).get('max_accel')
        lines = ["SET_VELOCITY_LIMIT ACCEL=%.3f" % self.clean_accel, "G90"]
        for unused in range(self.unload_shake_moves):
            lines.append("G1 X%.3f Y%.3f F%.3f"
                         % (far, self.purge_y, feedrate))
            lines.append("G1 X%.3f Y%.3f F%.3f"
                         % (self.purge_x, self.purge_y, feedrate))
        lines.append("M400")
        try:
            self.gcode.run_script_from_command("\n".join(lines))
        finally:
            if prior_accel is not None:
                self.gcode.run_script_from_command(
                    "SET_VELOCITY_LIMIT ACCEL=%.3f" % prior_accel)
        if self._wait_nozzle_filament(False, 1.):
            gcmd.respond_info(
                "CFS unload: the nozzle sensor stayed on with the filament"
                " out; shaking the toolhead freed it")
            return True
        return False

    def _clear_nozzle_stub(self, gcmd):
        # Brittle filament can snap during the unload pulls and leave a
        # short loose piece under the nozzle sensor while the CFS rewinds
        # the rest (twice on white Hyper PLA, 10-25). The unload runs over
        # the chute with a hot nozzle, so push the piece through the melt
        # zone a little at a time until the sensor clears.
        if not self.unload_clear_tries or not self._at_chute():
            return False
        heater = self.printer.lookup_object('extruder').get_heater()
        if not heater.can_extrude:
            return False
        pushed = 0.
        for unused in range(self.unload_clear_tries):
            self.gcode.run_script_from_command(
                "M83\nG1 E%.3f F%.3f\nM400"
                % (self.unload_clear_length,
                   self.unload_clear_speed * 60.))
            pushed += self.unload_clear_length
            if self._wait_nozzle_filament(False, 1.):
                self.gcode.run_script_from_command(
                    "G1 E-%.3f F%.3f\nM400"
                    % (self.purge_retract_length,
                       self.purge_retract_speed * 60.))
                gcmd.respond_info(
                    "CFS unload: pushed a loose piece of filament out over"
                    " the chute (%.0fmm); nozzle sensor now clear" % pushed)
                return True
        return False

    def _gcode_z(self, raw_z):
        # Raw toolhead Z to the G-code Z that reaches it under the current
        # G-code offset, plus a hair so float rounding stays above a gate
        # (offset read off the live position pair, so a G92 counts too)
        status = self.printer.lookup_object('gcode_move').get_status(0.)
        origin_z = status['position'][2] - status['gcode_position'][2]
        return raw_z - origin_z + 0.001

    def _raise_to_gate(self):
        # purge_min_z is checked on the raw toolhead Z, which carries the bed
        # mesh offset at this XY. A G-code Z can't allow for that in advance
        # and the offset differs between the cut and the purge positions, so
        # measure here: -0.0046 mm at the chute paused two colour changes at
        # 4.496 of 4.500 (11-07).
        short = (self.purge_min_z
                 - self.printer.lookup_object('toolhead').get_position()[2])
        if short <= 0.:
            return
        status = self.printer.lookup_object('gcode_move').get_status(0.)
        self.gcode.run_script_from_command(
            "G90\nG1 Z%.3f F600\nM400"
            % (status['gcode_position'][2] + short + 0.001))

    def _flex_filament_path(self, gcmd, message):
        # Jacob10383's filament_retry_motion: sweep the toolhead across the
        # bed so the PTFE tube to the head changes shape, which frees
        # filament dragging in a tight bend. Runs from the purge chute (the
        # load and the rewind both run there) at the current Z, which the
        # callers have already checked (purge_min_z, or the bed parked low
        # at print start), and ends back at the chute. The moves stay inside
        # the bed and in front of the purge safe line.
        toolhead = self.printer.lookup_object('toolhead')
        position = toolhead.get_position()
        tolerance = self.purge_position_tolerance
        if (abs(position[0] - self.purge_x) > tolerance
                or abs(position[1] - self.purge_y) > tolerance):
            return False
        prior_accel = toolhead.get_status(0.).get('max_accel')
        if prior_accel is None:
            return False
        gcmd.respond_info(message)
        rate = self.purge_speed * 60.
        # Mid-print the head sits only just above the part, so lift clear of
        # it before crossing the bed and come back down at the chute
        z_max = toolhead.get_status(0.).get('axis_maximum', [0., 0., 0.])[2]
        z_lift = self._gcode_z(
            min(position[2] + self.stall_retry_z_lift, z_max))
        lines = ["G90", "G1 Z%.3f F600" % z_lift,
                 "G1 Y%.3f F%.3f" % (self.purge_safe_y, rate)]
        for move in self.stall_retry_moves:
            lines.append("G1 %s F%.3f" % (" ".join(
                "%s%.3f" % (axis, move[axis]) for axis in sorted(move)), rate))
        lines.extend([
            "G1 Y%.3f F%.3f" % (self.purge_safe_y, rate),
            "G1 X%.3f F%.3f" % (self.purge_entry_x, rate),
            "G1 Y%.3f F%.3f" % (self.purge_y, rate),
            "G1 X%.3f Y%.3f F%.3f" % (self.purge_gate_x, self.purge_y, rate),
            "G1 X%.3f Y%.3f F%.3f" % (self.purge_x, self.purge_y, rate),
            "G1 Z%.3f F600" % self._gcode_z(position[2]),
            "M400",
        ])
        self.gcode.run_script_from_command(
            "SET_VELOCITY_LIMIT ACCEL=%.3f" % self.clean_accel)
        try:
            self.gcode.run_script_from_command("\n".join(lines))
        finally:
            self.gcode.run_script_from_command(
                "SET_VELOCITY_LIMIT ACCEL=%.3f" % prior_accel)
        self.status['stall_retry_motions'] = \
            self.status.get('stall_retry_motions', 0) + 1
        return True

    def _wait_knife_return(self, timeout):
        reactor = self.printer.get_reactor()
        deadline = reactor.monotonic() + timeout
        while (self.cutter_switch_state is not True
               and reactor.monotonic() < deadline):
            reactor.pause(reactor.monotonic() + .05)
        return self.cutter_switch_state is True

    def _free_knife(self, gcmd):
        # The blade is in and the head has backed off: move the filament
        # under it. Down first (what freed it by hand on the Hi), then back
        # up past where it was (stock and Jacob10383 retract). True when the
        # knife sensor reports returned.
        if not self.cutter_free_push:
            return False
        heater = self.printer.lookup_object('extruder').get_heater()
        if not heater.can_extrude:
            return False
        push = self.cutter_free_push
        for name, length in (("pushing the stub down", push),
                             ("pulling it back", -(push + 2.))):
            logging.info("k2_cfs: knife still in; %s %.1f mm",
                         name, abs(length))
            gcmd.respond_info(
                "CFS cutter: the blade has not sprung back; %s %.1f mm"
                % (name, abs(length)))
            self.status['cut_free_jogs'] = \
                self.status.get('cut_free_jogs', 0) + 1
            self.gcode.run_script_from_command(
                "M83\nG1 E%.3f F120\nM400" % length)
            if self._wait_knife_return(max(self.cutter_return_timeout, 1.)):
                return True
        return False

    def _cut_sequence(self, gcmd, slot, state, tip=True):
        """The cut itself, from the toolhead at the staging point (X
        purge_return_x, Y purge_safe_y): pre-cut retract, to the cutter,
        ram and release (re-cut and free the blade if it stays in), then
        the after-cut retract and tip shaping (tip=False skips the
        shaping, which only matters for a rewind through the CFS tubes).
        Raises RuntimeError when
        the blade does not come back. state['accel_changed'] is set once
        the ram acceleration is in force (the caller restores it). Shared
        by CFS_CUT_UNLOAD and SPOOL_CUT_UNLOAD (no CFS)."""
        # Exact current-wrapper release sequence: tiny engagement, 2mm
        # retract, cutter stage/ram/release, another 2mm retract, then
        # a 7mm forward/back tip-shaping cycle.
        if self.cutter_retract_length:
            self.gcode.run_script_from_command(
                "M83\n"
                "G1 E0.010 F60\n"
                "G1 E-%.3f F%.3f\n"
                "M400"
                % (self.cutter_retract_length,
                   self.cutter_retract_speed * 60.))
        travel_rate = self.cutter_speed * 60.
        self.gcode.run_script_from_command(
            "G90\n"
            "G1 Y%.3f F%.3f\n"
            "G1 X%.3f F%.3f\n"
            "M400"
            % (self.cutter_y, travel_rate,
               self.cutter_x, travel_rate))
        if self.cutter_switch_state is not True:
            raise RuntimeError(
                "cutter did not report returned at staging point")
        state['accel_changed'] = True
        self.cutter_events = []
        reactor = self.printer.get_reactor()
        ram_script = self._cutter_ram_script()
        returned = False
        for attempt in range(self.cutter_cut_attempts):
            if attempt:
                self.status['cut_recuts'] = \
                    self.status.get('cut_recuts', 0) + 1
                gcmd.respond_info(
                    "CFS cutter: the blade has not sprung back; cutting"
                    " again (%d of %d)"
                    % (attempt + 1, self.cutter_cut_attempts))
                self.gcode.run_script_from_command(
                    "G90\nG1 X%.3f Y%.3f F%.3f\nM400"
                    % (self.cutter_x, self.cutter_y, travel_rate))
            self.gcode.run_script_from_command(ram_script)
            reactor.pause(reactor.monotonic() + .2)
            if not attempt:
                pressed = any(not st for t, st in self.cutter_events)
                self.cutter_events = None
                self.status['last_cut_sensor_pressed'] = pressed
                key = ('cut_sensor_hits' if pressed
                       else 'cut_sensor_misses')
                self.status[key] = self.status.get(key, 0) + 1
                if not pressed and self.status.get('cut_sensor_hits'):
                    # Only once the sensor has tripped on a cut since
                    # the restart: on a toolhead whose sensor never
                    # changes (DXC2) every cut would count as a miss
                    self._count(slot, 'cut_misses')
                if not pressed:
                    # With the DXC2 the sensor has never changed during
                    # a cut (10-25), so this is a log line, not a
                    # warning
                    logging.info(
                        "k2_cfs: knife sensor did not change during "
                        "the cut at X%.2f", self.cutter_cut_x)
            if (self._wait_knife_return(self.cutter_return_timeout)
                    or self._free_knife(gcmd)):
                returned = True
                break
        self.cutter_events = None
        if not returned:
            raise RuntimeError(
                "cutter did not return after ram/release"
                + ("" if self.cutter_cut_attempts == 1
                   and not self.cutter_free_push
                   else " (%d cuts, extruder jogs: the blade is still"
                        " in)" % self.cutter_cut_attempts)
                + " (Creality key841)")
        after_cut = ["M83"]
        if self.cutter_retract_length:
            after_cut.append("G1 E-%.3f F%.3f" % (
                self.cutter_retract_length,
                self.cutter_retract_speed * 60.))
        if tip and self.cutter_tip_length:
            after_cut.extend([
                "G1 E%.3f F%.3f" % (self.cutter_tip_length,
                                    self.cutter_tip_push_speed * 60.),
                "G1 E-%.3f F%.3f" % (self.cutter_tip_length,
                                     self.cutter_tip_pull_speed * 60.)])
        if len(after_cut) > 1:
            after_cut.append("M400")
            self.gcode.run_script_from_command("\n".join(after_cut))

    def cmd_SPOOL_CUT_UNLOAD(self, gcmd):
        # No CFS (the rear spool holder): stock QUIT_MATERIAL for the
        # filament rack is heat, BOX_MOVE_TO_CUT, then G0 E-10 F360 and the
        # user pulls the spool end out. Same cut as CFS_CUT_UNLOAD (staging,
        # ram, blade-return checks, re-cut, freeing the blade), then the
        # head goes back to the chute and backs the filament out of the
        # gears. Before 14 Dec 2026 UNLOAD_FILAMENT only tip-formed and
        # pulled: the cutter never ran without a CFS.
        if self.fitted:
            raise gcmd.error(
                "This printer has a CFS: use CFS_UNLOAD_ACTIVE")
        self._require_idle(gcmd)
        retract = gcmd.get_float('RETRACT', 10., minval=0., maxval=60.)
        retract_speed = gcmd.get_float('RETRACT_SPEED', 6., above=0.,
                                       maxval=20.)
        position = self._require_safe_motion(gcmd, "SPOOL_CUT_UNLOAD")
        self._require_position(
            gcmd, position, self.purge_return_x, self.purge_safe_y,
            "spool cut/unload")
        if self._nozzle_has_filament() is False:
            raise gcmd.error(
                "No filament at the toolhead switch: nothing to cut")
        self._require_hot_extruder(gcmd)
        if self.cutter_switch_state is not True:
            raise gcmd.error(
                "Cutter is not in its returned state before cutting")
        toolhead = self.printer.lookup_object('toolhead')
        prior_accel = toolhead.get_status(0.).get('max_accel')
        if prior_accel is None:
            raise gcmd.error("Unable to read current acceleration limit")
        saved = False
        cut_completed = False
        runout_disabled = False
        cut_state = {'accel_changed': False}
        travel_rate = self.cutter_speed * 60.
        try:
            self.gcode.run_script_from_command(
                "SAVE_GCODE_STATE NAME=K2_SPOOL_CUT_UNLOAD\n"
                + FIXED_RATE_GCODE)
            saved = True
            # Backing the filament out passes the runout switch
            self._set_runout_sensor_enabled(False)
            runout_disabled = self.manage_runout_sensor
            self._cut_sequence(gcmd, 'E', cut_state, tip=False)
            cut_completed = True
            self.gcode.run_script_from_command(
                "SET_VELOCITY_LIMIT ACCEL=%.3f\n"
                "G90\n"
                "G1 Y%.3f F%.3f\n"
                "G1 X%.3f F%.3f\n"
                "G1 Y%.3f F%.3f\n"
                "G1 X%.3f Y%.3f F%.3f\n"
                "G1 X%.3f Y%.3f F%.3f\n"
                "M400"
                % (prior_accel,
                   self.purge_safe_y, travel_rate,
                   self.purge_entry_x, travel_rate,
                   self.purge_y, travel_rate,
                   self.purge_gate_x, self.purge_y, travel_rate,
                   self.purge_x, self.purge_y, travel_rate))
            if retract:
                self.gcode.run_script_from_command(
                    "M83\nG1 E-%.3f F%.3f\nM400"
                    % (retract, retract_speed * 60.))
        except Exception as exc:
            if cut_completed:
                try:
                    self.gcode.run_script_from_command(
                        "NOZZLE_WIPE CONFIRM=1 PARK=0")
                except Exception:
                    logging.exception("k2_cfs: wipe after a failed unload")
            raise gcmd.error("Spool cut/unload failed: %s" % exc)
        finally:
            try:
                if cut_state['accel_changed']:
                    self.gcode.run_script_from_command(
                        "SET_VELOCITY_LIMIT ACCEL=%.3f" % prior_accel)
                if saved:
                    self.gcode.run_script_from_command(
                        "RESTORE_GCODE_STATE NAME=K2_SPOOL_CUT_UNLOAD")
            finally:
                if runout_disabled:
                    self._set_runout_sensor_enabled(True)
        self.status['last_cut_unloaded_slot'] = 'E'
        gcmd.respond_info(
            "Spool filament cut and backed out %.0f mm: pull it out of the"
            " toolhead from the spool side" % retract)

    def cmd_CFS_CUT_UNLOAD(self, gcmd):
        self._require_cfs(gcmd)
        self._require_actuation(gcmd)
        self._require_idle(gcmd)
        if gcmd.get_int('CONFIRM', 0, minval=0, maxval=1) != 1:
            raise gcmd.error("CFS_CUT_UNLOAD requires CONFIRM=1")
        slot = gcmd.get('SLOT').upper()
        if slot not in self.SLOT_MASKS:
            raise gcmd.error("SLOT must be one of A, B, C, D")
        mask = self.SLOT_MASKS[slot]

        position = self._require_safe_motion(gcmd, "CFS_CUT_UNLOAD")
        self._require_position(
            gcmd, position, self.purge_return_x, self.purge_safe_y,
            "CFS cut/unload")
        filament = self._run_query('FILAMENT_SENSOR')
        slots_loaded = filament.get('slots_loaded')
        slot_index = ord(slot) - ord('A')
        if not slots_loaded or not slots_loaded[slot_index]:
            raise gcmd.error("CFS slot %s does not report filament" % slot)
        path_mask = self._path_mask(self._measuring())
        if path_mask != mask:
            raise gcmd.error(
                "CFS_CUT_UNLOAD slot %s requires active mask 0x%02x "
                "(reported 0x%02x)"
                % (slot, mask, path_mask))
        if self._nozzle_has_filament() is not True:
            raise gcmd.error(
                "CFS cut/unload requires filament at the nozzle sensor")
        self._require_hot_extruder(gcmd)
        if self.cutter_switch_state is not True:
            raise gcmd.error(
                "CFS cutter is not in its returned state before cutting")

        toolhead = self.printer.lookup_object('toolhead')
        prior_accel = toolhead.get_status(0.).get('max_accel')
        if prior_accel is None:
            raise gcmd.error("Unable to read current acceleration limit")
        saved = False
        accel_changed = False
        cut_completed = False
        runout_disabled = False
        cut_state = {'accel_changed': False}
        try:
            self.gcode.run_script_from_command(
                "SAVE_GCODE_STATE NAME=K2_CFS_CUT_UNLOAD\n" + FIXED_RATE_GCODE)
            saved = True
            # A deliberate unload transitions the same physical switch used
            # for print runout. Mask only its runout handler while retaining
            # physical state reads for completion verification.
            self._set_runout_sensor_enabled(False)
            runout_disabled = self.manage_runout_sensor
            self._cut_sequence(gcmd, slot, cut_state)
            accel_changed = cut_state['accel_changed']
            cut_completed = True
            travel_rate = self.cutter_speed * 60.
            self.gcode.run_script_from_command(
                "G90\n"
                "G1 Y%.3f F%.3f\n"
                "G1 X%.3f F%.3f\n"
                "G1 Y%.3f F%.3f\n"
                "G1 X%.3f Y%.3f F%.3f\n"
                "G1 X%.3f Y%.3f F%.3f\n"
                "M400"
                % (self.purge_safe_y, travel_rate,
                   self.purge_entry_x, travel_rate,
                   self.purge_y, travel_rate,
                   self.purge_gate_x, self.purge_y, travel_rate,
                   self.purge_x, self.purge_y, travel_rate))
            if not cut_completed:
                raise RuntimeError(
                    "internal safety gate: rewind requested before cut")
            self._cmd_CFS_UNLOAD_AFTER_CUT(gcmd)
        except Exception as exc:
            if cut_completed:
                # The cut relieves the nozzle and it oozes; the success
                # paths purge and wipe, so wipe here too before the error
                # stops things, or it hardens on the tip as it cools
                try:
                    self.gcode.run_script_from_command(
                        "NOZZLE_WIPE CONFIRM=1 PARK=0")
                except Exception:
                    logging.exception("k2_cfs: wipe after a failed unload")
            raise gcmd.error("CFS cut/unload failed: %s" % exc)
        finally:
            try:
                if accel_changed or cut_state['accel_changed']:
                    self.gcode.run_script_from_command(
                        "SET_VELOCITY_LIMIT ACCEL=%.3f" % prior_accel)
                if saved:
                    self.gcode.run_script_from_command(
                        "RESTORE_GCODE_STATE NAME=K2_CFS_CUT_UNLOAD")
            finally:
                if runout_disabled:
                    self._set_runout_sensor_enabled(True)

        self.status['last_cut_unloaded_slot'] = slot
        gcmd.respond_info(
            "CFS slot %s cut and unload complete" % slot)

    def _load_stage(self, name, mask, stage, value=0,
                    report_error=True):
        try:
            return self._run_actuation(
                name,
                [0xff, 0x10, mask, stage, value],
                timeout=self.load_bus_timeout)
        except Exception:
            if report_error:
                raise
            return None

    def cmd_CFS_LOAD(self, gcmd):
        self._require_cfs(gcmd)
        self._require_actuation(gcmd)
        self._require_idle(gcmd)
        if gcmd.get_int('CONFIRM', 0, minval=0, maxval=1) != 1:
            raise gcmd.error("CFS_LOAD requires CONFIRM=1")
        slot = gcmd.get('SLOT').upper()
        if slot not in self.SLOT_MASKS:
            raise gcmd.error("SLOT must be one of A, B, C, D")
        mask = self.SLOT_MASKS[slot]

        position = self._require_safe_motion(gcmd, "CFS_LOAD")
        self._require_position(
            gcmd, position, self.purge_x, self.purge_y,
            "CFS load")
        filament = self._run_query('FILAMENT_SENSOR')
        slots_loaded = filament.get('slots_loaded')
        slot_index = ord(slot) - ord('A')
        if not slots_loaded or not slots_loaded[slot_index]:
            raise gcmd.error("CFS slot %s does not report filament" % slot)
        measuring = self._measuring()
        old_mask = measuring.get('active_mask', 0)
        if old_mask not in (0, mask):
            raise gcmd.error(
                "CFS selected mask is 0x%02x; refusing load from slot %s"
                % (old_mask, slot))
        if self._nozzle_has_filament() is not False:
            raise gcmd.error(
                "CFS load requires the nozzle filament sensor to be clear")
        self._require_hot_extruder(gcmd)

        saved = False
        try:
            # Current Creality wrapper sequence, reconstructed offline:
            # all-idle -> stage 0 -> stage 4 -> repeated stage 5. Its
            # filament-sensor callback then feeds E+5 and sends stage 6.
            # The callback releases the stage-5 loop; E+9 and stage 7(value=3)
            # follow immediately. Sending another stage 5 after stage 6 is
            # rejected by CFS firmware 1.5.0 as EXTRUDE_ERR8 (state 0x0c).
            # Stock: pre-loading off and nothing in the shared hub first.
            self._set_preloading(False)
            self._clear_hub(gcmd)
            self._run_actuation(
                'SET_BOX_MODE IDLE',
                [0xff, 0x04, 0x00, self.MODE_IDLE])
            # Stock issues ff 0f 01 before stage 0, then ff 0f 00 only after
            # selecting the steady print route. Despite the command name,
            # value 1 stops normal buffer tension while the staged load owns
            # the hub motor.
            self._run_actuation(
                'TIGHTEN_UP DISABLE',
                [0xff, 0x0f, self.TENSION_DISABLE])
            self.gcode.run_script_from_command(
                "SAVE_GCODE_STATE NAME=K2_CFS_LOAD\n" + FIXED_RATE_GCODE)
            saved = True
            self._load_stage('EXTRUDE STAGE 0', mask, 0)
            self._load_stage('EXTRUDE STAGE 4', mask, 4)

            reactor = self.printer.get_reactor()
            deadline = reactor.monotonic() + self.load_timeout
            err8_retries = 0
            flexed = False
            stall_ref = None
            while True:
                try:
                    self._run_actuation(
                        'EXTRUDE STAGE 5', [0xff, 0x10, mask, 5, 0],
                        timeout=self.load_stage5_timeout)
                except Exception as exc:
                    if (self.last_resp
                            or isinstance(exc, CFSStatusError)):
                        # Firmware 1.5.0 may advance while the nozzle
                        # sensor callback is arriving, then reject the
                        # in-flight stage-5 retry with state 0x0c. The
                        # asserted physical sensor makes that response
                        # terminal success. The filament can still be a
                        # moment short of the sensor when the CFS advances
                        # (seen live 10-24: sensor tripped after the load
                        # had been failed), so give it a few seconds.
                        if self._wait_nozzle_filament(
                                True, self.load_sensor_grace):
                            break
                        if (getattr(exc, 'status', None)
                                == STATUS_ODOMETER_STALLED
                                and err8_retries < 2):
                            # EXTRUDE_ERR8 has no user message in stock;
                            # its wrapper retries instead of failing.
                            err8_retries += 1
                            moved = False
                            if self.stall_retry_motion and not flexed:
                                moved = flexed = self._flex_filament_path(
                                    gcmd, "CFS hub wheel stopped during the"
                                    " load (EXTRUDE_ERR8); moving the"
                                    " toolhead to free the tube, then"
                                    " retrying")
                            if not moved:
                                gcmd.respond_info(
                                    "CFS stage 5 returned EXTRUDE_ERR8;"
                                    " re-sending stage 4 (retry %d/2)"
                                    % err8_retries)
                            self._load_stage('EXTRUDE STAGE 4', mask, 4)
                            reactor.pause(reactor.monotonic()
                                          + self.load_poll_interval)
                            continue
                        raise
                    # No reply: the box is still feeding (it does not
                    # answer stage 5 until it is done). Send it again.
                if self._nozzle_has_filament() is True:
                    break
                now = reactor.monotonic()
                if now >= deadline:
                    raise RuntimeError(
                        "no filament at nozzle sensor after %.1fs"
                        % self.load_timeout)
                stall_ref = self._check_load_stall(stall_ref, now, slot)
                # Watch the sensor until the next stage-5 send, so the load
                # moves on as soon as filament arrives instead of up to a
                # whole interval later (the box keeps feeding meanwhile)
                if self._wait_nozzle_filament(
                        True, min(deadline - now, self.load_poll_interval),
                        poll=self.load_arrival_poll_interval):
                    break

            # Queue the engage move and send stage 6 (stop feeding) at once,
            # as stock does: no M400 here. Waiting out the 5 s move first
            # left the box pushing filament against an extruder taking 1 mm/s,
            # which can force the PTFE tube out of the buffer (#31). The M400
            # after E+9 below waits for both moves.
            self.gcode.run_script_from_command(
                "M83\n"
                "G1 E%.3f F%.3f"
                % (self.load_engage_length,
                   self.load_engage_speed * 60.))
            self._load_stage('EXTRUDE STAGE 6', mask, 6)
            self.gcode.run_script_from_command(
                "M83\n"
                "G1 E%.3f F%.3f\n"
                "M400"
                % (self.load_extrude_length,
                   self.load_extrude_speed * 60.))
            try:
                self._load_stage(
                    'EXTRUDE STAGE 7', mask, 7,
                    value=self.load_box_finish_length)
            except CFSStatusError as exc:
                # STAGE7_NO_MOTION: the final nudge moved under 1.5 mm
                # because the filament is already home. Jacob10383 logs
                # it and carries on when the nozzle sensor confirms.
                if (exc.status != STATUS_STAGE7_NO_MOTION
                        or self._nozzle_has_filament() is not True):
                    raise
                logging.info("k2_cfs: stage 7 moved under 1.5 mm (0x0e);"
                             " nozzle sensor confirms filament, carrying on")
            self._run_query('BUFFER_STATE')
            self._run_actuation(
                'SET_BOX_MODE PRINT',
                [0xff, 0x04, mask, self.MODE_PRINT])
            self._run_actuation(
                'TIGHTEN_UP ENABLE',
                [0xff, 0x0f, self.TENSION_ENABLE])
        except Exception as exc:
            self.last_load_status = getattr(exc, 'status', None)
            self._best_effort_stop(mask)
            if self._nozzle_has_filament() is not True:
                # Don't leave a part-loaded slot in the hub.
                try:
                    self._clear_hub(gcmd)
                except Exception:
                    logging.exception("k2_cfs: hub clear after failed load")
                try:
                    self._restore_idle_preload()
                except Exception:
                    logging.exception("k2_cfs: pre-loading on after failed load")
            raise gcmd.error("CFS load failed: %s" % exc)
        finally:
            if saved:
                self.gcode.run_script_from_command(
                    "RESTORE_GCODE_STATE NAME=K2_CFS_LOAD")

        if self._nozzle_has_filament() is not True:
            self._best_effort_stop(mask)
            raise gcmd.error(
                "CFS load finished but the nozzle sensor is not triggered")
        verified = self._measuring()
        box_mode = self._run_query('BOX_MODE')
        if (verified.get('active_mask') != mask
                or box_mode.get('box_mode_code')
                != self.BOX_MODE_IDLE):
            self._best_effort_stop(mask)
            raise gcmd.error(
                "CFS loaded filament but did not arm steady slot %s feed: "
                "selection=%s operation_mode=%s"
                % (slot, verified, box_mode))
        self.status.update({
            'feed_enabled': True,
            'active_mask': mask,
            'active_slots': [slot],
            'active_slot': slot,
            'box_mode_code': box_mode.get('box_mode_code'),
            'box_mode': box_mode.get('box_mode'),
            'last_loaded_slot': slot,
            'feed_slot': slot,
        })
        gcmd.respond_info(
            "CFS slot %s load complete; nozzle sensor is triggered" % slot)

    # The wheel counts as moving once it has turned this far (mm)
    LOAD_STALL_MIN_MOVE = 2.

    def _check_load_stall(self, ref, now, slot):
        # load_stall_timeout: the hub wheel has not turned for that long
        # and the nozzle sensor is still clear, so this attempt is not
        # going anywhere; end it now and let the retries (or the pause)
        # take over instead of waiting out load_timeout. ref = (time,
        # wheel) of the last movement; returns the new one.
        if not self.load_stall_timeout:
            return ref
        wheel = self._read_wheel()
        if wheel is None:
            return ref
        if ref is None or abs(wheel - ref[1]) >= self.LOAD_STALL_MIN_MOVE:
            return (now, wheel)
        if now - ref[0] < self.load_stall_timeout:
            return ref
        if self._nozzle_has_filament() is True:
            return ref
        raise RuntimeError(
            "the CFS measuring wheel has not turned for %.0fs and no"
            " filament reached the nozzle sensor; stopping this load of"
            " slot %s early" % (now - ref[0], slot))

    def _purge_wipe_script(self, final):
        # Creality Print's K2 wipe, run after every flush block: swing in
        # the chute, a full circle on each half of the silicone brush, then
        # three passes back over the chute.
        feedrate = self.clean_speed * 60.
        circle_rate = self.clean_circle_speed * 60.
        if self.wipe_style == 'strip':
            # Creality Hi: the PTFE strip sits between the chute and the
            # bed, so each pass out of the chute and back drags the tip
            # over it (stock: 7 passes X-18.5 <-> X-5 after every flush).
            lines = ["G90"]
            for unused in range(self.clean_passes):
                lines.extend([
                    "G1 X%.3f Y%.3f F%.3f"
                    % (self.clean_right_x, self.purge_y, feedrate),
                    "G1 X%.3f Y%.3f F%.3f"
                    % (self.purge_x, self.purge_y, feedrate),
                ])
            if final:
                lines.extend([
                    "G1 X%.3f F%.3f" % (self.purge_entry_x, feedrate),
                    "G1 Y%.3f F%.3f" % (self.purge_safe_y, feedrate),
                    "G1 X%.3f F%.3f" % (self.purge_return_x, feedrate),
                ])
            lines.append("M400")
            return "\n".join(lines)
        lines = [
            "G90",
            "G1 X%.3f F%.3f" % (self.clean_right_x, feedrate),
            "G1 X%.3f F%.3f" % (self.clean_left_x, feedrate),
            "G1 X%.3f Y%.3f F%.3f"
            % (self.clean_circle_left_x, self.clean_y, feedrate),
            "G2 I4 J0 P1 F%.3f" % circle_rate,
            "G1 X%.3f Y%.3f F%.3f"
            % (self.clean_circle_right_x, self.clean_y, feedrate),
            "G3 I-4 J0 P1 F%.3f" % circle_rate,
        ]
        for unused in range(self.clean_brush_strokes):
            lines.extend([
                "G1 X%.3f Y%.3f F%.3f"
                % (self.clean_brush_left_x, self.clean_y, feedrate),
                "G1 X%.3f Y%.3f F%.3f"
                % (self.clean_brush_right_x, self.clean_y, feedrate),
            ])
        for unused in range(self.clean_passes):
            lines.extend([
                "G1 X%.3f Y%.3f F%.3f"
                % (self.clean_right_x, self.clean_y, feedrate),
                "G1 X%.3f Y%.3f F%.3f"
                % (self.purge_x, self.purge_y, feedrate),
            ])
        if final:
            lines.extend([
                "G1 X%.3f F%.3f" % (self.clean_right_x, feedrate),
                "G1 Y%.3f F%.3f" % (self.purge_safe_y, feedrate),
                "G1 X%.3f F%.3f" % (self.purge_return_x, feedrate),
            ])
        lines.append("M400")
        return "\n".join(lines)

    def _purge_segments(self, requested_length, clamp=True):
        # The stock wrapper clamps its nominal 140mm baseline to an actual
        # 160mm flush. Offline traces of 140/160/240mm requests produce
        # 90+70, 90+70, and 90+70+80 respectively. A short colour-change
        # purge (the prime tower flushes the rest) is not clamped.
        # Flushed in Creality's blocks of at most purge_chunk_length (90mm),
        # each one followed by a fan blast and a full wipe.
        actual_length = max(
            requested_length,
            self.purge_minimum_actual_length if clamp else 0.)
        count = int(math.ceil(actual_length / self.purge_chunk_length - 1e-6))
        return actual_length, [actual_length / count] * count

    def cmd_CFS_PURGE(self, gcmd):
        self._require_cfs(gcmd)
        self._require_actuation(gcmd)
        self._require_idle(gcmd)
        if gcmd.get_int('CONFIRM', 0, minval=0, maxval=1) != 1:
            raise gcmd.error("CFS_PURGE requires CONFIRM=1")

        position = self._require_safe_motion(gcmd, "CFS_PURGE")
        self._require_position(
            gcmd, position, self.purge_x, self.purge_y, "CFS purge")
        if self._nozzle_has_filament() is not True:
            raise gcmd.error(
                "CFS purge requires filament at the nozzle sensor")
        self._require_hot_extruder(gcmd)

        mask = self._path_mask(self._measuring())
        if mask not in self.SLOT_MASKS.values():
            raise gcmd.error(
                "CFS purge requires exactly one active slot "
                "(reported mask 0x%02x)" % mask)
        box_mode = self._run_query('BOX_MODE')
        if box_mode.get('box_mode_code') != self.BOX_MODE_IDLE:
            raise gcmd.error(
                "CFS purge requires an idle operation engine "
                "(reported %s)"
                % box_mode.get('box_mode'))

        short = gcmd.get_int('SHORT', 0, minval=0, maxval=1)
        change = gcmd.get_int('CHANGE', 0, minval=0, maxval=1)
        length = gcmd.get_float(
            'LENGTH', self.purge_extrude_length,
            minval=30. if short
            else min(140., self.purge_minimum_actual_length), maxval=360.)
        speed = gcmd.get_float('SPEED', None, above=0., maxval=9.58)
        actual_length, segments = self._purge_segments(
            length, clamp=not short)
        slot = [s for s, m in self.SLOT_MASKS.items() if m == mask][0]
        slots = [slot]
        if change and self.status.get('last_unloaded_slot'):
            # the old colour comes out first
            slots.append(self.status['last_unloaded_slot'])
        flush_fan = self._purge_fan(slots)
        if speed is None:
            speed = self._purge_flow_speed(slots)
        # Creality Print's K2 FLUSH block: fast pushes broken by 1 mm/s
        # pauses so the strand comes out in pieces, part fan low while
        # flushing, a full blast so the strand sets and snaps off, then the
        # retract. A colour change opens with one 36 mm push of the old
        # colour. Later blocks first push back the previous retract.
        rate = speed * 60.
        retract = self.purge_retract_length
        blocks = []
        for index, chunk in enumerate(segments):
            pushes = ["M83", "M106 S%d" % flush_fan]
            pushes.extend(self._purge_pushes(
                chunk, rate, retract if index else 0.,
                change and index == 0 and chunk > 36.))
            lines = ["M400"]
            if self.purge_cool_time:
                lines.extend([
                    "M106 S%d" % round(self.purge_cool_fan * 255.),
                    "G4 P%d" % (self.purge_cool_time * 1000.),
                    "M106 S%d" % flush_fan,
                ])
            if retract:
                lines.append("G1 E-%.3f F%.3f"
                             % (retract, self.purge_retract_speed * 60.))
            check = (self.purge_clog_check
                     and chunk >= self.purge_clog_min_length)
            blocks.append((pushes, "\n".join(lines), chunk if check else 0.))
        toolhead = self.printer.lookup_object('toolhead')
        fans_before = self._fan_speeds()
        prior_accel = toolhead.get_status(0.).get('max_accel')
        if prior_accel is None:
            raise gcmd.error("Unable to read current acceleration limit")
        saved = False
        accel_changed = False
        try:
            self.gcode.run_script_from_command(
                "SAVE_GCODE_STATE NAME=K2_CFS_PURGE\n" + FIXED_RATE_GCODE)
            saved = True
            accel_changed = True
            self.gcode.run_script_from_command(
                "SET_VELOCITY_LIMIT ACCEL=%.3f" % self.clean_accel)
            for index, (pushes, finish, check_length) in enumerate(blocks):
                self.gcode.check_start_cancel()
                wheel = self._read_wheel() if check_length else None
                for push in pushes:
                    # CANCEL_PRINT during START_PRINT: leave out the rest,
                    # but still cool, retract and wipe the strand off
                    if not self.gcode.start_cancel:
                        self.gcode.run_script_from_command(push)
                self.gcode.run_script_from_command(finish)
                if wheel is not None and not self.gcode.start_cancel:
                    self._check_purge_wheel(wheel, check_length)
                self.gcode.run_script_from_command(self._purge_wipe_script(
                    index == len(blocks) - 1 or self.gcode.start_cancel))
            self.gcode.check_start_cancel()
        except Exception as exc:
            if getattr(exc, 'start_cancelled', False):
                raise
            raise gcmd.error("CFS purge failed: %s" % exc)
        finally:
            self._set_fans(fans_before)
            if accel_changed:
                self.gcode.run_script_from_command(
                    "SET_VELOCITY_LIMIT ACCEL=%.3f" % prior_accel)
            if saved:
                self.gcode.run_script_from_command(
                    "RESTORE_GCODE_STATE NAME=K2_CFS_PURGE")

        if self._nozzle_has_filament() is not True:
            raise gcmd.error(
                "CFS purge finished but the nozzle sensor is clear")
        verified = self._measuring()
        box_mode = self._run_query('BOX_MODE')
        if (self._path_mask(verified) != mask
                or box_mode.get('box_mode_code')
                != self.BOX_MODE_IDLE):
            raise gcmd.error(
                "CFS purge changed selection or left an operation active: "
                "selection=%s operation_mode=%s" % (verified, box_mode))
        self.status.update({
            'last_purge_requested_length': length,
            'last_purge_length': actual_length,
            'last_purge_speed': speed,
        })
        gcmd.respond_info(
            "CFS purge complete: requested %.3fmm, stock-clamped %.3fmm "
            "at %.3fmm/s" % (length, actual_length, speed))

    def _purge_pushes(self, chunk, rate, pre, change_first):
        # One flush block's extruder moves: pulses of a fast push and a
        # 1 mm/s push of purge_slow_fraction / 10 of the block (0.2 =
        # Creality Print's five 18 % + 2 % pulses, or after a change's 36 mm
        # opening push four 23 % + 2 % pulses of the rest); 0 = one steady
        # push.
        slow = self.purge_slow_fraction / 10.
        slow_rate = "F60" if rate >= 60. else "F%.3f" % rate
        lines = []
        if change_first:
            rest = chunk - 36.
            lines.append("G1 E36.000 F%.3f" % rate)
            if not slow:
                lines.append("G1 E%.3f F%.3f" % (rest, rate))
                return lines
            for unused in range(4):
                lines.append("G1 E%.3f %s" % (rest * slow, slow_rate))
                lines.append("G1 E%.3f F%.3f" % (rest * (.25 - slow), rate))
            return lines
        if not slow:
            lines.append("G1 E%.3f F%.3f" % (chunk + pre, rate))
            return lines
        for pulse in range(5):
            lines.append("G1 E%.3f F%.3f"
                         % (chunk * (.2 - slow) + (pre if not pulse else 0.),
                            rate))
            lines.append("G1 E%.3f %s" % (chunk * slow, slow_rate))
        return lines

    def _filament_area(self):
        extruder = self.printer.lookup_object('extruder', None)
        area = getattr(extruder, 'filament_area', None)
        if not isinstance(area, (int, float)) or area <= 0.:
            area = FILAMENT_AREA
        return area

    def _purge_flow_speed(self, slots):
        # purge_extrude_speed, or with purge_flow_fraction set: that share
        # of the slowest of these slots' max volumetric speeds (old colour
        # and new both pass the nozzle), at most purge_speed_max
        speed = self.purge_extrude_speed
        if not self.purge_flow_fraction:
            return speed
        cfs_slots = self.printer.lookup_object('hark_cfs_slots', None)
        if cfs_slots is None:
            return speed
        records = cfs_slots.get_status(0.)['slots']
        flows = []
        for slot in slots:
            try:
                flow = float(records.get(slot, {}).get('max_flow') or 0.)
            except (TypeError, ValueError):
                flow = 0.
            if flow > 0.:
                flows.append(flow)
        if not flows:
            return speed
        return max(.5, min(self.purge_speed_max,
                           self.purge_flow_fraction * min(flows)
                           / self._filament_area()))

    def _check_purge_wheel(self, before, length):
        # Stock's flush watchdog (key845): the box follows the extruder,
        # so while the nozzle takes length mm the hub wheel turns too. A
        # blocked nozzle (or feed) leaves it nearly still.
        after = self._read_wheel()
        if after is None:
            return
        moved = abs(after - before)
        if moved >= self.purge_clog_min_fraction * length:
            logging.info("k2_cfs: purge wheel check: %.1f of %.0f mm, ok",
                         moved, length)
            return
        msg = ("CFS purge: the measuring wheel barely moved (%.1f of %.0f"
               " mm) - nozzle or feed blocked? (Creality key845)"
               % (moved, length))
        logging.info("k2_cfs: %s", msg)
        raise RuntimeError(msg)

    def _purge_fan(self, slots):
        # Part fan (0-255) while the purge comes out: the lowest that
        # _PURGE_FAN gives these slots' materials (Creality's 30 without it)
        macro = self.printer.lookup_object('gcode_macro _PURGE_FAN', None)
        if macro is None:
            return 30
        variables = macro.variables
        materials = variables.get('material') or {}
        records = {}
        cfs_slots = self.printer.lookup_object('hark_cfs_slots', None)
        if cfs_slots is not None:
            records = cfs_slots.get_status(0.)['slots']
        fans = []
        for slot in slots:
            kind = (records.get(slot, {}).get('type') or '').upper()
            fan = variables.get('default', 30)
            for key, value in materials.items():
                if kind.startswith(str(key).upper()):
                    fan = value
            fans.append(fan)
        try:
            return max(0, min(255, int(min(fans))))
        except (TypeError, ValueError):
            return 30

    # Box statuses that point at the tube path, not a one-off slip: another
    # load would push filament into a tube that may already be out of its
    # fitting (issue #31: the CFS-to-buffer tube kept coming out of the
    # buffer). Stop and let the user look instead of retrying.
    NO_RETRY_LOAD_STATUSES = (0x0b, 0x0d)

    def _load_with_retries(self, gcmd):
        # CFS_LOAD, tried again after a failure: a failed load leaves the
        # box idle and the hub rewound, so a fresh load can follow. Only a
        # load that fails every time is passed on (a print change then
        # pauses). Counted per slot. Path faults are not retried.
        slot = gcmd.get('SLOT').upper()
        reactor = self.printer.get_reactor()
        attempts = 1 + self.load_retries
        for attempt in range(1, attempts + 1):
            self.last_load_status = None
            try:
                self.cmd_CFS_LOAD(gcmd)
            except Exception as exc:
                self._count(slot, 'load_failures', ok=False)
                if (attempt == attempts
                        or self._nozzle_has_filament() is True
                        or self.last_load_status
                        in self.NO_RETRY_LOAD_STATUSES):
                    raise
                gcmd.respond_info(
                    "CFS slot %s did not load (%s); trying again (%d/%d)"
                    % (slot, str(exc).replace("CFS load failed: ", "")
                       [:120], attempt, attempts - 1))
                reactor.pause(reactor.monotonic() + 2.)
                continue
            self._count(slot, 'loads', ok=True)
            if attempt > 1:
                self._count(slot, 'retried_loads')
            return

    # --- per-slot counts ---------------------------------------------

    STAT_KEYS = ('loads', 'load_failures', 'retried_loads',
                 'changes_paused', 'clogs', 'runouts', 'cut_misses')
    RECENT_LOADS = 10
    RECENT_WARN = 3

    def _load_stats(self):
        try:
            with open(self.stats_path, encoding='utf-8') as f:
                data = json.load(f)
            stats = data.get('slots', {})
        except (OSError, IOError, ValueError):
            stats = {}
        out = {}
        for slot in 'ABCD':
            rec = stats.get(slot) or {}
            out[slot] = {k: int(rec.get(k) or 0) for k in self.STAT_KEYS}
            out[slot]['recent'] = [bool(x) for x in
                                   (rec.get('recent') or [])][
                                       -self.RECENT_LOADS:]
        return out

    def _save_stats(self):
        tmp = self.stats_path + '.tmp'
        try:
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump({'slots': self.slot_stats}, f, indent=1,
                          sort_keys=True)
            os.replace(tmp, self.stats_path)
        except (OSError, IOError):
            logging.exception("k2_cfs: saving slot counts failed")

    def _count(self, slot, key, ok=None):
        # Bookkeeping only: never let it replace the error being handled
        try:
            self._count_event(slot, key, ok)
        except Exception:
            logging.exception("k2_cfs: counting %s for slot %s", key, slot)

    def _count_event(self, slot, key, ok):
        # One event for a slot. ok=True/False also records a load attempt
        # in the slot's recent history, which warns about a slot that
        # keeps failing (a worn feeder, a bad spool, a tangle-prone reel).
        rec = self.slot_stats.get(slot)
        if rec is None:
            return
        rec[key] = rec.get(key, 0) + 1
        if ok is not None:
            rec['recent'] = (rec.get('recent', []) + [ok])[
                -self.RECENT_LOADS:]
            failed = rec['recent'].count(False)
            if not ok and failed >= self.RECENT_WARN:
                self.gcode.respond_info(
                    "CFS slot %s has failed %d of its last %d load"
                    " attempts. Check its spool turns freely, the filament"
                    " end is cut clean and its path to the hub is clear."
                    % (slot, failed, len(rec['recent'])))
        self.status['slot_stats'] = self._stats_summary()
        self._save_stats()

    def _stats_summary(self):
        return {slot: {'loads': rec['loads'],
                       'load_failures': rec['load_failures'],
                       'recent_failures': rec['recent'].count(False),
                       'recent': len(rec['recent'])}
                for slot, rec in self.slot_stats.items()}

    def cmd_CFS_SLOT_STATS(self, gcmd):
        reset = gcmd.get('RESET', None)
        if reset is not None:
            slots = 'ABCD' if reset.upper() == 'ALL' else reset.upper()
            for slot in slots:
                if slot in self.slot_stats:
                    self.slot_stats[slot] = dict(
                        {k: 0 for k in self.STAT_KEYS}, recent=[])
            self.status['slot_stats'] = self._stats_summary()
            self._save_stats()
            gcmd.respond_info("CFS slot counts reset: %s" % slots)
            return
        lines = ["CFS slot counts (recent = last %d load attempts):"
                 % self.RECENT_LOADS]
        for slot in 'ABCD':
            rec = self.slot_stats[slot]
            lines.append(
                "%s: %d loads, %d failed attempts (%d of the last %d),"
                " %d loaded on a retry, %d changes paused, %d clogs,"
                " %d runouts, %d cut misses"
                % (slot, rec['loads'], rec['load_failures'],
                   rec['recent'].count(False), len(rec['recent']),
                   rec['retried_loads'], rec['changes_paused'],
                   rec['clogs'], rec['runouts'], rec['cut_misses']))
        gcmd.respond_info("\n".join(lines))

    def _heat_for_old_filament(self, gcmd, old_slot, new_slot):
        # The filament left in the nozzle from the last print is cut and
        # cleared at its own temperature when that is hotter than this
        # print's (PETG left in for a PLA print), as a mid-print change
        # already does and Creality and Bambu do at a print start. Returns
        # the temperature to go back to, or None if nothing changed.
        heater = self.printer.lookup_object('extruder').get_heater()
        target = heater.get_status(0.).get('target', 0.)
        old_temp = self._slot_nozzle_temp(old_slot)
        if not target or old_temp <= target + 1.:
            return None
        gcmd.respond_info(
            "Slot %s's filament is in the nozzle: clearing it at %.0fC, its"
            " own temperature, before loading slot %s"
            % (old_slot, old_temp, new_slot))
        self.gcode.run_script_from_command(
            "M104 S%.1f\nTEMPERATURE_WAIT SENSOR=extruder MINIMUM=%.1f"
            % (old_temp, old_temp - self.toolchange_temp_margin))
        return target

    def _slot_nozzle_temp(self, slot):
        slots = self.printer.lookup_object('hark_cfs_slots', None)
        if slots is None:
            return 0.
        record = slots.get_status(0.)['slots'].get(slot, {})
        return float(record.get('nozzle_temp') or 0.)

    def _fan_speeds(self):
        speeds = {}
        for name in self.purge_fans:
            fan = self.printer.lookup_object(name, None)
            if fan is not None:
                speeds[name] = fan.get_status(0.).get('speed', 0.)
        return speeds

    def _set_fans(self, speeds):
        # These are the fans' real speeds. The Hi's M106 macro halves what a
        # slicer asks for, so a saved speed goes to the command behind it.
        m106 = ('M106.1' if 'M106.1' in getattr(
            self.gcode, 'gcode_handlers', ()) else 'M106')
        lines = []
        for name, speed in speeds.items():
            if name == 'fan':
                lines.append("%s S%d" % (m106, round(speed * 255.)))
            else:
                lines.append("SET_FAN_SPEED FAN=%s SPEED=%.3f"
                             % (name.split()[-1], speed))
        if lines:
            self.gcode.run_script_from_command("\n".join(lines))

    def cmd_CFS_TOOLCHANGE(self, gcmd):
        self._require_cfs(gcmd)
        # The work stock firmware does behind a T command mid-print: lift
        # clear of the print, cut and rewind the loaded slot, load and purge
        # the new one at the hotter of the two temperatures, wipe, and go
        # back down to where the print left off. Same bounded transaction as
        # CFS_PRINT_START, so the standalone cut/load/purge gates still apply
        # everywhere else.
        # PURGE=<mm>: a shorter chute purge for a colour change between
        # like materials, with the prime tower doing the rest of the flush
        # (a file printed by object has none, so it gets the full purge).
        # PURGE_FALLBACK=<mm>: the same, used only when
        # toolchange_purge_from_file finds nothing in the print file.
        purge_length = gcmd.get_float('PURGE', None, minval=30., maxval=360.)
        purge_fallback = gcmd.get_float(
            'PURGE_FALLBACK', None, minval=30., maxval=360.)
        # FLUSH=<mm>: the slicer's own length for a change of material
        # (Orca's {flush_length}); the full purge, at least the stock one
        slicer_flush = gcmd.get_float('FLUSH', None, minval=0., maxval=360.)
        self._require_actuation(gcmd)
        print_stats = self.printer.lookup_object('print_stats', None)
        state = print_stats.get_status(
            self.printer.get_reactor().monotonic()).get('state', '') \
            if print_stats is not None else ''
        if state != 'printing':
            raise gcmd.error(
                "CFS_TOOLCHANGE is only available while printing "
                "(state is %s)" % (state or "unknown"))
        slot = gcmd.get('SLOT').upper()
        if slot not in self.SLOT_MASKS:
            raise gcmd.error("SLOT must be one of A, B, C, D")
        if self.print_start_transaction:
            raise gcmd.error("A CFS transaction is already active")

        # Finish the queued moves before touching the box. At a print start
        # T<n> runs right after START_PRINT with the prime line still queued,
        # then again for Orca's own first tool selection, and on a printer
        # running Klipper on its own board that shut the MCUs down ("Stepper
        # too far in past", GitHub issue #5). Harmless for a real change,
        # which has to stop here anyway.
        self.gcode.run_script_from_command("M400")
        mask = self.SLOT_MASKS[slot]
        active_mask = self._path_mask(self._measuring())
        nozzle_loaded = self._nozzle_has_filament() is True
        if nozzle_loaded and active_mask == mask:
            self._start_feed(
                gcmd, slot, require_confirm=False, require_selected=True)
            gcmd.respond_info("CFS slot %s already loaded" % slot)
            return
        old_slot = {m: s for s, m in self.SLOT_MASKS.items()}.get(
            active_mask)
        if not nozzle_loaded or old_slot is None:
            raise gcmd.error(
                "CFS tool change needs a loaded slot to change from "
                "(nozzle sensor %s, active mask 0x%02x)"
                % (nozzle_loaded, active_mask))
        full_length = None
        if purge_length is None and slicer_flush:
            full_length = min(max(slicer_flush, self.purge_extrude_length,
                                  140.), 360.)
            gcmd.respond_info(
                "CFS tool change purge from the slicer: %.0f mm, purging"
                " %.0f mm" % (slicer_flush, full_length))
        if (purge_length is None and full_length is None
                and self.toolchange_purge_from_file):
            purge_length, full_length = self._file_purge(
                gcmd, old_slot, slot,
                gcmd.get_int('OLD_TOOL', None, minval=0, maxval=3),
                gcmd.get_int('TOOL', None, minval=0, maxval=3))
        if purge_length is None and full_length is None:
            purge_length = purge_fallback
        if purge_length is not None and self._file_by_object():
            full_length = self._by_object_full(purge_length)
            purge_length = None
            gcmd.respond_info(
                "CFS tool change: printing by object, so nothing else clears"
                " the old colour; purging %.0f mm" % full_length)

        toolhead = self.printer.lookup_object('toolhead')
        start = toolhead.get_position()
        heater = self.printer.lookup_object('extruder').get_heater()
        print_temp = heater.get_status(0.).get('target', 0.)
        new_temp = self._slot_nozzle_temp(slot) or print_temp
        purge_temp = max(print_temp, new_temp)
        # start is the raw toolhead Z and the purge gate checks raw Z, but G1
        # takes G-code Z: convert, or a negative SET_GCODE_OFFSET (the hot
        # nozzle comp, ~-0.04 for PETG) lands the lift just under
        # purge_min_z and the change aborts (a real print, 2026-11-01)
        lift_z = self._gcode_z(
            max(start[2] + self.toolchange_lift, self.purge_min_z))
        ctx = {'slot': slot, 'old_slot': old_slot, 'start': start,
               'purge_length': purge_length, 'full_length': full_length,
               'new_temp': new_temp, 'purge_temp': purge_temp}
        self.gcode.run_script_from_command(
            "SAVE_GCODE_STATE NAME=K2_CFS_TOOLCHANGE\n"
            "G90\n"
            "G1 Z%.3f F600\n"
            "M104 S%.1f" % (lift_z, purge_temp))
        try:
            timings = self._change_steps(ctx, unload=True, load=True)
        except Exception as exc:
            self._pause_failed_change(gcmd, ctx, exc)
            return
        self._change_return(gcmd, ctx, timings)

    def _change_steps(self, ctx, unload, load):
        # The cut/unload, load and purge of a colour change, at the chute
        # with the print's fans off. Returns the step end times.
        slot, mask = ctx['slot'], self.SLOT_MASKS[ctx['slot']]
        purge_length = ctx['purge_length']
        full_length = ctx['full_length']
        purge_temp = ctx['purge_temp']
        fan_speeds = self._fan_speeds()
        self._set_fans({name: 0. for name in fan_speeds})
        reactor = self.printer.get_reactor()
        timings = [reactor.monotonic()]
        self.print_start_transaction = True
        try:
            if unload:
                self._move_to_cut_start()
                self._raise_to_gate()
                unload_gcmd = self.gcode.create_gcode_command(
                    "CFS_CUT_UNLOAD", "",
                    {"SLOT": ctx['old_slot'], "CONFIRM": "1"})
                self.cmd_CFS_CUT_UNLOAD(unload_gcmd)
            else:
                self._raise_to_gate()
                self._ensure_purge_position(
                    self.gcode.create_gcode_command(
                        "CFS_PURGE_POSITION", "", {"CONFIRM": "1"}))
            timings.append(reactor.monotonic())
            # M109 waits for the PID to settle within 1C, which cost up to
            # 45s per change at an unchanged temperature (10-25). The load
            # only needs the nozzle near flush temperature; the CFS feed
            # takes ~20s more before any filament reaches the melt zone.
            self.gcode.run_script_from_command(
                "TEMPERATURE_WAIT SENSOR=extruder MINIMUM=%.1f"
                % (purge_temp - self.toolchange_temp_margin))
            load_params = {"SLOT": slot, "CONFIRM": "1", "CHANGE": "1"}
            if purge_length is not None:
                load_params.update(LENGTH="%.1f" % purge_length, SHORT="1")
            elif full_length is not None:
                load_params.update(LENGTH="%.1f" % full_length)
            load_gcmd = self.gcode.create_gcode_command(
                "CFS_LOAD", "", load_params)
            self._raise_to_gate()
            if load:
                self._load_with_retries(load_gcmd)
            else:
                # Filament already at the nozzle (loaded by hand, or the
                # failure came after the load). The failure left the box
                # idle: arm the feed again or the print runs without it.
                self._start_feed(load_gcmd, slot, require_confirm=False,
                                 require_selected=True)
            timings.append(reactor.monotonic())
            self.cmd_CFS_PURGE(load_gcmd)
            self._after_change_purge(slot, ctx)
            timings.append(reactor.monotonic())
        except Exception:
            self._best_effort_stop(mask)
            self.status.update({
                'feed_enabled': False,
                'box_mode_code': self.BOX_MODE_IDLE,
                'box_mode': 'idle',
            })
            raise
        finally:
            self.print_start_transaction = False
            self._set_fans(fan_speeds)
        return timings

    def _after_change_purge(self, slot, ctx):
        # Optional printer-config hook, still at the chute after a colour
        # change's purge with the feed armed and the part fan off: the Hi
        # measures the new slot's max flow and pressure advance here
        # (_CFS_CHANGE_PURGED). Whatever it does, a failure there is
        # reported and the colour change carries on.
        if self.printer.lookup_object('gcode_macro _CFS_CHANGE_PURGED',
                                      None) is None:
            return
        flow_cal = self.printer.lookup_object('hark_flow_cal', None)
        tested = flow_cal is None or slot in flow_cal.print_tested
        try:
            self.gcode.run_script_from_command(
                "_CFS_CHANGE_PURGED SLOT=%s OLD=%s TEMP=%.1f"
                % (slot, ctx.get('old_slot') or '', ctx['new_temp']))
        except Exception as exc:
            logging.exception("k2_cfs: _CFS_CHANGE_PURGED failed")
            self.gcode.respond_raw(
                "!! After the colour change to slot %s: %s (the print"
                " carries on)" % (slot, exc))
        if tested or slot not in flow_cal.print_tested:
            return
        # The tests leave a strand and an emptied nozzle. One more short
        # purge ends in the state every colour change ends in.
        gcmd = self.gcode.create_gcode_command(
            "CFS_PURGE", "", {"CONFIRM": "1", "SHORT": "1",
                              "LENGTH": "%.1f" % self.TEST_PURGE})
        self._ensure_purge_position(gcmd)
        self.cmd_CFS_PURGE(gcmd)

    TEST_PURGE = 30.    # mm

    def _change_return(self, gcmd, ctx, timings):
        # Over the print at the lifted height, then straight down.
        slot, old_slot, start = ctx['slot'], ctx['old_slot'], ctx['start']
        new_temp = ctx['new_temp']
        reactor = self.printer.get_reactor()
        self.gcode.run_script_from_command(
            "M104 S%.1f\n"
            "G90\n"
            "G1 X%.3f Y%.3f F%.3f\n"
            "RESTORE_GCODE_STATE NAME=K2_CFS_TOOLCHANGE MOVE=1 MOVE_SPEED=10"
            % (new_temp, start[0], start[1], self.purge_speed * 60.))
        timings.append(reactor.monotonic())
        self.status['last_toolchange'] = "%s>%s" % (old_slot, slot)
        gcmd.respond_info(
            "CFS tool change complete: slot %s to slot %s in %.0fs "
            "(cut/unload %.0fs, load %.0fs, purge %.0fs, return %.0fs)"
            % ((old_slot, slot, timings[-1] - timings[0])
               + tuple(b - a for a, b in zip(timings, timings[1:]))))

    def _pause_failed_change(self, gcmd, ctx, exc):
        # Stock pauses on a CFS error instead of ending the print: pause
        # here at the chute with the nozzle hot, so the slot can be sorted
        # out and RESUME (CFS_CHANGE_RETRY) tries the change again
        # (a real print, 11-02: a load error ended a 3 h print).
        self.pending_change = ctx
        self.status['change_pending'] = "%s>%s" % (ctx['old_slot'],
                                                    ctx['slot'])
        self._count(ctx['slot'], 'changes_paused')
        reason = str(exc)
        for prefix in ("CFS load failed: ", "CFS purge failed: "):
            if reason.startswith(prefix):
                reason = reason[len(prefix):]
        self.status['last_change_error'] = reason[:200]
        logging.info("k2_cfs: colour change %s failed, pausing: %s",
                     self.status['change_pending'], reason)
        # What the PAUSE macro would record: RESUME reheats to these after
        # an idle timeout, and old values would be from an earlier pause
        bed = self.printer.lookup_object('heater_bed', None)
        bed_target = bed.get_status(0.).get('target', 0.) if bed else 0.
        self.gcode.run_script_from_command(
            "SET_GCODE_VARIABLE MACRO=PAUSE VARIABLE=extruder_target"
            " VALUE=%.1f\n"
            "SET_GCODE_VARIABLE MACRO=PAUSE VARIABLE=bed_target VALUE=%.1f"
            % (ctx['purge_temp'], bed_target))
        self.gcode.run_script_from_command("PAUSE_BASE")
        gcmd.respond_raw(
            "!! Colour change to slot %s failed: %s Print paused at the"
            " chute with the nozzle hot. Check slot %s (a tangle, the spool"
            " turning freely, a clean cut filament end), then Resume to try"
            " the change again." % (ctx['slot'], reason.rstrip('.') + '.',
                                     ctx['slot']))

    def cmd_CFS_CHANGE_RETRY(self, gcmd):
        # RESUME after a failed colour change: try it again from where it
        # stopped, go back over the print and leave RESUME to carry on.
        ctx = self.pending_change
        if ctx is None:
            return
        self._require_cfs(gcmd)
        self._require_actuation(gcmd)
        print_stats = self.printer.lookup_object('print_stats', None)
        state = print_stats.get_status(
            self.printer.get_reactor().monotonic()).get('state', '') \
            if print_stats is not None else ''
        if state != 'paused':
            self._clear_pending_change()
            return
        if self.print_start_transaction:
            raise gcmd.error("A CFS transaction is already active")
        mask = self.SLOT_MASKS[ctx['slot']]
        loaded = self._nozzle_has_filament() is True
        active = self._path_mask(self._measuring())
        unload = load = True
        if not loaded:
            unload = False
        elif active == mask:
            # loaded by hand: purge only
            unload = load = False
        else:
            old = {m: s for s, m in self.SLOT_MASKS.items()}.get(active)
            if old is None:
                raise gcmd.error(
                    "The nozzle has filament but the CFS selects mask"
                    " 0x%02x. Unload it, then Resume." % active)
            ctx['old_slot'] = old
        gcmd.respond_info(
            "Trying the colour change to slot %s again" % ctx['slot'])
        self.gcode.run_script_from_command(
            "M104 S%.1f" % ctx['purge_temp'])
        try:
            timings = self._change_steps(ctx, unload=unload, load=load)
        except Exception as exc:
            self.status['last_change_error'] = str(exc)[:200]
            raise gcmd.error(
                "Colour change to slot %s failed again: %s Still paused:"
                " sort out slot %s, then Resume." % (
                    ctx['slot'], str(exc).rstrip('.') + '.', ctx['slot']))
        self._clear_pending_change()
        self._change_return(gcmd, ctx, timings)
        # RESUME_BASE restores PAUSE_STATE: make that here, over the print,
        # not the chute where the pause happened
        self.gcode.run_script_from_command(
            "SAVE_GCODE_STATE NAME=PAUSE_STATE")

    def _clear_pending_change(self):
        self.pending_change = None
        self.status['change_pending'] = None

    def _flush_matrix(self):
        # The print file's flush matrix, read once per file
        sdcard = self.printer.lookup_object('virtual_sdcard', None)
        path = sdcard.get_status(0.).get('file_path') if sdcard else None
        if not path:
            return None
        try:
            key = (path, os.path.getmtime(path), os.path.getsize(path))
            if self.flush_cache is None or self.flush_cache[0] != key:
                self.flush_cache = (key, read_flush_metadata(path))
        except (OSError, IOError):
            logging.exception("k2_cfs: reading the flush matrix failed")
            return None
        return self.flush_cache[1]

    def _file_by_object(self):
        meta = self._flush_matrix()
        return bool(meta and meta.get('by_object'))

    def _by_object_full(self, length):
        return min(max(length, self.purge_extrude_length, 140.), 360.)

    def _file_purge(self, gcmd, old_slot, slot, old_tool=None, tool=None):
        # Jacob10383's _purge_plan: flush volume (mm^3) for this change from
        # the file's matrix over the filament area. The matrix is indexed by
        # the file's tools: OLD_TOOL/TOOL from the T macros, else T0-T3 as
        # slots A-D (no CFS_TOOL_MAP).
        # Returns (short purge, full purge): between like materials it is a
        # SHORT purge clamped to 30-360 mm (the load's limit; Orca asks
        # 309 mm for black to white PLA); otherwise the stock purge, made
        # longer when the file asks for more. Printing by object also gets
        # the full purge, from the matrix without a multiplier below 1 (that
        # relies on infill or a tower taking the rest): the next object's
        # first layers would show whatever is left (a real print, 11-08).
        meta = self._flush_matrix()
        matrix = meta and meta['matrix']
        src, dst = ord(old_slot) - ord('A'), ord(slot) - ord('A')
        if old_tool is not None and tool is not None:
            src, dst = old_tool, tool
        if not matrix or src >= len(matrix) or dst >= len(matrix[src]):
            gcmd.respond_info("CFS tool change: no usable flush matrix in "
                              "the print file; using the fixed purge")
            return None, None
        extruder = self.printer.lookup_object('extruder')
        area = getattr(extruder, 'filament_area', math.pi * .875 ** 2)
        by_object = meta.get('by_object')
        multiplier = max(meta['multiplier'], 1.) if by_object \
            else meta['multiplier']
        volume = matrix[src][dst] * multiplier
        length = volume / area
        slots = self.printer.lookup_object('hark_cfs_slots', None)
        records = slots.get_status(0.)['slots'] if slots is not None else {}
        old_type = (records.get(old_slot, {}).get('type') or '').upper()
        new_type = (records.get(slot, {}).get('type') or '').upper()
        if old_type and old_type == new_type and not by_object:
            short, full = min(max(length, 30.), 360.), None
        else:
            short = None
            full = self._by_object_full(length)
        gcmd.respond_info(
            "CFS tool change purge from the file's flush matrix: T%d>T%d "
            "%.0f mm^3 = %.0f mm, purging %.0f mm"
            % (src, dst, volume, length, short or full))
        return short, full

    def cmd_CFS_RUNOUT_REFILL(self, gcmd):
        self._require_cfs(gcmd)
        # Stock BOX_CHECK_MATERIAL_REFILL: the loaded slot ran out mid-print
        # and another slot holds the same filament. Klipper has already
        # paused and parked (pause_on_runout). Push the old tail through at
        # the chute, release the empty slot, load and purge the new one,
        # wipe, then RESUME. Any failure leaves the print paused, as before.
        # RESUME=0: the RESUME macro called this for a spool replaced by
        # hand, in the same slot or another; it resumes when this returns,
        # so a failure has to raise.
        resume = gcmd.get_int('RESUME', 1, minval=0, maxval=1)
        slot = gcmd.get('SLOT').upper()
        if slot not in self.SLOT_MASKS:
            raise gcmd.error("SLOT must be one of A, B, C, D")
        if gcmd.get_int('CONFIRM', 0, minval=0, maxval=1) != 1:
            raise gcmd.error("CFS_RUNOUT_REFILL requires CONFIRM=1")
        print_stats = self.printer.lookup_object('print_stats', None)
        state = print_stats.get_status(
            self.printer.get_reactor().monotonic()).get('state', '') \
            if print_stats is not None else ''
        if state != 'paused':
            raise gcmd.error(
                "CFS_RUNOUT_REFILL runs from a runout pause (state is %s)"
                % (state or "unknown"))
        if self.print_start_transaction:
            raise gcmd.error("A CFS transaction is already active")
        mask = self.SLOT_MASKS[slot]
        self.print_start_transaction = True
        try:
            self._require_actuation(gcmd)
            self._require_hot_extruder(gcmd)
            if self._nozzle_has_filament() is True:
                raise gcmd.error("the nozzle sensor still sees filament")
            # A runout low in the print pauses below purge_min_z
            self._raise_to_gate()
            self._ensure_purge_position(gcmd)
            if self.runout_push_length > 0:
                self.gcode.run_script_from_command(
                    "M83\nG1 E%.1f F300\nM400" % self.runout_push_length)
            old_mask = self._measuring().get('active_mask', 0)
            if old_mask not in (0, mask):
                # The empty slot is still selected: put the box idle
                self._best_effort_stop(old_mask)
                old_mask = self._measuring().get('active_mask', 0)
                if old_mask not in (0, mask):
                    raise gcmd.error(
                        "the CFS still selects mask 0x%02x" % old_mask)
            load_gcmd = self.gcode.create_gcode_command(
                "CFS_LOAD", "", {"SLOT": slot, "CONFIRM": "1", "CHANGE": "1"})
            self.cmd_CFS_LOAD(load_gcmd)
            if self.runout_purge_length:
                # Same material and colour: a short purge (no colour-change
                # opening push) clears the joint with the old tail
                purge_gcmd = self.gcode.create_gcode_command(
                    "CFS_PURGE", "", {
                        "CONFIRM": "1", "SHORT": "1",
                        "LENGTH": "%.1f" % self.runout_purge_length})
            else:
                purge_gcmd = load_gcmd
            self.cmd_CFS_PURGE(purge_gcmd)
            self.gcode.run_script_from_command("NOZZLE_WIPE CONFIRM=1")
            # The purge ends with a retract; push it back so the first
            # millimetres after RESUME are not thin (a visible line)
            if self.purge_retract_length:
                self.gcode.run_script_from_command(
                    "M83\nG1 E%.3f F%.3f\nM400"
                    % (self.purge_retract_length,
                       self.purge_retract_speed * 60.))
        except Exception as e:
            self._best_effort_stop(mask)
            self.status.update({
                'feed_enabled': False,
                'box_mode_code': self.BOX_MODE_IDLE,
                'box_mode': 'idle',
            })
            self.status['last_runout_refill'] = "failed: %s" % (str(e)[:80],)
            if not resume:
                raise gcmd.error(
                    "Loading slot %s failed (%s). The print stays paused: "
                    "load filament, then RESUME." % (slot, e))
            gcmd.respond_raw(
                "!! Automatic refill from slot %s failed (%s). The print "
                "stays paused: load filament, then RESUME." % (slot, e))
            return
        finally:
            self.print_start_transaction = False
        self.status['last_runout_refill'] = slot
        self._clear_runout_warning()
        if not resume:
            gcmd.respond_info("Runout: slot %s loaded and purged" % slot)
            return
        gcmd.respond_info(
            "Runout: refilled from slot %s, resuming the print" % slot)
        self.gcode.run_script_from_command("RESUME")

    def cmd_CFS_PRINT_START(self, gcmd):
        self._require_cfs(gcmd)
        self._require_print_start(gcmd)
        self._clear_pending_change()
        self._load_and_purge(gcmd, "CFS_PRINT_START")

    def cmd_CFS_CHANGE_SLOT(self, gcmd):
        self._require_cfs(gcmd)
        # The same cut/load/purge as a print start, from the screen while
        # idle. Asking for the slot already loaded just purges it.
        self._require_idle(gcmd)
        self._load_and_purge(gcmd, "CFS_CHANGE_SLOT")

    def _load_and_purge(self, gcmd, command):
        self._require_actuation(gcmd)
        if gcmd.get_int('CONFIRM', 0, minval=0, maxval=1) != 1:
            raise gcmd.error("%s requires CONFIRM=1" % command)
        slot = gcmd.get('SLOT').upper()
        if slot not in self.SLOT_MASKS:
            raise gcmd.error("SLOT must be one of A, B, C, D")
        if self.print_start_transaction:
            raise gcmd.error("CFS print-start transaction is already active")

        mask = self.SLOT_MASKS[slot]
        self._require_safe_motion(gcmd, command)
        self._require_hot_extruder(gcmd)
        filament = self._run_query('FILAMENT_SENSOR')
        slots_loaded = filament.get('slots_loaded')
        slot_index = ord(slot) - ord('A')
        if not slots_loaded or not slots_loaded[slot_index]:
            raise gcmd.error("CFS slot %s does not report filament" % slot)
        active_mask = self._path_mask(self._measuring())
        nozzle_loaded = self._nozzle_has_filament() is True

        mask_to_slot = {
            slot_mask: slot_name
            for slot_name, slot_mask in self.SLOT_MASKS.items()
        }
        restore_temp = None
        self.print_start_transaction = True
        try:
            hub = None
            if nozzle_loaded and active_mask not in mask_to_slot:
                # Feeding a new spool while another is in the nozzle can
                # leave that slot selected too (seen 10-27: mask 0x05 with C
                # in the nozzle). The hub sensor tells which slot's filament
                # is in the shared path; rewind the others home.
                hub = self._hub_mask()
                if hub in mask_to_slot and active_mask & hub:
                    stray = active_mask & ~hub
                    gcmd.respond_info(
                        "CFS selects mask 0x%02x but slot %s is in the path;"
                        " rewinding the others (mask 0x%02x)"
                        % (active_mask, mask_to_slot[hub], stray))
                    self._finish_unload(stray, report_error=False)
                    active_mask = self._measuring().get(
                        'active_mask', 0)
            if nozzle_loaded:
                active_slot = mask_to_slot.get(active_mask)
                if active_slot is None:
                    raise gcmd.error(
                        "Nozzle has filament but CFS active mask is 0x%02x"
                        " (hub 0x%02x; more than one slot selected). Pull"
                        " back the slot you fed last by hand, then retry"
                        % (active_mask, hub or 0))
                if active_mask != mask:
                    restore_temp = self._heat_for_old_filament(
                        gcmd, active_slot, slot)
                    self._move_to_cut_start()
                    unload_gcmd = self.gcode.create_gcode_command(
                        "CFS_CUT_UNLOAD", "",
                        {"SLOT": active_slot, "CONFIRM": "1"})
                    self.cmd_CFS_CUT_UNLOAD(unload_gcmd)
                    self._load_with_retries(gcmd)
                else:
                    self._start_feed(
                        gcmd, slot, require_confirm=False,
                        require_selected=True)
                    self._ensure_purge_position(gcmd)
            else:
                if active_mask:
                    # A spool pushed in by hand or an interrupted unload
                    # leaves a slot selected with nothing at the nozzle,
                    # often with its filament still in the hub. Idling alone
                    # does not clear that (10-25), so rewind the selected
                    # slot home first, then idle.
                    gcmd.respond_info(
                        "CFS still selects mask 0x%02x with the nozzle clear;"
                        " rewinding it before the load" % active_mask)
                    self._run_actuation(
                        'SET_BOX_MODE IDLE',
                        [0xff, 0x04, 0x00, self.MODE_IDLE])
                    self._finish_unload(active_mask, report_error=False)
                    left = self._measuring().get('active_mask', 0)
                    if left:
                        raise gcmd.error(
                            "CFS still selects mask 0x%02x after a rewind; "
                            "pull that slot's filament back by hand" % left)
                self._ensure_purge_position(gcmd)
                self._load_with_retries(gcmd)

            if command == "CFS_PRINT_START":
                # Cancelled during the load: no purge. The slot stays loaded,
                # as after any cancel, and the next start purges it
                self.gcode.check_start_cancel()
            self.cmd_CFS_PURGE(gcmd)
        except Exception as exc:
            self._best_effort_stop(mask)
            self.status.update({
                'feed_enabled': False,
                'box_mode_code': self.BOX_MODE_IDLE,
                'box_mode': 'idle',
            })
            if isinstance(exc, RuntimeError):
                # A bus or box status error: a readable G-code error, not
                # Klipper's "Internal error" shutdown
                raise gcmd.error(str(exc))
            raise
        finally:
            self.print_start_transaction = False
            if restore_temp is not None:
                # back to this print's temperature (START_PRINT cools for
                # the wipe and Z tap next anyway)
                self.gcode.run_script_from_command(
                    "M104 S%.1f" % restore_temp)

        self.status['last_print_start_slot'] = slot
        gcmd.respond_info(
            "CFS print start complete: slot %s loaded, purged, and armed"
            % slot)

def load_config(config):
    return K2CFS(config)
