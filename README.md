# Hi OpenKlipper

**Open Klipper for the Creality Hi: normal upstream Klipper with open modules
for the Hi's nozzle probe, closed-loop motors and CFS. It runs on the printer
itself.**

> **Status: test version.** Klipper has printed on one Creality Hi (board
> CR4NU200360C21) since November 2026, most of the time from a PC. *(The
> install on the printer itself has not run on a real Hi yet. Change this
> after the bench test.)* Stay with the printer for the first prints, and read
> [the install guide](docs/HI-INSTALL.md) first, above all the part about Z
> height.

Nothing of Creality's is replaced. If ours does not come up, the printer goes
back to stock by itself.

## What you need

- A Creality Hi (F018) on firmware **1.1.0.79**, with root turned on
- A computer on the same network, for the install

## What works

| Area | What you get |
| --- | --- |
| Homing and Z | X/Y homed by the motors, both Z motors levelled at the top switches, nozzle tap on the bed, 9x9 mesh around the part |
| Print start | Nozzle clean, level, mesh and a purge line before every print |
| Pressure advance and flow | Measured with the nozzle's force sensor, plus printed test pieces |
| CFS | Load, cut, unload, colour changes, runout. Not fitted to the test Hi at the moment |
| Spool holder | Load, unload, runout pause and reload |
| Power loss | Resume after a power cut |
| Screens | Mainsail, Creality's Fluidd, and the printer's own touchscreen |
| Camera | 10 pictures a second, and time-lapse (off until you switch it on) |

## What does not

- Creality Cloud, Creality Print's own upload, and Creality's AI camera checks
- An update button: for now you install the new version over the old one

## Start here

- [Install, and the way back to stock](docs/HI-INSTALL.md)
- [Changes](CHANGELOG.md)
- [Running a program from G-code](docs/SHELL-COMMANDS.md)
- [Advanced: Klipper on a Linux PC instead](docs/HI-PC-ROUTE.md)
- [Where the code comes from](THIRD_PARTY.md)

GNU GPLv3. Not made or supported by Creality.
