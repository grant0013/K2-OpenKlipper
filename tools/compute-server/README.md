# Compute server (optional)

Moves printer calculations off the printer onto any Linux box on your
network. Nothing changes for printers that don't name a server.

Today it runs the pressure-advance fits (`[pa_tester]`). The printer sends
the measured windows as JSON, the server runs the printer's own
`pa_tester.py` with scipy and sends the fits back. Any problem and the
printer does the sum itself:

- no answer within `remote_compute_timeout` (default 30 s)
- wrong key
- the server does not have this printer's exact `pa_tester.py` (checked by
  hash)

The request is made from the forked calculation process, so Klipper never
waits on the network.

## Set up the box (Debian/Ubuntu)

```
apt install python3 python3-numpy python3-scipy
useradd --system --no-create-home --shell /usr/sbin/nologin printer-compute
mkdir -p /opt/printer-compute/code /etc/printer-compute
cp server.py /opt/printer-compute/
cp klippy/mathutil.py /opt/printer-compute/code/
# one copy per printer version, named by the first 16 hex of its sha256:
h=$(sha256sum klippy/extras/pa_tester.py | cut -c1-16)
cp klippy/extras/pa_tester.py /opt/printer-compute/code/pa_tester-$h.py
python3 -c "import secrets; print(secrets.token_hex(24))" > /etc/printer-compute/token
chown root:printer-compute /etc/printer-compute/token; chmod 640 /etc/printer-compute/token
cp printer-compute.service /etc/systemd/system/
systemctl enable --now printer-compute
curl http://<box>:7130/health
```

## Point the printer at it

In `printer-overrides.cfg`:

```
[pa_tester]
remote_compute_url: http://<box>:7130
remote_compute_token: <the key from /etc/printer-compute/token>
```

Restart Klipper. The klippy.log fit report ends with
`Computed on http://<box>:7130 ...`, or with `Compute server ... not used
(...): computed on the printer` and the reason.

After updating the printer, copy its new `pa_tester.py` to the box the same
way (old copies can stay). Keep the server on your own network: it has a key
but no TLS.
