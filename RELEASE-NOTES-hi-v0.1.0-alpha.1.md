# Hi OpenKlipper v0.1.0-alpha.1 (DRAFT, not released)

**Open Klipper for the Creality Hi, on the printer's own computer. Test
version.**

Creality's firmware stays on the printer and none of it is replaced. You can
go back to it in a minute, and the printer goes back by itself if ours does
not come up.

## Before you install

- **For the Creality Hi (F018) on firmware 1.1.0.79 only.** Not for the K2,
  K2 Pro or K2 Plus.
- **Tried on one printer, with board CR4NU200360C21.** Board C20 is let in
  after a question, but nobody has tried it.
- **Find your Z height before anything else** (install guide, step 3). A wrong
  number drives the nozzle into the bed.
- Switch off Creality's automatic updates.
- Stay with the printer for the first prints.

[Install guide, with the way back to stock](docs/HI-INSTALL.md)

## What has been tested

- **The Klipper in it:** one Creality Hi, from 15 November to 19 December 2026:
  87 finished prints, about 2.9 km of filament, mostly PLA and PETG, from the
  spool holder and the CFS. Nearly all of them with Klipper on a PC. One print
  of 5.8 hours ran on the Hi's own computer, with an earlier version.
- **The installer:** on a copy of the Hi's own system (firmware 1.1.0.48) on a
  PC. Install, install again, uninstall, remove everything, and the power going
  in the middle. After removal every file of Creality's was as before.
- The extruder motor's driver settings (0.37 A, HSTRT 7 / HEND 4, interpolation
  on) were tuned by measurement on that one Hi, for less vibration than stock's.

## What has not

- **The installer has never run on a real Hi.** *(Update these lines after the
  bench test.)*
- **The changes marked "new" in the changelog have not run on a Hi.** They
  pass the automatic tests only.
- How hard the Hi's computer works with this version, the camera and Mainsail
  together. The 5.8 hour print took 18% of one of its two cores on average and
  68% in the busiest second.
- Nobody has installed this from the guide.
- Firmware versions other than 1.1.0.79.

## Not in this version

- An update button. Install the new version over the old one.
- Watching the print for failures with the camera. It needs a PC.

## Thanks

carmanspb (macro state, speed-ups), Jacob10383 (temperature stop, speed-ups),
Timofey Titovets, Eric Callahan, Kalico and KIAUH (shell command), Christoph
Frei and mainsail-crew (time-lapse), and the Klipper project.

[Full list of changes](CHANGELOG.md)
