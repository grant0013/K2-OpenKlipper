#!/usr/bin/env python3
"""The program's files: checked, and copied.

  files.py verify DIR          compares DIR with its SHA256SUMS
  files.py copy SRC DST        copies the release and checks the copy
  files.py moonraker SRC DST TIMELAPSE
                               our own copy of Creality's Moonraker, with the
                               same three additions as on the K2

Copyright (C) 2026  Hark Tech
This file may be distributed under the terms of the GNU GPLv3 license.
"""
import hashlib, os, py_compile, shutil, sys

SUMS = "SHA256SUMS"
NOT_COPIED = shutil.ignore_patterns(".git", ".github", "__pycache__", "tests")
NEEDED = ("VERSION", "klippy/klippy.py", "klippy/chelper/c_helper.so",
          "config/mainline_stage2_hi.cfg", "hi/boot.sh", "hi/start.sh",
          "hi/lib.sh", "hi/ask.py", "hi/back-to-stock.sh", "hi/uninstall.sh",
          "harkscreen/harkscreen_hi.py", "harkscreen/hi_icons.py",
          "harkcam/harkcam.py",
          "system/mainsail/index.html",
          "system/moonraker-compat/timelapse.py")


def digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 18), b""):
            h.update(block)
    return h.hexdigest()


def verify(root):
    for name in NEEDED:
        if not os.path.isfile(os.path.join(root, name)):
            sys.exit("%s is missing: this is not a complete release" % name)
    if not os.path.isfile(os.path.join(root, SUMS)):
        print("no %s: not a release download, its files are not checked" % SUMS)
        return
    bad = []
    with open(os.path.join(root, SUMS)) as f:
        for line in f:
            want, _, name = line.rstrip("\n").partition("  ")
            path = os.path.join(root, name)
            if not os.path.isfile(path) or digest(path) != want:
                bad.append(name)
    if bad:
        sys.exit("damaged or missing: %s%s. Copy the release to the printer"
                 " again" % (", ".join(bad[:5]), " ..." if bad[5:] else ""))


def copy(src, dst):
    shutil.copytree(src, dst, ignore=NOT_COPIED)
    for folder, _, names in os.walk(dst):
        for name in names:
            new = os.path.join(folder, name)
            if digest(new) != digest(os.path.join(
                    src, os.path.relpath(new, dst))):
                sys.exit("%s did not copy correctly" % name)
    # No compiler here: Klipper must not find the library older than its source
    chelper = os.path.join(dst, "klippy", "chelper")
    newest = max(os.path.getmtime(os.path.join(chelper, n))
                 for n in os.listdir(chelper) if n.endswith((".c", ".h")))
    os.utime(os.path.join(chelper, "c_helper.so"), (newest, newest))


ORCA_AFTER = "'SuperSlicer': r\"SuperSlicer\\s(.*)\\son\",\n"
ORCA = "'OrcaSlicer': r\"OrcaSlicer\\s(.*)\\son\",\n"
CAM_OLD = ("        return {k: v for k, v in self.__dict__.items()"
           " if k[0] != \"_\"}\n")
CAM_NEW = '''        data = {k: v for k, v in self.__dict__.items() if k[0] != "_"}
        data.setdefault("enabled", True)
        data.setdefault("icon", "mdiWebcam")
        data.setdefault("aspect_ratio", "16:9")
        data.setdefault("target_fps_idle", 5)
        data.setdefault("extra_data", {})
        return data
'''


def patch(path, what, change):
    """An addition that no longer fits is left out: Moonraker works without."""
    with open(path) as f:
        old = f.read()
    new = change(old)
    if new == old:
        print("    Moonraker: %s not added, this version is different" % what)
        return
    with open(path, "w") as f:
        f.write(new)
    try:
        py_compile.compile(path, doraise=True)
    except py_compile.PyCompileError:
        with open(path, "w") as f:
            f.write(old)
        print("    Moonraker: %s not added, it did not compile" % what)


def orca(text):
    """Orca's files are read as an unknown slicer, without their pictures."""
    if ORCA_AFTER not in text or "'OrcaSlicer'" in text:
        return text
    i = text.index(ORCA_AFTER)
    indent = text[text.rindex("\n", 0, i) + 1:i]
    return text.replace(ORCA_AFTER, ORCA_AFTER + indent + ORCA, 1)


def moonraker(src, dst, timelapse):
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__"))
    comp = os.path.join(dst, "components")
    patch(os.path.join(comp, "file_manager", "metadata.py"),
          "print previews for OrcaSlicer files", orca)
    # Newer Mainsail and Fluidd hide a camera without these fields
    patch(os.path.join(comp, "webcam.py"), "camera in newer web pages",
          lambda t: t.replace(CAM_OLD, CAM_NEW, 1))
    shutil.copy(timelapse, os.path.join(comp, "timelapse.py"))


if __name__ == "__main__":
    what, args = (sys.argv[1:2] or [""])[0], sys.argv[2:]
    if what == "verify" and len(args) == 1:
        verify(*args)
    elif what == "copy" and len(args) == 2:
        copy(*args)
    elif what == "moonraker" and len(args) == 3:
        moonraker(*args)
    else:
        sys.exit(__doc__)
