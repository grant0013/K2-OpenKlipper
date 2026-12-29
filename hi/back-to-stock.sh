#!/bin/sh
# Back to Creality's firmware: flag off, restart. Everything stays installed.
# To come back: touch /mnt/UDISK/hi-openklipper/boot-on && reboot
#   --no-reboot   only for the next time the printer is switched on
#
# Copyright (C) 2026  Hark Tech
# This file may be distributed under the terms of the GNU GPLv3 license.
HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
. "$HERE/lib.sh"
refuse_while_printing "$HERE"
stock_next_boot
[ -f "$FLAG" ] && { echo "STOPPED: could not remove $FLAG" >&2; exit 1; }
if [ "$1" = --no-reboot ]; then
    echo "Stock firmware the next time the printer is switched on."
    exit 0
fi
echo "Restarting on Creality's firmware. If it then shows an error, switch the printer off, wait ten seconds, and switch it on."
(sleep 2; reboot) >/dev/null 2>&1 &
