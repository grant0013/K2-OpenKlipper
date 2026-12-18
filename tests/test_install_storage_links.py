"""install.sh with USB storage chosen and the drive unplugged: gcodes and logs
are links to a drive that is not there. Runs that part of install.sh, with the
real storage-links.sh, in a temporary folder."""
import os
import pathlib
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).parents[1]
START = 'mkdir -p "$CONF" "$FLAGS"\n'
END = 'cp -a "$BUILD/system/mainsail"'


class StorageLinks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name).resolve()
        self.disk = self.tmp / "UDISK"
        self.pdata = self.disk / "printer_data_mainline"
        self.usb = self.tmp / "exUDISK"
        self.mounts = self.tmp / "mounts"
        self.mounts.write_text("")
        (self.disk / "printer_data" / "gcodes").mkdir(parents=True)

    def install(self):
        text = (ROOT / "install.sh").read_text()
        self.assertEqual((text.count(START), text.count(END)), (1, 1))
        part = START + text.split(START)[1].split(END)[0]
        part = part.replace("/mnt/UDISK", str(self.disk))
        script = ('set -eu\nBUILD="%s"\nPDATA="%s"\nCONF="$PDATA/config"\n'
                  'FLAGS="%s/.system"\n%s' % (ROOT, self.pdata, self.disk,
                                              part))
        env = dict(os.environ, OKL_PDATA=str(self.pdata),
                   OKL_DATA=str(self.disk / "printer_data"),
                   OKL_MOUNTS=str(self.mounts), OKL_USB=str(self.usb))
        done = subprocess.run(["sh", "-c", script], env=env, text=True,
                              capture_output=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)

    def choose_usb(self):
        (self.pdata / "config").mkdir(parents=True)
        (self.pdata / "config" / "harkscreen-settings.json").write_text(
            '{"gcode_storage": "usb"}')
        for name, target in (("gcodes", "gcodes"), ("logs", "k2-logs"),
                             ("timelapse", "timelapse")):
            (self.pdata / name).symlink_to(self.usb / target)

    def target(self, name):
        return pathlib.Path(os.readlink(self.pdata / name))

    def test_drive_unplugged(self):
        self.choose_usb()
        self.install()
        self.assertEqual(self.target("gcodes"),
                         self.disk / "printer_data" / "gcodes")
        self.assertTrue((self.pdata / "logs").is_dir())
        self.assertFalse(self.usb.exists())

    def test_drive_plugged_in_stays_in_use(self):
        self.choose_usb()
        self.usb.mkdir()
        self.mounts.write_text("/dev/sda1 %s ext4 rw 0 0\n" % self.usb)
        self.install()
        self.assertEqual(self.target("gcodes"), self.usb / "gcodes")
        self.assertEqual(self.target("logs"), self.usb / "k2-logs")

    def test_first_install(self):
        self.install()
        self.assertEqual(self.target("gcodes"),
                         self.disk / "printer_data" / "gcodes")
        self.assertTrue((self.pdata / "logs").is_dir())

    def test_files_in_real_folders_are_kept(self):
        for name in ("gcodes", "logs"):
            (self.pdata / name).mkdir(parents=True)
            (self.pdata / name / "mine.txt").write_text("keep")
        self.install()
        for name in ("gcodes", "logs"):
            self.assertEqual((self.pdata / name / "mine.txt").read_text(),
                             "keep")


if __name__ == "__main__":
    unittest.main()
