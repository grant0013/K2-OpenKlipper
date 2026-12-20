# K2 OpenKlipper v0.4.27-alpha.1

**Files print as you sliced them again, corners come out cleaner, and the CFS
cutter can be calibrated properly.**

Thanks to @mylife4aiurr for testing on a K2 Plus, and to Jacob10383,
@ANDROID2468 and @jammydodger6996-spec for their findings.

## Do these after updating

- **Stock extruder with a CFS: run the cutter calibration.** Our installer set
  the cut 1.5 mm too shallow, and an update keeps your old number. Unload,
  home, stay with the printer, and run
  `CFS_CUTTER_CALIBRATE METHOD=STALL CONFIRM=1`. Put the number it shows in
  `cutter_cut_x` under `[k2_cfs]` in `printer-overrides.cfg`, then restart.
- **Check your pressure advance again** if you tuned it on an earlier version.
  The smoothing has changed, so the best number can change too.
- **Replaced your hotend?** With the printer cold, the nozzle and bed should
  read within a few degrees of each other. If they don't, read "Replaced
  hotends" in [docs/INSTALL.md](docs/INSTALL.md#replaced-hotends) before
  heating it.

## What behaves differently

- **Temperatures and part fan come from the sliced file** (#43). The last
  version let the loaded slot's saved settings replace them. To have that
  back, put this in `printer-overrides.cfg`:
  ```
  [gcode_macro _FILAMENT_PROFILE]
  variable_enabled: 1
  ```
- **The warm-chamber wait for ASA, ABS and PC has its own switch**,
  `variable_chamber_warmup` in the same section. It is on for the K2, even if
  you had set `variable_enabled: 0`. The K2 Plus still doesn't wait unless you
  set it up.
- **Pressure advance smoothing is back to Creality's 0.038.** Our 0.06 left
  PETG corners bulging.
- **A temperature reading out of range now stops the printer** and turns its
  heaters off. Before, it was only logged.

## Fixed

- **Fan commands no longer hold up a print on the K2's own computer.** A file
  with many of them could stop with "Stepper too far in past".
- **The cutter calibration now finds the end stop**, the way Creality's does.
- **A cutter knife stuck in the filament frees itself** and cuts again. If it
  can't, the change stops with the filament still loaded.
- **Installing and updating work with the USB drive unplugged.**
- **K2s without the bottom bed sensor are refused** by the installer and the
  updater. The bed could have kept driving down on them.

## New

- `END_HOLD_CANCEL` stops the reprint hold and leaves the heaters on, and the
  hold counts down in the console (#36, #40).
- Guides: [the Phaetus DXC2 extruder](docs/PHAETUS-DXC2.md), and
  [a Raspberry Pi inside the K2](docs/EXTERNAL-HOST.md) (#33).

## How much has been tested

- **K2:** the maintainer's K2 has printed with these changes, with Klipper
  running on the printer itself. That includes a Benchy with 1,249 fan
  commands, which had stopped twice before the fix. A long PETG print was still
  running, four hours in, when this was released. That printer also carries
  CFS changes that are not in this release, so this exact version has not been
  run on it.
- **K2 Plus:** @mylife4aiurr ran the code up to 18 December. A print kept its
  sliced temperatures and the chamber wait worked. **The cutter changes and
  the new smoothing came after that and have not been tried on a K2 Plus.**
- **Corners:** compared on one K2, with one PETG.
- **Not seen on a real printer:** the stop on a faulty temperature sensor, and
  the installer's check for the missing bed sensor. A full fresh install of
  this version has not been done either.

## Known problems

- **The knife can still stick on the first cut.** On our K2 it did so at every
  depth we tried, and freed itself each time. We suspect a worn blade.
- **K2 Plus: "Timer too close" warnings during bed probing** are still there
  (#24). We have not found the cause yet.

The full list is in [CHANGELOG.md](CHANGELOG.md).

## Updating

Mainsail's Update button, the touchscreen's Machine page, or
`OKL_UPDATE CONFIRM=1`. Your settings are kept.

Alpha software on your own printer: stay near it for the first prints.
