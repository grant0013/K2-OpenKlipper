# Changelog: Hi OpenKlipper

## v0.1.0-alpha.1 (draft, not released)

The first version for the Creality Hi (F018). It is built on K2 OpenKlipper
v0.4.25-alpha.1, with chosen fixes from v0.4.26 and v0.4.27.

Items marked **(new)** have passed the automatic tests but have **not run on a
Hi yet**. The rest has been printing on the test Hi.

### Faster pressure advance measurement (new, 20 Dec 2026)

- **(new) The pressure-advance sum takes seconds, not minutes.** Without scipy
  (the Hi and the K2 have none) it searched from up to 8 starting points,
  1,300-1,500 tries each: 3-6.5 minutes on the Hi with the nozzle held hot. A
  bounded search (what scipy would do) needs about 70 and gives the same
  answer. It also runs on the core Klipper is not using. A new spool's
  measurement now takes about 2.5 minutes instead of about 8.
- The new-spool message now says it is measured when you load it.

### Faster print start (new, 20 Dec 2026)

The start took 8 minutes from warm and 9.5 from cold. Expected now: about 2
minutes less from warm, 3 from cold.

- **(new) Mesh, gantry levelling and the strip touches probe at 3 mm/s from 1 mm
  up**, as the K2's mesh always has. The bed taps stay at 1 mm/s.
- **(new) The first bed tap starts nearer the bed** when its height is already
  known (after a tap or the nozzle clean), and the strip touch starts 3 mm
  lower. Each still searches as deep as before.
- **(new) Fewer temperature waits**: the nozzle goes on to levelling once it is
  at 140 (plus 5 s), the clean does not wait for an overshoot to come back
  down, and the seal on the strip cools with the fan on full and stops at 120.

### Runs on the printer itself

None of this has run on a real Hi. It was tried on a copy of the Hi's own
system on a PC.

- **(new) Installs on the Hi's own computer**, with no PC. Creality's files are
  left as they are: two folders and one line in `/etc/rc.local` are added.
- **(new) Goes back to stock by itself** when it does not come up, and stays on
  stock when Creality's firmware has changed or an update is running.
- **(new) Back to stock** from the touchscreen, Mainsail or SSH, and an
  uninstaller that leaves Creality's files as they were.
- **(new) Mainsail on port 4409**, next to Creality's Fluidd on 4408. The
  slicer address keeps port 7125.
- **(new) Moonraker is a copy of Creality's own**, with previews for Orca's
  files, the camera in newer web pages, and time-lapse added.

Klipper on a Linux PC still works: docs/HI-PC-ROUTE.md.

### From watching the stock firmware print

- **(new) The nozzle cools to 140 C while paused**, as stock does, so it does
  not ooze. `RESUME` heats it again before it purges.
- **(new) The part fan blows at half for 3.5 s after a load or resume purge**,
  so the strand sets and wipes off clean.
- **(new) Files with the old `ACCEL_TO_DECEL` setting are followed.** It was
  ignored, so short moves ran harsher than on stock.
- **(new) Flow watch, report only.** It compares the nozzle's force sensor
  with the extruder and says when plastic may not be coming out.

### Fixed

- **(new) No more "Stepper too far in past" on files with arcs.** Every arc
  was cut into 0.1 mm pieces, so one 39 mm circle became 1200 moves and
  the Hi's own board could not prepare them in time (a print stopped on layer
  2, 20 Dec 2026). Arcs are now cut by accuracy, within 0.01 mm, as on the K2:
  in that file about an eighth of the moves.
- **(new) The nozzle no longer drags through the purge line.** It waited at
  the line's far end, and some files then sent it through the line on the way
  to the first part. It now waits on the side where the parts are.
- **(new) It no longer stays on stock after a power cut.** The printer has no
  battery clock. When the network set the time during start-up, our wait for
  stock Klipper thought its 240 s were over and gave up.
- **(new) A busy spot costs a short pause, not the print.** When Klipper came
  back late it made only 0.25 s of motor steps at a time, even with more moves
  ready, so it fell further behind until it stopped. It now catches up.
- **(new) The part fan comes back at the right speed** after a colour change
  or a power-loss resume. It came back at half.
- **(new) `SAVE_CONFIG` saves values that are set in included files.**
- **(new) A temperature reading out of range stops the printer** and turns the
  heaters off. Some of Creality's boards report it and keep heating. Found by
  Jacob10383.
- **(new) Fan commands take less time**: the filament library is
  no longer copied for each one.
- **(new) CFS: the box stops feeding as soon as filament arrives**, and a load
  is not tried again after a tube fault. The first has run on a K2 only.

### Touchscreen

All **(new)**: tested against made-up printer states, not yet on a Hi's panel.

- **One command at a time.** A second tap on Load or Resume was queued and ran
  after the first. After a runout, the second Resume skipped the check that
  plastic comes out. Cancel always goes through.
- **Stop** while the printer homes, heats or loads.
- **Moves stop at the ends and above the bed**, and a move that is refused no
  longer leaves the printer counting in steps.
- **Loading in a pause uses the print's own temperature**, not the one picked
  on the screen. Load and Unload ask before they heat.
- **Clean nozzle homes first** when that is still to do, and uses the
  temperatures of the filament that is in.
- **Errors can be read in full and closed**, and go when they are over. A pause
  no longer shows an older error as its cause.
- **Saving the Z offset counts `hot_z_material`** when that is set.
- **Back to stock and the printer's address stay within reach** while Klipper
  is down. Buttons that need Klipper are off until it is back.
- **Less memory and processor time**: print files are read in pieces, and the
  page is drawn again only when something on it changed.
- Bigger text and buttons, full file names, the filament that is loaded, and
  the time left in plain sight.

### Extruder motor

- **The extruder motor has its own driver settings**: 0.37 A, HSTRT 7 / HEND 4,
  interpolation on. Stock runs it at HSTRT 5 / HEND 0 without interpolation,
  which buzzed. Measured with the toolhead's own sensor on **one Hi**; another
  may differ. The settings `klipper_tmc_autotune` works out for this motor
  shook about 23% more there, so it is not included.

### Less work for the processor

For the Hi's own board. Together they take about 8% off the processor time of
a whole print, measured on a Mac with a fast Benchy; not measured on a Hi.

- **(new) The print file is read ahead on a separate thread**, so slow storage
  does not hold the print up. From upstream Klipper (Timofey Titovets, Kevin
  O'Connor and others), the read-ahead by Jacob10383 and carmanspb.
- **(new) Plain moves, bed mesh correction and pressure advance take less
  work.** The moves come out the same. First written by Jacob10383 (kalico),
  adapted to mainline Klipper by carmanspb (k2-unlocked-klipper).
- **(new) One update for all screens and web pages**, worked out once instead
  of for each. From upstream Klipper.
- **(new) The log names what held Klipper up** when something takes 50 ms or
  more ("Reactor ... busy for"). These lines are a measurement, not a fault.
- **(new) The shipped motion library is rebuilt from the current source.** The
  Hi has no compiler, and the old one missed a fix.

### From other Klipper projects

- **(new) `preserve_gcode_state: True` for a macro**: if it stops on an error,
  G90/G91 and M82/M83 go back as they were. On for the purge and the pressure
  advance test. By carmanspb (k2-unlocked-klipper).
- **(new) `gcode_shell_command`**, used for `BACK_TO_STOCK` only. Read
  docs/SHELL-COMMANDS.md before you add your own: anyone who can send G-code to
  the printer can then run your scripts. By Eric Callahan (Arksine), from Kalico, with changes by Rogerio Goncalves,
  Clifford and the KIAUH project.
