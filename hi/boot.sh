#!/bin/sh
# Every boot, from our line in /etc/rc.local while the flag file is there.
#
# Stock has started in full by then, which is what wakes the nozzle board.
# This waits for it, hands the boards over to our Klipper, and sees that it
# came up. Whenever something is not as expected the printer stays on stock,
# or goes back to it: see docs/HI-INSTALL.md, "If it does not start".
#
# Copyright (C) 2026  Hark Tech
# This file may be distributed under the terms of the GNU GPLv3 license.
HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
. "$HERE/lib.sh"
STOCK_WAIT=${HI_STOCK_WAIT:-240}    # seconds for stock to reach the boards
OUR_WAIT=${HI_OUR_WAIT:-240}        # seconds for ours to answer
WEB=${HI_WEB_PORT:-7125}
STEP=${HI_STEP:-2}

mkdir -p "$R/tmp" && mkdir "$RUN" 2>/dev/null || exit 0   # once per boot
LOG=$HOME_DIR/boot.log
[ -f "$LOG" ] && mv "$LOG" "$LOG.1"
exec > "$LOG" 2>&1

# The printer has no battery clock: seconds since power on say more
now() { cut -d. -f1 /proc/uptime 2>/dev/null || date +%s; }
say() { echo "$(now)s $*"; }
stay() { say "staying on stock: $*"; sync; exit 0; }
off() { say "staying on stock from now on: $*"; stock_next_boot; echo 0 > "$TRIES"; sync; exit 0; }
back() {
    say "going back to stock: $*"
    stock_next_boot
    echo 0 > "$TRIES"
    tail -n 60 "$PDATA/logs/klippy.log" > "$HOME_DIR/last-failure.log" 2>/dev/null
    sync
    reboot
    exit 1
}
say "Hi OpenKlipper $(cat "$APP/VERSION" 2>/dev/null), firmware $(firmware_id)"

# --- Reasons to leave the printer alone
[ -f "$HOSTLINK_FLAG" ] && stay "the link to a PC is switched on"
FW=$(firmware_id) || stay "cannot read the firmware version"
[ "$FW" = "$(cat "$FIRMWARE" 2>/dev/null)" ] \
    || off "Creality's firmware has changed since the install"
[ "$(free_mb "$UDISK")" -ge "${HI_BOOT_MB:-50}" ] || stay "less than 50 MB free"
N=$(cat "$TRIES" 2>/dev/null)
case "$N" in ''|*[!0-9]*) N=0 ;; esac
[ "$N" -lt 2 ] || off "the last two starts failed"
# Counted before the start, so a hang or a power cut counts too
echo $((N + 1)) > "$TRIES"
sync
[ "$(cat "$TRIES" 2>/dev/null)" = $((N + 1)) ] || stay "cannot write to the disk"
uncounted() { echo "$N" > "$TRIES"; stay "$*"; }

# --- Stock first
python3 "$HERE/ask.py" wait "$STOCK_WAIT" \
    || stay "stock did not reach the boards in $STOCK_WAIT s"
sleep "${HI_SETTLE:-5}"
update_running && uncounted "a Creality update is running or waiting to carry on"
case "$(python3 "$HERE/ask.py" print)" in
    printing|paused) uncounted "stock is printing" ;;
esac

# --- Hand over
# The updater and the watchdog go first: the one could start an update now,
# the other starts Creality's programs again.
killall Monitor upgrade-server 2>/dev/null
sleep 1
if update_running; then
    # It began in the same second. An update of the system or a board must
    # not be cut off: let it finish, then start again on stock.
    say "a Creality update has just begun: waiting for it"
    while [ -n "$(pidof swupdate mcu_util mcu_util_485)" ]; do sleep 5; done
    echo "$N" > "$TRIES"
    sync
    reboot
    exit 1
fi
sh "$HERE/start.sh" || back "the start script failed"
PID=$(cat "$RUN/klippy.pid" 2>/dev/null)

# --- Did it come up? Klipper and Moonraker both have to answer: the screen
# and the web pages need Moonraker.
UNTIL=$(($(now) + OUR_WAIT))
again=0
while :; do
    kill -0 "$PID" 2>/dev/null || back "Klipper stopped"
    S=$(python3 "$HERE/ask.py" state)
    case "$S" in
        ready|error|shutdown)
            python3 "$HERE/ask.py" web $WEB && break ;;
    esac
    [ "$(now)" -lt "$UNTIL" ] || back "Klipper is '$S' and Moonraker $(python3 "$HERE/ask.py" web $WEB && echo answers || echo does not answer) after $OUR_WAIT s"
    sleep "$STEP"
done
say "Klipper is $S, the web pages work"
# The first try can come before the boards are ready for it
while [ "$S" != ready ] && [ "$again" -lt 2 ]; do
    again=$((again + 1))
    say "trying again ($again of 2)"
    python3 "$HERE/ask.py" firmware_restart
    UNTIL=$(($(now) + ${HI_AGAIN:-30}))
    while [ "$(now)" -lt "$UNTIL" ]; do
        sleep "$STEP"
        S=$(python3 "$HERE/ask.py" state)
        [ "$S" = ready ] && break
    done
done
killall Monitor master-server upgrade-server display-server app-server 2>/dev/null
if [ "$S" != ready ]; then
    # Most likely a mistake in the settings. It stays up, so that the screen
    # and Mainsail can say what is wrong and it can be put right there.
    say "Klipper reports a problem: see Mainsail or $PDATA/logs/klippy.log"
    while [ "$S" != ready ]; do
        kill -0 "$PID" 2>/dev/null || { say "Klipper stopped"; exit 1; }
        sleep $((STEP * 5))
        S=$(python3 "$HERE/ask.py" state)
    done
fi
echo 0 > "$TRIES"
sync
say "Klipper is ready"
