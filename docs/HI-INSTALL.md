# Install on a Creality Hi

> **Test version.** It has been tried on one printer, with board
> CR4NU200360C21. *(The install on the printer itself has not run on a real Hi
> yet. Change this after the bench test.)* Stay with the printer for the first
> prints.

It runs on the printer's own computer. **Nothing of Creality's is replaced.**
The installer adds two folders and one line in a start file, and
[back to stock](#back-to-stock) takes a minute.

You need:

- a Creality Hi (F018) on firmware **1.1.0.79** with **root turned on**
- a computer on the same network, for copying one file and for SSH
- 300 MB free on the printer

If your printer has **automatic updates** in Creality's settings, switch them
off first ([why](#crealitys-updates)). Nothing may be printing, and the bed must be
empty. Read this through once before you start.

## 1. Install

Download `creality-hi-openklipper.zip` and copy it to the printer. Use your
printer's address for `PRINTER-IP`:

```bash
scp -O creality-hi-openklipper.zip root@PRINTER-IP:/mnt/UDISK/
```

(If `scp` does not know `-O`, leave it out.) Then log in with
`ssh root@PRINTER-IP` and unpack it:

```bash
cd /mnt/UDISK && rm -rf hi-release && python3 -m zipfile -e creality-hi-openklipper.zip hi-release
```

Let it look first. This changes nothing:

```bash
sh /mnt/UDISK/hi-release/hi/install.sh --check
```

If all checks pass, install. It restarts the printer at the end:

```bash
sh /mnt/UDISK/hi-release/hi/install.sh
```

It stops with the reason if something is not right: a print is running, a
Creality update is not finished, there is too little storage or memory, the
file is damaged, or it is not a printer it knows.

**If the power goes during the install, the printer starts as stock.** Run the
installer again.

## 2. First start

The printer starts Creality's firmware first, as always, because that wakes
the boards. Then ours takes over. Allow three minutes.

- **Mainsail: `http://PRINTER-IP:4409`**
- Fluidd stays at `http://PRINTER-IP:4408`
- The touchscreen shows Ready

Check before anything moves:

- `MOTOR_VALUES MOTOR=x` and `MOTOR_VALUES MOTOR=y` both answer
- the fan under the printer is running
- `M106 S128` starts the part fan and `M107` stops it
- nozzle and bed both read about room temperature

Anything wrong: see [If it does not start](#if-it-does-not-start).

## 3. Find your Z height

**Do not skip this. A wrong number here drives the nozzle into the bed.**

The gantry goes up to two switches at the top, and then down by a distance the
config knows. That distance is different on every printer. The test Hi's is
301.6. Yours starts at 290, which is too low on purpose.

Keep a hand on the power switch, bed empty, nozzle clean and cold:

1. Run `G28`. The head homes, the gantry goes up, then comes down, stops well
   above the bed, searches a little and stops with **"No trigger on probe"**.
   That is right for the first go.
2. In `printer-overrides.cfg`, raise `position_endstop` under `[k2_z_align]`
   by **5 at most**, run `RESTART`, and run `G28` again.
3. Repeat until the nozzle taps the bed and `G28` finishes. Never go up by
   more than 5: the search is 6.5 mm deep, so steps of 5 cannot miss the bed.
4. Run `KZ_ALIGN_MEASURE CONFIRM=1`. It goes up slowly and reports where the
   switches really are.
5. Set `position_endstop` to that number **minus 0.25**, `RESTART`, `G28`.

Measure again after any work on the gantry or the switches.

## 4. Set up your printer

1. `PROBE_ACCURACY`: the range should be under 0.02 mm.
2. `Z_TILT_ADJUST`, then `BED_MESH_CALIBRATE`.
3. `PID_CALIBRATE HEATER=extruder TARGET=220`, then
   `PID_CALIBRATE HEATER=heater_bed TARGET=60`, then `SAVE_CONFIG`.
4. `SHAPER_CALIBRATE`, then `SAVE_CONFIG`. The supplied numbers are the test
   printer's.
5. With a CFS: put your printer's cut position in `printer-overrides.cfg`,
   `cutter_cut_x` under `[k2_cfs]`. It is `cut_pos_x` at the end of Creality's
   own `printer.cfg`. Without a CFS: `cfs_fitted: False` in the same section.

Your settings go in `printer-overrides.cfg`. Updates replace
`k2-openklipper.cfg` and `on-board.cfg`, so don't edit those.

The bed is limited to 2500 mm/s², because the Hi's bed is heavy and shakes the
printer at more.

## 5. First print

Import the `orca/` profiles (Orca's own Creality Hi profiles must be there
too) and put your printer's address in the printer profile:
`http://PRINTER-IP:7125`. Print something small and stay with it.

If the first layer is too high or too low:

```ini
[gcode_macro START_PRINT]
variable_hot_z_comp: 0.02   # more = closer to the bed
```

**Files as sliced, or the spool's own settings.** When you have saved settings
for a spool (temperature, fan, pressure advance, flow), they replace the ones
in the file. To print files exactly as sliced, run `FILAMENT_OVERRIDE ENABLE=0`
once.

## Things to know

- **While paused the nozzle cools to 140 C** and `RESUME` heats it again.
  Colour changes stay hot. To stay hot always:
  ```ini
  [gcode_macro PAUSE]
  variable_pause_temp: 0
  ```
- `CFS_RUNOUT_REFILL` typed by hand needs a hot nozzle, so heat it first after
  a pause.
- **The flow watch only reports.** It says when the nozzle force stops
  following the extruder. It can be wrong, and it never pauses a print.
- **The camera** shows 10 pictures a second, shared by everyone watching. The
  Hi's computer is small: close camera pages you don't need while it prints.
- **Time-lapse** is off until you switch it on in Mainsail.

## If it does not start

The printer looks after itself here:

| What happens | What the printer does |
| --- | --- |
| Klipper stops, or Klipper or the web pages don't answer within 4 minutes | Restarts as stock, and stays stock |
| Two starts in a row were cut off, by you or a power cut, before Klipper was ready | Stays stock |
| Creality's firmware has changed since the install | Stays stock |
| A Creality update is running, stock is printing, or under 50 MB is free | Stock for this time only |
| A mistake in your settings | Stays on, so that Mainsail and the screen can show it. Correct it and press restart |

The reason is in `/mnt/UDISK/hi-openklipper/boot.log`, and the end of Klipper's
log in `last-failure.log` next to it.

To try again after it went back to stock:

```bash
touch /mnt/UDISK/hi-openklipper/boot-on && reboot
```

After a change of Creality's firmware run the installer again instead. It asks
first if it does not know the new version.

## Back to stock

Any one of these. None works while a print is running:

- **Touchscreen:** Setup (the gear), Printer, then **Back to Creality**
- **Mainsail:** `BACK_TO_STOCK CONFIRM=1` in the console
- **SSH:**
  ```bash
  sh /mnt/UDISK/hi-openklipper/app/hi/back-to-stock.sh
  ```

**If nothing else works,** remove one file over SSH, then switch the printer
off, wait ten seconds, and switch it on. SSH is Creality's own and does not
depend on ours:

```bash
rm /mnt/UDISK/hi-openklipper/boot-on
```

If stock shows an error after its restart, switch the printer off for ten
seconds. Files sliced for this firmware do not suit the stock one, so slice
again with a stock profile. After a switch back, let Creality run its own
calibration once.

To take it off the printer:

```bash
sh /mnt/UDISK/hi-openklipper/app/hi/uninstall.sh
```

Your settings stay for next time. With `--purge` they are deleted too. Print
files and time-lapse videos are never deleted.

## Creality's updates

**Switch off automatic updates.** Creality's updater runs at every start until
ours takes over, so it can begin an update in that minute or so.

- **It is only downloading when we take over:** the download stops. It installs
  from a finished file, so nothing on the printer has been changed.
- **It is already installing:** we leave the printer alone and it stays on
  stock, so the update can finish.
- **The update went through:** the printer stays on stock from then on. A new
  version can also put new programs on the boards, and ours may not know them.

Our line in the start file stays there after an update. It does nothing while
the printer is on stock.

## Updating

Do step 1 again with the new file. Your settings stay, and a copy of them as
they were is kept in `/mnt/UDISK/hi-openklipper/backups`.

## Klipper on a PC instead

[Possible, but more work](HI-PC-ROUTE.md): it needs a Linux PC that stays on
and a special USB cable.
