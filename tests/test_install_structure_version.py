"""install.sh refuses a K2 (F021) without the bottom bed sensor
(structure_version 1) before it changes anything, OKL_FORCE=1 included.

Runs the real checks part of install.sh in a temporary folder, with stand-ins
for the printer's own commands. Everything from the download on is cut off."""
import os
import pathlib
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).parents[1]
CUT = "# ---------------------------------------------------------------- source"
REACHED = "REACHED THE INSTALL PART"
APP_INIT = ('APP_LIST="$BIN_PATH/$MASTER_SERVER $BIN_PATH/$APP_SERVER '
            '$BIN_PATH/$WIFI_SERVER"\n')


class StructureVersion(unittest.TestCase):
    def run_checks(self, struct, model="F021", board="CR0CN200400C10",
                   args=(), installed=False, **env):
        """struct: what get_sn_mac.sh answers, None = no such command."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp = pathlib.Path(tmp)
            text = (ROOT / "install.sh").read_text()
            self.assertEqual(text.count(CUT), 1)
            text = text.split(CUT)[0] + 'echo "%s"\n' % REACHED
            # No query to whatever runs on this computer's Moonraker ports
            self.assertIn("for port in (7125, 7126):", text)
            text = text.replace("for port in (7125, 7126):", "for port in ():")
            text = text.replace("/mnt/UDISK", "%s/UDISK" % tmp)
            text = text.replace("/etc/", "%s/etc/" % tmp)
            script = tmp / "install.sh"
            script.write_text(text)

            conf = tmp / "UDISK" / "printer_data" / "config"
            conf.mkdir(parents=True)
            (conf / "printer.cfg").write_text("# %s\n" % model)
            (tmp / "etc" / "init.d").mkdir(parents=True)
            (tmp / "etc" / "os-release").write_text('NAME="OpenWrt"\n')
            (tmp / "etc" / "init.d" / "app").write_text(APP_INIT)
            if installed:
                build = tmp / "UDISK" / "k2-mainline-20260729-v62"
                build.mkdir()
                (build / "VERSION").write_text("0.4.25-alpha.1\n")
                (tmp / "UDISK" / ".system").mkdir()
                (tmp / "UDISK" / ".system" / "boot-mainline").touch()

            commands = {"id": "echo 0", "fw_printenv": "echo version=1.1.8.9",
                        "df": "echo Filesystem; echo x 9999 1 9998 1% /"}
            if struct is not None:
                commands["get_sn_mac.sh"] = (
                    'case "$1" in board) echo "%s" ;; '
                    'structure_version) echo "%s" ;; esac' % (board, struct))
            (tmp / "bin").mkdir()
            for name, body in commands.items():
                path = tmp / "bin" / name
                path.write_text("#!/bin/sh\n%s\n" % body)
                path.chmod(0o755)

            environ = {k: v for k, v in os.environ.items()
                       if not k.startswith("OKL_")}
            environ.update(OKL_REF="test", OKL_EXTRUDER="stock", **env)
            environ["PATH"] = "%s:%s" % (tmp / "bin", environ["PATH"])
            before = self.snapshot(tmp)
            result = subprocess.run(
                ["sh", str(script), *args], env=environ, text=True,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, timeout=60)
            self.assertEqual(self.snapshot(tmp), before)
            return result.returncode, result.stdout

    @staticmethod
    def snapshot(folder):
        return {str(p): p.read_bytes() if p.is_file() else None
                for p in folder.rglob("*")}

    def assert_refused(self, result):
        code, out = result
        self.assertEqual(code, 1, out)
        self.assertIn("STOPPED: this K2 version (structure_version 1) has no "
                      "bottom bed sensor and isn't supported yet", out)
        self.assertNotIn(REACHED, out)
        self.assertNotIn("Checks passed", out)

    def test_1_is_refused_in_every_mode(self):
        self.assert_refused(self.run_checks("1"))
        self.assert_refused(self.run_checks("1", args=["--check"]))
        self.assert_refused(
            self.run_checks("1", args=["--update"], installed=True))

    def test_force_does_not_skip_it(self):
        self.assert_refused(self.run_checks("1", OKL_FORCE="1"))
        self.assert_refused(self.run_checks(
            "1", args=["--update"], installed=True, OKL_FORCE="1"))

    def test_an_installed_printer_is_told_how_to_go_back(self):
        self.assertIn("uninstall.sh", self.run_checks(
            "1", args=["--update"], installed=True)[1])
        self.assertNotIn("uninstall.sh", self.run_checks("1")[1])

    def test_0_installs_and_updates(self):
        for args, installed in (([], False), (["--update"], True)):
            code, out = self.run_checks("0", args=args, installed=installed)
            self.assertEqual(code, 0, out)
            self.assertIn(REACHED, out)
        code, out = self.run_checks("0", args=["--check"])
        self.assertEqual(code, 0, out)
        self.assertIn("Checks passed", out)

    def test_missing_installs(self):
        # An empty answer, and a firmware without the command
        for struct in ("", None):
            code, out = self.run_checks(struct)
            self.assertEqual(code, 0, out)
            self.assertIn("structure_version: unknown", out)
            self.assertIn(REACHED, out)

    def test_k2_plus_check_is_unchanged(self):
        plus = dict(model="F008", board="CR0CN240319C13")
        self.assertEqual(self.run_checks("0", **plus)[0], 0)
        self.assertEqual(self.run_checks("1", **plus)[0], 1)
        self.assertEqual(self.run_checks("1", OKL_FORCE="1", **plus)[0], 0)


if __name__ == "__main__":
    unittest.main()
