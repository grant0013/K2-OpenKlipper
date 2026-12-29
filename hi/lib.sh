# Paths and small helpers shared by the scripts in this folder. Sourced.
#
# Everything of ours is in $HOME_DIR and $PDATA. The only file outside them
# that is ever changed is /etc/rc.local: one line (rclocal.py).
#
# HI_ROOT is for the tests: a folder that stands for the printer's "/". So
# are the other HI_ names.
#
# Copyright (C) 2026  Hark Tech
# This file may be distributed under the terms of the GNU GPLv3 license.
R=${HI_ROOT:-}
UDISK=$R/mnt/UDISK
HOME_DIR=$UDISK/hi-openklipper
APP=$HOME_DIR/app                   # the program, swapped in whole
FLAG=$HOME_DIR/boot-on              # no flag = the printer stays on stock
TRIES=$HOME_DIR/boot-tries          # starts since Klipper last came up
FIRMWARE=$HOME_DIR/firmware         # Creality firmware it was installed on
BACKUPS=$HOME_DIR/backups
PDATA=$UDISK/printer_data_mainline  # settings, logs
CONF=$PDATA/config
STOCK_DATA=$UDISK/printer_data
RC_LOCAL=$R/etc/rc.local
RUN=$R/tmp/hi-openklipper
HOSTLINK_FLAG=$UDISK/hi-hostlink/boot-hostlink
STOCK_MOONRAKER=$R/usr/share/moonraker
KPY=$R/usr/share/klippy-env/bin/python
MPY=$R/usr/share/moonraker-env/bin/python
export HI_UDS=$R/tmp/klippy_uds

# Creality's firmware version and build. Their system updates keep /etc, so
# our boot line outlives an update; boot.sh compares this instead.
firmware_id() {
    v=$(fw_printenv -n version 2>/dev/null)
    [ -n "$v" ] || return 1
    b=$(sed -n "s/^DISTRIB_INFO='\(.*\)'/\1/p" "$R/etc/openwrt_release" 2>/dev/null)
    echo "$v $b"
}

# True while a Creality update of the system or of a board is running, or a
# system update was cut off and is to be carried on with at the next boot
update_running() {
    for p in swupdate mcu_util mcu_util_485; do
        [ -n "$(pidof $p)" ] && return 0
    done
    [ -n "$(fw_printenv -n swu_mode 2>/dev/null)" ]
}

free_mb() { python3 -c 'import os, sys
s = os.statvfs(sys.argv[1])
print(s.f_bavail * s.f_frsize >> 20)' "$1"; }

# Flag off, safely on the disk before anything else happens
stock_next_boot() { rm -f "$FLAG"; sync; }

# Stops the caller when a print is running or paused
refuse_while_printing() {
    s=$(python3 "$1/ask.py" print)
    case "$s" in
        printing|paused) echo "STOPPED: the printer is $s. Nothing was changed." >&2; exit 1 ;;
    esac
}
