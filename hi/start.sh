#!/bin/sh
# Stops Creality's programs and starts ours. Called by boot.sh, which has
# made sure that stock has woken the boards. Nothing here outlives a reboot.
#
# Copyright (C) 2026  Hark Tech
# This file may be distributed under the terms of the GNU GPLv3 license.
HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
. "$HERE/lib.sh"
PIN0="python3 $HERE/pin.py 0"       # everything but Klipper
PIN1="python3 $HERE/pin.py 1"       # Klipper

# The watchdog first, then the programs that use the boards, the screen or
# Creality's cloud. Wi-Fi, sound and SSH stay Creality's.
killall Monitor 2>/dev/null
killall master-server upgrade-server display-server app-server log_main 2>/dev/null
"$R"/etc/init.d/klipper stop >/dev/null 2>&1
"$R"/etc/init.d/klipper_mcu stop >/dev/null 2>&1
"$R"/etc/init.d/moonraker stop >/dev/null 2>&1
n=0
while :; do
    left=$(python3 "$HERE/ask.py" running /usr/share/klipper/klippy/klippy.py)
    [ -z "$left" ] && break
    n=$((n + 1))
    [ $n -eq 10 ] && kill -9 $left 2>/dev/null
    [ $n -lt 15 ] || { echo "stock Klipper does not stop"; exit 1; }
    sleep 1
done
rm -f "$HI_UDS"

mkdir -p "$RUN" "$PDATA/logs" || exit 1
$PIN1 0 "$KPY" "$APP/klippy/klippy.py" "$CONF/printer.cfg" \
    -l "$PDATA/logs/klippy.log" -a "$HI_UDS" >/dev/null 2>&1 &
echo $! > "$RUN/klippy.pid"
echo "Klipper started, process $(cat "$RUN/klippy.pid")"

# Creality's Moonraker (our copy of it) on the port stock uses, so that
# Fluidd on :4408, the slicers and the screen keep their address
HOME=$UDISK $PIN0 2 sh -c "while :; do '$MPY' '$APP/moonraker/moonraker.py' \
    -d '$PDATA' -c '$CONF/moonraker.conf' -l '$PDATA/logs/moonraker.log'; \
    sleep 5; done" >/dev/null 2>&1 &
echo $! > "$RUN/moonraker.pid"

# Mainsail on :4409. Creality's own web server is left alone.
$PIN0 0 nginx -c "$HERE/nginx.conf" || echo "Mainsail's web server did not start"

# The touchscreen and the camera
$PIN0 0 sh "$APP/harkscreen/start.sh"
$PIN0 0 sh "$APP/harkcam/start.sh"
exit 0
