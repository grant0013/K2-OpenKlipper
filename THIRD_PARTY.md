# Third-party software and provenance

This repository combines upstream software with open K2 integration work.

## Klipper

The `klippy/` host tree is based on Klipper commit
`d7cea5bb1aca70849f28d0bb98ab1b96b9f6db65`.

Klipper is licensed under GNU GPLv3. See `COPYING` and
<https://www.klipper3d.org/>.

`harkscreen/klipper-logo.png` is the Klipper logo from the Klipper
repository (`docs/img/klipper-logo.png`), with its grey recoloured light grey
so it shows on a dark screen. It identifies the Klipper software the screen
runs on; this project is not affiliated with the Klipper project.

`klippy/chelper/c_helper.so` was cross-built from the included Klipper C
sources for the K2 platform. It is not intended to be a proprietary binary.

## Code from other Klipper projects

All GNU GPLv3.

- `preserve_gcode_state` in `klippy/extras/gcode_macro.py`: carmanspb,
  <https://github.com/carmanspb/k2-unlocked-klipper>, commit `21a7ea47`.
- `klippy/extras/gcode_shell_command.py`: Eric Callahan (Arksine), from
  <https://github.com/KalicoCrew/kalico> at `e871f9ef`, with later changes by
  Rogerio Goncalves, Clifford and the KIAUH project. Off unless you add a
  section for it: `docs/SHELL-COMMANDS.md`.
- The `fakeshutdown` stop in `klippy/mcu.py`: found by Jacob10383 in
  <https://github.com/Jacob10383/kalico>, commit `475a2b1d`.

## Speed-ups from other K2 projects

Some of the speed-ups in `klippy/` come from two other open K2 projects, both
under GNU GPLv3:

- Jacob10383's Kalico fork, <https://github.com/Jacob10383/kalico>, where they
  were first written.
- carmanspb's K2-Unlocked Klipper,
  <https://github.com/carmanspb/k2-unlocked-klipper>, which adapted them to
  mainline Klipper.

The commit messages and the comments in the code name the source commits.

## Mainsail

The bundled web client is Mainsail 2.18.2 from
<https://github.com/mainsail-crew/mainsail>. Its version information is
retained in `system/mainsail/release_info.json`.

## Moonraker compatibility

`system/moonraker-compat/update_manager.py` is a compatibility modification of
the Moonraker update manager distributed in the Creality appliance. Moonraker
is licensed under GNU GPLv3: <https://github.com/Arksine/moonraker>.

`system/moonraker-compat/timelapse.py` is moonraker-timelapse by Christoph Frei
and mainsail-crew, GNU GPLv3, with the changes named at its top:
<https://github.com/mainsail-crew/moonraker-timelapse>.

On a Creality Hi the installer makes its own copy of the Moonraker that is on
the printer and adds to the copy. Nothing of Creality's is in this project.

## Creality K2 integration

The PRTouch and K2 integration work was derived through study of GPL-covered
Creality K2 Klipper source, upstream Klipper behaviour, captured logs, and
supervised testing on owned hardware.

No proprietary Creality firmware image is intended to be distributed here.
If an included file has unclear provenance, open an issue before reusing or
redistributing it. Exact build identity is in `K2-BUILD-MANIFEST`.

## Mainsail (Hark K2 edition)

`system/mainsail/` is the build of the Hark K2 edition of Mainsail, revision 3
(based on Mainsail v2.18.2, GPLv3). It adds the CFS panel (an External spool
card on printers without a CFS; load, unload and pressure-advance calibration
from the slot dialog; printed flow and retraction tests with a picker for
the result), the control-centre dashboard, appearance settings and
movable cards. Source: https://github.com/grant0013/mainsail (branch
`hark-cfs-panel`, commit `42f0333`; revision 1 is tag `v2.18.2-hark.1`). Upstream:
https://github.com/mainsail-crew/mainsail.
