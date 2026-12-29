"""Hi OpenKlipper on the printer's own computer (hi/): the real scripts, run
in a folder that stands for the printer, with stand-ins for its programs."""
import importlib.util
import json
import os
import pathlib
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).parents[1]
HI = ROOT / "hi"
STOCK_RC = (b"# Put your custom commands here that should be executed once\n"
            b"# the system init finished. By default this file does nothing.\n"
            b"\nexit 0\n")


def load(name):
    spec = importlib.util.spec_from_file_location("hi_" + name,
                                                  str(HI / (name + ".py")))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


rclocal = load("rclocal")

# Klipper's socket, for stock and for ours. The state is read from a file.
FAKE_KLIPPER = r'''
import json, os, socket, sys
uds, state, printing = sys.argv[1:4]
if os.path.exists(uds): os.unlink(uds)
srv = socket.socket(socket.AF_UNIX); srv.bind(uds); srv.listen(5)
while True:
    c, _ = srv.accept()
    buf = b""
    while b"\x03" not in buf:
        d = c.recv(4096)
        if not d: break
        buf += d
    if buf:
        req = json.loads(buf[:-1].decode())
        if req["method"] == "info":
            res = {"state": open(state).read().strip()}
        elif req["method"] == "gcode/firmware_restart":
            res = {}
            if os.path.exists(state + ".after"):
                os.rename(state + ".after", state)
        else:
            res = {"status": {"print_stats": {"state": open(printing).read().strip()}}}
        c.sendall(json.dumps({"id": 1, "result": res}).encode() + b"\x03")
    c.close()
'''


FAKE_WEB = r'''
import os, socket
srv = socket.socket()
srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
srv.bind(("127.0.0.1", int(os.environ["HI_WEB_PORT"]))); srv.listen(5)
while True:
    c, _ = srv.accept()
    c.recv(4096)
    c.sendall(b'HTTP/1.0 200 OK\r\n\r\n{"klippy_connected": true}')
    c.close()
'''


class Printer:
    """A folder with the parts of a stock Hi that the scripts look at."""
    def __init__(self, case):
        self.dir = tempfile.mkdtemp(prefix="hi", dir="/tmp")
        case.addCleanup(self.close)
        self.root = r = pathlib.Path(self.dir) / "r"
        self.bin = b = pathlib.Path(self.dir) / "b"
        self.procs = []
        for d in ("etc", "tmp", "proc", "mnt/UDISK/printer_data/gcodes",
                  "usr/share/klippy-env/bin", "usr/share/moonraker-env/bin",
                  "usr/share/moonraker/components/file_manager"):
            (r / d).mkdir(parents=True)
        b.mkdir()
        (r / "etc/rc.local").write_bytes(STOCK_RC)
        (r / "etc/rc.local").chmod(0o644)
        (r / "etc/openwrt_release").write_text("DISTRIB_INFO='tina.1'\n")
        (r / "proc/meminfo").write_text(
            "MemTotal: 500000 kB\nMemAvailable: 300000 kB\n")
        (r / "mnt/UDISK/printer_data/gcodes/cube.gcode").write_text("G28\n")
        mr = r / "usr/share/moonraker"
        (mr / "moonraker.py").write_text("pass\n")
        files = load("files")
        (mr / "components/webcam.py").write_text(
            "class A:\n    def as_dict(self):\n" + files.CAM_OLD)
        (mr / "components/file_manager/metadata.py").write_text(
            "X = {\n    " + files.ORCA_AFTER + "}\n")
        self.state, self.printing = r / "tmp/state", r / "tmp/printing"
        self.set("ready", "standby")
        (pathlib.Path(self.dir) / "k.py").write_text(FAKE_KLIPPER)
        env = {"version": "1.1.0.79", "swu_mode": ""}
        self.fw = pathlib.Path(self.dir) / "fw"
        self.set_fw(**env)
        self.stub("fw_printenv", '. "%s"; eval echo "\\$$2"' % self.fw)
        self.stub("get_sn_mac.sh",
                  "case $1 in model) echo ${T_MODEL:-F018};; "
                  "board) echo ${T_BOARD:-CR4NU200360C21};; esac")
        self.stub("id", "echo 0")
        self.running()
        self.stub("pidof", 'for p in $*; do grep -x "$p" "%s/running"; done'
                  % self.dir)
        self.stub("killall", 'echo "$@" >> "%s/killed"' % self.dir)
        self.stub("nginx", "exit ${T_NGINX:-0}")
        self.stub("ffmpeg", "exit 0")
        self.stub("reboot", 'echo reboot >> "%s/reboots"' % self.dir)
        # sync: the Nth one can be where the power goes
        self.stub("sync", 'n=$(cat "%(d)s/syncs" 2>/dev/null || echo 0); '
                  'n=$((n + 1)); echo $n > "%(d)s/syncs"; '
                  '[ "$n" != "$T_POWER_CUT" ] || kill -9 $PPID'
                  % {"d": self.dir})
        self.python("klippy-env", 'case "$1" in -) exit 0;; esac\n'
                    '[ -z "$T_KLIPPER_DIES" ] || exit 1\n'
                    'cp "%s" "%s" 2>/dev/null\nexec "%s" "%s/k.py" "%s" "%s" "%s"'
                    % (self.state.with_name("ours"), self.state,
                       sys.executable, self.dir, r / "tmp/klippy_uds",
                       self.state, self.printing))
        self.python("moonraker-env", 'case "$1" in -c) exit 0;; esac\n'
                    '[ -z "$T_NO_WEB" ] || exit 1\nexec "%s" "%s/web.py"'
                    % (sys.executable, self.dir))
        (pathlib.Path(self.dir) / "web.py").write_text(FAKE_WEB)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        self.home = r / "mnt/UDISK/hi-openklipper"
        self.pdata = r / "mnt/UDISK/printer_data_mainline"
        self.conf = self.pdata / "config"
        self.rc = r / "etc/rc.local"
        self.flag = self.home / "boot-on"

    def close(self):
        for p in self.procs:
            p.kill()
            p.wait()
        subprocess.run(["pkill", "-9", "-f", self.dir], check=False)
        shutil.rmtree(self.dir, ignore_errors=True)

    def stub(self, name, body):
        (self.bin / name).write_text("#!/bin/sh\n" + body + "\n")
        (self.bin / name).chmod(0o755)

    def python(self, env, body):
        p = self.root / "usr/share" / env / "bin/python"
        p.write_text("#!/bin/sh\n" + body + "\n")
        p.chmod(0o755)

    def set(self, state, printing="standby"):
        self.state.write_text(state)
        self.printing.write_text(printing)

    def set_fw(self, **kw):
        self.fw.write_text("".join("%s='%s'\n" % i for i in kw.items()))

    def running(self, *names):
        (pathlib.Path(self.dir) / "running").write_text(
            "".join(n + "\n" for n in names))

    def stock_klipper(self):
        self.procs.append(subprocess.Popen(
            [sys.executable, self.dir + "/k.py",
             str(self.root / "tmp/klippy_uds"), str(self.state),
             str(self.printing)]))
        for _ in range(100):
            if (self.root / "tmp/klippy_uds").exists():
                return
            time.sleep(0.05)

    def stop_stock(self):
        while self.procs:
            p = self.procs.pop()
            p.kill()
            p.wait()
        uds = self.root / "tmp/klippy_uds"
        if uds.exists():
            uds.unlink()

    def power_cycle(self):
        """What is in memory goes, what is on the disk stays."""
        self.stop_stock()
        shutil.rmtree(self.root / "tmp/hi-openklipper", ignore_errors=True)

    def run(self, script, *args, **env):
        (pathlib.Path(self.dir) / "syncs").unlink(missing_ok=True)
        e = dict(os.environ, PATH="%s:%s:%s" % (
                     self.bin, os.path.dirname(sys.executable),
                     os.environ["PATH"]),
                 HI_ROOT=str(self.root), HI_NEED_MB="1", HI_BOOT_MB="1",
                 HI_STEP="1", HI_SETTLE="0", HI_STOCK_WAIT="3",
                 HI_OUR_WAIT="20", HI_WEB_PORT=str(self.port),
                 PYTHONDONTWRITEBYTECODE="1")
        e.update(env)
        return subprocess.run(["sh", str(script), *args], env=e, text=True,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, timeout=90)

    def install(self, *args, src=None, **env):
        return self.run((src or release()) / "hi/install.sh", "--yes",
                        "--no-reboot", *args, **env)

    def boot(self, **env):
        """What our line in rc.local starts, if the flag lets it."""
        if not self.flag.exists():
            return "stock"
        self.run(self.home / "app/hi/boot.sh", **env)
        return (self.home / "boot.log").read_text()

    def reboots(self):
        f = pathlib.Path(self.dir) / "reboots"
        return len(f.read_text().split()) if f.exists() else 0

    def killed(self):
        f = pathlib.Path(self.dir) / "killed"
        return f.read_text() if f.exists() else ""

    def tree(self, *skip):
        """Every file, link and folder of the printer with its content."""
        out = {}
        for folder, dirs, names in os.walk(self.root):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for n in dirs + names:
                p = pathlib.Path(folder) / n
                rel = p.relative_to(self.root).as_posix()
                if rel.startswith(("tmp/",) + skip):
                    continue
                out[rel] = ("link", os.readlink(p)) if p.is_symlink() else (
                    ("dir", p.stat().st_mode) if p.is_dir() else
                    (p.stat().st_mode, p.read_bytes()))
        return out


_release = None


def release():
    """This tree as the release the installer runs from."""
    global _release
    if _release is None:
        tmp = tempfile.mkdtemp(prefix="hirel", dir="/tmp")
        import atexit
        atexit.register(shutil.rmtree, tmp, True)
        _release = pathlib.Path(tmp) / "Hi-OpenKlipper"
        # Without the bulk of the files: each test copies all of it
        skip = shutil.ignore_patterns(".git", "tests", "__pycache__", "orca",
                                      "docs", "img", "assets", "bootanim",
                                      ".pytest_cache", "extras", "tools",
                                      "kinematics", "K2*", "RELEASE*")
        shutil.copytree(ROOT, _release, ignore=skip)
        (_release / "VERSION").write_text("0.1.0-test\n")
        # These two look at the computer they run on
        for name in ("harkscreen", "harkcam"):
            (_release / name / "start.sh").write_text("echo %s\n" % name)
    return _release


class RcLocalTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "rc.local")

    def do(self, what, data=None):
        if data is not None:
            with open(self.path, "wb") as f:
                f.write(data)
        with open(os.devnull, "w") as null:
            old, sys.stdout = sys.stdout, null
            try:
                rclocal.main([what, self.path])
            finally:
                sys.stdout = old
        with open(self.path, "rb") as f:
            return f.read()

    def test_added_before_exit_once_and_taken_out_again(self):
        for data in (STOCK_RC, b"", b"echo a", b"echo a\n", b"exit 0",
                     b"echo \xff\xfe\n\n  # exit\nexit 0\necho never\n",
                     b"if true; then\n  exit 1\nfi\necho b\nexit 0\n",
                     b"[ -f /mnt/UDISK/hi-hostlink/boot-hostlink ] && (date)"
                     b" > /tmp/x 2>&1 &\nexit 0\n"):
            once = self.do("add", data)
            self.assertEqual(once.count(rclocal.LINE), 1, data)
            self.assertEqual([l for l in once.splitlines()
                              if l != rclocal.LINE], data.splitlines())
            lines = once.splitlines()
            if b"exit 0" in lines:
                self.assertLess(lines.index(rclocal.LINE),
                                lines.index(b"exit 0"))
            self.assertEqual(self.do("add"), once)
            self.assertEqual(self.do("remove"), data)
            self.assertEqual(self.do("remove"), data)

    def test_takes_out_only_our_line_after_someone_changed_the_file(self):
        data = self.do("add", STOCK_RC)
        changed = b"echo before\n" + data.replace(
            b"exit 0\n", b"logger after &\nexit 0\n")
        self.assertEqual(self.do("remove", changed),
                         b"echo before\n" + STOCK_RC.replace(
                             b"exit 0\n", b"logger after &\nexit 0\n"))

    def test_a_commented_out_line_is_switched_on_or_removed(self):
        off = STOCK_RC.replace(b"exit", b"# " + rclocal.LINE + b"\nexit")
        self.assertEqual(self.do("remove", off), STOCK_RC)
        self.assertEqual(self.do("add", off), self.do("add", STOCK_RC))

    def test_an_edited_line_stops_the_install_and_is_left_in(self):
        mixed = b"echo mine; " + rclocal.LINE + b"\nexit 0\n"
        with self.assertRaises(SystemExit):
            self.do("add", mixed)
        self.assertEqual(self.do("remove", mixed), mixed)

    def test_a_broken_file_is_refused(self):
        for what in ("check", "add"):
            with self.assertRaises(SystemExit):
                self.do(what, b"if true\nexit 0\n")

    def test_the_mode_stays(self):
        self.do("check", STOCK_RC)
        os.chmod(self.path, 0o755)
        self.do("add")
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o755)
        self.assertEqual(os.listdir(self.tmp.name), ["rc.local"])

    def test_the_line_does_not_hold_up_the_boot(self):
        self.assertIn(b" & #", rclocal.LINE)
        self.assertTrue(rclocal.LINE.startswith(
            b"[ -f /mnt/UDISK/hi-openklipper/boot-on ] && "))


class InstallTest(unittest.TestCase):
    def setUp(self):
        self.p = Printer(self)
        self.p.stock_klipper()

    def assertInstalled(self):
        p = self.p
        self.assertTrue(p.flag.exists())
        self.assertEqual(p.rc.read_bytes().count(rclocal.LINE), 1)
        self.assertEqual(sorted(os.listdir(p.home)),
                         ["app", "backups", "boot-on", "boot-tries",
                          "firmware"])

    def test_install_twice_then_uninstall_and_purge(self):
        p = self.p
        before = p.tree()
        res = p.install()
        self.assertEqual(res.returncode, 0, res.stdout)
        self.assertInstalled()
        # Nothing of stock's changed but the one line
        after = p.tree("mnt/UDISK/hi-openklipper",
                       "mnt/UDISK/printer_data_mainline")
        self.assertEqual(
            {k for k in after if after[k] != before.get(k)}
            | (set(before) - set(after)), {"etc/rc.local"})
        self.assertRegex((p.conf / "printer-overrides.cfg").read_text(),
                         r"(?m)^\[k2_z_align\]\nposition_endstop: 290$")
        comp = p.home / "app/moonraker/components"
        self.assertIn("OrcaSlicer",
                      (comp / "file_manager/metadata.py").read_text())
        self.assertIn('"enabled", True', (comp / "webcam.py").read_text())
        self.assertTrue((comp / "timelapse.py").exists())
        first = p.tree("mnt/UDISK/hi-openklipper/backups")
        self.assertEqual(p.install().returncode, 0)
        self.assertInstalled()
        self.assertEqual(p.tree("mnt/UDISK/hi-openklipper/backups"), first)

        res = p.run(p.home / "app/hi/uninstall.sh", "--no-reboot")
        self.assertEqual(res.returncode, 0, res.stdout)
        self.assertEqual(p.rc.read_bytes(), STOCK_RC)
        self.assertTrue((p.conf / "printer-overrides.cfg").exists())
        self.assertFalse((p.home / "app").exists())
        # Settings found again, then everything off
        self.assertEqual(p.install().returncode, 0)
        res = p.run(p.home / "app/hi/uninstall.sh", "--purge", "--no-reboot")
        self.assertEqual(res.returncode, 0, res.stdout)
        self.assertEqual(p.tree(), before)

    def test_power_cut_at_every_step_leaves_stock_for_the_next_boot(self):
        p = self.p
        before = p.tree()
        for update in (False, True):
            step = 1
            while True:
                res = p.install(T_POWER_CUT=str(step))
                if res.returncode == 0:
                    break
                self.assertEqual(res.returncode, -signal.SIGKILL, res.stdout)
                done = p.flag.exists()
                # The very last sync comes after the flag: all is in place
                if done:
                    self.assertInstalled()
                rc = p.rc.read_bytes()
                self.assertEqual(rclocal.without(rc), STOCK_RC)
                self.assertLessEqual(rc.count(rclocal.LINE), 1)
                if not done:
                    self.assertEqual(p.boot(), "stock")
                # ... and the next try puts it right
                self.assertEqual(p.install().returncode, 0, step)
                self.assertInstalled()
                if not update:
                    p.run(p.home / "app/hi/uninstall.sh", "--purge",
                          "--no-reboot")
                    self.assertEqual(p.tree(), before)
                step += 1
            self.assertGreaterEqual(step, 6)

    def test_a_failed_copy_puts_the_flag_back_for_the_old_version(self):
        p = self.p
        self.assertEqual(p.install().returncode, 0)
        old = p.tree("mnt/UDISK/hi-openklipper/backups")
        res = p.install(T_NGINX="1")
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("stays on", res.stdout)
        self.assertEqual(p.tree("mnt/UDISK/hi-openklipper/backups"), old)

    def test_a_damaged_upload_is_refused(self):
        p = self.p
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            src = pathlib.Path(tmp) / "rel"
            shutil.copytree(release(), src)
            name = "klippy/klippy.py"
            digest = load("files").digest(str(src / name))
            (src / "SHA256SUMS").write_text("%s  %s\n" % (digest, name))
            self.assertEqual(p.install("--check", src=src).returncode, 0)
            with open(src / name, "a") as f:
                f.write("\n")
            before = p.tree()
            res = p.install(src=src)
            self.assertIn("damaged or missing: klippy/klippy.py", res.stdout)
            self.assertNotEqual(res.returncode, 0)
            self.assertEqual(p.tree(), before)

    def test_reasons_to_refuse_change_nothing(self):
        p = self.p
        def meminfo(total, free):
            (p.root / "proc/meminfo").write_text(
                "MemTotal: %d kB\nMemAvailable: %d kB\n" % (total, free))
        link = p.root / "mnt/UDISK/hi-hostlink/boot-hostlink"
        link.parent.mkdir()
        cases = {
            "storage": (dict(HI_NEED_MB="99999999"), None, "MB free"),
            "memory": ({}, lambda: meminfo(250000, 200000), "MB of memory"),
            "memory free": ({}, lambda: meminfo(500000, 20000), "memory free"),
            "model": (dict(T_MODEL="F021"), None, "only for the Creality Hi"),
            "board": (dict(T_BOARD="CR0CN200400C10"), None, "not known"),
            "printing": ({}, lambda: p.set("ready", "printing"), "printing"),
            "paused": ({}, lambda: p.set("ready", "paused"), "paused"),
            "update": ({}, lambda: p.running("swupdate"), "update is running"),
            "board update": ({}, lambda: p.running("mcu_util"), "update"),
            "cut-off update": ({}, lambda: p.set_fw(
                version="1.1.0.79", swu_mode="now_A_next_B"), "update"),
            "PC link": ({}, lambda: link.write_text(""), "link to a PC"),
            "rc.local": ({}, lambda: p.rc.write_bytes(b"if\nexit 0\n"),
                         "cannot be changed safely"),
        }
        for name, (env, change, text) in cases.items():
            with self.subTest(name):
                if change:
                    change()
                before = p.tree()
                res = p.install(**env)
                self.assertNotEqual(res.returncode, 0, res.stdout)
                self.assertIn(text, res.stdout)
                self.assertEqual(p.tree(), before)
                meminfo(500000, 300000)
                p.set("ready", "standby")
                p.running()
                p.set_fw(version="1.1.0.79", swu_mode="")
                link.unlink(missing_ok=True)
                p.rc.write_bytes(STOCK_RC)
        self.assertEqual(p.install("--check").returncode, 0)
        self.assertEqual(p.reboots(), 0)

    def test_restarts_only_after_a_yes(self):
        p = self.p
        res = p.run(release() / "hi/install.sh")
        self.assertEqual((res.returncode, p.reboots()), (0, 0), res.stdout)
        self.assertIn("Restart the printer when you are ready", res.stdout)
        self.assertInstalled()
        p.run(release() / "hi/install.sh", "--yes")
        self.assertEqual(p.reboots(), 1)

    def test_another_firmware_needs_a_yes(self):
        p = self.p
        p.set_fw(version="1.1.0.90")
        before = p.tree()
        res = p.run(release() / "hi/install.sh", "--no-reboot")
        self.assertIn("only tried on firmware 1.1.0.79", res.stdout)
        self.assertNotEqual(res.returncode, 0)
        self.assertEqual(p.tree(), before)

    def test_settings_from_before_are_kept_and_the_screen_asks_here(self):
        p = self.p
        p.conf.mkdir(parents=True)
        mine = "[k2_z_align]\nposition_endstop: 301.6\n"
        (p.conf / "printer-overrides.cfg").write_text(mine)
        saved = "#*# <---------------------- SAVE_CONFIG --->\n#*# [extruder]\n"
        (p.conf / "printer.cfg").write_text("[include x.cfg]\n\n" + saved)
        (p.conf / "harkscreen.cfg").write_text(
            "[screen]\nmoonraker: http://10.0.0.9:7126\nsleep_after: 5\n")
        (p.conf / "moonraker.conf").write_text("[server]\nport: 7126\n")
        self.assertEqual(p.install().returncode, 0)
        self.assertEqual((p.conf / "printer-overrides.cfg").read_text(), mine)
        self.assertTrue((p.conf / "printer.cfg").read_text().endswith(saved))
        self.assertEqual((p.conf / "harkscreen.cfg").read_text(),
                         "[screen]\nmoonraker: http://127.0.0.1:7125\n"
                         "sleep_after: 5\n")
        self.assertIn("port: 7125", (p.conf / "moonraker.conf").read_text())
        kept = list((p.home / "backups").glob("config-*/moonraker.conf"))
        self.assertIn("port: 7126", kept[0].read_text())

    def test_purge_never_deletes_print_files_or_videos(self):
        p = self.p
        self.assertEqual(p.install().returncode, 0)
        (p.pdata / "gcodes").unlink()
        for d in ("gcodes", "timelapse"):
            (p.pdata / d).mkdir()
            (p.pdata / d / "mine").write_text("x")
        p.run(p.home / "app/hi/uninstall.sh", "--purge", "--no-reboot")
        self.assertEqual(sorted(os.listdir(p.pdata)), ["gcodes", "timelapse"])
        self.assertTrue((p.root / "mnt/UDISK/printer_data/gcodes/cube.gcode")
                        .exists())

    def test_uninstall_refuses_while_printing(self):
        p = self.p
        self.assertEqual(p.install().returncode, 0)
        p.set("ready", "printing")
        before = p.tree()
        for script, args in (("uninstall.sh", ["--purge"]),
                             ("back-to-stock.sh", [])):
            res = p.run(p.home / "app/hi" / script, *args)
            self.assertNotEqual(res.returncode, 0)
        self.assertEqual(p.tree(), before)


class BootTest(unittest.TestCase):
    def setUp(self):
        self.p = p = Printer(self)
        p.stock_klipper()
        res = p.install()
        self.assertEqual(res.returncode, 0, res.stdout)
        p.power_cycle()
        self.ours = p.root / "tmp/ours"
        self.ours.write_text("ready")

    def tries(self):
        return (self.p.home / "boot-tries").read_text().strip()

    def test_stock_then_ours(self):
        p = self.p
        p.stock_klipper()
        log = p.boot()
        self.assertIn("Klipper is ready", log)
        self.assertEqual((self.tries(), p.reboots()), ("0", 0))
        self.assertTrue(p.flag.exists())
        self.assertTrue(p.killed().startswith("Monitor"))

    def test_only_once_per_boot(self):
        p = self.p
        (p.root / "tmp/hi-openklipper").mkdir()
        p.run(p.home / "app/hi/boot.sh")
        self.assertFalse((p.home / "boot.log").exists())

    def test_two_failed_starts_then_stock(self):
        """Power lost, or the printer hung, before Klipper came up."""
        p = self.p
        for n in ("1", "2"):
            p.boot(HI_STOCK_WAIT="1")       # stock never answers
            self.assertEqual(self.tries(), n)
            self.assertTrue(p.flag.exists())
            self.assertEqual(p.killed(), "")
            p.power_cycle()
        self.assertIn("the last two starts failed", p.boot())
        self.assertFalse(p.flag.exists())
        p.power_cycle()
        self.assertEqual(p.boot(), "stock")
        # Switched on again by hand it gets two new tries
        p.flag.write_text("")
        p.stock_klipper()
        self.assertIn("Klipper is ready", p.boot())

    def test_klipper_that_dies_goes_back_to_stock_at_once(self):
        p = self.p
        p.stock_klipper()
        self.assertIn("Klipper stopped", p.boot(T_KLIPPER_DIES="1"))
        self.assertEqual(p.reboots(), 1)
        self.assertFalse(p.flag.exists())

    def test_no_moonraker_goes_back_to_stock(self):
        p = self.p
        p.stock_klipper()
        self.assertIn("does not answer", p.boot(T_NO_WEB="1", HI_OUR_WAIT="3"))
        self.assertEqual(p.reboots(), 1)
        self.assertFalse(p.flag.exists())

    def test_a_first_error_is_tried_again(self):
        p = self.p
        self.ours.write_text("error")
        p.state.with_name("state.after").write_text("ready")
        p.stock_klipper()
        log = p.boot()
        self.assertIn("trying again (1 of 2)", log)
        self.assertIn("Klipper is ready", log)
        self.assertEqual(p.reboots(), 0)

    def test_new_creality_firmware_stays_on_stock(self):
        p = self.p
        p.set_fw(version="1.1.0.90")
        p.stock_klipper()
        self.assertIn("firmware has changed", p.boot())
        self.assertFalse(p.flag.exists())
        self.assertEqual((p.killed(), p.reboots()), ("", 0))

    def test_an_update_is_never_cut_off(self):
        p = self.p
        for busy in ("swupdate", "mcu_util", "mcu_util_485"):
            p.running(busy)
            p.stock_klipper()
            self.assertIn("update is running", p.boot())
            self.assertEqual((p.killed(), self.tries()), ("", "0"))
            self.assertTrue(p.flag.exists())
            p.power_cycle()

    def test_an_update_that_starts_in_the_same_second_is_let_finish(self):
        p = self.p
        run = p.dir + "/running"
        p.stub("killall", 'echo "$@" >> "%s/killed"; echo swupdate > "%s"; '
               '(/bin/sleep 5; : > "%s") &' % (p.dir, run, run))
        p.stub("sleep", "exec /bin/sleep 1")
        p.stock_klipper()
        self.assertIn("waiting for it", p.boot())
        self.assertEqual(p.reboots(), 1)
        self.assertNotIn("master-server", p.killed())
        self.assertTrue(p.flag.exists())

    def test_left_alone(self):
        p = self.p
        link = p.root / "mnt/UDISK/hi-hostlink/boot-hostlink"
        link.parent.mkdir()
        p.stock_klipper()
        p.set("ready", "printing")
        self.assertIn("stock is printing", p.boot())
        p.power_cycle()
        self.assertIn("MB free", p.boot(HI_BOOT_MB="99999999"))
        p.power_cycle()
        link.write_text("")
        self.assertIn("link to a PC", p.boot())
        self.assertEqual((p.killed(), self.tries()), ("", "0"))

    def test_back_to_stock_and_on_again(self):
        p = self.p
        res = p.run(p.home / "app/hi/back-to-stock.sh", "--no-reboot")
        self.assertEqual(res.returncode, 0, res.stdout)
        self.assertEqual(p.boot(), "stock")
        self.assertTrue((p.home / "app").exists())


class ConfigTest(unittest.TestCase):
    def test_no_setting_points_at_a_pc(self):
        import configparser
        cp = configparser.RawConfigParser(
            strict=False, inline_comment_prefixes=(";", "#"))
        for path in (ROOT / "config/mainline_stage2_hi.cfg",
                     HI / "on-board.cfg"):
            cp.read_string(path.read_text())
        for section in cp.sections():
            for key, value in cp.items(section):
                if "gcode" not in key:
                    self.assertNotRegex(
                        value, r"~/|/home/|printer_data_hi|7126",
                        "%s: %s" % (section, key))
        self.assertEqual(cp.get("mcu", "serial"), "/dev/ttyS2")

    def test_paths_and_ports_agree(self):
        lib = (HI / "lib.sh").read_text()
        self.assertIn("HOME_DIR=$UDISK/hi-openklipper", lib)
        board = (HI / "on-board.cfg").read_text()
        self.assertIn("moonraker_url: http://127.0.0.1:7125", board)
        self.assertIn("/mnt/UDISK/hi-openklipper/app/hi/back-to-stock.sh",
                      board)
        self.assertIn("\nport: 7125\n", (HI / "moonraker.conf").read_text())
        self.assertIn("http://127.0.0.1:7125\n",
                      (HI / "harkscreen.cfg").read_text())
        nginx = (HI / "nginx.conf").read_text()
        self.assertIn("listen 4409;", nginx)
        self.assertNotIn("7126", nginx + board)
        for f in (ROOT / "orca").glob("Creality Hi *.json"):
            self.assertIn("http://PRINTER-IP:7125", f.read_text())

    def test_no_file_of_crealitys_is_written(self):
        """Outside /mnt/UDISK and /tmp only rc.local, by rclocal.py."""
        for name in ("install.sh", "uninstall.sh", "boot.sh", "start.sh",
                     "back-to-stock.sh"):
            for line in (HI / name).read_text().splitlines():
                code = line.split("#")[0]
                self.assertNotRegex(code, r"(cp|mv|ln|tee|rm|sed -i)\b[^|;]*"
                                    r"\s(\"?\$R\"?)?/(etc|usr|sbin|lib)/", line)
                self.assertNotRegex(code, r">\s*(\"?\$R\"?)?/(etc|usr)/", line)


if __name__ == "__main__":
    unittest.main()
