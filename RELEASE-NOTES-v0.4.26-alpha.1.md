# K2 OpenKlipper v0.4.26-alpha.1

**A big catch-up release: K2 Plus safety fixes, safer homing and resuming,
CFS load fixes, and everything the maintainer's own K2 has been running since
November.**

**K2 Plus owners: please update.** The old Z limit let a move drive the bed
into its bottom stop without any error.

Thanks to everyone who sent logs and test results, above all @mylife4aiurr and
@typekborispav.

## What behaves differently after updating

- **Your filament settings now win over the slicer's.** The bed and nozzle
  temperatures and the fan limit saved for the loaded slot are used, whatever
  the file was sliced with, and `START_PRINT` reports both. Check your slots'
  temperatures before the first print. This works when the slicer's start
  G-code sends `TOOL=`. To print every file exactly as sliced, put this in
  printer-overrides.cfg:
  ```
  [gcode_macro _FILAMENT_PROFILE]
  variable_enabled: 0
  ```
- **Creality Cloud is switched off.** `app-server` and Creality's log uploader
  no longer run. `uninstall.sh` puts them back.
- **Home no longer measures Z again** when Z is already known, so it can't
  push the bed up into a finished print. Every print still measures it, and
  `G28 Z FORCE=1` does it by hand with the bed clear.
- **ASA, ABS and PC prints wait for a warm chamber on the K2**, up to 15
  minutes. Keep the lid shut. K2 Plus unchanged.
- **The rear spool is gripped as you push it in**, and flushes 90 mm before a
  print.
- **The chamber light comes on for every print.**

## Fixed

- **K2 Plus: the bed can't be driven into its bottom stop** (#28).
- **K2 Plus: `PA_CAL_RUN` no longer runs the nozzle into the chute** (#23). It
  asks for `XA=` and `XB=` first.
- **A false nozzle tap is refused** instead of setting Z=0 in the air (#27).
- **K2 Plus: "Stepper too far in past" at the first Z tap** (#24): the probe
  now uses Creality's own K2 Plus timing. "Timer too close" warnings during
  bed probing can still appear and are being looked at.
- **CFS: the box stops feeding as soon as the filament arrives** (#31), and a
  load that points at a loose tube is no longer retried. This is the likely
  cause of the tube being pushed out of the buffer, but it is not confirmed
  yet.
- **G28 right after a restart waits for the motors** instead of failing (#7).
- **The bed mesh reaches its first point higher up** (#14), away from the
  nozzle.
- **RESUME goes over the part, not through it.**
- **A rear spool runout loads the new spool properly** before carrying on.
- **Excluding a big object no longer stops the print** with "Timer too close".
- **Input shaper, PID and Z offset results can be saved.** `SAVE_CONFIG` and
  the touchscreen's Save used to refuse them. A saved value replaces the
  default; the same line in `printer-overrides.cfg` is commented out, with a
  backup. An old saved value in `printer.cfg` that was ignored until now will
  start to apply.
- **Light auto-off no longer switches off** while something is heating or
  moving (#17).
- **Power-loss recovery** saves without pausing the printer, and restores more
  of the print's settings.
- **Four Klipper fixes in the motion code**, including a memory error. The
  K2's own copy of that code is rebuilt with them.

## New, off unless you turn them on

- Keep the bed warm after a print for a quick reprint (#19):
  `[gcode_macro END_PRINT] variable_hold_time: 900`.
- KAMP purge line beside the part: `variable_purge_style: 'kamp'`.
- `PA_SWEEP_CAL`, a second way to measure pressure advance.
- Four optional modules, with examples in `printer-overrides.cfg.example`.

The touchscreen also gains an Objects page to skip a failed part, and shows
the time left, layer and print time when Klipper runs on another computer.

## How much has been tested

- **K2:** a stock Benchy with a filament change and a three hour OrcaSlicer
  print both finished cleanly, and the maintainer's K2 has printed with most
  of this code for weeks. On that printer Klipper runs on a separate
  computer. **Installing this version on a K2 itself has not been tried yet.**
- **K2 Plus:** @mylife4aiurr installed the merged code on the printer and
  finished a 1 h 28 min ABS print. That run also covered the Z homing, the
  reprint hold, the light auto-off and Creality Cloud staying off. It did not
  have the rebuilt motion library, which came after it.
- **The rebuilt motion library** gave exactly the same motor steps as the old
  one on a K2's own processor, but has not printed on one yet.
- **Not seen on a real printer:** the false tap refusal.

The full list is in [CHANGELOG.md](CHANGELOG.md).

## Updating

Mainsail's Update button, the touchscreen's Machine page, or
`OKL_UPDATE CONFIRM=1`. Your settings are kept.

Alpha software on your own printer: stay near it for the first prints.
