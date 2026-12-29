#!/bin/sh
# Takes Hi OpenKlipper off the printer: our line in /etc/rc.local and the
# program. Your settings stay, so a later install finds them again.
#
#   sh /mnt/UDISK/hi-openklipper/app/hi/uninstall.sh
#   ... --purge       also deletes the settings, logs and backups. Print files
#                     and time-lapse videos are never deleted
#   ... --no-reboot   without the restart
#
# Copyright (C) 2026  Hark Tech
# This file may be distributed under the terms of the GNU GPLv3 license.
HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
. "$HERE/lib.sh"
PURGE=0 REBOOT=1
for a in "$@"; do
    case "$a" in
        --purge) PURGE=1 ;;
        --no-reboot) REBOOT=0 ;;
        *) echo "usage: sh uninstall.sh [--purge] [--no-reboot]"; exit 2 ;;
    esac
done
[ "$(id -u)" = 0 ] || { echo "STOPPED: run this as root" >&2; exit 1; }
refuse_while_printing "$HERE"

# The flag first: from here on the next boot is stock, whatever happens
stock_next_boot
[ -f "$FLAG" ] && { echo "STOPPED: could not remove $FLAG" >&2; exit 1; }
python3 "$HERE/rclocal.py" remove "$RC_LOCAL" \
    || echo "NOTE: our line is still in /etc/rc.local. It does nothing without the program."
# Never through a link, and never a folder with the user's own files in it
cd /
if [ $PURGE = 1 ]; then
    rm -rf "$HOME_DIR"
    if [ -d "$PDATA" ] && [ ! -L "$PDATA" ]; then
        for f in "$PDATA"/* "$PDATA"/.[!.]*; do
            [ -e "$f" ] || [ -L "$f" ] || continue
            if [ -L "$f" ]; then rm -f "$f"; continue; fi
            case "${f##*/}" in
                gcodes|timelapse)
                    rmdir "$f" 2>/dev/null || echo "Kept: $f"
                    continue ;;
            esac
            rm -rf "$f"
        done
        rmdir "$PDATA" 2>/dev/null
    fi
    echo "Hi OpenKlipper and its settings are gone."
else
    rm -rf "$APP" "$HOME_DIR/app.new" "$HOME_DIR/app.old" "$TRIES" "$FIRMWARE"
    echo "Hi OpenKlipper is gone. Your settings are still in $PDATA/config, older copies in $BACKUPS."
fi
sync
if [ $REBOOT = 1 ]; then
    echo "The printer restarts on Creality's firmware."
    (sleep 2; reboot) >/dev/null 2>&1 &
else
    echo "Switch the printer off and on to be back on Creality's firmware."
fi
