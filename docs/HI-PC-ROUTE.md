# Advanced: Klipper on a Linux PC

**Most people don't need this.** [The normal install](HI-INSTALL.md) runs on
the printer itself. Here Klipper runs on a Linux PC, and the Hi's own computer
only passes data between the USB port and the printer's boards. The one test
printer has printed this way since November 2026.

Use one or the other. The normal install refuses to go on while the link to a
PC is switched on.

**Nothing of Creality's is changed or removed.** [Back to
stock](#back-to-stock) takes a minute.

You need a Hi (F018) on firmware 1.1.0.79 with root turned on, a Debian or
Ubuntu PC that stays on while you print, and SSH to both. Do this with nothing
printing and the bed empty. Read it through once before you start.

## 1. The cable

USB-A to USB-A, a data cable, **with the red 5 V wire cut**. The Hi's USB-A
port gives out 5 V all the time, and so does the PC.

With the wire left whole, the two feed each other. The Hi's computer can then
stay half on when you switch the printer off, and its boards do not start
properly the next time.

## 2. The printer

As root on the Hi (it has no `scp`; this works from the PC, in the unpacked
release):

```bash
tar -c -C host/hi relay.py mux.py start.sh wait-stock.py | ssh root@HI-ADDRESS 'mkdir -p /mnt/UDISK/hi-hostlink && tar -x -C /mnt/UDISK/hi-hostlink'
```

Then on the Hi:

1. Keep a copy of the start file:
   `cp -p /etc/rc.local /mnt/UDISK/hi-hostlink/rc.local.stock`
2. Put the last line of `host/hi/rc.local.snippet` in `/etc/rc.local`, above
   `exit 0`.
3. Don't turn it on yet. That is step 4.

## 3. The PC

1. Remove `brltty` and `modemmanager` if they are installed. Both grab new
   serial ports.
2. Unzip `creality-hi-openklipper-host.zip` into `~/okl-hi`.
3. Make Klipper's Python environment:
   ```bash
   python3 -m venv ~/klippy-env
   ```
   ```bash
   ~/klippy-env/bin/pip install cffi pyserial greenlet jinja2 markupsafe python-can numpy
   ```
   Also install `gcc` and `python3-dev`. Klipper builds a small C helper the
   first time it starts.
4. Install Moonraker in `~/moonraker` with its environment in
   `~/moonraker-env`. KIAUH does this.
5. Make the config, with the Hi's address:
   ```bash
   HI_ADDRESS=192.168.1.50 sh ~/okl-hi/host/hi/host.sh setup
   ```
6. Start it now and at every boot (asks for your password):
   ```bash
   sh ~/okl-hi/host/hi/host.sh install
   ```
7. Mainsail: `host/linux/nginx-mainsail-k2.conf` is an nginx example for
   Moonraker on port 7126. Point its `root` at `~/okl-hi/system/mainsail`.

Your settings go in `~/printer_data_hi/config/printer-overrides.cfg`. Updates
replace `k2-openklipper.cfg` and `hostlink.cfg`, so don't edit those.

## 4. Turn it on

Plug in the cable, then on the Hi:

```bash
touch /mnt/UDISK/hi-hostlink/boot-hostlink && reboot
```

The Hi starts its stock firmware first, which wakes the boards, and then hands
over. That takes about two minutes. Mainsail should say the printer is ready.
If not, `/tmp/hostlink-boot.log` and `/tmp/hirelay.log` on the Hi and
`~/printer_data_hi/logs/klippy.log` on the PC say why.

The Hi's own screen stays blank unless you install the
[optional screen](#optional-the-his-own-screen-and-camera).

Check before anything moves:

- `MOTOR_VALUES` answers for X and Y
- the fan under the printer is running
- `M106 S128` starts the part fan and `M107` stops it
- nozzle and bed both read about room temperature

## 5. Find your Z height

**Do not skip this. A wrong number here drives the nozzle into the bed.**
Follow [Find your Z height](HI-INSTALL.md#3-find-your-z-height).

## 6. Set up and print

As in [the normal guide](HI-INSTALL.md#4-set-up-your-printer), with your PC's
address and port **7126** in the Orca printer profile:
`http://PC-ADDRESS:7126`.

## Optional: the Hi's own screen and camera

Copy `harkscreen/` to `/mnt/UDISK/harkscreen` and `harkcam/` to
`/mnt/UDISK/harkcam` the same way as in step 2. Copy `harkscreen.cfg.example`
to `/mnt/UDISK/printer_data_mainline/config/harkscreen.cfg` and set
`moonraker: http://PC-ADDRESS:7126`. Both start with the host link. The camera
is then at `http://HI-ADDRESS:8080`.

## Back to stock

On the Hi:

```bash
rm /mnt/UDISK/hi-hostlink/boot-hostlink
```

Then switch the printer off, wait ten seconds, and switch it on. It starts
Creality's firmware and screen as before. On the PC:

```bash
sudo systemctl disable --now klipper-hi moonraker-hi hi-demux
```

To go back again, make the file with `touch` as in step 4, switch the three
services on with `enable --now`, and reboot the Hi.

To remove it for good, also take its line out of `/etc/rc.local` and delete
the folder `/mnt/UDISK/hi-hostlink`.

Files sliced for this firmware do not suit the stock one. Slice again with a
stock profile. After a switch back, let Creality run its own calibration once.

## Updating

Unzip the new release over `~/okl-hi`, run `host.sh setup`, and restart
`klipper-hi`. If the release notes say `host/hi` changed, copy the files in
step 2 again and reboot the Hi.
