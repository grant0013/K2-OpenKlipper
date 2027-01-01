# K2 OpenKlipper v0.4.28-alpha.1

**Fewer "Timer too close" and "Stepper too far in past" stops, cancel works
while a print is starting, and files print with the flow you sliced.**

Most of this release comes from @mylife4aiurr's reports and testing on a K2
Plus. Thanks also to Jacob10383 and @carmanspb, whose speed-ups are in it.

## Do these after updating

- **Take out `[hark_safety] e_action: log`** if you added it (#22). It let a
  print carry on with the extruder motor off. Klipper now warns and pauses
  instead.
- **Take out `freeze_interval` under `[hark_gcwatch]`** if you set it. It
  leaked about 28 MB an hour while printing. It now does nothing.
- **Dried a reel because the max flow test called it damp?** Run
  `FLOW_CAL_STATIC` again. The test was wrong (#53).

## What behaves differently

- **Files print with the flow they were sliced with** (#52). Reel flow is off
  by default, and this update turns it off once on printers that had it on.
  The next print start says so. `REEL_FLOW ENABLE=1` turns it back on, and it
  then stays on.
- **After an extruder overcurrent, the motor is checked before you carry on**
  (#54). Resume, print start, load and unload turn it 1 mm back and forth. If
  it doesn't move, they stop and ask you to power cycle the printer. Before, a
  print could run with no filament coming out.
- **The chamber light comes on for loading and unloading** (#59).

## Fixed

- **Nozzle taps stand a short pause of Klipper** (#24). Their steps are now
  sent 0.25 s ahead, not 0.1 s.
- **Motor messages and saving small files no longer hold Klipper up** (#24).
- **Very detailed spots should pause briefly, not shut the printer down.**
  Hundreds of tiny moves could make Klipper fall behind and stop with "Stepper
  too far in past".
- **Cancel works during a print start** (#44): about a second while heating,
  after the current point in the mesh and Z tilt. Homing, a CFS load, and the
  flow and pressure advance tests finish first.
- **Unloading the rear spool frees a stuck knife** and cuts again, as the CFS
  unload does. The second cut now stops at the cutter's own end stop.
- **Plastic on the nozzle no longer stops a print start.** If the Z tap
  misses, the nozzle is cleaned and it taps once more.
- **The pressure advance test uses every step** and won't save a result that
  only worked in one direction (#23).

## New

- `MOTOR_CHECK_E` checks that the extruder motor turns. See
  [docs/MOTOR-CONTROLLER.md](docs/MOTOR-CONTROLLER.md).
- Klipper logs what held it up for 50 ms or more: `Reactor ... busy for 0.123
  with:`. If you get a timing stop, please send a klippy.log with these lines.

## How much has been tested

- **K2 Plus:** @mylife4aiurr printed ABS from the external spool on test
  branches of this code. More than 1,300 taps and none late, with no "Timer
  too close". Cancel worked while heating, purging, tilting and meshing. Rear
  spool load and unload, the light and the motor check worked too.
- **K2:** the maintainer's K2 has printed PLA and PETG with most of these
  changes, with Klipper on the printer itself. That printer also carries CFS
  changes that are not in this release, and it does not have the reel flow
  change or all of the fix for very detailed spots. **This exact version has
  not been run on it.**
- **Not seen on a real printer:** the motor check after a real overcurrent, the
  update turning reel flow off, and the nozzle cleaning after a missed tap.
- **Not tested on a K2 Plus:** anything with a CFS, and the second cut of a
  stuck knife.
- All 854 offline tests pass. A full fresh install of this version has not been
  done.

## Known problems

- **"Stepper too far in past" may not be gone** (#24). It has not come back in
  testing, but that doesn't prove it. If you see it, please post the log.
- **K2 Plus: `PA_CAL_STATIC` reads about twice too high** on at least one
  printer (#23). Use the value from a printed pattern.
- **The knife can still stick on the first cut.** It frees itself and cuts
  again.

The full list is in [CHANGELOG.md](CHANGELOG.md).

## Updating

Mainsail's Update button, the touchscreen's Machine page, or
`OKL_UPDATE CONFIRM=1`. Your settings are kept.

Alpha software on your own printer: stay near it for the first prints.
