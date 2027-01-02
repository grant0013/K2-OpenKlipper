# Changelog

## Unreleased

- **The OrcaSlicer profile for the K2 no longer purges every colour change
  twice.** Creality's K2 profile in Orca has "Purge in prime tower" on, and
  ours inherited it, so the full purge went in the chute and then again on the
  prime tower. Both of our profiles now switch it off. To fix a profile you
  have already imported, turn off **Purge in prime tower** (Printer Settings >
  Multimaterial) or import the new file. The K2 Plus profile was not affected.

## v0.4.28-alpha.1 (2027-01-01)

RELEASE-NOTES-v0.4.28-alpha.1.md has the short version.

- **The chamber light comes on for loading and unloading (#59, thanks
  @mylife4aiurr).** Rear spool and CFS, from the macros or the touchscreen, so
  you can see the nozzle. It is switched on only if it was off, and the normal
  idle timer (`_LIGHT_IDLE`) switches it off again. With that timer off (the
  default) the light stays on, as after a print.
- **Unloading the rear spool frees a stuck knife too (thanks
  @mylife4aiurr).** `UNLOAD_FILAMENT` cut once and pulled, whatever the knife
  had done. It now checks the knife sensor like the CFS unload: a knife stuck
  in the filament is worked free, then it cuts once more a little deeper. If
  the knife sticks twice, the unload stops with the filament still loaded.
- **The deeper second cut stops at the cutter's end stop.** Its limit was a
  fixed X-9.5, whatever the calibration had found, so with a cut position of
  X-8.60 the second cut went to X-9.00, 0.1 mm past where the stop is first
  felt, and a re-cut could go further still. The limit now follows
  `cutter_cut_x`: 0.3 mm deeper, where the calibration first felt the stop. A
  `cut_recovery_min_x` you set yourself still wins (thanks @mylife4aiurr).
  Three second cuts on a K2 were clean; none has been needed on a K2 Plus yet.
- **The cutter calibration says when the knife stays stuck.** An "empty"
  toolhead still holds the end left by the last cut, and with a cold nozzle
  the pushes can leave the knife stuck in it. It then tells you to heat the
  nozzle before loading anything.
- **Reel flow is off by default (#52, thanks @mylife4aiurr).** A slot's saved
  flow ratio replaced the slicer's, so a file sliced at 0.945 printed at 0.95.
  New installs now print the flow the file was sliced with, as with
  temperatures since v0.4.27-alpha.1 (#43). `REEL_FLOW ENABLE=1`, or **Reel's
  calibrated** under **Flow** in the touchscreen's settings, turns it on and
  is remembered. **The update also turns it off once on printers that already
  had it on**, because it was saved as on even if you never chose it. The next
  print start says so in the console. After a flow test print, the printer now
  says when the result will not be used.
- **The max flow test no longer calls good filament damp (#53, thanks
  @mylife4aiurr).** Each step was measured until about a quarter of a second
  after the filament had stopped, so the force fell away inside the
  measurement and a dry roll read about 65% unsteady. The measurement now ends
  with the step. If the test told you a reel was damp, run it again before
  drying it.
- **A stopped extruder motor is no longer taken for a working one.** After an
  extruder overcurrent the motor switches itself off, and clearing the fault
  showed "ok" while it stayed off, so the next print could run with no
  filament coming out. Now, after an extruder fault, resuming, starting a
  print, loading and unloading first switch the motor off and on and check
  that it turns (1 mm back and forth, nozzle hot). If it does not, they stop
  with "The extruder motor is off: power cycle the printer". New command
  `MOTOR_CHECK_E`; details in `docs/MOTOR-CONTROLLER.md`. Not yet tried on a
  printer with a real fault (#54, thanks @mylife4aiurr).
- **`[hark_safety] e_action: log` is gone.** The print would carry on with the
  motor off. If your config still has it, Klipper starts with a warning and
  pauses instead; please remove the line (#22).
- **Motor and CFS messages no longer hold up Klipper (#24).** After each one
  Klipper waited in the kernel until it was sent: 20-30 ms on a K2 for a
  message of under 1 ms, with nothing else able to run. The safety watch asks
  X and Y every 3 s during a print, so its waits added up. Thanks
  @mylife4aiurr, whose log named it.
- **Extruder motor messages go out once.** Klipper asked again after 10 ms
  without an answer, but the nozzle board may take 50 ms, so the motor got
  many of them twice or more, and the log filled with unexpected replies
  (a fifth of a day's log on one K2).
- **Saving small files no longer holds up Klipper.** `/mnt/UDISK` waits for
  the flash on every write. Klipper did those itself: 0.44 s each time the
  tool map changed (the whole filament library was written again), up to
  0.2 s for the maintenance counters every 30 s of a print, and up to 2.6 s
  for the flow governor's log at the end of a long one. A thread does them
  now (`hark_file_writer.py`), and a restart waits until it is done.
- **Each look at the CFS slots is cheaper.** The filament library was copied
  and compared several times a second for the touchscreen. It is now made
  new only when it changes.
- **A pressure advance result from one direction only is not saved (#23).**
  The step test measures the flow speeding up and slowing down. When only one
  gave a result, `SAVE=1` kept it as if both had agreed.
- **The pressure advance test uses every step** (#23). The nozzle gauge reads
  in bursts, about a third of the time, and the test threw out each step
  that missed the start of its decay. On a K2 Plus that was 9 of 10 fast
  steps, so it passed or failed on the last one. `PA_CAL_STATIC` now fits all
  steps of one speed together, removes the junk readings some bursts start
  with, shows the error of each result (`0.064 +-0.012`) and refuses one whose
  error is over a quarter of it (`[pa_tester] max_fit_error`). On the
  maintainer's earlier K2 captures it agrees with the old fit within 3%
  where that had enough steps. `fit_all_steps: False` goes back.
- **A print no longer stops when plastic came off the nozzle.** Homing by hand
  with plastic stuck on the nozzle sets the bed height wrong. The next print
  wiped it off, then stopped with "No trigger on probe after full movement",
  because the nozzle no longer reached the bed. The Z tap now searches once
  more, up to 3 mm, and only if the force sensor is working and felt no press
  (`home_miss_search` under `[prtouch_mainline]`, 0 = off).
- **Z taps stand a short pause of Klipper (#24).** The steps of a tap were
  sent 0.1 s ahead, so any longer pause of Klipper made a step arrive late:
  "Timer too close" lines, at worst a "Stepper too far in past" stop. They are
  now sent 0.25 s ahead (`pres_tap_lead` in `[prtouch_mainline]`), and
  klippy.log says after each tap how much of it was left. In a replay on a
  computer, a 0.15 s pause made the old steps 0.03 s late and the new ones not.
  On one K2, 17 taps with it were none of them late, and 10 on one spot agreed
  within 0.002 mm. On a K2 Plus, over 1,300 taps and none late. Thanks @mylife4aiurr for the
  measurements and @carmanspb for comparing notes.
- **`[hark_gcwatch]` no longer leaks memory.** With `freeze_interval` set, as
  our own example said, Klipper lost about 28 MB an hour during a print, and
  a print of 10 hours could run a K2 out of memory. The option now does
  nothing, so take it out of printer-overrides.cfg. Without it, or without
  the section, you were not affected.

Changes taken from upstream Klipper (our base is `d7cea5b`). Tested offline
with the K2 and K2 Plus configs, and with Python 3.9 and greenlet 1.0.0 as on
the K2, and printed with since on a K2 and a K2 Plus. No change to the board firmware; the only
change to the C code is the pressure advance one at the end.

- **Reading the print file no longer holds up the printer.** The G-code file
  (and `[save_variables]` and `temperature_host`, if you use them) is read on
  a separate thread. With storage slowed to 150 ms per read, Klipper used to
  stop for 150 ms each time; now it carries on. We have not shown that this
  changes the "Timer too close" reports in #24. (upstream df1a8cd8, a5572347,
  cb020566, 332fbf23, 2b2f8ecb, d8659974)
- **Pausing or cancelling while the file is being read is safe.** This is our
  own addition: with the upstream change alone, a cancel in the moment the
  file ended could shut Klipper down, and a pause there could end as a
  finished print.
- **Klipper logs when something holds it up.** Once it is ready, anything that
  keeps it busy for 50 ms or more writes `Reactor ... busy for 0.123 with:`
  and the names of the functions to `klippy.log`. These lines are a
  measurement, not a fault; how many a K2 writes is not known yet. If you see
  "Timer too close", please send the log with them in. (6abe01df, a18ef018,
  12951118, a83fa605, e5465051, 0499b303)
- **Less work for each status update.** What changed is worked out once and
  shared by Mainsail, the touchscreen and other clients, not once for each.
  (67c8c2d4, 741be53a, c8d9a79e)
- **The log header is no longer repeated for every line** after a midnight
  rollover that did not advance. (7bc4d094)
- **Axis twist compensation** uses the probe's position on the bed, not the
  nozzle's, and accepts 0 as a calibration point. Not used by our configs: if
  you set up `[axis_twist_compensation]` with a probe beside the nozzle, keep
  the calibration but measure a new bed mesh. (94a9658d, ede50baf)
- Boards that send several ADC readings in one message have all of them used.
  The K2 boards we checked send one at a time, so nothing changes there.
  (5e20b21b)

### Speed-ups from other K2 projects

First written by [Jacob10383](https://github.com/Jacob10383/kalico) and adapted
to mainline Klipper by
[carmanspb](https://github.com/carmanspb/k2-unlocked-klipper), both GPL-3.0.
Thank you both. The times are from a Mac; the share saved on a K2 has not been
measured.

- **Plain G0/G1 lines are read faster**: about 40% less time for each line of
  two real print files. Lower case, line numbers, checksums and anything else
  unusual still go through the general parser, and what the printer is given is
  the same. (kalico c92284b, k2-unlocked-klipper d3e6c76)

- **Moves of 3 mm or less skip the bed mesh splitter**, as it never splits
  them. Over 80% of the moves in two real print files are that short, and mesh
  correction takes about a fifth less time for each move. The Z height sent is
  exactly the same. (kalico 20f632e, k2-unlocked-klipper 4fbdd72)

- **The print file is read 1 MB ahead.** Reading on a separate thread keeps
  Klipper running while the storage hangs, but the print itself still ran out
  of moves once a hang lasted more than about 0.8 seconds. Offline, a 3 second
  hang used to stop the nozzle for 2.2 seconds; now it does not stop.
  (kalico 6e85408, k2-unlocked-klipper 7cbd723)

- **The "Reactor ... busy" lines name the G-code command**: the one that took
  the time and the macro it came from, or the last move. If Klipper shuts
  down, the log also lists the last 30 times it was held up for 20 ms or more,
  and what it was doing at that moment. That list is what we would like to see
  with a "Timer too close" report. This builds on the upstream lines above; it
  does not add a second set. (after kalico 7e50582)

- **Pressure advance takes less work on very short moves.** The smoothing
  added up every move in its window again for each step; it now keeps running
  totals. Up to about half the time where moves last 1 to 10 ms, and no gain on
  long ones. `c_helper.so` is rebuilt for the K2. The motor steps of three real
  prints are identical, and so are those of the K2's own library on the two
  files we ran it on. (kalico 80d56c7, k2-unlocked-klipper c7b6f63)
- **Plastic on the nozzle: the print start cleans it and tries again.** If the
  Z tap of a print start misses the bed, touches far too high or does not
  repeat, the screen says "Debris detected on the nozzle", the nozzle is
  heated and wiped at the chute, and the tap is done once more. If it still
  fails, the print stops as before. `home_debris_clean: False` under
  `[prtouch_mainline]` turns it off. No real print has needed it yet.
- **No more "Stepper too far in past" when a very detailed spot outruns the
  printer.** Hundreds of tiny moves can take the K2's own board longer to
  prepare than to print, and then the queue runs dry. That should only cost a
  short pause, but Klipper started again 0.25 s later with over a second of
  work still to do, sent the steps late and shut down. It now starts as much
  later as the board needs. Seen on a K2 on 20 Dec, on a fast Benchy, and
  repeated and fixed on a test bench. A K2 Plus has printed with this since,
  but we have not seen such a spot come up there. You may see a short pause at
  one.
- **Cancel works while a print is starting (#44).** Klipper runs `START_PRINT`
  as one command, so a cancel used to wait minutes for all of it, and only an
  emergency stop was quicker. Now the start stops at its next step and the
  normal cancel follows: heaters off, lift, park. Heating stops within about a
  second, and the bed mesh and the K2 Plus's Z tilt after the point they are
  on. A step that must not be cut short is finished first: homing, a CFS load
  (the rest of its purge is left out, then the nozzle is wiped), the max flow
  test (about 20 s) and the pressure advance test (about 90 s). Tested on a
  K2 with the CFS and on a K2 Plus with the external spool, not with a CFS on a
  K2 Plus. Thanks @mylife4aiurr for the report and the tests.

## v0.4.27-alpha.1 (2026-12-20)

RELEASE-NOTES-v0.4.27-alpha.1.md has the short version.

- **Docs: replaced hotends.** Some replacement K2 hotends have a 100K
  temperature sensor, not the 260K one the K2 ships with, and then the nozzle
  runs about 35 C colder than shown. How to tell, and the settings for it:
  `docs/INSTALL.md`, "Replaced hotends" (#42, thanks @jammydodger6996-spec).
- **New guide: the Phaetus DXC2 extruder.** What went wrong with ours on CFS
  colour changes, what we do not blame it for, and how to go back to the stock
  extruder: `docs/PHAETUS-DXC2.md`.
- **Cleaner corners: pressure advance smoothing is back to Creality's 0.038.**
  We shipped 0.06, which spreads the correction over more time than a fast
  corner takes, so PETG corners bulged even with the right pressure advance.
  Printed on one K2 with one PETG so far; the K2 Plus gets the same value,
  which is also Creality's, but it has not been printed there. **If you tuned
  pressure advance on an earlier version, check it again**: the best number
  can change. To keep the old smoothing, put this in printer-overrides.cfg:
  ```
  [extruder]
  pressure_advance_smooth_time: 0.06
  ```
- **The cutter calibration works, and gives the same depth as Creality's.**
  `CFS_CUTTER_CALIBRATE METHOD=STALL CONFIRM=1` never felt the cutter's end
  stop: it read the motors' status, but the motor only reports this as a short
  pulse on its stall wire. It now works the way Creality's own calibration
  does (recorded on a K2) and pushes at 100 mm/s instead of ramming at 500.
  Unload first, home, and stay with the printer. It shows the number to put
  in `cutter_cut_x`; nothing is saved. Tried on one K2 so far.
- **The installer set the stock extruder's cut 1.5 mm too shallow.** It copied
  Creality's saved cut position, but Creality's X is 1.5 mm away from ours
  after homing. New installs correct for it. **If you already have K2
  OpenKlipper with the stock extruder, run the calibration above** and set
  `cutter_cut_x` in `printer-overrides.cfg`: updates keep your old number.
- **A CFS cutter knife stuck in the filament frees itself.** When the knife
  sensor still reads pressed after a cut, the change used to stop with
  "cutter did not return after ram/release". Now the filament is moved back
  and forth by 0.5 to 2 mm until the knife springs back, then cut once more
  0.4 mm deeper. If it sticks twice, or will not come free, the change stops
  as before with the filament still loaded: check the blade. Set
  `knife_free_distance: 0` under `[k2_cfs]` to switch it off. Toolheads whose
  knife sensor never changes (Phaetus DXC2) are not affected.
- **Fan commands no longer hold up a print on the K2's own computer.** Every
  `M106` reads the slot list, and Klipper copied the whole filament library
  (over 300 filaments) each time: about a quarter of a second, twice for some
  setups. A print with many fan changes could run out of queued moves and
  stop with "Stepper too far in past". The library is now shared, not copied
  (0.24 s down to 0.003 s on a K2).
- **The installer and updater work with the USB drive unplugged.** With "USB
  drive" chosen for storage and no drive in, the install stopped half way
  ("can't create directory .../logs"). It now uses the printer's own memory
  until the drive is back.
- **Files print as sliced again** (#43, thanks @mylife4aiurr). v0.4.26-alpha.1
  let the loaded slot's filament record replace the slicer's bed and nozzle
  temperatures and cap its part fan. That is now off unless you turn it on.
  If you want it, put this in printer-overrides.cfg:
  ```
  [gcode_macro _FILAMENT_PROFILE]
  variable_enabled: 1
  ```
  With it on, `START_PRINT` now also warns in a box on the touchscreen when
  the record's bed or first-layer nozzle temperature is not the file's.
- **The chamber warm-up for ASA, ABS and PC has its own switch**
  (`_FILAMENT_PROFILE variable_chamber_warmup`, on as shipped). It no longer
  depends on `variable_enabled`: if you had set that to 0, the K2 now waits
  for a warm chamber again unless you set `variable_chamber_warmup: 0` too.
  The K2 Plus still waits for nothing by default.
- **A temperature reading out of range now stops the printer.** Creality's
  board firmware reports it ("ADC out of range": a broken or shorted sensor,
  or a heater past its `max_temp`) but keeps running, where normal Klipper
  boards shut down. Klipper here only logged the message, which left the
  slower "not heating at expected rate" check. It now shuts down and sends
  that board an emergency stop, which turns its heaters off. Found by
  Jacob10383. The message is in Creality's K2 Plus and K2 Pro board files;
  not tried on a printer with a faulty sensor.
- **The installer and updater refuse a K2 without the bottom bed sensor**
  (model F021 with `structure_version` 1). Creality's firmware 1.1.8.9 added
  a config for this K2 version with that sensor switched off.
  `KZ_ALIGN_BOTTOM`, which `START_PRINT`, filament loading and the
  calibrations use, lowers the bed until the sensor triggers, so there the
  bed could keep driving down for up to 60 s. Found by reading the firmware,
  not seen on a printer. The check runs before anything is changed and
  `OKL_FORCE=1` does not skip it. Other K2s install as before.
- **`END_HOLD_CANCEL` stops the reprint hold and leaves the heaters on**
  (idea from @mylife4aiurr, #36). Start your own heat-up or prep macro with
  it: the end of the hold could switch the bed off while the macro ran. It
  also puts the idle timeout back, and does nothing when no hold is running.
- **The reprint hold counts down in the console**, once a minute:
  `Reprint hold: 14 min left, bed 89.9C (target 90C)`. A hold now also ends
  within a minute of a new print starting, and says so:
  `Reprint hold ended: a new print started` (thanks @mylife4aiurr, #40).
- **Docs: a Raspberry Pi inside the K2** as the external host, thanks to
  @ANDROID2468 (#33). docs/EXTERNAL-HOST.md.
- `pa_pattern.py` and `flow_pads.py` take `--moonraker` for the K2's address
  instead of a fixed one.

## v0.4.26-alpha.1 (2026-12-16)

RELEASE-NOTES-v0.4.26-alpha.1.md has the short version.

- **Four upstream Klipper fixes in the motion code** (an out-of-bounds memory
  write in the step queue, the homing timeout comparison, pressure advance
  records that were never freed, and reading back old moves). The library
  the K2 itself runs, `c_helper.so`, is rebuilt with them: it had been
  unchanged since July. 45,000 lines of a Benchy gave the same 11 million
  motor steps with the old and new library on a K2's own processor.
  `tools/release/build_chelper.sh` rebuilds it, and a test fails when the C
  sources change without it.
- **Checking a config offline no longer empties OrcaSlicer's filament sync.**
  `klippy.py -o` on the computer that runs the printer posted its own empty
  slots over the real ones, until a slot was next changed.
- **Saving a calibration works.** `SAVE_CONFIG` (and the touchscreen's Save)
  refused every input shaper, PID and Z offset result with "conflicts with
  included value", because this project keeps its settings in included files.
  A saved value now replaces the one in `k2-openklipper.cfg` and survives
  updates. If `printer-overrides.cfg` sets the same value, that line is
  commented out (the file is backed up next to it first). A value you put in
  `printer-overrides.cfg` later wins over the saved one.
- **Fixes that ran on the maintainer's K2 but were never committed.** Since
  November the maintainer's own K2 has run a hand-merged build. Everything it
  had that the repo didn't is now here:
  - Excluding a big object no longer stops the print with "Timer too close":
    skipping thousands of lines could take the host longer than the motion
    buffer, and the next move was timed in the past.
  - A stall flag left from an earlier homing no longer makes every `G28`
    fail with "still triggered after retract" until a power cycle. Homing
    leaves stall mode even when it fails (`RUN_SAFE`), a stuck flag is
    cleared, and the motor controller is rebooted if clearing is not enough.
  - CFS: `CFS_GRAB` (feed a newly inserted spool to its own sensor and park
    it; `grab_on_insert`, off by default), `CFS_MOTOR_SPEED` (feeder and hub
    speeds, so a fast feeder rewind doesn't fight the hub), a refeed after a
    failed cut, and an optional unload into the chute when a print completes
    (`[k2_cfs] end_print_unload: True`; the nozzle stays hot for it).
  - Per-reel flow from the sliced file (`REEL_FLOW`), and slot menu actions
    for the screen (`CFS_SLOT_MENU`, `CFS_SLOT_ACTION`).
  - Flow and PA at print start: `FLOW_CAL_AUTO ENABLE=1` / `PA_CAL_AUTO
    ENABLE=1` are saved switches that run the test at every print start
    (the flow test first). Without them, `_PA_AUTO on_print_start` still
    measures only when a print loads a different slot.
    `PA_HOLD_MEASURED` keeps a measured PA over the one in the file.
  - `PRINT_CAL MESH=0` skips the bed mesh (prints on the Z tap alone).
  - The rear spool flushes 90 mm at the chute at print start, so the last
    filament is out before the prime line (`_SPOOL_PRINT_START
    flush_length`, 0 = the old short prime).
  - The chamber light always comes on for a print, even when it was
    switched off by hand: the camera and the print watcher need it.
  - Optional KAMP purge line beside the objects instead of Creality's
    front-edge line: `[gcode_macro START_PRINT] variable_purge_style:
    'kamp'` (from KAMP by Kyleisah, GPLv3). Default stays the stock line.
  - The PA step test's force direction is read from every steady move, not
    just the last two, which read backwards on one K2 run.
- **External host: the toolhead board comes back after a power cut.** With
  Klipper on a separate PC the K2's own computer stays up on USB power when
  the printer is switched off at the mains, so nothing started the toolhead
  board again and Klipper sat at "nozzle_mcu: Unable to connect".
  `host/k2/nozzlewatch.py` (started by `start.sh`) starts it and
  firmware-restarts Klipper, and only acts on that error.
- **Four optional modules**, each loaded only when its section is in
  printer-overrides.cfg (examples in `printer-overrides.cfg.example`):
  `[hark_afc]` (the CFS in Fluidd's AFC panel), `[hark_gcwatch]` (short
  Python garbage collections during prints, for "Stepper too far in past"
  on a slow host), `[hark_flow_governor]` (lowers the max flow when the
  extruder motor current shows the feed struggling), `[hark_shaper_check]`
  (`SHAPER_CHECK`: does the input shaper still fit?).
- K2 Plus config regenerated: it had fallen behind the K2 config (PA sweep,
  print calibration switches). The generator now keeps the K2 Plus's two
  hand edits (no PID integral band, no chamber warm-up wait).

- **Screen shows the time left again, plus layer and print time.** With
  Klipper on an external host the print files live on the host, so the
  screen never found the file and its "time left / done about" was blank.
  It now reads the slicer's time markers through Moonraker (once per print,
  in the background); a file without them gets an estimate from the time
  so far once the print is 3% in. Paused prints say how long is left when
  resumed. A new row under the progress bar shows the layer, how long it
  has been printing and the filament used.
- **Home no longer brings the bed up into a finished print.** With Z already
  homed, `G28` (the screen's Home, Mainsail) raised the bed to 5 mm under
  the nozzle at the bed centre to tap again, into any part left on the bed.
  Outside a print it now keeps Z and homes X and Y; `G28 Z FORCE=1` measures
  Z again with the bed clear, and every print still measures it. Z homing is
  refused while a print is paused, and so is `NOZZLE_CLEAR`. K2 and K2 Plus
  configs (K2 Plus not yet tried on a printer). The screen asks before Home
  only when Z really is measured.
- **Rear spool runout: the new spool is actually loaded.** The old tail was
  left in the extruder gears, so filament pushed in by hand stopped against
  it and the insert grip turned the tail; RESUME then saw filament at the
  sensor and printed with nothing feeding (27 Nov: a 20 h print lost). Now
  the runout pushes the tail out at the chute while the nozzle is hot (like
  stock's E30), the insert grip turns 10 mm, and the first RESUME after a
  hand reload loads and purges, then waits for you to check plastic came out;
  the next RESUME wipes and carries on. If the filament slips back out
  during the load, it stays paused.
- **RESUME goes back over the part, not through it.** PAUSE notes where the
  print was; RESUME rises to 2 mm above that height, moves over, then drops
  in, instead of one straight X/Y/Z line from wherever the head was.
- **Power-loss recovery:** a second `PLR_RESUME` (the screen's offer and the
  console) is refused while one runs; the object list and the object being
  printed come back, so objects can still be excluded after a resume; the
  material's PID profile, flow cap and filament profile are restored; the
  heat waits are within 3 C instead of M109's settle, which a nozzle resting
  on the part may never reach.
- **Exclude objects from the touchscreen.** While printing, Controls has an
  Objects button: a bed map with every object, the one printing now and the
  ones excluded; tap one and confirm to skip it for the rest of the print.
- `_HEAT_FAST` no longer hangs when a filament profile maps the temperature;
  the first-layer temperature stops after layer 1 even when it equals the
  file's body temperature.
- harkcam says "Camera not detected: check its USB plug" and waits quietly
  instead of restarting ffmpeg every few seconds when the camera is gone.
  The screen asks Moonraker for timelapse settings hourly, not every 30 s,
  when the add-on isn't installed.

- **Pressure advance sweep from the Creality Hi (`PA_SWEEP_CAL`).** Creality's
  own strain-gauge test, as the Hi port runs it: over the chute, 31 rounds
  of one PA each, a slow stroke, a fast stroke back and a slow stroke home,
  extruding in the air while the head moves (Klipper only applies PA to
  moves with X/Y in them). The K2 reads the force just after each fast
  stroke (`PA_SWEEP_COMPUTE METHOD=tail`): pressure left in the nozzle
  while the PA is too low, pulled under once it is too high; the PA is where
  that crosses zero across the rounds. The Hi's own reading (where the
  force peaks in the stroke) does not work on the K2, whose nozzle pressure
  settles within 0.1 s. Read on the host; no Creality program needed. The Hi moves its bed, the K2 moves its head, so
  the K2 runs a scaled copy that fits between the bucket lever and the wiper
  pad (14 mm with `purge_x: 110`): stroke, speed and accel all scaled alike,
  so the extruder runs exactly the Hi's flow against time. The gauge is
  logged with `HIGH_HOLD=1` so a flow step up does not freeze it.
  `PA_SWEEP_CAL TEMP=250 MATERIAL=PETG` (or `CENTRE=0.05`, `SAVE=1` to keep it
  in the slot). `_PA_AUTO variable_method: 'blend'` runs the Hi's automatic
  blend (step test plus sweep); the default stays `'step'` until the sweep
  is checked against printed chevrons on a K2.
- **Loads, unloads, nozzle cleaning and print start no longer pause at
  temperature.** `M109` waits for the hotend PID to settle within 1 C after
  its ~5 C overshoot, which held the nozzle at temperature for 25-36 s before
  anything moved (an ASA load reached 270 C, then waited 36 s). These macros
  now use `_HEAT_FAST`, which carries on once the nozzle is within 3 C
  (`variable_margin`). `M109` stays for the Z tap temperature and the PA and
  flow calibrations, where a settled nozzle matters.
- **Rear spool filament is gripped as soon as it is pushed in.** When the
  toolhead switch sees filament with nothing running, the extruder turns 6 mm
  (cold is fine: it stops well short of the melt zone), so you can let go
  before `LOAD_FILAMENT`. `UNLOAD_FILAMENT` now switches the sensor back on
  when it finishes so the next spool is seen. Set `variable_length: 0` on
  `_FILAMENT_INSERTED` to turn it off.
- **Less hotend overshoot on heat-up.** New `pid_integral_band` option on a
  PID heater: the integral only builds within that many degrees of the
  target while the temperature is still closing on it, so it no longer winds
  up on the way in. On the K2 hotend (`pid_integral_band: 5`) a 135 to 270 C
  heat peaked at 272 C instead of 277 C and held within 1 C a couple of
  seconds sooner; `_HEAT_FAST` releases about 6 s later as it creeps up the
  last few degrees. If the heater stalls short of the target it integrates
  as stock, so a cold boot still gets there. Unset, nothing changes (the bed
  and the K2 Plus hotend leave it off). `PID_PROFILE` profiles keep the
  heater's band.
- **The loaded filament's own settings now win over the slicer's.** The
  slot's filament record (`CFS_SLOTS`, the touchscreen filament page,
  `CFS_SLOT_SET SLOT= BED= NOZZLE= NOZZLE_FIRST= FAN_MAX=`) sets the bed and
  nozzle temperatures and caps the part fan, whatever the file was sliced
  with. `START_PRINT` reports both values ("bed 105C (file 90)"). During the
  print the file's `M140`/`M190` and `M104`/`M109` get the record's values
  and its part fan stops at `fan_max`; heater-off, standby and Z-tap
  temperatures pass through. After a mid-print tool change the nozzle is
  left to the file, since each filament's heat is then the slicer's. A 0 in
  the record keeps the file's value. The brim, walls and infill are in the
  sliced shape and still come from the slicer.
  `_FILAMENT_PROFILE variable_enabled: 0` prints every file exactly as sliced.
- **Chamber warm-up for warping materials (K2).** For ASA, ABS and PC
  (`_FILAMENT_PROFILE variable_chamber_soak`, exact type match), `START_PRINT`
  waits before the Z tap, with the bed hot and every fan off, until the
  chamber reaches its target (ASA 44 C, ABS and PC 50 C) or `soak_max` (15 min)
  runs out, and reports what it reached. A 105 C bed took a K2 chamber from
  39 to 43.8 C in 15 min, and an ASA test bar printed flat with it. The K2 has no chamber heater, so keep the lid shut. Off on the
  K2 Plus, which heats its chamber itself.
- **Power-loss recovery no longer pauses the printer while it saves.** The
  journal used to be written and synced to disk inside Klipper's main loop
  every 10 seconds. When the host's disk was busy with something else (a
  package update, TRIM) one save took over a second, and on the Ender 5 Plus
  port that stopped a 13 hour print with "Timer too close". The save now runs
  on its own thread; only building the text stays in the main loop. A save
  that takes over half a second is logged, and the last one still reaches the
  disk on a restart.
- **Creality Cloud is switched off** (#32, thanks @typekborispav). The
  installer now also takes `app-server` (Creality Cloud's MQTT client) out of
  the boot list, and stops `log_main` (Creality's log uploader) at install
  and at every start. Before, both kept running and talking to Creality's
  servers. `--update` applies it to existing installs; `uninstall.sh` puts
  the original start list back. docs/INSTALL.md "Creality Cloud".
- **A CFS load that points at a loose tube is not retried** (#31). After
  `BUFFER_NOT_FULL` (0x0d) or `OVERTRAVEL` (0x0b) the load used to run up to
  twice more, pushing filament into a tube that may already be out of its
  fitting. It now stops at once, and the 0x0d message says to check the tube
  from the CFS into the back of the buffer. Other load errors still retry.

Fixes and options from the GitHub backlog. The G28 wait, the mesh approach,
the Z comp line and the light auto-off were checked on a K2; the rest only
offline (unit tests, macros rendered from both configs).

- **G28 right after a restart waits for the motors** (#7). Klipper reports
  ready about 10 s before the X/Y/E motors finish waking up; G28 now waits
  for that (new `MOTOR_WAIT_READY`) instead of failing. It still fails at
  once if the wake-up already finished without them.
- **K2 Plus docs: G28 Z outside a print undoes `Z_TILT_ADJUST`** (#7), with
  how to re-zero Z without losing the levelling.
- **The print-start mesh reaches its first point at Z5** (#14), then lowers
  to 1 mm. The long fast move in from the scrub strip was made at Z1 with a
  hot nozzle. New `[bed_mesh] first_move_z`; moves between points unchanged.
- **The first-layer Z comp line shows the values you set** (#15), e.g.
  `First-layer Z comp -0.060 for ABS (hot_z_comp -0.050, ABS -0.010)`. The
  full working goes to klippy.log (new `HARK_LOG`).
- **A G28 outside a print counts as a warm start** (#16), so the next print
  skips the bed park after a cancel or restart followed by G28.
- **Light auto-off counts from the last real activity** (#17): a heater with
  a target, homing, probing or moves keep the light on.
- **Optional hold after a completed print** (#19): `[gcode_macro END_PRINT]
  variable_hold_time: 900` keeps the bed (and the K2 Plus chamber heater if
  it was on) warm for 15 minutes so a reprint skips the heat-up. Off by
  default; not after a cancel. At the end the heaters go off, unless a new
  print has started or the bed was set to another temperature meanwhile
  (idea from @mylife4aiurr's macros).
- **CFS load: the box is told to stop feeding straight away** (#31, thanks
  @typekborispav for the log). When filament reached the nozzle sensor, the
  load waited out its slow 5 mm extruder move (5 s) before sending the stop,
  and the box could keep pushing meanwhile. That is the likely cause of the
  PTFE tube being forced out of the buffer, followed by BUFFER_NOT_FULL. The
  stop now goes out as soon as the move is queued, as in stock. Loads
  and changes filament normally on the maintainer's K2; not yet confirmed as
  the cure for #31.

K2 Plus safety fixes from user reports (thanks @mylife4aiurr, who also
tested them on a K2 Plus: start-up, bottom reference, Z taps and a 56 minute
ABS print). The refused false tap (#27) has only been tested offline.

- **K2 Plus: Z can no longer drive the bed into its bottom stop** (#28).
  `position_max` was 360, but stock keeps moves 10 mm short of that and the
  real bottom is about 350, so a move to Z350-360 jammed the bed with no
  error and left Z silently wrong. It is now 349. `KZ_ALIGN_MEASURE` gets its
  own limit, `[k2_z_align] measure_max` (356 on the K2 Plus), so it still
  finds switches that sit lower than 349.
- **A Z home tap that feels "contact" far above the bed is refused** (#27).
  Before a Z home tap the bed is already known to within a fraction of a mm,
  so a contact more than `home_contact_max_z` (1.5 mm) above Z=0 is a strand
  or blob on the nozzle. It taps once more, then stops with Z unhomed and a
  message, instead of setting Z=0 in the air. K2 and K2 Plus; 0 turns it off,
  `PRTOUCH_HOME_Z MAX_CONTACT_Z=` per command.
- **K2 Plus: strain-gauge arming window is the stock K2 Plus value** (#24),
  `pres_ded_tkms: 164`. With 128, two prints stopped with "Stepper too far in
  past" at the first Z tap; with 164 a K2 Plus has had none in 36 taps.
- **K2 Plus: `PA_CAL_RUN` needs `XA=` and `XB=`** (#23). The K2's X113-127
  wiggle hits the K2 Plus chute. `PA_CAL_STATIC` (the touchscreen PA test)
  is unchanged.

## v0.4.25-alpha.1 (2026-11-09)

Fixes from a code review of v0.4.24-alpha.1. RELEASE-NOTES-v0.4.25-alpha.1.md
says which were tested on a printer and which only offline.

- **First print on a new K2 no longer stops at the bed voltage check.**
  `BED_POWER_CALIBRATE` refused to run inside `START_PRINT`, its automatic
  caller.
- **A failed home no longer ends motor fault watching** for the rest of the
  session.
- **A runout outside a print no longer sticks.** The next print could not
  pause and ignored a real runout. A second `PAUSE` no longer lifts and parks
  again.
- **Runout refill works in the first few layers.** It now raises to the
  height the chute needs, as colour changes do.
- **Resume after a failed colour change re-arms the CFS feed** when the
  filament was already at the nozzle.
- **`RELOAD_GCODE_MACROS` is refused during a print**, where it can stall
  the host and shut the MCU down.
- **A stopped hotend fan switches the nozzle off** as well as pausing. Resume
  reheats it.
- **Loading the rear spool during a long pause uses the print's temperature**,
  so Resume does not carry on at the load's. `RESUME` with nothing paused no
  longer heats anything.
- **The K2 Plus chamber over-temperature cut-off can now fire.** It needed
  heater power, which is already off at that point.
- **Power-loss resume**: refuses a part too tall for the Z reference instead
  of pushing it into the nozzle, and excluded objects stay excluded.
- **Typos and full disks give an error instead of shutting Klipper down**:
  `FLOW_CAL_RUN FLOWS=`, `CALIB_PICK VALUES=`, `MOTOR_VALUES INDEX=`,
  `MOTOR_BUS_SEND PAYLOAD=`, saving slot records, `PA_LOG_STOP`, a motor bus
  that cannot open, and CFS bus errors at print start.

## v0.4.24-alpha.1 (2026-11-09)

- **The max flow test goes further.** The ramp now runs to 40 mm^3/s instead
  of 24, where nearly half of the runs on one K2 found no limit. It is one
  continuous run that stops at the limit, because a pause partway makes every
  step after it read low. Force falling away under the line now counts as a
  limit as well as force going over it, and a noisy baseline needs a bigger
  bend. A sudden loss of force stops the ramp at once (the idea is
  FlowTune's). "No limit" now says the flow it reached. The log line
  `extruder max flow: no cap` now reads `none set`, because it only means
  no test set one for that print.
- **Print time no longer jumps to days.** A CFS check at print start could
  add the host's uptime to the print time in the history.

## v0.4.23-alpha.1 (2026-11-09)

- **The host-link relay reconnects after a USB drop.** It kept the dead USB
  ports open after a disconnect, so Klipper could not reach the boards again
  until the K2 was rebooted. It now reopens them when the host comes back.
- **Power-loss resume heats up before anything moves.** The nozzle stops on
  the part and the plastic sets round it, and `PLR_RESUME` lowered the bed
  with the nozzle cold, which pulled the part off the bed. It now heats the
  bed, then the nozzle to print temperature, and only then moves. The first
  real resume of a stopped print showed this.

## v0.4.22-alpha.1 (2026-11-09)

- **The last probe lift finishes before a bed mesh is built** (GitHub issue
  #4). Building a dense mesh holds up Klipper for up to a second on the K2's
  board, and the `M400`s added in v0.4.21-alpha.1 only ran after the build.
- **The mesh guard no longer stops a mesh on a warped bed** (GitHub issue
  #3). It compares each point to its neighbours, so real curve looks
  abnormal, above all at the edges, and with more than
  `mesh_guard_max_points` of those it gave up with no mesh at all. It now
  warns, re-checks the worst points and carries on, and `BED_MESH_CHECK`
  still judges the result.
- **A probe that runs out of travel now says what to check**: the bed
  stopping short (`position_endstop`, `KZ_ALIGN_MEASURE`) or a dirty nozzle.

## v0.4.21-alpha.1 (2026-11-08)

- **Printing by object now gets the full purge at a colour change.** Between
  two slots of the same material the purge could be as short as 30 mm, which
  relies on a prime tower or infill taking the rest. By object has neither,
  so the next object's first layers blended (a grey to black PETG job at
  flush multiplier 0.3). These files now purge at least the stock 160 mm,
  and a flush multiplier below 1 is ignored. Painted prints are unchanged.
- **The nozzle scrub follows Creality's own sequence and presses harder.**
  Traced from the stock `prtouch_v3` code: hot strokes start at the stock
  position and run 10 mm right, then fans on and cool strokes further right,
  Y fixed, then the nozzle stays down on the strip until it reaches 140 C.
  K2 X160-170 then X175-180, K2 Plus X185-195 then X200-205. `NOZZLE_CLEAR`
  now scrubs from 180 C at print start (it was 140 C) and presses 0.32 mm
  below its height tap (`PRESS=`, was 0.1), which cleaned the tip on one K2
  where 0.1 did not. Stock presses 0.6. The tap and scrub take about 2
  minutes 20 seconds. The K2 Plus now scrubs by default too, untested on that printer
  (`variable_scrub_strip: False` turns it off).
- **The print-start mesh waits for the toolhead around `BED_MESH_CHECK`**
  (GitHub issue #4, mylife4aiurr). With `M400` after `BED_MESH_CALIBRATE` and
  after `BED_MESH_CHECK`, a 21x21 mesh at `mesh_pps: 2, 2` finished without
  the `Stepper too far in past` shutdown it had before. That is one run on
  one K2 Plus. `mesh_pps: 1, 1` remains the advice for dense meshes.
- **K2 Plus guide: set the measured `position_endstop` even when it is close
  to 349.5.** The guide said to change it only above 1 mm; 0.6 mm was enough
  to fail the nozzle tap on one printer (GitHub issue #3).
- **The stepper threads use both of the K2's cores.** klippy is pinned to
  CPU1, so its one step generation thread per stepper queued up on one core
  while Python waited for them. New `[hark_cpu]` frees those threads while
  Python and the serial threads stay on CPU1, which cut a batch run on the
  T113 by 12%. It does nothing on a host PC.
- **`[printer] buffer_headroom` (experimental, off by default).** Keeps extra
  seconds of motion queued. It is aimed at the host stalls in GitHub issues
  #4 and #5, but stall tests on a host PC showed no fewer shutdowns, so no
  config turns it on. Pause and cancel respond that much later.
- **T0-T3 wait for the prime line before touching the CFS** (GitHub issue #5,
  Promotheux: every CFS print on a fresh install ended in `Stepper too far
  in past`). The `T<n>` line in the slicer's start G-code runs right after
  `START_PRINT`, with the prime line still queued, and the CFS work behind
  it ran while those moves were executing. T0-T3 now wait for the moves
  first, so a file sliced with an older profile is covered, and the Orca
  profiles, `docs/INSTALL.md` and `config/ORCA-K2-PROFILE.cfg` add `M400`
  before the `T` line. Re-import the profile when convenient; it is not
  needed for this fix.
- **Low colour changes no longer pause on the bed mesh.** A change below
  about Z 2.5 lifted to exactly `purge_min_z`, and a negative mesh offset at
  the chute left it a hair short, so the load was refused and the print
  paused (`CFS move requires Z >= 4.500 (current 4.496)`). The change now
  measures the height at the cut position and again before the load, and
  lifts by what is missing.
- **Bed mesh note for a high `probe_count`** (GitHub issue #4, nur00):
  `config/printer-overrides.cfg.example` now says to use `mesh_pps: 1, 1`
  above about 13x13. 19x19 and 21x21 full-bed meshes at `mesh_pps: 2, 2` shut
  a K2 Plus down as the mesh finished at a print start; 21x21 at `1, 1`
  printed. The stall itself is not fixed yet.

- **The chamber camera recovers from a USB drop by itself.** A USB error made
  the camera drop out and come back, Creality's `cam_sub_app` took it, and
  `harkcam` served its last frame for 21 hours as if it were live, blinding
  an AI print watcher. `harkcam` now stops a Creality camera app holding the
  camera, restarts a silent `ffmpeg`, and answers 503 instead of an old frame.
  The AI watcher now counts a repeated frame as no frame, so a frozen feed
  raises its "watcher is blind" alert (`tools/ai-detect/watch.py`).

- **Other brands sync to their own Orca preset**. A CFS slot holding a
  library filament from Elegoo, Bambu Lab, Polymaker, eSUN, SUNLU, JAYO or
  Overture now reaches OrcaSlicer with that preset's filament_id, so it
  syncs as, say, "Elegoo PLA @System" instead of "Generic PLA". 61 of the
  63 library filaments have an Orca preset; DeepLee has none and stays
  generic.

- **Choose the slot each filament prints from** (GitHub issue #3,
  masteryodha: a file started from the touchscreen always printed from slot
  A, and the rear spool could not be used with a CFS connected). Like
  Creality's mapping step: the touchscreen's file details show the file's
  filaments (colour, number, material) and the slot each will print from,
  guessed by material and nearest colour among the loaded slots; tap a slot
  for a box of every slot and the rear spool, and Print sets the map and
  starts. From Mainsail or the
  console: `CFS_TOOL_MAP T0=C T1=E ...` (`RESET=1`, `FILE=`, no arguments
  shows it). Slots are ids with room for more CFS boxes later (`A`-`D`
  today, `2A`-`4D` recognised and refused). T0-T3 and START_PRINT follow
  the map (`printer.hark_cfs_slots
  .tool_map`); it is kept through a power-loss resume and cleared when its
  print ends, also after an error.
- **The external spool with a CFS fitted** (slot `E`). As on Creality's
  firmware a print uses the rear spool or the CFS, not both: mapping a
  filament to `E` prints the whole file from it, with the box idle.
  `LOAD_FILAMENT SLOT=E` unloads the CFS slot in the toolhead first, then
  loads the rear spool; `UNLOAD_FILAMENT SLOT=E` unloads it; START_PRINT
  stops before heating if a slot is still loaded or the spool is not at the
  toolhead; a runout pauses for a new spool instead of a CFS refill.
  Without a CFS, T1-T3 can now be mapped to the rear spool too (one colour)
  instead of stopping the print. Not yet tried with a CFS on a real printer.
- A mid-print change reads the file's flush matrix by its tools, not by
  slot letter (they differ once filaments are mapped).
- Tests: tests/test_cfs_tool_map.py (the map, and the T0-T3, START_PRINT,
  runout and load/unload macros rendered from the real config), filament
  step tests in tests/test_harkscreen_files.py.

- **`RESUME` loads and purges a new spool after a runout.** With no matching
  slot the print pauses for a new spool, but `RESUME` then carried on with
  nothing at the toolhead and the print went on in the air. If the toolhead
  has no filament, `RESUME` now reheats, pushes the old tail through, loads
  the slot, purges and wipes first; if that fails the print stays paused.
  Without a CFS it stays paused and asks for the spool to be loaded.
- **`RESUME` reheats after a long pause.** The idle timeout turns the hotend
  off during a pause; `RESUME` brings the heaters back and waits for them.

Camera `mode: webrtc`, from nur00's K2 Plus tests (GitHub issue #4):

- **At most `max_streams` viewers.** Each viewer is its own session in
  `webrtc_local`; three at 1080p filled the core that serves WiFi and the MCU
  serial lines. A third viewer is now refused.
- **Always 1280x720.** Creality's start picks 1080p on some models.
- **The wrong camera type can no longer leak.** Mainsail's "WebRTC (MediaMTX)"
  left a session running with no video and nobody watching. Its offer is now
  refused with a message, and `start.sh` no longer tells you to use it.
- **Switching from `mjpeg` by hand no longer leaves the camera stuck.**
  `start.sh` waits for `ffmpeg` to let go of the camera, and retries `cam_app`
  and `webrtc_local` up to four times if they do not stay up.

Fixes from nur00's K2 Plus report (GitHub issue #4):

- **Mesh retry no longer aborts the print.** A failed mesh check cleans the
  nozzle and measures again, but the clean began with a retract at 140 C,
  which Klipper refuses, so the print stopped. The retract now needs a hot
  nozzle.
- **go2rtc's web UI and config editor are off the network.** Where the app
  installed go2rtc, nginx passes its video endpoints only, and `/cam` on
  port 4409 is Mainsail's camera page again.
- **Webcams show in newer Mainsail and Fluidd on every install.** `install.sh`
  now applies the `enabled` defaults to Creality's Moonraker; `uninstall.sh`
  restores the original.
- **Touchscreen:** stays on for the sleep time after a print instead of going
  dark as it ends. The light button's bulb is filled when the light is on.
- `printer-overrides.cfg.example` shows the bed mesh limits, for an unshimmed
  K2 Plus bed.

## v0.4.20-alpha.1 (2026-11-05)

- **Camera WebRTC mode (H.264), in testing** (GitHub issue #4, nur00's
  measurements). `mode: webrtc` in `harkcam.cfg` hands the camera to
  Creality's own `cam_app` + `webrtc_local`; harkcam translates for
  Mainsail's and Fluidd's "WebRTC (go2rtc)" camera type (WebSocket). It
  collects the browser's offer and candidates and sends them to
  `webrtc_local` in one call (it never connects without candidates),
  swapping Chrome's `.local` names for the browser's real address, and
  refuses the audio track in the answer. Seen working on a K2 on 5 Nov
  2026, in Mainsail and on the test page: 1280x720 at 15 fps, 224 KB/s a
  viewer against about 820 for MJPEG, `webrtc_local` at 4% CPU. No
  snapshots in this mode (time-lapse and the AI watcher need
  `mode: mjpeg`, still the default). nginx's `/webcam/` (port 4408) now
  passes WebSockets. Creality's camera apps are pinned to CPU0 (Klipper
  has CPU1), like harkcam. tests/test_harkcam_webrtc.py.

## v0.4.19-alpha.1 (2026-11-05)

- **Print a file from the touchscreen** (asked for in GitHub issue #3).
  The idle Status page has a Print a file button: the print files newest
  first with their thumbnails, print time and filament, a detail view with
  a large preview, and Print. A finished print offers Print again (through
  the detail view, so the bed is cleared first) and Other file. Hidden while
  printing or while Klipper is busy; Moonraker's reason is shown if a start
  is refused. Tests in tests/test_harkscreen_files.py (fake Moonraker,
  rendered screens); the list was also read from a real host's 46 files.
- **Quicker touchscreen.** Measured on the K2's own processor: changing
  page 513 -> 219 ms, opening a box (temperatures, fans, a question)
  806 -> 251 ms, a redraw 93 -> 61 ms, with the same look (pages
  pixel-identical). The logo and text widths are cached instead of worked
  out every frame; the halo round a box is pasted as its four edges; the
  dimming behind a box uses a lookup table; a page slide is 3 frames of the
  page body only, and a box appears at once (`transitions: smooth` brings
  back the old animations, `off` drops the slide). The frame a slide or
  fade ended on is no longer written a second time. The file list redraws
  once a page is in, not per thumbnail, loads the next page behind it, and
  scales thumbnails in the background. Previous / Next page the list.

## v0.4.18-alpha.3 (2026-11-05)

- **Fix: watching the camera could stop a print** (GitHub issue #4,
  measured by nur00 on a K2 Plus). harkcam sent 720p at 15 fps to every
  viewer: about 1.3 MB/s each with the chamber light on, which slowed the
  printer's network until the toolhead board missed its moves (`MCU
  'nozzle_mcu' shutdown: Stepper too far in past`); two viewers took the
  network down. The camera now runs at 10 fps and every viewer shares that
  one budget (streams and snapshots together), so a second tab halves each
  tab's frame rate instead of doubling the data. At most 2 streams stay
  open; a new one closes the oldest, so Mainsail's or Fluidd's fullscreen
  camera never comes up blank. Size, frame rate and the stream cap are in
  `harkcam.cfg` (new, editable in Mainsail); an update restarts a running
  camera. Tests in tests/test_harkcam.py.

## v0.4.18-alpha.2 (2026-11-03)

- **Fix: a CFS print start shut Klipper down on v0.4.18-alpha.1.** Applying
  a slot's hotend PID profile (`CFS_SLOT_APPLY`, part of every CFS print
  start) built the heater control with a stand-in config that did not
  know the new optional high-temperature PID options and raised, which
  Klipper treats as an internal error and a shutdown. Found on the first
  real print after the release; the stand-in now returns the defaults.
  Regression test. If you updated to alpha.1, update again before printing.
- **Console messages in words.** `MOTOR_STALL_MODE` says which motors
  confirmed and what the mode means; `MOTOR_FAULTS` shows the status codes
  only when a motor has any; `CFS_FEED_START/STOP` and a failed box
  command no longer print bus frames. The frames still go to klippy.log,
  and `console_frames: True` in `[k2_motor_bus]` or `[k2_cfs]` shows them
  in the console again.

## v0.4.18-alpha.1 (2026-11-03)

- **The melt limit is measured at print start and the print is held to
  it** (`hark_flow_cal`, `SET_MAX_FLOW`). After the slot is loaded and
  purged, still over the chute at print temperature, the flow steps up
  from 8 mm^3/s in 3 s steps while the nozzle strain gauge is read; where
  the pressure leaves the straight line of the low flows by 4% is the
  knee, and the print's moves are capped 3 mm^3/s under it. Purges, primes
  and the slicer's own limit are untouched; `END_PRINT` and `CANCEL_PRINT`
  clear it. Seven runs on CR-PETG at 250 C put the knee at 14-17 and the
  cap at 11-14 mm^3/s; 16 had printed gaps in inner walls. Off by default:
  `[gcode_macro _FLOW_AUTO] variable_on_print_start: 1` in
  printer-overrides.cfg turns it on; `FLOW_CAL_STATIC [SLOT= TEMP= APPLY=]`
  runs it by hand. The flow ramps that led here also showed that 260 C
  lowers the pushing force 20-37% but does not move the knee: the melt
  zone is the limit. Tests: tests/test_hark_flow_cal.py,
  tests/test_extruder_max_flow.py.
- **Every read on the extruder motor's bus came back one request late.**
  The nozzle board's bridge answers with whatever its buffer already
  holds, and the controller's reply lands after that, so the E motor's
  fault status, temperature and stall reads were always the previous
  answer. The bridge is drained first now. New diagnostics on the same
  bus: `MOTOR_VALUES MOTOR=x|y|e` (position, speed, id/iq current, MCU
  temperature), `MOTOR_GET_PROBE`, and `MOTOR_LOG_START/STOP` which
  samples a motor into a CSV beside the PA logs; `tools/flow/flow_test.py`
  logs the extruder servo through a ramp and `flow_analyse.py` prints its
  current and speed per step (on the K2 the servo kept 96-104% of the
  commanded speed and its current rose with pressure right up to 22
  mm^3/s: the gears hold, the hotend is the limit).
- **Fan rpm in Mainsail.** The part fan, hotend fan and (K2 Plus) PTC fan
  carry Klipper's own `tachometer_pin` on the K2's fan-feedback inputs, so
  Mainsail, the API and the touchscreen see each fan's rpm (part fan
  ~7500, hotend fan ~8000 at full on our K2). `[fan_feedback]` is gone;
  hark_safety and the chamber heater read the fans' rpm instead. The fans
  are powered through their PWM, so the rpm is only true at full speed;
  0 still means stopped.
- **Fan health and minimum speed** (`hark_fans`). `FAN_CHECK` reads each
  fan's full-speed rpm (the part fan with a 3 s blast) and keeps it in
  `hark_fans.json`; a reading 15% under the fan's usual, or no pulses, is
  reported with `!!` so the touchscreen shows it. `FAN_MIN_CAL` steps the
  part fan down until the tachometer reads 0 and saves the lowest turning
  duty plus 2% (8% on our K2) as its minimum; `M106` raises any lower
  request to it, so a fan told to run turns. `_FAN_AUTO` (on by default)
  checks the part fan at the start of every print and the hotend fan at
  the chute once hot. `FAN_HEALTH` shows the records.
- **Bed heater power on 110 V mains** (`hark_bed_power`, K2 only).
  Creality's config has a 220 V set (half power) and a 110 V set (full
  power, its own PID) and picks one by heating the bed 30 C at half
  power: at or under 0.35 C/s is 110 V. Ours only ever ran the 220 V set,
  a quarter of the power a 110 V printer's bed should have. The test now
  runs once before the first print's bed heat-up (about a minute from
  cold; 0.76 C/s on our 230 V K2) and the answer is kept in
  `hark_bed_power.json`; `voltage: 110|220` forces a set;
  `BED_POWER_CALIBRATE`, `BED_POWER_STATUS`, `BED_POWER_SET`.
- **Touchscreen: fan rpm and health in the Fans box** (the part fan's rpm
  or its usual, a Hotend fan line, warning colours after a slow or
  stopped reading), and a **new boot animation**: the Hark Tech badge
  lights up with its circuit traces, "K2 OpenKlipper" and harktech.co.uk
  (`harkscreen/bootanim`, built by the rewritten
  `tools/bootanim/make_bootanim.py`). The installer puts it in place and
  keeps Creality's set in `/mnt/UDISK/mainline-backups/boot-play-stock.tar`
  (uninstall.sh restores it); `OKL_BOOTANIM=keep` leaves the printer's
  own, `OKL_BOOTANIM=/folder` installs one made from your logo
  (docs/SCREEN-CUSTOMISE.md).
- **K2 Plus: no more beta gate.** The config has run on a real K2 Plus
  since 31 October (homing, Z tilt, probing, chamber heater, full prints,
  touchscreen), so `install.sh` no longer needs `OKL_K2PLUS_BETA=1` (the
  board-layout check stays); README, PROJECT-STATUS and the K2 Plus guide
  say so. A K2 Plus with a CFS is still untested.
- **K2 Plus: automatic belt tensioners** (`k2_belt_tension`). The
  motorised tensioners sit on the motor bus at 0x21/0x22 with its frame,
  so `BELT_TENSION_STATUS` reads each belt's newtons, slider position and
  calibration, and `BELT_TENSION CONFIRM=1` is Creality's routine (home,
  park at the back, motors off, tighten to 140 N, work the belt 200 mm
  each way, tighten again, save). `BELT_TENSION_MOVE` and
  `BELT_TENSION_CALIBRATE` are the service and factory commands. Not yet
  run on a real K2 Plus (docs/K2-PLUS-BETA.md step 10).
- **K2 Plus: saved Z tilt.** The whole correction of a `Z_TILT_ADJUST`
  run is kept in `hark_z_tilt.json` and `Z_TILT_APPLY_SAVED` puts it back
  without probing. Print start goes through `_Z_TILT_START`: `mode:
  "probe"` (default, as before) or `"saved"` (Creality's ADJUST_STEPPERS,
  about 30 s less per print).
- **Maintenance counters** (`hark_maintenance`): print hours, grams
  through the nozzle and cutter uses against Creality's thresholds
  (nozzle 20 kg, cutter 100k cuts, belt and PTFE 1000 h, shaper, lube,
  camera, fans, wipe strip, filter and desiccant 500 h). `MAINTENANCE_STATUS`,
  `MAINTENANCE_DONE ITEM=`; due items are listed when a print ends.
- **`FIRST_LAYER_PAUSE ENABLE=1`** pauses every print after layer 1 for a
  look (stock's FIRST_FLOOR_PAUSE), through the slicer's layer-change
  line. **`SILENT_MODE ENABLE=1`** is stock's quiet mode (accel 2500,
  150 mm/s, corner speed 5, speed 50%, `M204` held to 2500); `ENABLE=0`
  restores the limits. **A second extruder PID set above 280 C**
  (`pid_*_high_temp`, `high_temp_value`) as stock switches to for hot
  materials; the K2 extruder carries stock's values commented out.
- docs/PROJECT-STATUS.md lists what is still only in Creality's firmware
  after a full pass over 1.1.7.0, ranked.
- **Power-loss recovery** (new `klippy/extras/hark_plr.py`, `[hark_plr]`,
  after Jacob10383's power_loss_recovery and Prusa's power panic). While
  printing, right after a plain move line (G0-G3, never inside a macro
  such as a colour change) the file position and the print's state are
  noted; a note counts once the toolhead has made its moves, and the
  newest is written to `hark_plr.json` in the config folder every 10 s.
  Finished, cancelled or failed prints delete it; a shutdown (the MCUs
  lost power) keeps it. After a restart the console and the touchscreen
  ("Print interrupted": Discard / Resume) offer `PLR_RESUME CONFIRM=1`:
  Z from the bottom switches mapped into the print's nozzle-tap frame
  (k2_z_align now notes each Z motor's step count at the switches), home
  X/Y, heat the bed, raise it clear with the nozzle over the chute, heat,
  load and purge the slot (or prime the rear spool), restore PA, limits,
  mesh, excluded objects, G-code offsets and fans, go back over the part
  and down, then M23/M26/M24 from the saved byte. Up to 10 s is printed
  twice. K2 Plus: a Z tilt made after the switches is kept on average
  (warned over 0.05 mm). `PLR_STATUS`, `PLR_DISCARD`. Not yet tried on a
  real power cut. Tests: tests/test_hark_plr.py; the line watch was
  checked in real Klipper.
- **Silent load retries.** A CFS load that fails is rewound and tried
  again (`load_retries`, 2) before a colour change pauses, like Prusa's
  MMU3; replaces the single stage-0 retry.
- **Per-slot counts** (`hark_cfs_stats.json` next to the config, kept
  across restarts): loads, failed attempts, loads that needed a retry,
  paused changes, clogs, runouts and cut misses (counted only once the knife
  sensor has tripped on a cut since the restart, so a toolhead whose sensor
  never changes, like the DXC2, logs none). A warning when a slot
  fails 3 of its last 10 load attempts; `CFS_SLOT_STATS [RESET=<slot>|ALL]`;
  the touchscreen's slot menu shows the load record (in warning colour
  when the slot keeps failing).
- **Orca's own purge length for every colour change.** Orca's
  `{flush_length}` (the matrix times the flush multiplier, less what is
  flushed into infill, objects or support) was only used between two
  slots of the same material; a change of material looked the length up
  in the file's matrix, which ignores those savings and counted the flush
  multiplier twice. `_CFS_TC` now passes it as `FLUSH=` for a change of
  material too (at least the stock purge, at most 360 mm).
- **Cutter calibration with the X/Y motors**: `CFS_CUTTER_CALIBRATE
  METHOD=STALL CONFIRM=1` for toolheads whose knife sensor never trips
  (e.g. a Phaetus DXC2). Rams the cutter at the real cut speed 0.1 mm
  deeper each time from -5 to -11, reads both CoreXY motors' stall latches
  after each ram (homing X again after a hit, then clearing the stall flag
  homing leaves), and reports the first two hits in
  a row less `cutter_stall_offset` (0.4) as the `cutter_cut_x` to use, as
  stock motor_control and Jacob10383's CALIBRATE_CUT_POS do. Reported
  only. The first run on a K2 (11-02) read only the X motor and missed
  every hit: the stall latched on the Y motor (0x82). Now reads both; not
  yet re-run on a printer: stay with it.
- A filament sensor pin that stays in after an unload (a weak spring on the
  DXC2) is shaken free: 6 quick swings over the chute, then a second look,
  before pushing through the nozzle or stopping (`unload_shake_moves`).
- A CFS unload that fails after the cut (filament still at the nozzle
  sensor, hub blocked) wipes the nozzle at the chute before stopping: the
  cut lets the nozzle ooze, and it used to harden on the tip.
- Touchscreen: long words (file names) wrap instead of running off a box.

- **A failed colour change pauses the print instead of ending it.** Any
  error in CFS_TOOLCHANGE (cut, unload, load or purge) used to end the
  print (HT-P-2026-0416, 11-02: slot A did not feed at the 3-hour mark).
  Now, as stock does, the CFS is put idle, the print pauses at the chute
  with the nozzle hot and the fans back on, and the console and
  touchscreen say which slot failed and why. RESUME runs the new
  CFS_CHANGE_RETRY first: it reheats, works out what is left from the
  nozzle sensor (load and purge if the nozzle is clear; purge only if the
  new slot was loaded by hand; a full change if the old slot is still
  in), goes back over the print at the lifted height, comes straight down
  and saves that as the resume position. If the retry fails the print
  stays paused. The usual 30-minute paused timeout turns the hotend off;
  the retry reheats. `change_pending` / `last_change_error` in
  `printer.k2_cfs`. Tests: tests/test_cfs_change_pause.py.
- **Print start clears the old filament at its own temperature.** The
  filament left in the nozzle from the last print was cut and purged at
  the new print's temperature (PETG left in for a PLA print: cut and
  pushed out at 220C instead of 250C, a poor cut and a sticky, incomplete
  clear). CFS_PRINT_START and CFS_CHANGE_SLOT now heat to the old slot's
  record temperature when it is hotter, wait, cut, load and purge, then
  go back to the print's temperature, as a mid-print change and Creality
  and Bambu do. Tests: tests/test_cfs_old_filament_temp.py.
- **The load retries a slot that did not feed once by itself.** EXTRUDE
  stage 0's STAGE0_ODOMETER_TIMEOUT (0x09, the hub's measuring wheel did
  not turn for 2 s) now rewinds the hub and feeds again once before
  failing.
- **CFS loads up to ~10 s faster per colour change, and a slow feed no
  longer fails.** The load sends EXTRUDE stage 5 and waited up to 15 s for
  the box to answer. CFS firmware 1.5.0 does not answer stage 5 while it
  feeds: on 11-01 every change waited the full 15 s after the filament had
  already reached the nozzle sensor, and a feed taking longer than 15 s +
  3 s grace failed the load. Each send now waits `load_stage5_timeout`
  (1 s, as Jacob10383's driver does); no reply means still feeding, the
  nozzle sensor ends the wait (checked every 0.1 s) and `load_timeout`
  (90 s) still bounds it. Error replies (EXTRUDE_ERR8 retry etc.) are
  handled as before. Tests: tests/test_cfs_load_stage5.py.
- **PETG purge no longer curls back into the nozzle.** Creality flushes
  with the part fan at 30/255; the K2's part fan blows from one side, so a
  PETG strand cooled unevenly while it came out, curled up, stuck to the
  nozzle and blocked the chute (Grant's K2, 11-02). New `_PURGE_FAN` macro
  (`variable_material`, matched on the start of the slot's type like
  `_SOFT_FILAMENT`): PETG, PCTG, ABS, ASA and PC flush with the fan off,
  everything else keeps 30 (`variable_default`). Used by the colour-change
  purge (lowest of the old and new slot's materials) and START_PRINT's
  flush. The 5 s full blast that snaps the strand off is unchanged.
  Tests: tests/test_cfs_purge_fan.py.
- **K2 Plus config: three values back to stock** (from nur00's read-only
  review of the beta against his printer's own F008 config, 11-02): the
  extruder PID is Creality's K2 Plus set (14.296 / 1.271 / 40.206, its
  below-280C set; it was the K2's tuned values), the bed heater check is
  120 s (stock K2 Plus; the K2 uses 180) and Z_TILT_ADJUST travels at
  300 mm/s (was 200).
- OPEN-STACK.md: upgrade-server is disabled too (since 10-24), and the
  camera is Hark Cam MJPEG on 8080, not WebRTC on 8000.

## v0.4.17-alpha.1 (2026-11-01)

- **Touchscreen froze on the time zone picker** (K2 Plus report). Choosing a
  zone ran `/etc/init.d/system reload` (which also resets the clock chip
  with `hwclock`) on the screen's own loop, waiting up to 10 s per step.
  It now does what Creality's `/usr/bin/timezone.sh` does (uci zonename +
  commit, `/tmp/localtime` link, no service reload) in the background, and
  logs the zone and the time taken to /tmp/harkscreen.log.
- **A button that fails no longer stops the screen.** An error in a tap is
  logged and the screen carries on (rendering errors already were).
- The Status page redraws when the chamber heater's target changes.

## v0.4.16-alpha.1 (2026-11-01)

- **Eject the USB drive from the touchscreen** (Settings > Storage, next to
  Format). Moves G-codes and time-lapses back to the printer's storage; when
  Klipper's log is on the drive, restarts Klipper the way the printer starts
  it (the rc.local hook's `switch-to-mainline.sh` and config), which reopens
  the log internally and restarts Moonraker and the screen; the restarted
  screen finishes the eject. Then `sync` and `umount` (retried for 40 s),
  and "Safe to remove" or, if the drive is still busy, "switch the printer
  off before unplugging it". Refused while printing. The prefs flag
  `usb_ejected` keeps the drive unused (`storage-links.sh` and the screen)
  until it is unplugged, or Storage: USB is chosen while it is still
  mounted; no "USB drive found" prompt for an ejected drive.
- **Chamber target on the Status page.** With the K2 Plus chamber heater
  enabled, the Chamber gauge shows its target (`hark_chamber.requested`)
  like the nozzle and bed.

## v0.4.15-alpha.1 (2026-11-01)

- **Pressure advance calibration saves print-ready values by default.** The
  stationary strain-gauge measurement (`PA_CAL_STATIC`, the touchscreen's
  Calibrate PA) reads lower than the value that prints best; printed PA
  patterns put the factor at x1.34 for PLA and x1.13 for PETG (10-28). That
  was only in our test printer's overrides, so other printers saved PA
  13-34% low. `_PA_STATIC_SAVE variable_scale_material` now defaults to
  `{'PLA': 1.34, 'PETG': 1.13}` (other materials: `variable_scale`, 1.0).
  Already-saved slot values are not changed: run Calibrate PA again.

## v0.4.14-alpha.1 (2026-11-01)

- **USB drive: plug in and go.** The touchscreen asks once per drive whether
  to use a newly plugged drive for storage, and offers to format one the
  K2 cannot read (two confirmations). Format (also on Settings > Storage)
  makes the whole drive one FAT32 volume (`mkfs.fat -F 32 -I`, label
  K2PRINTER, the kernel's own driver; the K2 mounts a partitionless sda
  itself). Refused for anything but sdX (the K2's memory is mmcblk0), for
  sizes outside 256 MB-2.2 TB, while printing, and while the drive holds
  the G-code, time-lapse or log folders in use.
- **Time-lapse on the K2** (moonraker-timelapse, vendored and adapted: the
  K2 has no wget, frames are fetched with Python): one frame a layer from
  the chamber camera into RAM, the video rendered after the print with the
  K2's own ffmpeg at lowest priority, shown in Mainsail's Timelapse tab.
  Off until switched on (Mainsail or the touchscreen's Settings). The Orca
  profiles' layer change G-code takes the frames and reports the layer
  number (exact layer counts in Mainsail); TIMELAPSE_TAKE_FRAME is in the
  printer config everywhere and does nothing while off.
- **Storage choice covers G-code files, time-lapse videos and logs**: with a
  USB drive chosen, uploads (Moonraker writes its temporary upload file in
  the same folder), prints, thumbnails, videos and Klipper's log stay off
  the eMMC (system/storage-links.sh at start-up, before Klipper opens its
  log; the touchscreen moves G-code and videos between prints).
- **K2 Plus chamber heater on by default** after the supervised test on a
  real K2 Plus heated as stock did (`[hark_chamber] enable: False` turns it
  off). Mainsail's chamber box, the slicer's M141/M191 and the touchscreen
  set it.
- **Safety watch stays off the motor bus while homing**: a protection query
  between stall-homing arm (`MOTOR_STALL_MODE DATA=1`) and `G28 Y` made Y
  homing fail at a print start (10-31). It now waits while homing or stall
  homing is armed, and a few seconds after; fan checks carry on. The
  `[hark_safety] start_grace: 300` workaround can come out.
- **From upstream Klipper** (our base is 28 July): `PID_CALIBRATE` recommended
  values twice too high (Astrom-Hagglund Ku), now corrected, with a smaller
  oscillation band and `PID_PROFILE CALIBRATE` using the same fix; a lost
  MCU link fails waiting commands at once ("No communication with MCU")
  instead of hanging; `BED_MESH_CALIBRATE` always checks the mesh algorithm
  and the direct mode no longer shares its matrix; motion reports no stale
  speed between moves. Existing PID values are kept (upstream: re-tune only
  if heating oscillates).
- **Touchscreen Settings page** (gear in the side bar): panel brightness,
  chamber light off time, idle time before heaters and motors go off, the
  printer's time zone (picker of 17 regions, written to the printer's own
  setting) and the highlight colour. Kept in harkscreen-settings.json; the
  Klipper ones are sent again whenever Klipper restarts. The idle message
  shows the timeout in force. Also on the Settings page: screen-off time,
  and where G-code files are kept (the printer's storage or a USB drive in
  the K2's USB port; follows the drive when it is unplugged and plugged back,
  only while idle). While printing, the Controls page has Z offset buttons
  (-0.05/-0.01/+0.01/+0.05) and Save Z, kept for every print. Audited across
  1,320 page/state/box renders. The installer repoints a G-code link left
  dangling by a removed USB drive.
- **Touchscreen temperature and fan control** (nur00): tap the Nozzle or Bed
  gauge for a temperature box (presets, steps, limits from the config), the
  Chamber gauge for the K2 Plus chamber heater once enabled, and the fan in
  the bottom bar for part, side and exhaust fans (exhaust Auto = automatic
  chamber control). Audited across 1,800 renders; every command run through
  Klipper on both configs.

## v0.4.13-alpha.1 (2026-11-01)

- Touchscreen clock: `timezone: auto` (new default) uses the printer's own
  time zone as set in Creality's settings; it was fixed to UK time. Updating
  switches the shipped `timezone: uk` to `auto` when the printer has a time
  zone set.
- **Klipper fix: small arcs printed as straight lines.** Klipper's G2/G3
  support cuts every arc into pieces of one fixed length and rounded the
  count down, so any arc shorter than two pieces became a single straight
  chord: a half circle of radius 0.3 mm (fillets, letters, small holes)
  missed its curve by 0.3 mm at our resolution 0.5. Measured on 564,000 arcs
  from six real K2 prints: worst miss 0.30 mm. `gcode_arcs` now rounds up and
  takes `max_deviation`: arcs are cut by accuracy, with `resolution` as the
  longest segment. The K2 config uses 0.01 mm / 2 mm: worst miss 0.01 mm
  with 11% fewer moves than before (lighter on the K2's processor). Upstream
  Klipper has the same bug. If you set `[gcode_arcs] resolution` in
  printer-overrides.cfg, remove it. New test: tests/test_gcode_arcs.py.

## v0.4.12-alpha.1 (2026-11-01)

- **Fix: no print preview on the K2 for OrcaSlicer files** (Mainsail and
  touchscreen). Creality's Moonraker read OrcaSlicer files as an unknown
  slicer, which skips thumbnails (and the slicer's time estimate). The
  installer now adds OrcaSlicer to its PrusaSlicer-style reader, as current
  Moonraker does; the original is backed up and uninstall.sh restores it.
  Files already on the printer keep their old details: send them again.
  Checked on Creality's metadata.py with a real Orca 2.5 file: "Unknown",
  no thumbnails before; OrcaSlicer, 300/96/32 px thumbnails after.

## v0.4.11-alpha.1 (2026-11-01)

- **K2 driven by a separate PC: the touchscreen now updates itself.** A host
  update replaced Klipper's files on the PC only; the touchscreen program on
  the K2 board stayed on whatever was copied at setup (Grant's was from
  10-28, missing every screen fix since). While idle, the screen now fetches
  the release the host runs from GitHub, checks it, keeps the old copy and
  restarts; a copy that fails to start is rolled back and not fetched again.
  One manual copy is needed to get this version onto an existing setup
  (docs/EXTERNAL-HOST.md, K2 side step 6). The installer now writes the
  screen's VERSION file.

## v0.4.10-alpha.1 (2026-11-01)

- **Fix: colours bled on multicolour prints.** An OrcaSlicer printer preset
  whose change-filament G-code lacks the `next_purge` line passed no flush
  length, so every PLA-to-PLA change purged a fixed 70 mm. Orca's own matrix
  in HT-P-2026-0416 asked for up to 743 mm^3 = 309 mm (black to white).
  `[k2_cfs] toolchange_purge_from_file` is now on by default: the printer
  reads the flush matrix from the print file itself. Colour-change purges
  can now be up to 360 mm (was 240), the load's own limit. New test:
  tests/test_cfs_flush_matrix.py.

## v0.4.9-alpha.1 (2026-11-01)

- Touchscreen preview: the thumbnail was asked for once, the moment a print
  started. A file the slicer had just uploaded and started could still be
  in Moonraker's metadata scan, and the screen then showed no preview for
  the whole print. A miss is now retried every 15 s for 5 minutes, and the
  reason is written to /tmp/harkscreen.log.

## v0.4.8-alpha.1 (2026-11-01)

- Fixed: every K2 Plus warned "Motor check: ... calibration param 19 is 0.15
  ... may not be calibrated" for all four motors at start-up. K2 Plus motors
  read 0.15 there with a normal calibration offset (param 09); the warning
  now needs the offset itself near zero.
- Touchscreen: messages from while the printer was idle (start-up lines,
  console typos) no longer pop up when the next print starts; the heating
  rings and spinners of the page underneath no longer draw over a box.
- Touchscreen: only one box shows at a time (a question, then an error or
  safety message, a calibration result or pick, the slot menu, an update
  offer). A PA calibration result clears when a print starts, or after 10
  minutes. The busy banner shows on the Status page only (other pages show
  the work in the header) and fits its text; the footer's fan no longer
  animates through it. Checked across every page, printer state and box
  (924 combinations) for overlapping, clipped or off-screen text.

## v0.4.7-alpha.1 (2026-11-01)

- **Fix: colour changes low in a print stopped the print.** A CFS change
  below about Z 2.5 mm failed with "CFS move requires Z >= 4.500 (current
  4.461)". The change lifts to `purge_min_z` before the cut, but it sent
  that height as G-code Z while the purge gate checks the real toolhead
  height. The hot-nozzle first-layer offset (about -0.04 mm for PETG at
  250C) left the nozzle just under the gate. The lift, and the
  filament-path retry's lift and return, now allow for the G-code offset.
  New test: tests/test_cfs_toolchange_lift.py.

## v0.4.6-alpha.1 (2026-11-01)

- **Print preview on the touchscreen:** the Status page shows the slicer's
  thumbnail of the print, a faint ghost that fills in with colour from the
  bottom as Z climbs (Z / model height from Moonraker's metadata), with a
  shimmering line at the layer being printed. Shown in full when the print
  completes. Files without a thumbnail keep the old layout.
- Touchscreen animations: boxes (confirmations, notices, slot menu, results)
  fade in and out; error notices pulse their warning icon.
- Touchscreen fit pass on every page with the printer's font: long filament,
  file and network names end in "…" instead of running off their tile or
  under buttons, CFS slot names use two lines, button labels shrink to fit,
  a long print-start step ends in "…".

## v0.4.5-alpha.1 (2026-11-01)

- **Touchscreen notices:** a pending update shows a box with **Update now**
  and **Later** (Later puts that version off for 24 h; the Machine page row
  still updates any time). A print that stops on an error shows the reason,
  and error messages during a print (safety watch, runout, failed bed mesh)
  show in a box with OK; they wake the screen. While idle only safety-watch
  and chamber-heater messages pop up. A Klipper shutdown shows Klipper's own
  reason on the not-ready page.

## v0.4.4-alpha.1 (2026-11-01)

- **Cancel works like stock:** `CANCEL_PRINT` runs `END_PRINT` (heaters off,
  lift, park) instead of stopping dead with the motors off. The safety watch
  cancels with `CANCEL_PRINT SAFE=1`: no motion, motors off, as before.
- **END_PRINT keeps the motors on** (stock comments out `M84`) and lowers the
  bed half way, like stock's END_PRINT_POINT, so the bed no longer drops on
  the K2 Plus and the print is presented.
- **Warm start:** a print that follows one that finished or was cancelled
  normally, with the motors still on, skips `KZ_ALIGN_BOTTOM` and `G28 X Y`;
  the Z tap (and the K2 Plus Z tilt) still runs.
  `[gcode_macro START_PRINT] variable_warm_start: False` always homes in full.
- **Chamber light auto-off:** `[gcode_macro _LIGHT_IDLE] variable_off_after:`
  seconds after a print, a cancel or start-up (0 = stays on, the default).
- Idle timeout messages show the configured time; `[idle_timeout] timeout:`
  in printer-overrides.cfg sets how long before heaters and motors go off.
- **Network announce:** Moonraker `[zeroconf]`, added to existing installs.
- **Nozzle tap with the fans down:** like stock `prth_min_fans`, the hotend
  fans drop to 60% while the strain gauge is armed (8 s settle,
  `prth_fan_settle`), held through the tap. Fan vibration fired hot taps on
  the K2 Plus with nothing touching. The safety watch checks the hotend fan
  only at full power.
- **Failed bed mesh:** the nozzle is cleaned and Z and the mesh measured
  again (`variable_dirty_retries: 2`) before the print stops and asks for a
  nozzle and plate clean.
- **K2 Plus first layer:** Creality's own hot-nozzle correction
  (0.017316 + 5.1e-6 x (print - tap temperature)^2, 0.050 mm for PLA at
  220C). `variable_z_offset` is your fine-tune, in Creality's direction
  (negative = nozzle closer).
- **K2 Plus beta, first prints on a real K2 Plus:** hotend fans on toolhead
  PB7 + main PB1 as stock; G28 outside a print sets Z from the bottom
  switches first; scrub and probe points from stock; chamber heater
  supervisor (`[hark_chamber]`, off until enabled). A printer already on the
  K2 Plus config now updates with the Update button like a K2 (the first
  install still needs `OKL_K2PLUS_BETA=1`).

## v0.4.3-alpha.1 (2026-11-01)

- **K2 Plus (F008) beta config** (`k2plus-beta` branch, untested on a real
  K2 Plus): `config/mainline_stage2_k2plus.cfg`, generated from the K2 config
  by `tools/k2plus/make_k2plus_cfg.py` from Creality's stock K2 Plus 1.1.7.0
  values. Two closed-loop Z motors woken on the motor bus (`bus_motors`),
  extruder address list (`extruder_addr`), two bottom switches in
  `k2_z_align` (`endstop_pin: PA15, PA8`) plus `KZ_ALIGN_MEASURE`,
  `Z_TILT_ADJUST` in START_PRINT, `CHUTE_POSITION_CHECK`. The installer takes
  the K2 Plus only with `OKL_K2PLUS_BETA=1` on the board layout the config
  was written for. Tester guide: docs/K2-PLUS-BETA.md.
- **Filament sync with stock OrcaSlicer:** lane_data now carries Orca's own
  filament id for Creality filaments (`klippy/extras/hark_orca_ids.json`,
  built by `tools/orca/make_orca_filament_ids.py` from Orca's Creality K2
  profiles), so OrcaSlicer 2.5.0-beta and newer pick "Hyper PLA @K2-all"
  instead of "Generic PLA". Our own library id moves to `k2_filament`. Setup
  in docs/INSTALL.md, "Filament sync with OrcaSlicer".
- Fixed: after a restart Orca could see empty CFS slots. Two lane_data posts
  raced at start-up (CFS not found yet, then found) and the older, empty one
  could land last; one poster now always sends the newest slots.
- hark_safety watches every motor k2_motor_bus wakes (Z and Z1 on the K2
  Plus) instead of a fixed X/Y/E list.
- Chamber fan: `variable_prefer_material: 1` uses the material table even
  when the slicer sends a chamber temperature (OrcaSlicer's K2 filament
  profiles all send `M191 S35`).
- **The touchscreen shows what the printer is doing** during a print start,
  load, tool change, runout refill or calibration: the current step
  (homing, heating, loading slot X and purging, measuring pressure advance,
  cooling and wiping, Z tap, bed mesh, purge, prime line...) with a timer,
  the earlier steps with their times, the total set-up time and the latest
  console line. Macros set it with `_STAGE TEXT="..."` (`printer["gcode_macro
  _STAGE"].text` for other UIs).
- **Calibrate PA on the touchscreen and in Mainsail runs the stationary
  test** (`PA_CAL_STATIC SLOT=x SAVE=1`, with the per-material scale) instead
  of the older moving one, and the touchscreen shows its result (saved value,
  measured value and scale). With auto PA on load, "load then calibrate" no
  longer measures twice.
- **Soft filaments (TPU, TPE):** loads, the print start's prime-out, flush
  and prime line run them at a flow cap (`[gcode_macro _SOFT_FILAMENT]
  variable_max_flow`, default TPU 3, TPE 2 mm3/s) so they don't buckle in the
  extruder gears, and the automatic pressure advance test is skipped for
  them (the slot keeps its saved PA).
- Prime line: the nozzle lifts 1 mm after the Z0 wipe, so the slicer's first
  travel no longer drags it across the plate.
- **Mainsail updates come from the Hark releases only**
  (grant0013/mainsail, full releases): stock mainsail-crew/mainsail would
  replace the Hark build. The updater's beta channel takes the newest
  published release (GitHub lists the one marked Latest first).
- **External Klipper host: updates from Mainsail's Update Manager.** Each
  release now carries `k2-openklipper-host.zip`
  (`tools/release/make_host_zip.py`, attached by a release workflow), which
  Moonraker installs with `[update_manager k2-openklipper]` (type zip). Setup
  in docs/EXTERNAL-HOST.md, "Updating a host".

## v0.4.2-alpha.1 (2026-10-28)

- **CFS lights stay white:** the driver now talks to the CFS every 2 s
  (`env_poll_interval`, was 10 s). With the longer gap the CFS showed red
  flashing (not connected) in quiet stretches such as the print start's mesh,
  until the next feed.
- **Chamber fan by material:** without a slicer `M141`, the print start
  takes the chamber target from the loaded filament
  (`[gcode_macro _CHAMBER_FAN] variable_material_targets`, default PLA/TPU
  35C, PETG 40C, ABS/ASA/PC/PA 50C); the exhaust fan vents 2C above it.
- Hark Screen switches the panel on at start (a restart could leave it dark
  if the previous copy had put it to sleep).
- **End-of-print vent** (opt-in): `variable_end_vent: 180` runs the exhaust
  fan at full for that many seconds after a print or cancel, to clear fumes
  and cool the chamber. The next print start stops it.
- **Printed flow and retraction tests from the screen or Mainsail**
  (`[hark_calib]`): Flow test and Retraction test in the slot menu (screen)
  and slot dialog (Mainsail), or `CALIBRATE_FLOW SLOT=x` /
  `CALIBRATE_RETRACTION SLOT=x`. The printer writes and prints the test
  (nine labelled flow-ratio pads; seven labelled pillar pairs, each pair's
  travel retracting by its own length), then asks for the best one, a
  picker on the touchscreen and the Mainsail card plus a Mainsail prompt.
  The pick is saved to the slot (`FLOW=` / `RETRACT=`), so OrcaSlicer and
  the next print use it. Mainsail revision 3.

## v0.4.1-alpha.1 (2026-10-28)

- **Automatic pressure advance when a slot loads** (opt-in):
  `[gcode_macro _PA_AUTO] variable_on_load: 1` measures it with the nozzle
  still over the chute after `CFS_LOAD_SLOT` / `LOAD_FILAMENT`, and
  `variable_on_print_start: 1` when a print start loads a different slot. A
  plausible result is saved to the slot (`PA_CAL_STATIC ... SAVE=1` does the
  same by hand); a failed one is reported and the load carries on.
- `RUN_SAFE RUN= FINALLY= [ON_ERROR=report]` ([hark_safe_run]): runs a macro
  and always its cleanup. `PA_CAL_STATIC` uses it, so a failed test no longer
  leaves the nozzle hot.
- **Stronger nozzle wipe** (opt-in): `[k2_cfs] clean_brush_strokes` adds
  full-length strokes across the silicone brush (`clean_brush_left_x` /
  `clean_brush_right_x`, about X146-158 on the F021) after Creality's
  circles, and the wipe speed and acceleration limits are lifted (e.g.
  `clean_speed: 300`, `clean_circle_speed: 250`, `clean_accel: 10000`). It
  took hardened filament off that the stock wipe left (10-28).
- PA test: 2 mm pressure relief afterwards, so the tip does not weep after
  the wipe. Auto PA can scale the stationary value to the printed one per
  material (`[gcode_macro _PA_STATIC_SAVE] variable_scale_material`, e.g.
  `{'PLA': 1.34, 'PETG': 1.13}` from chevron patterns,
  `tools/pa/pa_pattern.py`).
- **First layer, after the K2 Plus firmware's method:** per-material
  offsets, `variable_hot_z_material: {'PLA': -0.01}` in `START_PRINT`, added
  to `hot_z_comp` (material from `START_PRINT MATERIAL=` or the loaded slot's
  record), alongside its nozzle growth rate (`variable_hot_z_rate`, 0.00083
  mm/C in that firmware).

## v0.4.0-alpha.1 (2026-10-28)

### Printers without a CFS, and any CFS found by itself

- **K2 without a CFS** (filament from the rear spool holder), handled like
  stock and on the fly: new `[k2_cfs] cfs_fitted: auto` (default) looks for
  the CFS at every start, and a CFS unplugged or plugged in while the printer
  is idle is noticed within about 30 s with no restart (`True` always expects
  one, `False` never uses one; `OKL_CFS=yes|no` for the installer). The
  external spool has its own filament record, slot `E` (`CFS_SLOT_SET SLOT=E
  ...`), which OrcaSlicer sees as its first filament without a CFS. Without a
  CFS the box is not polled, feed and pre-load calls do nothing, the print
  start primes the spool at the chute, T0 uses slot E and T1-T3 stop with a
  message. With `True` and a CFS that does not
  answer, print starts and CFS loads stop before homing or heating. New `LOAD_FILAMENT` and
  `UNLOAD_FILAMENT` (Mainsail Load/Unload buttons): heat, feed and purge at
  the chute; cut at the knife and pull back. Runout pauses with a plain
  message. Mainsail (revision 2) shows an External spool card in place of the
  CFS card and the touchscreen an External spool page in place of the CFS
  page, with filament editing, load/unload and pressure-advance calibration;
  Mainsail's slot dialog now also has load, unload and calibration buttons
  for CFS slots. See docs/INSTALL.md, "Printers without a CFS".
- **The CFS is found without a configured id.** The shipped config carried
  our test printer's CFS id (`cfs_uniid`), which is what re-addresses the CFS
  after a power-off, so another printer's CFS could go unanswered after a cold
  start. At startup the driver now asks the CFS at its address, and if it does
  not answer, uses the stock discover broadcast (`00 a1`, after Jacob10383's
  AutoAddressClient) to get the id and give it back its address; a CFS
  powered up while the printer runs waits in its loader and is started with
  the loader-to-app broadcast (`00 0b 01`), as Jacob10383's firmware does.
  `cfs_uniid`
  is optional (the installer copies it from Creality's config); `cfs_detect`
  turns the search off.

### Ported from Jacob10383's K2 Plus firmware

Logic adapted (GPLv3, with credit in each file) from
[Jacob10383/k2-plus-custom-firmware](https://github.com/Jacob10383/k2-plus-custom-firmware).

- Motor fault detection fixed: a faulted controller answers with a status
  byte of 02, which the watch used to read as no answer, so it never tripped.
  Replies are now parsed and decoded (logic adapted from Jacob10383's K2 Plus
  firmware): only an error code pauses or cancels, and the message names it
  (for example "excessive position tracking error"). Warnings such as low
  supply voltage or a hot controller MCU are reported and the print carries
  on. Print start reads, clears and re-reads the motor faults.
- `[k2_motor_bus]` checks replies (CRC, sender address, function echo) so a
  late CFS reply or noise is not taken as a motor reply, and retries motor
  reads once (`reply_check`). `MOTOR_STALL_MODE` reports a missing echo
  (`stall_mode_check: abort` stops the homing instead). New diagnostics:
  `MOTOR_FAULTS`, `MOTOR_CLEAR_FAULTS`, `MOTOR_TEMPS`, `MOTOR_E_ADDR`, a
  calibration check at wake, optional `homing_fault_check` and
  `temp_poll_interval`.
- PRTouch: fail-closed arming (the MCU's acknowledgement is checked, a probe
  is refused when the trigger line already reads contact, and a line that
  does not release is reported), the 64-sample pressure buffer is logged when
  a probe never triggers, and mesh taps that trigger far above the bed (for
  example on a plastic blob) are re-probed once, then stop the mesh. Optional,
  off by default: multi-tap selection (keep the tightest taps of a window) for
  the Z home and mesh points, a temperature-scaled hot-nozzle correction
  (`variable_hot_z_rate`), scrub-until-clean before the Z tap, one retry after
  a missed probe.
- PRTouch: `PRTOUCH_SCRUB`, the K2 Plus strip-detecting nozzle scrub. Three
  normal and three firmer taps (MCU hold thresholds x 2.5) at the strip centre
  tell a flexible tab from a solid strip and set the depth (0.15 or 0.05 mm),
  then the nozzle scrubs the strip line following its measured slope and
  repeats until the contact stops dropping. K2 coordinates (X155-165,
  Y264.5-266.5) come from the existing strip scrub. Opt-in:
  `NOZZLE_CLEAR METHOD=detect`, or `variable_scrub_method: 'detect'` in
  `START_PRINT` to scrub before the Z tap; settings `scrub_*` in
  `[prtouch_mainline]`. Default print starts are unchanged.
- CFS: a same-filament runout refill purges 40 mm instead of the full colour
  purge (`runout_purge_length`), box BUSY replies are retried, a final load
  nudge that barely moves (0x0E) counts as success when the nozzle sensor sees
  filament, every status code has a plain-English message, slot-event replies
  are no longer read as temperature and humidity, tool changes accept the slot
  feeding the print when the box reports none (checked against the hub
  sensor), and the load sees filament arrive within 0.1 s. Optional, off by
  default: a PTFE-freeing toolhead sweep before stall retries, purge lengths
  from the file's flush matrix, clog detection from the measuring wheel.
  `CFS_RFID_READ` reads a slot's RFID record. `CFS_STATUS` no longer wipes the
  feeding slot.

### Pressure advance and flow

- `PA_CAL_STATIC SLOT=x`: pressure advance from nozzle force with the nozzle
  standing still over the chute (the way Bambu's force-sensor printers do it),
  using Dmitry Butyugin's `pa_tester` (GPLv3, from his Klipper branch) with the
  K2 strain gauge as its load cell. The gauge samples in bursts, so step
  lengths are varied (`segment_jitter`) and steps whose start was not sampled
  are left out (`max_start_gap`); both the speeding-up and slowing-down steps
  now fit. On our printer: PLA 0.048, PETG 0.065.
- Flow tools (`tools/flow/`): a maximum-flow test that steps the flow over
  the chute and finds where the nozzle pressure leaves its trend (PETG about
  16 mm3/s, PLA about 22-24 mm3/s at 250/220C here), and a flow-ratio pad
  generator (nine labelled pads around the slot's ratio; pick the smoothest
  and save it with `CFS_SLOT_SET SLOT=x FLOW=`).

### Other

- `OKL_UPDATE_CHECK` always shows the update dialog (a Mainsail opened after
  the timed check never saw it).
- External host guide: the two-file config layout, delete the shipped ARM C
  helper on a PC, and how to update a host.

## v0.3.0-alpha.1 (2026-10-27)

### Updates and settings

- Updates from GitHub releases only (tested versions, never branches): a
  dialog in Mainsail with **Update now**, an **Update** row on the
  touchscreen's Machine page, `OKL_UPDATE_CHECK` / `OKL_UPDATE CONFIRM=1`
  (`[hark_update]`), and `install.sh --update`. Never offers an older version.
- The configuration is now `k2-openklipper.cfg` (managed, refreshed from the
  installed version on every start) plus `printer-overrides.cfg` (this
  printer's settings, loaded last, never touched by updates). The first
  update moves a v0.2 install's settings across. SAVE_CONFIG blocks in
  printer.cfg are kept.
- `creality-update.sh`: saves your settings to the G-code folder and returns
  the printer to stock for a Creality firmware update; the installer restores
  them afterwards.

### Stock features

- Runout auto-refill: `CFS_RUNOUT_REFILL` loads another slot with the same
  material and colour from the runout pause and resumes; if none matches, or
  anything fails, the print stays paused as before.
- Early runout warning: when the end of a spool passes its CFS slot's entry
  sensor mid-print, the console, Mainsail's status line and the touchscreen
  say which slot takes over (or that the print will pause), while about a
  tube's length is still on its way to the nozzle.
- Automatic chamber fan: the exhaust fan vents above the chamber target (35C,
  stock's watermark) while printing; M141/M191 set the target; an explicit
  M106 P1 / M107 P1 wins for that print.
- Creality's Fluidd page (4408) talks to the open stack's Moonraker.
- Hark Screen stops Creality's screen app (`display-server`), which could draw
  over it after an install without a reboot and used CPU Klipper needs;
  `switch-to-stock.sh` and the uninstall start it again.
- No nginx access logs: on the K2 they live in RAM, and a camera-polling tab
  filled 222 MB overnight.

### Installer

- `install.sh` / `uninstall.sh`: one-command install next to the stock
  firmware with full backups, and one command back to stock
  ([docs/INSTALL.md](docs/INSTALL.md)). Tested end to end on a stock K2
  (install about a minute, reboot, test print, uninstall, clean reinstalls).
- Asks whether the stock extruder or a Phaetus DXC2 is fitted and sets the
  post-cut pull length (10 or 20 mm) and cutter depth (the printer's own
  Creality calibration for stock; at least -8.0 for the DXC2). The shipped
  config now defaults to the stock extruder.
- Waits for Klipper after install and clears a main board left shut down by
  stock Klipper.
- Edits the printer's own `/etc/init.d/app` in place (removes master-server,
  Monitor and upgrade-server from its start list) instead of shipping a
  modified copy of Creality's script; `system/app.init.mainline` is gone.
- Warranty note in the install guide.

### Start sequence

- The cool-wipe no longer parks at the far-right return point between its
  four wipes (`NOZZLE_WIPE PARK=0`); the head stays over the chute.

### Klipper on a separate PC (external host)

- Klipper and Moonraker can run on any Linux PC, connected to the K2's
  mini-USB port. The K2 board turns into a three-port USB serial gadget and
  relays its main MCU, nozzle MCU and motor/CFS bus (`host/`,
  [docs/EXTERNAL-HOST.md](docs/EXTERNAL-HOST.md)). klippy went from about 108%
  CPU on the K2 to a median 5% of one core on a Celeron host; the first
  7.5-hour print had zero "Timer too close" and zero invalid bytes.
- Automatic reconnect when the K2 reboots or the cable is replugged.
- The K2's internal camera works on the host with a USB-A lead
  (`k2-camera.service`, ustreamer MJPEG, 15 fps).

### Touchscreen

- Generic default look: the Klipper logo and Klipper's colours, header
  "K2 OpenKlipper". The Hark Tech look moved to `harkscreen/themes/hark-tech.cfg`.
- [docs/SCREEN-CUSTOMISE.md](docs/SCREEN-CUSTOMISE.md): your own name, logo,
  colours, font and pages, edited in Mainsail and applied live.
- A mistyped number or a broken line in `harkscreen.cfg` no longer stops the
  screen: it falls back to the default or keeps the last good settings.

### Print safety

- `[hark_safety]`: pauses when the hotend or part fan is commanded on but its
  tachometer reads zero, cancels on an X/Y motor controller fault, and pauses on
  an extruder controller fault (clog or jam). Stock firmware did this in
  master-server and motor_control, which the open stack does not run.
- Hotend `max_temp` back to the stock 350.
- `PAUSE` lifts the nozzle 2 mm and parks it off the part. A job left paused
  for 30 minutes turns the hotend off but keeps the bed and homing, so it can
  still resume.

### First layer and print start

- First-layer height correction `hot_z_comp` (0.04 mm): Z is probed with the
  nozzle at 140C but printed hotter. Stock PRTouch corrects this
  (`temp_non_linaer_c` 0.045); the open driver did not, and edge-to-edge first
  layers lifted.
- Faster start: the bed waits only while it is still heating (no M190 settle
  or cool-down wait), and mesh taps run at 3 mm/s. Tap speeds of 0.75, 3 and
  5 mm/s measured the same bed shape.
- Cold starts get an extra 90 s soak, because the plate edges warm after the
  centre.

### AI failure detection (`tools/ai-detect/`)

- Obico's failure model on every 10th second, with a local vision-language
  model (Qwen3-VL 4B on llama.cpp, CPU only) as a second opinion: it confirms or
  drops Obico warnings and takes its own look every 3 minutes. Runs on the
  host PC, alerts only by default.

### Colour changes

- Cleaner cuts: cut position X-8.0 at acceleration 5000; the CFS rewind now
  takes about 15 s instead of 24 s, and the "nozzle sensor still detects
  filament" stops are gone (23/23 clean on a two-colour test print).
- Automatic clearing of a snapped piece left under the nozzle sensor.
- The tool change no longer waits for a fully settled PID; travel at
  Creality's speeds. About 101 s per change, down from 113-131 s.
- Chute purge per change from the slicer's flush matrix (`{flush_length}`),
  run as Creality's pulsed flush blocks with a 5 s fan blast and a full wipe.

### Print start

- Nozzle cleaning copied from Creality Print's K2 profile, including its
  front-edge prime line.
- The adaptive mesh covers the prime tower when the slicer passes its
  position (`TOWER_X`/`TOWER_Y`/`TOWER_W`); the tower no longer comes loose.
- `BED_MESH_CHECK` stops a print on an implausible mesh.
- CFS load, unload and PA calibration take Z from the bottom switch, with no
  nozzle contact.

### Ideas from Kalico, as add-on modules (no core changes)

- `RELOAD_GCODE_MACROS`: reload macro bodies without a restart.
- `PID_PROFILE`: named hotend PID profiles, loaded per CFS slot material.
- `BED_MESH_CHECK`: deviation and slope limits on the probed points.

### Tools

- `tools/multicolour-test/`: a generated two-colour pumpkin test print.

## v0.2.0-alpha.1 - 2026-10-25

### New

- **Strain-gauge pressure advance calibration** (`PA_CAL_RUN`,
  `pa_pressure_log.py`, `pa_analysis.py`): per-slot PA measured over the purge
  chute, validated by a printed comparison. See `docs/PA-CALIBRATION.md`.
- **CFS slot records** (`hark_cfs_slots.py`): per-slot filament, temperatures,
  PA, flow and retraction, applied on slot selection and mirrored for
  OrcaSlicer.
- **Head accelerometer driver** (`lis2dw_k2.py`) for `SHAPER_CALIBRATE` on
  Creality's nozzle-board LIS2DW protocol.
- **Hark Screen** touchscreen UI and **harkcam** MJPEG camera for Mainsail.
- **Motor controller tooling**: `MOTOR_BUS_SEND READ_LEN/TIMEOUT` for
  telemetry, a full parameter map, scan and A/B test tools. See
  `docs/MOTOR-CONTROLLER.md`.

### Print start

- One heat cycle before probing: CFS load/purge at temperature over the chute,
  a cool-wipe, a clean precise Z tap, a bed-strip scrape and the mesh.
- PA15 bottom-switch Z reference on every print (`k2_z_align` now allows it
  until the first extrusion).
- Adaptive heat soak for jobs without a slicer tool.
- The swamp-and-drag purge line keeps a margin from the parts.

### CFS

- Idle pre-loading (spool take-up) restored after boot and failed loads.
- EXTRUDE_ERR8 retry, stale active-mask cleanup, a purge-tail retract and a
  fan blast before the wipe.
- `CFS_CHANGE_SLOT` and `CFS_LOAD_SLOT` for idle slot changes; firmware
  retraction set per slot.

### Tuning on F021

- Input shaper X mzv 54.8 Hz / Y mzv 45.4 Hz, extruder PID at 250 °C,
  minimum cruise ratio 0, `pressure_advance_smooth_time` 0.06.
- `[gcode_arcs] resolution: 0.5`. 0.1 starved the move queue on an arc-heavy
  organic model (MCU "Stepper too far in past"); 1.0 shows chord joints.

### Fixes

- Manual G28 no longer runs the in-print nozzle wipe; the in-print wipe is
  skipped around START_PRINT's own Z home.

## v62 - 2026-07-29

### Printer control

- Improved the experimental host PRTouch fallback classifier with contact
  hysteresis while retaining conservative entry detection and three-window
  persistence. The validated v62 motion stop remains the PA15-to-PC7 hardware
  edge through native Klipper trsync.
- Kept Creality's rough-home, thermal-settle, nozzle-clean, precision-Z-home
  sequencing before adaptive bed meshing.
- Moved to the purge bucket immediately after adaptive mesh so nozzle ooze
  cannot land on the measured surface.
- Corrected CFS steady-feed validation and failure cleanup.

### Scheduling and UI

- Restored Creality's factory-safe 1.0 mm arc resolution after a 0.1 mm setting
  caused dense move queues and a dual-MCU timing shutdown.
- Added isolated Mainsail 2.18.2 on port 4409 and Moonraker on port 7126.
- Kept the legacy Fluidd/Moonraker pair on ports 4408/7125 for rollback.
- Exposed all active open-stack configuration through Mainsail.

### Final print-start fixes

- Disabled the late firmware-incompatible Klipper updater construction that
  left Moonraker's connection task incomplete and caused 20-second
  `/printer/print/start` timeouts.
- Added the safe OrcaSlicer initial tool-change Z guard and removed the source
  of the pre-first-layer left-side bed scrape.

### Live validation

- Verified Moonraker ready with no warnings or failed components.
- Verified a safe nonexistent-file start probe reached Klipper in 0.061 s.
- Verified real Orca upload and print start.
- Verified homing, nozzle cleaning, second PRTouch home, adaptive mesh,
  purge-bucket parking, CFS purge, and first-layer printing.
- Benchy passed 32% with no pause, MCU timing error, or reported toolhead
  stall at the saved validation point.

### Known items

- A completed long print is still required for production qualification.
- Print-duration accounting includes startup/CFS activity incorrectly and may
  display an unrealistic value in the UI; motion and virtual-SD progress are
  unaffected.
- Creality's stock touchscreen control plane is unavailable while
  `master-server` remains disabled.
