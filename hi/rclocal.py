#!/usr/bin/env python3
"""Our one line in /etc/rc.local.

  rclocal.py check FILE    can the line be added? Changes nothing
  rclocal.py add FILE      adds it once, above the first "exit"
  rclocal.py remove FILE   takes out our line and nothing else

Works on bytes: every other line stays as it is, whatever is in it. The new
file is written next to the old one, tested with "sh -n", and then takes its
place in one step, so a power cut leaves the old file or the new one.

Copyright (C) 2026  Hark Tech
This file may be distributed under the terms of the GNU GPLv3 license.
"""
import os, re, subprocess, sys

PATH = b"/mnt/UDISK/hi-openklipper/"
LINE = (b"[ -f " + PATH + b"boot-on ] && sh " + PATH
        + b"app/hi/boot.sh > /dev/null 2>&1 & # Hi OpenKlipper")


def is_ours(line):
    """The line as we wrote it, also when somebody has commented it out."""
    return line.strip().lstrip(b"#").strip() == LINE


def without(data):
    # Added to a last line that had no newline: take that newline back too
    if data.endswith(b"\n" + LINE):
        data = data[:-len(LINE) - 1]
    return b"".join(l for l in data.splitlines(True) if not is_ours(l))


def with_line(data):
    """The file with our line in it exactly once and switched on."""
    lines = without(data).splitlines(True)
    for i, line in enumerate(lines):
        if re.match(rb"exit\b", line):
            return b"".join(lines[:i]) + LINE + b"\n" + b"".join(lines[i:])
    data = b"".join(lines)
    if data and not data.endswith(b"\n"):
        return data + b"\n" + LINE
    return data + LINE + b"\n"


def edited(data):
    """Lines that start our boot script but are not our line any more."""
    return [l for l in without(data).splitlines() if PATH + b"app/hi/boot.sh" in l]


def good_shell(path):
    return subprocess.run(["sh", "-n", path], stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL).returncode == 0


def replace(path, data):
    new = path + ".okl-new"
    st = os.stat(path)
    try:
        with open(new, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(new, st.st_mode & 0o7777)
        if os.geteuid() == 0:
            os.chown(new, st.st_uid, st.st_gid)
        if good_shell(path) and not good_shell(new):
            sys.exit("the new %s failed its test; the old one is untouched"
                     % path)
        os.rename(new, path)
    finally:
        if os.path.exists(new):
            os.unlink(new)
    fd = os.open(os.path.dirname(path) or ".", os.O_RDONLY)
    os.fsync(fd)
    os.close(fd)


def main(argv):
    if len(argv) != 2 or argv[0] not in ("check", "add", "remove"):
        sys.exit(__doc__)
    what, path = argv
    if os.path.islink(path) or not os.path.isfile(path):
        sys.exit("%s is missing or not a normal file" % path)
    with open(path, "rb") as f:
        data = f.read()
    strange = edited(data)
    if what == "remove":
        if without(data) != data:
            replace(path, without(data))
            print("our line is out of %s" % path)
        for line in strange:
            print("left in %s, it was changed by hand and does nothing now: %s"
                  % (path, line.decode("utf-8", "replace")))
        return
    if strange:
        sys.exit("%s has a changed copy of our line. Take it out first:\n  %s"
                 % (path, strange[0].decode("utf-8", "replace")))
    if not good_shell(path):
        sys.exit("%s has a mistake in it (try: sh -n %s)" % (path, path))
    if what == "add" and with_line(data) != data:
        replace(path, with_line(data))
        print("one line added to %s" % path)


if __name__ == "__main__":
    main(sys.argv[1:])
