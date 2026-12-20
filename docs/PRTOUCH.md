# PRTouch findings

## Active v62 path

The validated v62 Z-home and mesh operations use the K2's hardware contact
path:

```text
pressure sensors -> pressure MCU -> PA15 -> main MCU PC7 -> Klipper trsync
```

`prtouch_mainline.py` creates the PC7 MCU endstop and calls Klipper's native
`homing.probing_move()`. `prtouch_open/endstop.py` starts the pressure and step
capture session, then delegates motion stop timing to that MCU endstop.

The pressure MCU, not a Python polling loop, decides when to assert the edge
that stops Z.

## Probe safety and tap selection (10-27)

Ported from Jacob10383's K2 Plus custom firmware (GPLv3,
https://github.com/Jacob10383/k2-plus-custom-firmware). Both stacks give the
trigger decision to the nozzle MCU with the same `start_prtouch_pres`
parameters; these are host-side changes.

On by default (they only refuse or report probes that could not have
measured the bed):

- **Fail-closed arming** (`pres_arm_checks: True`). The step and pressure
  start commands already wait for their `ack_prtouch`; a non-zero `err` now
  stops the probe before any movement. After the dead-time warmup, PC7 must
  read "no contact", otherwise the probe is refused (a stuck or preloaded
  line would report the start height as the bed). After each probe PC7 must
  release within `pres_release_timeout` (0.25 s), otherwise a warning is
  printed and the next probe refuses to start. Motors off during a probe
  disarms it; a shutdown forgets the session.
- **Tap lead** (`pres_tap_lead: 0.25`, issue #24). The steps of a tap are sent
  0.25 s ahead instead of Klipper's usual 0.1 s for homing moves, so a short
  pause of Klipper no longer makes a step arrive late ("Timer too close",
  "Stepper too far in past"). The board drops the waiting steps at contact, so
  the nozzle does not go further down; the lift after a tap starts up to
  0.15 s later. `klippy.log` says after each tap how far ahead its steps went
  out; `(LATE)` means a pause was longer than the lead. 0.1 is the old timing.
- **No-trigger diagnostics** (`probe_fail_dump: True`). When a probe runs to
  its end without a contact edge, the MCU's 64-sample pressure buffer is read
  while still streaming and logged to `klippy.log` (summary on the console).
- **Second search after a missed Z home tap** (`home_miss_search: 3.0`). Z
  homed with plastic on the nozzle puts Z=0 too far from the nozzle. If a
  print start then wipes the plastic off, the Z tap stops at
  `probe_minimum_z` (-0.6) without reaching the bed. It now searches once
  more, down to Z=-3, but only if the 64 force samples from the end of the
  missed tap show a working sensor (the readings vary) and no press (they
  stay under the contact threshold). Otherwise, or if the second search
  finds nothing, it stops as before. `0` turns it off. Bed-mesh taps never do
  this.
- **Debris cleaning at a print start** (`home_debris_clean: True`). When the
  Z tap of a print start misses (with a working sensor and no press, as
  above), touches too high, or the taps disagree, the `_HOME_DEBRIS` macro
  shows "Debris detected on the nozzle" and heats, wipes and cools the nozzle
  at the chute, with the bed lowered. Then Z is tapped again, once per home.
  The wider second search only follows if that tap misses too. Homing by hand
  never heats the nozzle for this. If cleaning fails, Z stays unhomed.
- **Bed-mesh contact plane** (`probe_plane_check: True`,
  `probe_arm_below_z: 0.45`, `probe_plane_retries: 1`). `PRTOUCH_HOME_Z`
  defines the contact plane as Z=0. While the Z coordinate frame is still
  the one it set (anything that redefines Z, such as `KZ_ALIGN_BOTTOM` or
  `SET_KINEMATIC_POSITION`, or motors off, clears it), a `BED_MESH_CALIBRATE` tap that triggers above Z=0.45 is a blob
  or a false trigger: it is re-probed once, then the mesh stops with an
  error. Real K2 meshes stay inside +-0.35 mm (`BED_MESH_CHECK`), so normal
  meshes are unaffected. `klippy.log` says at each mesh whether the check is
  on.

Off by default (change first-layer results or motion, so test first):

- **Multi-tap selection.** Tap until the tightest N taps among the last
  N + noisy agree within the tolerance, up to a maximum number of touches;
  the result is their median. Every tap still starts at the same Z, follow-up
  taps cannot search more than `home_followup_guard` (0.5 mm) below the taps
  so far, and the descent still stops at `probe_minimum_z` (-0.6).
  - Z home: `home_samples`, `home_samples_tolerance`, `home_max_touches`
    (0 = same as samples), `home_allowed_noisy`; per command
    `PRTOUCH_HOME_Z SAMPLES= SAMPLES_TOLERANCE= MAX_TOUCHES= ALLOWED_NOISY=`.
    With the defaults (1 tap) this is exactly the old behaviour; with
    `MAX_TOUCHES` = `SAMPLES` and no noisy taps it is the old
    "N taps, abort on spread".
  - Probe points: `probe_tap_samples` (1), `probe_tap_tolerance` (0.10),
    `probe_tap_max_touches`, `probe_tap_allowed_noisy`; per command
    `TAP_SAMPLES= TAP_TOLERANCE= TAP_MAX_TOUCHES= TAP_NOISY=` on `PROBE`,
    `PROBE_ACCURACY` or `BED_MESH_CALIBRATE`.
  - The K2 Plus ships 3 samples, 3 noisy, 10 touches, 0.010 mm. Single taps
    are a suspect for the ~0.05 mm start-to-start first-layer variation.
- **No-trigger retry** (`probe_no_trigger_retries: 0`): one retry from the
  original start Z after a clean miss, only for moves up to
  `probe_no_trigger_retry_max_distance` (2 mm, so mesh taps but not the
  5 mm Z home tap). Off because a miss means the nozzle already pressed to
  -0.6 without a trigger, and a retry presses again.

### Strip-detecting scrub (`PRTOUCH_SCRUB`, opt-in)

Ported from the K2 Plus firmware's `PRTOUCH_SCRUB`. Nothing runs it unless
`NOZZLE_CLEAR METHOD=detect` or `START_PRINT` `variable_scrub_method:
'detect'` asks for it. Needs X, Y and Z homed and the nozzle at
`scrub_min_temp` (130 C, or `MIN_TEMP=`) or hotter; `NOZZLE_CLEAR` heats
first.

1. Pick a random Y in `scrub_y_min`-`scrub_y_max` and lift to
   `scrub_start_z` (5 mm).
2. At the line centre, tap three times at the normal pressure thresholds and
   three times with the MCU `min_hold` and `max_hold` multiplied by
   `scrub_detect_hold_ratio` (2.5), a firmer press. `add_hold` is sent
   unchanged, as in the K2 Plus firmware. With our `pres_tri_hold: 4000,
   10000, 500` the firm taps arm at 10000, 25000, 500. Scaled values are
   clamped to the `min_hold` (100-50000) and `max_hold` (100-100000) config
   ranges, and the normal values are restored after every tap, also on an
   error.
3. The deflection is the median of |normal - firm| over the three pairs. Above
   `scrub_detect_deflection` (0.035 mm) the strip gives way like a flexible
   tab and the scrub presses `scrub_tab_depth` (0.15 mm) below the measured
   contact; otherwise `scrub_no_tab_depth` (0.05 mm).
4. Tap both line ends (`scrub_x_start` 160, `scrub_x_end` 170). Ends more than
   0.5 mm apart, or a centre more than 0.5 mm from the ends, stop the scrub.
5. Run start -> centre -> end -> centre -> start at `scrub_speed` (10 mm/s),
   each point at its measured contact minus the depth, so the moves follow
   the strip's slope. Tap both ends again.
6. Repeat up to `scrub_max_passes` (3) until the average end contact drops by
   less than `scrub_shorten_done` (0.01 mm): debris under the tip reads as a
   higher contact, so a contact that stops dropping means a clean tip.
7. Lift to `scrub_start_z` and report
   `tab=... deflection=... depth=... passes=... shorten=...`. The result is in
   `printer.probe.last_scrub` (`state` none/running/done/stopped, `tab`,
   `deflection`, `depth`, `passes`, `shorten`, `clean`, `y`, `error`).

Every tap is a single tap (no multi-tap selection) through the same bounded
search as the other probes: the first starts at `scrub_start_z` and stops at
`probe_minimum_z` (-0.6); later ones start `sample_retract_dist` (2 mm) above
the contact already measured and search at most `home_followup_guard`
(0.5 mm) below it. A probe failure or a refused line is reported as
"scrub stopped" and the nozzle lifts, like the K2 Plus firmware, so a print
start carries on to its Z tap; it only raises if the printer shut down or an
axis lost its home. A full run is about 10-14 taps, roughly a minute.

The line defaults are the strip coordinates the stock-style `NOZZLE_CLEAR`
already scrubs: X160-170 from stock `prth_clr_pose` X160 (the smooth right
tab), with Y264.5-266.5 around stock Y265.5. The K2 Plus values
(X173-223, Y353-356) are for its bigger bed. Untested on the K2: the
deflection threshold and depths are the K2 Plus values.

### Dead time (`pres_ded_tkms` -> `lmt_dead`)

We send `lmt_dead=128`. The K2 Plus firmware reads the option as
milliseconds and sends `round(128 / 0.78125) = 164`. The suffix `_tkms`
matches `pres_acq_tkms` (0.78125, a period in ms), which supports their
reading, but the MCU field is a bare `%u` and nothing in hand shows its unit.
If the MCU counts samples, ours is 100 ms of dead time and theirs 128 ms;
our warmup waits `(lmt_dead + 8)` samples (106 ms) before the move either
way, so our dead window always ends before Z moves. Unchanged until a
capture of what stock Creality firmware sends settles it.

### Hot-nozzle compensation sign

The K2 Plus `PRTOUCH_HOME PRINT_TEMP=` writes
`Z = z_offset - rate * (T_print - T_touch)` at the contact point. With a
hotter print the contact is labelled lower, so commanding Z=0 holds the
cold-measured tip `rate * dT` above the bed, and the hot nozzle grows down
into it: their term RAISES the nozzle for hotter prints. Our `hot_z_comp`
LOWERS it by a fixed 0.04 mm, tuned on prints (the stock firmware applied a
similar 0.045). So the opt-in `hot_z_rate` only scales around the tuning
temperature, in their direction, and is applied as a G-code offset rather
than written into homed Z, because our mesh is not zero-referenced and would
cancel it.

## Captured data

Pressure and step samples are still captured around probe moves. They are
useful for contact diagnostics, repeatability measurement, comparing clean and
contaminated nozzle behaviour, and developing a future portable classifier.

One clean single-tap observation on the development K2 was:

```text
PRTouch tap 1/1: contact Z=0.114063
PRTouch Z home: median 0.114063 spread 0.000000, retracted Z 4.885937
```

That is one observation, not a universal offset or quality threshold.

## Experimental host classifier

The repository retains a host amplitude/hysteresis probe implementation. It
uses a conservative entry threshold, a lower release threshold, and
multi-window persistence to reject isolated spikes.

It is not the active v62 motion-stop path. Changing host classifier settings
will not necessarily change the PC7 hardware trip force. The configuration
still needs cleanup so active hardware settings and experimental fallback
settings are clearly separated.

## Current operating lesson

Softened filament on the nozzle can preload bed contact and produce misleading
results. The validated print-start sequence therefore uses:

1. rough home
2. thermal settle
3. move to the rear silicone cleaner
4. nozzle wipe
5. precision Z home
6. adaptive mesh
7. immediate move to the purge area

The heated bed-drag cleaning routine used by Creality is not reproduced with
blind G-code. Its force-controlled behaviour remains a reverse-engineering
item.

## Help wanted

- identify how the pressure MCU derives and asserts PA15
- collect repeatability data across multiple K2 units
- compare clean nozzle, oozed nozzle, temperature, bed surface, and tap count
- map which configuration values influence the hardware edge
- provide sanitised pressure and step traces with exact test conditions
- determine whether a portable host classifier can safely replace the
  pressure-MCU decision

Do not test thresholds with an unattended printer. Keep travel short, speed
low, and an immediate power cutoff available.

## Reading the raw gauge stream (v0.2.0)

Used by `pa_pressure_log.py`:

- After `start_streaming`, the nozzle MCU fills a 64-sample buffer at
  0.78125 ms per sample and only exposes it once full (about 50 ms). Reads
  before that return zero ticks.
- `read_prtouch_pres oid is_src ch idx len` returns at most 7-16 samples per
  reply. Read from `idx` 0 onward until 64, while still streaming: stopping
  first empties the buffer.
- `ticks` decode (unsigned) to MCU clock values. Convert with
  `clock32_to_clock64` + `clock_to_print_time` for exact timestamps.
- Drop the first sample after a restart, which reads offset. Resting level is
  about -1.6M counts with roughly 200 counts of noise.
