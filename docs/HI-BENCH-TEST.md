# Bench test before the first Hi release

**None of this has been done, and it needs a yes from the printer's owner
first.** Start only when no customer work is waiting. About 3 hours at the
printer, plus one long print.

## Before anything is installed

1. Keep a copy of `/etc/rc.local` and of
   `/mnt/UDISK/printer_data_mainline/config` somewhere else. The second one is
   from November and out of date: put in `printer-overrides.cfg` and
   `hi_variables.cfg` from the PC that ran the printer, or the Z height and
   the tuning are a month old.
2. Read only, and write the answers down. The saved system image is 1.1.0.48,
   the printer runs 1.1.0.79:
   ```bash
   fw_printenv -n version; get_sn_mac.sh model; get_sn_mac.sh board; fw_printenv -n swu_mode; cat /etc/rc.local; df -k /mnt/UDISK /etc; free
   ```
3. `sh hi/install.sh --check` must pass and change nothing. If it names a
   Moonraker or Python that is not as expected, stop: 1.1.0.79 differs.

## A. Install and way back. All must pass before release

| # | Do | Pass |
| --- | --- | --- |
| 1 | `install.sh` | Restarts. Ours is ready in about 3 minutes: Mainsail :4409, Fluidd :4408, the screen |
| 2 | Look at `boot.log`, and `ps` for both cores | No errors. Klipper on core 1, the rest on core 0 |
| 3 | Back to stock from the touchscreen, then a short print on stock | Stock starts without an error and homes normally |
| 4 | `touch boot-on && reboot`, then `BACK_TO_STOCK CONFIRM=1` in Mainsail | Ours, then stock |
| 5 | On again. **Ten restarts in a row**, some by `reboot`, some with the power switch | Ours is ready every time. Note the time each one takes |
| 6 | Power off twice while ours is still starting | The third start is stock, and stays stock |
| 7 | On again. Put a mistake in `printer-overrides.cfg`, restart | Mainsail shows the mistake. Correct it, `RESTART`, ready |
| 8 | `mv app/klippy/klippy.py` away, restart | Goes back to stock by itself. Put it back |
| 9 | Write another version in the `firmware` file, restart | Stays on stock |
| 10 | `uninstall.sh`, restart | Stock. `/etc/rc.local` is the same as the copy from before |
| 11 | Install again | The settings are still there |

Steps 6, 8 and 9 want somebody at the printer who can use the power switch and
SSH.

## B. The printer works as before

| # | Do | Pass |
| --- | --- | --- |
| 12 | `G28` | All three boards connect, no new warnings, homes as before |
| 13 | `KZ_ALIGN_MEASURE CONFIRM=1` | About 301.85. The printer has been moved, so do this first |
| 14 | `SET_VELOCITY_LIMIT ACCEL=12000 ACCEL_TO_DECEL=3000`, then `SET_VELOCITY_LIMIT` | Shows minimum cruise ratio 0.75 |
| 15 | Nozzle cold: `G90`, `M82`, `HI_PURGE` | Refused, and Mainsail still shows absolute moves |
| 16 | `LOAD_FILAMENT` with PETG | Fan reads 50% for 3.5 s after the purge, wipes clean, fan back to what it was |
| 17 | `HI_PA_CAL`, then `HI_PA_CAL METHOD=pa_compute` | Both work without a PC |
| 18 | A 30 minute print with the fan at a steady speed. Pause for 5 minutes, then resume | Nozzle falls to 140, heats again before it purges, **the fan returns to the same speed**, no gap or blob |
| 19 | Same print: cut the filament before the sensor | Pauses, pushes the tail out hot, then cools to 140. First `RESUME` loads at print temperature and waits. Second carries on |
| 20 | `PID_CALIBRATE` on the bed, then `SAVE_CONFIG` | Saves, restarts, and the new numbers are there |

| 20a | Touchscreen: all five pages, then Load with two quick taps on **Yes** | Nothing cut off, taps land where they should, and it loads once. **Stop** shows while it runs |
| 20b | Touchscreen: Move, Z- with the 10 mm step until it says it is at its lowest | Stops 1 mm above the bed. X and Y stop at their ends |
| 20c | Touchscreen: `FIRMWARE_RESTART` in Mainsail while you watch, then let the screen go dark and tap it | Starting up, then Ready, with no error left over. The first tap only wakes it |

## C. Is the Hi's computer strong enough?

| # | Do | Pass |
| --- | --- | --- |
| 21 | The fast Benchy (33 min), with the camera open in Mainsail, Fluidd open, and the screen on | Finishes. No "Timer too close". In `klippy.log`: Klipper under about 50% of a core on average, `memavail` never under 100 MB, few "Reactor busy" lines. The estimate is 27% |
| 22 | Same print with time-lapse on | As 21. If not, time-lapse is named as a risk in the guide |
| 23 | Open Creality Print or Orca and send a file while it prints | The print carries on |
| 24 | One print of 3 hours or more | Finishes. No false flow watch message. Note the number it gives at the end |

## Can follow the release

| # | Do | Why |
| --- | --- | --- |
| 25 | A print with no filament and the runout sensor off | Shows what the flow watch reads with an empty nozzle. It stays report only until this is known |
| 26 | With the CFS plugged in: load each slot, a two-colour print, a pause in it | The CFS changes have not run on a Hi |
| 27 | Somebody else's Hi, from the guide | The guide and the Z height step have never been followed by anyone |
| 28 | The PC route again, from its guide | Same Klipper, other way in |

**Not on the list:**

- A real Creality update during the handover. The check was tried with a
  stand-in only. Forcing a real update to collide with it risks the printer.
- The stop on a bad temperature reading. Testing it means making a sensor fail
  on purpose. Two of the three boards were already found to shut down by
  themselves. The nozzle board's version could not be checked.
