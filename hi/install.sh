#!/bin/sh
# Hi OpenKlipper on the Creality Hi's own computer. Run on the printer, as
# root, from the unpacked release:
#
#   sh hi/install.sh --check       looks, changes nothing
#   sh hi/install.sh               installs or updates, then asks to restart
#   sh hi/install.sh --no-reboot   same, without the restart
#   ... --yes                      answers its questions with yes
#
# TEST VERSION: tried on one printer, with board CR4NU200360C21.
#
# Nothing of Creality's is replaced. It adds /mnt/UDISK/hi-openklipper,
# /mnt/UDISK/printer_data_mainline and one line in /etc/rc.local. The flag
# file that makes the line do something is written last, so a power cut at any
# point before that leaves the printer on stock.
#
# Copyright (C) 2026  Hark Tech
# This file may be distributed under the terms of the GNU GPLv3 license.
set -e
HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
SRC=$(CDPATH= cd -- "$HERE/.." && pwd)
. "$HERE/lib.sh"
TESTED_FW=1.1.0.79
TESTED_BOARD=CR4NU200360C21
NEED_MB=${HI_NEED_MB:-300}

CHECK=0 YES=0 REBOOT=1
for a in "$@"; do
    case "$a" in
        --check) CHECK=1 ;;
        --yes) YES=1 ;;
        --no-reboot) REBOOT=0 ;;
        *) echo "usage: sh hi/install.sh [--check] [--yes] [--no-reboot]"; exit 2 ;;
    esac
done
say() { echo "==> $*"; }
die() { echo "STOPPED: $*" >&2; exit 1; }
ask() {
    [ "$YES" = 1 ] && return 0
    [ "$CHECK" = 1 ] && return 0
    printf '    Go on? [y/N] '
    read -r answer || answer=
    case "$answer" in y|Y|yes) ;; *) die "nothing was changed" ;; esac
}

# ------------------------------------------------- checks, nothing is changed
say "Checking the printer"
[ "$(id -u)" = 0 ] || die "run this as root (ssh root@<printer address>)"
case "$SRC/" in
    "$HOME_DIR"/app/*|"$HOME_DIR"/app.*) die "run it from the folder you unpacked, not from the installed copy" ;;
esac
command -v python3 >/dev/null || die "python3 not found: this is not a Creality Hi"
MODEL=$(get_sn_mac.sh model 2>/dev/null || true)
BOARD=$(get_sn_mac.sh board 2>/dev/null || true)
FW=$(firmware_id) || die "cannot read Creality's firmware version"
echo "    model ${MODEL:-unknown}, board ${BOARD:-unknown}, firmware ${FW%% *}"
[ "$MODEL" = F018 ] || die "this is only for the Creality Hi (F018)"
case "$BOARD" in
    CR4NU200360C20|CR4NU200360C21) ;;
    *) die "board ${BOARD:-unknown} is not known to work" ;;
esac
[ "$BOARD" = $TESTED_BOARD ] || {
    echo "    NOTE: only tried on board $TESTED_BOARD. Yours is $BOARD."; ask; }
[ "${FW%% *}" = $TESTED_FW ] || {
    echo "    NOTE: only tried on firmware $TESTED_FW. Yours is ${FW%% *}."
    echo "    A different one can have other programs on the printer's boards."; ask; }

update_running && die "a Creality update is running or not finished. Let it finish, restart the printer, then try again"
refuse_while_printing "$HERE"
if [ "$(python3 "$HERE/ask.py" state)" = none ]; then
    echo "    NOTE: Klipper does not answer, so it cannot say whether a print is running."; ask
fi
[ -f "$HOSTLINK_FLAG" ] && die "the link to a PC is switched on. Switch it off first: rm $HOSTLINK_FLAG"

MB=$(free_mb "$UDISK")
[ "${MB:-0}" -ge $NEED_MB ] || die "only ${MB:-0} MB free on the printer, it needs $NEED_MB MB. Delete old print files first"
MB_ETC=$(free_mb "$R/etc")
[ "${MB_ETC:-0}" -ge 1 ] || die "the system partition is full, so /etc/rc.local cannot be changed safely"
MEM=$(awk '/^MemTotal/ { print int($2 / 1024) }' "$R/proc/meminfo")
[ "${MEM:-0}" -ge 400 ] || die "only ${MEM:-0} MB of memory, it needs 400 MB"
FREE=$(awk '/^MemAvailable/ { print int($2 / 1024) }' "$R/proc/meminfo")
[ "${FREE:-0}" -ge 64 ] || die "only ${FREE:-0} MB of memory free. Restart the printer, then try again"
echo "    $MB MB of storage and $FREE MB of memory free"

[ -f "$STOCK_MOONRAKER/moonraker.py" ] || die "Creality's Moonraker is not where it should be"
"$KPY" - "$SRC/klippy/chelper/c_helper.so" <<'PY' || die "the printer's Python is not as expected"
import ctypes, sys
import cffi, greenlet, jinja2, numpy, serial, PIL
if sys.version_info[:2] != (3, 9):
    sys.exit("Python %d.%d instead of 3.9" % sys.version_info[:2])
try:
    ctypes.CDLL(sys.argv[1])
except OSError as e:
    sys.exit("the motion library does not load: %s" % e)
PY
"$MPY" -c "import tornado" 2>/dev/null || die "Moonraker's Python is not as expected"
command -v ffmpeg >/dev/null || echo "    NOTE: no ffmpeg: no camera picture and no time-lapse"
# Our own Mainsail may be running there: that is an update
if [ ! -f "$RUN/nginx.pid" ] && python3 - <<'PY'
import socket, sys
s = socket.socket()
s.settimeout(2)
sys.exit(0 if s.connect_ex(("127.0.0.1", 4409)) == 0 else 1)
PY
then die "port 4409 is in use by something else"; fi
python3 "$HERE/rclocal.py" check "$RC_LOCAL" || die "/etc/rc.local cannot be changed safely"
python3 "$HERE/files.py" verify "$SRC" || die "the release is not complete"
if [ "$CHECK" = 1 ]; then
    say "All checks passed. Nothing was changed."
    exit 0
fi

# ---------------------------------------------------------------- program
VERSION=$(cat "$SRC/VERSION")
say "Installing Hi OpenKlipper $VERSION"
mkdir -p "$HOME_DIR" "$BACKUPS"
WAS_ON=0
[ -f "$FLAG" ] && WAS_ON=1
# From here to the very end the next boot is stock
stock_next_boot
SWAPPED=0
finish() {
    code=$?
    [ $code -eq 0 ] && return
    rm -rf "$HOME_DIR/app.new"
    if [ $SWAPPED = 0 ] && [ $WAS_ON = 1 ]; then
        : > "$FLAG"; sync
        echo "The version that was installed before is unchanged and stays on." >&2
    else
        echo "The install is not finished. The printer starts on Creality's firmware." >&2
    fi
}
trap finish EXIT
trap 'exit 1' HUP INT TERM
# A swap that was cut off half way
[ -d "$APP" ] || [ ! -d "$HOME_DIR/app.old" ] || mv "$HOME_DIR/app.old" "$APP"
rm -rf "$HOME_DIR/app.new" "$HOME_DIR/app.old"
python3 "$HERE/files.py" copy "$SRC" "$HOME_DIR/app.new"
python3 "$HERE/files.py" moonraker "$STOCK_MOONRAKER" "$HOME_DIR/app.new/moonraker" \
    "$SRC/system/moonraker-compat/timelapse.py"
chmod 755 "$HOME_DIR/app.new/system/timelapse-ffmpeg.sh"
mkdir -p "$R/tmp"
sed "s|/tmp/hi-openklipper/|/tmp/hi-openklipper-test-|" "$HOME_DIR/app.new/hi/nginx.conf" > "$R/tmp/hi-openklipper-test.conf"
SAYS=$(nginx -t -c "$R/tmp/hi-openklipper-test.conf" 2>&1) || die "Mainsail's web server settings failed their test:
$SAYS"
rm -rf "$R"/tmp/hi-openklipper-test*
sync

# ---------------------------------------------------------------- settings
say "Settings in /mnt/UDISK/printer_data_mainline/config"
mkdir -p "$CONF" "$PDATA/logs"
if [ -n "$(ls -A "$CONF")" ]; then
    KEEP=$BACKUPS/config-$(date +%Y%m%d-%H%M%S)
    cp -a "$CONF" "$KEEP"
    echo "    copy of the settings as they were: $KEEP"
fi
NEW=$HOME_DIR/app.new
managed() {     # managed SOURCE NAME
    {
        echo "# MANAGED BY Hi OpenKlipper: replaced on every install and update."
        echo "# Do not edit; put changes in printer-overrides.cfg."
        echo
        cat "$1"
    } > "$CONF/$2.okl-new"
    mv "$CONF/$2.okl-new" "$CONF/$2"
}
managed "$NEW/config/mainline_stage2_hi.cfg" k2-openklipper.cfg
managed "$NEW/hi/on-board.cfg" on-board.cfg
if [ ! -f "$CONF/printer-overrides.cfg" ]; then
    cp "$NEW/host/hi/printer-overrides.cfg.example" "$CONF/printer-overrides.cfg"
    echo "    printer-overrides.cfg is new: the Z height starts low, at 290"
fi
if ! grep -q '^\[include on-board.cfg\]' "$CONF/printer.cfg" 2>/dev/null; then
    SAVED=$(sed -n '/^#\*# <-* SAVE_CONFIG -*>/,$p' "$CONF/printer.cfg" 2>/dev/null || true)
    {
        echo "# Creality Hi, Klipper on the printer's own computer."
        echo "# Put your changes in printer-overrides.cfg."
        echo "[include k2-openklipper.cfg]"
        echo "[include on-board.cfg]"
        echo "[include printer-overrides.cfg]"
        [ -z "$SAVED" ] || { echo; echo "$SAVED"; }
    } > "$CONF/printer.cfg.okl-new"
    mv "$CONF/printer.cfg.okl-new" "$CONF/printer.cfg"
fi
grep -q '^# Hi OpenKlipper, on the printer' "$CONF/moonraker.conf" 2>/dev/null \
    || cp "$NEW/hi/moonraker.conf" "$CONF/moonraker.conf"
if [ ! -f "$CONF/harkscreen.cfg" ]; then
    cp "$NEW/hi/harkscreen.cfg" "$CONF/harkscreen.cfg"
elif grep -q '^[[:space:]]*moonraker[[:space:]]*:' "$CONF/harkscreen.cfg" \
        && ! grep -q '^moonraker: http://127.0.0.1:7125$' "$CONF/harkscreen.cfg"; then
    sed 's|^[[:space:]]*moonraker[[:space:]]*:.*|moonraker: http://127.0.0.1:7125|' \
        "$CONF/harkscreen.cfg" > "$CONF/harkscreen.cfg.okl-new"
    mv "$CONF/harkscreen.cfg.okl-new" "$CONF/harkscreen.cfg"
    echo "    harkscreen.cfg: the screen now asks this printer, not a PC"
fi
[ -f "$CONF/harkcam.cfg" ] || cp "$NEW/harkcam/harkcam.cfg.example" "$CONF/harkcam.cfg"
# The same print files as stock
mkdir -p "$STOCK_DATA/gcodes"
if [ -d "$PDATA/gcodes" ] && [ ! -L "$PDATA/gcodes" ]; then
    rmdir "$PDATA/gcodes" 2>/dev/null || echo "    NOTE: $PDATA/gcodes is a folder of its own and stays as it is"
fi
[ -e "$PDATA/gcodes" ] || ln -sfn /mnt/UDISK/printer_data/gcodes "$PDATA/gcodes"
sync

# ---------------------------------------------------------------- switch on
SWAPPED=1
[ ! -d "$APP" ] || mv "$APP" "$HOME_DIR/app.old"
mv "$HOME_DIR/app.new" "$APP"
sync
[ -f "$BACKUPS/rc.local" ] || cp -p "$RC_LOCAL" "$BACKUPS/rc.local"
python3 "$HERE/rclocal.py" add "$RC_LOCAL"
echo "$FW" > "$FIRMWARE"
echo 0 > "$TRIES"
rm -rf "$HOME_DIR/app.old"
sync
: > "$FLAG"
sync
trap - EXIT

say "Installed. After a restart the printer runs Hi OpenKlipper."
cat <<'TXT'
    BEFORE YOU HOME Z: read "Find your Z height" in docs/HI-INSTALL.md.
    A wrong number drives the nozzle into the bed.
    Mainsail:       http://<printer address>:4409
    Back to stock:  sh /mnt/UDISK/hi-openklipper/app/hi/back-to-stock.sh
TXT
[ "$REBOOT" = 1 ] || { echo "    Restart the printer when you are ready."; exit 0; }
if [ "$YES" = 0 ]; then
    printf '    Restart now? [y/N] '
    read -r answer || answer=
    case "$answer" in y|Y|yes) ;; *) echo "    Restart the printer when you are ready."; exit 0 ;; esac
fi
sync
reboot
