# Phaetus DXC2 extruder on the K2: what we found

The DXC2 is sold as an upgrade for the K2's extruder. The K2 used to develop
K2 OpenKlipper ran one for months, then went back to Creality's extruder on
19 December 2026. This page is for owners who have one and see failed colour
changes, and for anyone deciding whether to fit one.

**In short:** on our unit, colour changes were unreliable for mechanical
reasons that firmware could only work around. For CFS colour printing we
recommend the stock extruder.

> **This is one unit, and an early one.** It was bought while the DXC2 was
> still in development. Phaetus may have changed the design since, and yours
> may behave differently. If it does, please open an issue and tell us.

## What went wrong

| | DXC2 (our unit) | Stock extruder |
|---|---|---|
| Filament sensor after an unload | Often stayed on with no filament there | Cleared after all 6 unloads counted on 19 December |
| Knife sensor | Never changed, in a cut or pushed by hand | Works |
| Filament pulled back after each cut | 70 mm (Phaetus' instructions) | 40 mm |

**The filament sensor stuck on.** This was the biggest problem. The sensor
pin's spring is weak, and the pin can stay pressed after the filament has
gone. The printer then believes the old filament is still in the head and
stops the colour change.

- In one 16-change print, 4 changes paused the printer. This sensor caused 3.
- Cleaning the sensor did not cure it.
- It happened on our firmware and on Creality's, where it shows as error 2863
  (key863).

**The knife sensor never worked.** The knife's magnet was fitted the opposite
way round to the stock one, so the printer could not tell whether the knife
had come back after a cut.

**Cuts got worse over time.** In October it needed a deeper cut than our
setting at the time (X-8.0 instead of X-7.6) to stop leaving filament half
cut. By December, changes were failing again, and cutting deeper still (X-8.4,
then X-8.8) did not help. We suspected a worn blade or drag in the filament
path, but did not prove which.

## What we do not blame it for

- **Vibration.** The input shaper test gave one clean peak in each direction,
  the same shape with both extruders (X 55.6 and Y 45.6 Hz with the DXC2,
  57.8 and 46.8 Hz with the stock one).
- **Bulging corners.** That was our own pressure advance smoothing setting,
  now fixed. See [PA-CALIBRATION.md](PA-CALIBRATION.md).
- **Knife jams after the swap.** The stock extruder's first cuts have jammed
  too, but with the DXC2's old blade fitted in it. A new stock blade has not
  been tried yet.

**Not settled: pressure advance readings.** The head is held on by magnets,
and we wondered whether it moves as filament is pushed through. Three tests in
a row differed by 0.009 with the DXC2 and 0.004 with the stock extruder. The
filament and its path were different, so this is a hint, not a result.

## If you have a DXC2

- Choose **Phaetus DXC2** when the installer asks. It sets the longer pull and
  the deeper cut.
- If a change stops with "nozzle sensor still detects filament", the pin may
  be stuck with no filament there. K2 OpenKlipper already shakes the head and
  pushes filament through to free it before it stops, but that does not always
  work. Look in the head before you resume.
- Watch the rewind time in the log. About 13-17 s is a clean cut. 24 s or more
  means the filament is dragging: check the blade.

## Going back to the stock extruder

1. Fit a **new stock blade** too. Do not reuse the DXC2's.
2. In `printer-overrides.cfg`, under `[k2_cfs]`, set `unload_pull_length: 10`
   and `cutter_cut_x: -7.6`, then restart.
3. This step needs a version newer than v0.4.26-alpha.1. With no filament loaded, home the printer, stay with it and run
   `CFS_CUTTER_CALIBRATE METHOD=STALL CONFIRM=1`. Put the number it gives in
   `cutter_cut_x`.
4. Run the input shaper and check your pressure advance again.
