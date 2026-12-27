# Installing K2 OpenKlipper (step by step)

This puts open-source Klipper, an open strain-gauge probe driver, the CFS and
the closed-loop motors on a Creality K2, with Mainsail as the web interface and
Hark Screen on the touchscreen. It installs **next to** Creality's firmware:
nothing of Creality's is deleted, every system file it changes is backed up
first, and one command puts the printer back to stock.

> **Status: alpha.** Developed and used daily on one K2 Combo (model F021,
> Creality firmware 1.1.7.0) for real print jobs. It has not been tested on
> other K2s yet. Read "Before you start", and keep a way back (the uninstall
> command below) in mind.

## Before you start

| You need | Notes |
| --- | --- |
| A Creality **K2 or K2 Combo** (model F021) | K2 Pro (F012) and K2 Plus (F008) are untested; the installer refuses them unless you force it |
| The bottom bed sensor | A K2 version without it exists (`structure_version` 1, in Creality's firmware from 1.1.8.9). It isn't supported yet: step 4 stops on it, and `OKL_FORCE=1` does not skip that. To see yours: `get_sn_mac.sh structure_version` (0 is fine) |
| Creality firmware **1.1.7.0** | Other versions may work; the installer tells you which you have |
| The printer on your network (Wi-Fi or cable) | and a Windows PC or Mac on the same network |
| About 15 minutes | and no print running |

It is your printer and your risk. The open stack is not made or supported by
Creality, and **modifying the printer's software may void Creality's
warranty**: check your warranty terms before installing. Uninstalling returns
the software to stock. While it is installed, Creality's own updates are switched off (an
update wiped an earlier install), so undo it first if you want a Creality
update.

## 1. Turn on root access on the printer

1. On the printer's touchscreen open **Settings** and scroll down to
   **Root account information**.
2. Read the warning, tick the box, wait for the 30-second countdown and press
   **OK**.
3. Write down the **password** it shows. The user name is `root`. (Many K2s show
   `creality_2024`, but use whatever yours shows.)

## 2. Find the printer's IP address

On the touchscreen: **Settings > Network**. It looks like `192.168.1.57`. Below,
replace `PRINTER-IP` with it.

## 3. Connect to the printer

- **Windows 10/11:** press Start, type `PowerShell`, open it.
- **Mac:** open **Terminal** (Applications > Utilities).

Type this and press Enter:

```sh
ssh root@PRINTER-IP
```

The first time it asks `Are you sure you want to continue connecting`: type
`yes` and press Enter. Then type the root password (nothing shows while you
type) and press Enter. You are in when the prompt ends in `root@...:~#`.

## 4. Check the printer (changes nothing)

Copy this whole line, paste it into the window and press Enter:

```sh
python3 -c "import urllib.request as u; open('/tmp/install.sh','wb').write(u.urlopen('https://raw.githubusercontent.com/grant0013/K2-OpenKlipper/main/install.sh').read())" && sh /tmp/install.sh --check
```

It prints your model, Creality firmware version, free space and print state,
then asks **which extruder is fitted**: `1` for the stock Creality extruder,
`2` for a Phaetus DXC2. The DXC2 needs longer pulls after each filament cut
(Phaetus' K2 instructions) and a deeper cut, so the answer sets those two
values. If you have one, read [what we found with ours](PHAETUS-DXC2.md). For the stock extruder it uses your printer's own Creality cutter
calibration. A CFS needs no question: it is found at every start, and
without one the printer uses the rear spool holder (see
[Printers without a CFS](#printers-without-a-cfs)). It ends with `Checks passed. Nothing was changed`. If it says `STOPPED:`, the
line after it says why (for example a print is running, or less than 200 MB is
free: delete old G-code files or timelapses on the printer).

## 5. Install

```sh
sh /tmp/install.sh
```

It asks the extruder question again (answer the same). To answer it in
advance, run it as `OKL_EXTRUDER=stock sh /tmp/install.sh` (`dxc2` for a
DXC2).

It downloads the open stack (about 5 MB), backs up the files it changes to
`/mnt/UDISK/openklipper-backups/<date>`, installs, and starts it. It takes a minute or two. The touchscreen switches to Hark Screen, and the last lines show the
Mainsail address:

```
==> Done.
    Mainsail:   http://PRINTER-IP:4409/
```

Open that address in your browser. Mainsail should show **Printer is ready**.
From now on the open stack starts by itself 30 seconds after every power-on.

## 6. Set up OrcaSlicer

K2 OpenKlipper comes with a ready-made OrcaSlicer printer profile. It builds
on Creality's own profile and changes only the start G-code, the
filament-change G-code and the connection.

1. In OrcaSlicer, add Creality's printer if it is not there yet: **Creality
   K2** or **Creality K2 Plus**, 0.4 nozzle (printer list > Add/Remove
   printers). The profile builds on it and does not import without it.
2. Download the profile for your printer:
   [Creality K2 OpenKlipper.json](../orca/Creality%20K2%20OpenKlipper.json) or
   [Creality K2 Plus OpenKlipper.json](../orca/Creality%20K2%20Plus%20OpenKlipper.json)
   (on GitHub, open it and press the download button, "Download raw file").
3. **File > Import > Import Configs**, pick the file. "Creality K2
   OpenKlipper" (or K2 Plus) is now in the printer list: select it.
4. Click the Wi-Fi icon next to the printer name and replace `PRINTER-IP`
   with your printer's IP address, keeping `:7126`. **Test**, then **OK**.

That is all. Prefer to set it up by hand, or an older OrcaSlicer that does
not import it? Start from Creality's profile for your printer, then in
**Printer settings**:

1. **Machine G-code > Machine start G-code**, replace everything with:

   ```gcode
   START_PRINT EXTRUDER_TEMP=[nozzle_temperature_initial_layer] BED_TEMP=[bed_temperature_initial_layer_single] TOOL=[initial_no_support_extruder] TOWER_X={wipe_tower_x[0]} TOWER_Y={wipe_tower_y[0]} TOWER_W={if enable_prime_tower}[prime_tower_width]{else}0{endif}
   M400
   T[initial_no_support_extruder]
   M204 S2000
   M83
   ```

2. **Multimaterial > Change filament G-code**, replace everything with:

   ```gcode
   SET_GCODE_VARIABLE MACRO=_CFS_TC VARIABLE=next_purge VALUE={flush_length}
   G90
   G1 Z{max(z_after_toolchange, 0.6)} F600
   ```

   and leave **Purge in prime tower** off.

3. **Connection** (the Wi-Fi icon next to the printer name): host type
   **Octo/Klipper**, address `http://PRINTER-IP:7126` (note **7126**, not 7125).

Save the printer profile under a new name, for example "K2 OpenKlipper". The
reasons for each line are in [config/ORCA-K2-PROFILE.cfg](../config/ORCA-K2-PROFILE.cfg).

### Filament sync with OrcaSlicer

Orca can read what is loaded in each CFS slot and pick the filament for you.
On stock firmware it gets this from Creality's own service on the printer,
which K2 OpenKlipper switches off, so set Orca up to ask Moonraker instead:

1. In the same **Connection** dialog, check **Printer Agent** is **Moonraker**
   (the imported profile sets it; Orca's own K2 profiles default to Creality
   Print). It is an advanced option: switch Orca to Advanced mode if you do
   not see it.
2. In the **Device** tab, make sure the K2 is the selected printer. With more
   than one printer, Orca syncs whichever one is selected there.
3. Set each slot's filament on the printer (Mainsail's CFS panel, or the
   touchscreen), then press the **sync** button in the Filament section of
   Orca's sidebar.

What comes across, per slot:

| | OrcaSlicer 2.5.0-beta or newer | Older versions |
|---|---|---|
| Material and colour | yes | yes |
| Filament preset | Creality's own Orca preset for Creality filaments (Hyper PLA becomes "Hyper PLA @K2-all"), also for a custom filament based on one; Generic &lt;type&gt; for other brands | Generic &lt;type&gt; |

Your own per-slot changes (pressure advance, flow, temperatures) stay on the
printer: Orca uses its preset's values when it slices, and the printer applies
the slot's pressure advance at print start. Without a CFS, the rear spool
syncs as slot 1.

The slot's flow ratio is not used unless you ask for it: files print with the
flow they were sliced with. To print with each slot's saved flow ratio
instead, run `REEL_FLOW ENABLE=1`, or pick **Reel's calibrated** under **Flow**
in the touchscreen's settings. It is remembered; `REEL_FLOW ENABLE=0` or
**Slicer's** turns it off, and `REEL_FLOW` alone says which is in use.

If Orca shows empty slots, set the slots on the printer first. If Orca cannot
connect after a restart of Orca, check the address in **Connection** still
ends in `:7126` (older Orca versions dropped the port after the first
connection).

## 7. First print

**Before the first heat**, with the printer cold, compare the nozzle and bed
temperatures in Mainsail. They should be within a few degrees of each other.
If they are not, don't heat the nozzle: see
[Replaced hotends](#replaced-hotends).

1. In Mainsail, check the **CFS** panel shows your loaded slots. Set each slot's
   filament with its edit button (material, colour).
2. Print something small first, a calibration cube in PLA. `START_PRINT` heats
   up, homes, loads and purges the slot, cleans the nozzle, measures Z with the
   nozzle strain gauge, scrapes the nozzle on the bed strip, probes the mesh and
   prints a prime line. That takes about 5 minutes, all shown in Mainsail.
3. Watch the first layer. The printer already applies its model's own
   first-layer correction, so this is only for fine-tuning. If the lines do
   not stick (too high) or look squashed (too low), use Mainsail's **Z
   offset** buttons during the first layer, then put the total you moved in
   **`printer-overrides.cfg`** (Mainsail > Machine), like Creality's Z offset:

   ```ini
   [gcode_macro START_PRINT]
   variable_z_offset: -0.02
   ```

   (negative = nozzle closer to the bed, positive = further away; keep it to
   hundredths of a mm), save and restart. See "Your settings" below.
4. Optional: make the touchscreen your own (name, logo, colours):
   [customising the screen](SCREEN-CUSTOMISE.md).
5. Optional, per filament slot: pressure advance measured by the nozzle strain
   gauge, `PA_CAL_RUN SLOT=A` (see [PA calibration](PA-CALIBRATION.md)), and
   input shaping with `SHAPER_CALIBRATE`.

## Choosing the slots and the external spool

By default the file's filaments T0-T3 print from CFS slots A-D. To print
them from other slots without slicing again, set a map before the print
(the touchscreen's detail view does this when you press Print):

```
CFS_TOOL_MAP T0=C T1=A          ; filament 1 from slot C, filament 2 from A
CFS_TOOL_MAP T0=E               ; the whole print from the rear spool
CFS_TOOL_MAP                    ; show the map
CFS_TOOL_MAP RESET=1            ; back to A-D
```

- A slot is `A`-`D` (also `1A`-`1D`, or Creality's slot numbers `1`-`4`) or
  `E`. Slot ids leave room for chained CFS boxes, as Creality numbers them
  (T1A..T4D): `2A`-`4D` and `5`-`16` are recognised but refused for now,
  since the driver addresses one box. `printer.hark_cfs_slots.map_targets`
  lists the ids this printer takes, `map_tools` its tools.
- Tools not named keep A-D. Two filaments can share a slot (no change
  between them). `T0=AUTO` drops one entry; `RESET=1` with tools replaces
  the whole map. `FILE=<path>` sets it for that file only: another file
  printing ignores it.
- It holds for the next print and is cleared when that print ends (done,
  cancelled, or stopped by an error), and by a restart unless a power-loss
  resume of that print is waiting. It cannot be changed while printing.
  START_PRINT prints the map in the console when it is not A-D.
- `printer.hark_cfs_slots.tool_map` gives the slot each tool prints from
  now, `tool_map_set` / `tool_map_file` what was set.

**The external spool with a CFS fitted** (`E`, the rear spool holder): the
CFS cannot feed while the rear spool is in the toolhead, so, like Creality's
firmware, a print uses one or the other. Mapping any filament to `E` prints
every filament from it (in one colour); mixing `E` with CFS slots is
refused. Before the print:

1. `LOAD_FILAMENT SLOT=E`: if a CFS slot is in the toolhead, it is cut and
   rewound into the CFS first, and the command stops and asks you to push
   the rear spool in from the back until it stops at the extruder.
2. `LOAD_FILAMENT SLOT=E` again: heats, feeds and purges the spool at the
   chute (as without a CFS).
3. Start the print. START_PRINT checks, before heating, that no CFS slot is
   loaded and the toolhead sensor sees filament; the box stays idle and the
   spool is primed at the chute. Slot `E`'s record (pressure advance, flow,
   retraction, temperatures) is used. A runout pauses for a new spool
   (`UNLOAD_FILAMENT SLOT=E`, `LOAD_FILAMENT SLOT=E`, `RESUME`); there is no
   CFS refill. After the print, `UNLOAD_FILAMENT SLOT=E` unloads the spool,
   before loading a CFS slot again (a CFS load refuses while it is in).

Not yet tried on a real printer with a CFS: whether the rear spool's path
into the toolhead is clear once the CFS has rewound its slot, on the K2 and
the K2 Plus. Creality's own firmware prints from the spool holder with the
CFS connected, so the path is there; tell us on GitHub how it goes.

## Going back to stock

SSH in as in step 3, then:

```sh
sh /mnt/UDISK/k2-mainline-20260729-v62/uninstall.sh
reboot
```

That stops the open stack starting at boot, puts back every system file from
the install backup (Creality's app services, nginx, Moonraker) and restarts
Creality's services. Your G-code files are not touched, and the open-stack
files stay on the printer so `install.sh` can bring it back. To delete them as
well: `sh /mnt/UDISK/k2-mainline-20260729-v62/uninstall.sh --purge`.

## Your settings

The configuration is two files in Mainsail's **Machine** page:

- **`k2-openklipper.cfg`**: the open-stack configuration. It is managed:
  replaced from the installed version on every start and every update, so
  never edit it.
- **`printer-overrides.cfg`**: your printer's own settings, loaded last so they
  win. Updates never touch it. To change a setting, repeat its section header
  with only the options you want to change, for example
  `[gcode_macro START_PRINT]` and `variable_z_offset: -0.02`. The installer
  puts your extruder settings here.

## Updates

New versions come from this project's **GitHub releases**: versions tested on
a K2 before they are released, never unreleased work. When one is out:

- Mainsail shows a **K2 OpenKlipper update** dialog (while the printer is idle)
  with **Update now**, and
- the touchscreen's **Machine** page shows an **Update** row you can tap.

Or from Mainsail's console: `OKL_UPDATE_CHECK` to check, `OKL_UPDATE CONFIRM=1`
to install. Over SSH: `sh /mnt/UDISK/k2-mainline-20260729-v62/install.sh --update`.

An update keeps `printer-overrides.cfg`, your touchscreen theme, CFS slot data
and Mainsail settings, backs up first, and restarts Klipper (about 2 minutes).
It is refused while printing. A printer installed before v0.3.0 has its
settings moved into `printer-overrides.cfg` on the first update.

## Creality firmware updates

While K2 OpenKlipper is installed, Creality's updater is switched off: a
Creality update once wiped an earlier install. To update Creality's firmware
safely:

```sh
sh /mnt/UDISK/k2-mainline-20260729-v62/creality-update.sh
```

It saves your settings to the G-code folder (`okl-settings-backup-<date>.tar.gz`,
also downloadable from Mainsail), puts the printer back to stock, and tells you
the next steps: reboot, update from the touchscreen as usual, then run the
install command (steps 3 to 5) again. The installer finds the backup and
restores your settings.

## What the installer changes

| Where | Change |
| --- | --- |
| `/mnt/UDISK/k2-mainline-20260729-v62` | The open stack (Klipper, K2 modules, configs, scripts) |
| `/mnt/UDISK/printer_data_mainline` | Its settings and logs (shares the stock G-code folder) |
| `/mnt/UDISK/mainsail-mainline`, `harkscreen`, `harkcam` | Web interface, touchscreen app, camera stream |
| `/etc/init.d/app` | Edited in place: master-server, Monitor, upgrade-server and app-server are removed from its start list (the first two would fight Klipper for the printer, upgrade-server would allow an OTA, and app-server is the Creality Cloud client, see below). Nothing else in Creality's file changes |
| `/etc/rc.local` | One line: start the open stack 30 s after boot while `/mnt/UDISK/.system/boot-mainline` exists |
| `/etc/nginx/nginx.conf` | Adds Mainsail on port 4409; Creality's Fluidd page on 4408 now talks to the open stack too. No access logs (they live in RAM) |
| Moonraker | A second instance on port 7126; the stock one on 7125 is switched off |

All of these are backed up in `/mnt/UDISK/openklipper-backups/` first. Nothing
is flashed: the printer's control boards keep Creality's firmware, and motor
settings are only ever written to RAM, so a power cycle restores them.

## Replaced hotends

The K2 ships with a nozzle temperature sensor of about 260K (its resistance in
ohms at room temperature), and this project is set up for that. Some
replacement hotends have a 100K sensor instead. We have had both kinds from
the same Amazon seller, so the listing does not tell you which you have.

With a 100K sensor on the 260K settings, the cold nozzle reads about 40-50 C
in a normal room, and a print runs about 35 C colder than it shows. To be
sure, measure the disconnected sensor at room temperature: roughly 100k or
260k ohms.

**Only for a 100K sensor**, put this in `printer-overrides.cfg` before heating
the nozzle, then restart:

```ini
[thermistor k2_nozzle_thermistor]
temperature1: 25
resistance1: 98633
temperature2: 220
resistance2: 377
temperature3: 320
resistance3: 73
```

Check that the cold nozzle and bed now agree, then run
`PID_CALIBRATE HEATER=extruder TARGET=220` and `SAVE_CONFIG`.

**Never use this with a 260K sensor, and remove it if you fit one later.** The
nozzle would run about 40 C hotter than it shows. The sign is a cold nozzle
that reads far below room temperature. Don't go by the table in Creality's
`printer.cfg` either: on one K2 it was the 100K one with a 260K sensor fitted.

## Troubleshooting

- **Colour-change cuts are incomplete** (the CFS reports it cannot pull the
  filament back, or a strand stays in the extruder): the cutter does not go in
  far enough, or the blade is worn. Unload, home, and run
  `CFS_CUTTER_CALIBRATE METHOD=STALL CONFIRM=1` from the console, staying with
  the printer: it pushes the cutter up to 46 times and takes about a minute
  and a half. Put the number it shows in `cutter_cut_x` in
  `printer-overrides.cfg`, save, and restart. Do it again after changing the
  blade or the extruder.

- **Mainsail says Klipper is not ready, or homing fails after a restart:**
  power the printer off and on. Klipper restarts without a power cycle can leave
  the motor controllers unhappy.
- **The touchscreen is blank or shows the Creality logo after boot:** wait a
  minute (the open stack starts 30 s after boot), then refresh Mainsail.
- **Logs** for a bug report: in Mainsail, Machine > logs > `klippy.log`, plus
  `/tmp/mainline-boot.log` after a boot.
- **Want stock back quickly without uninstalling:**
  `sh /mnt/UDISK/k2-mainline-20260729-v62/switch-to-stock.sh` switches until the
  next reboot.

Bug reports and results from other K2s are very welcome:
[GitHub issues](https://github.com/grant0013/K2-OpenKlipper/issues).

## Going further

- [Run Klipper on a separate PC](EXTERNAL-HOST.md) over one USB cable, and leave
  the K2's own small computer to pass messages.
- [AI print-failure detection](../tools/ai-detect/) on that PC: a fast
  spaghetti detector plus a local vision model as a second opinion.

## Printers without a CFS

A K2 without a CFS feeds one filament from the rear spool holder. Nothing
needs setting: like Creality's firmware, K2 OpenKlipper looks for the CFS at
every start, and when none answers the console says
`No CFS found: printing from the rear spool holder` and the printer works as
below. This is `cfs_fitted: auto` under `[k2_cfs]` in
`printer-overrides.cfg`; `True` always expects a CFS (and says when it does
not answer), `False` never uses one.

Without a CFS:

- **Load and unload** with `LOAD_FILAMENT` and `UNLOAD_FILAMENT` (Mainsail's
  extruder panel shows them as Load/Unload buttons). Push the filament in
  from the back until it stops at the extruder, then `LOAD_FILAMENT` heats,
  feeds and purges it at the chute. `UNLOAD_FILAMENT` cuts it at the knife and
  pulls it back out of the gears; then pull it out from the back. Both work
  from a runout pause too, followed by `RESUME`.
  If the knife sticks in the filament, the unload frees it and cuts once
  more; if it sticks again, it stops with the filament still loaded: check
  the blade.
- **Printing**: slice for one filament (T0). The print start primes the spool
  at the chute. A file that asks for T1-T3 stops with a message, unless those
  filaments are mapped to the spool (`CFS_TOOL_MAP T1=E`, or Print on the
  touchscreen, which does it): then they all print from it, in one colour.
- **Filament settings**: the external spool has its own record, slot `E`
  (pressure advance, flow, retraction, temperatures), edited in the External
  spool card in Mainsail or on the touchscreen, or with
  `CFS_SLOT_SET SLOT=E ...`. OrcaSlicer sees it as the first filament.
  `PA_CAL_STATIC` and `PA_CAL_RUN` use slot E by default.
- **Runout** pauses the print and says to load a new spool. `RESUME` will not
  carry on with no filament at the toolhead.
- Mainsail shows an External spool card in place of the CFS card, and the
  touchscreen an External spool page in place of the CFS page, with the same
  filament editing, load/unload and pressure-advance calibration.
- A CFS unplugged or plugged in while the printer is idle is noticed within
  about 30 seconds, with no restart, as on Creality's firmware.

With `cfs_fitted: True` and a CFS that does not answer (cable, power), the
console says so at startup, and print starts and CFS loads stop before
heating anything, with the same hint.

## Creality Cloud

K2 OpenKlipper switches Creality Cloud off. Creality's `app-server` (the
cloud client: an MQTT link to Creality's servers) is taken out of the boot
list, and `log_main` (Creality's log uploader, which also sends to a
hard-coded address, so DNS blocking alone does not stop it) is stopped at
install and at every start. Without `master-server` the Creality Cloud app
could not run the printer anyway. Use Mainsail, Fluidd or OrcaSlicer on your
network instead. `uninstall.sh` puts Creality's original start list back,
cloud included. Older installs: run `install.sh --update` (issue #32).
