#!/usr/bin/env python3
# Build the Creality Hi's own source tree (the Hi-OpenKlipper repository) from
# this repository: one commit's files, without the history and without what
# only suits a K2.
#
#   python3 tools/release/make_hi_snapshot.py <out-dir> [ref] [--private FILE]
#
# out-dir must not exist or be empty. Before anything is kept, every text file
# is checked for addresses of a private network, home folders and order
# numbers, and for the words in FILE (one regular expression per line, kept
# outside the repository). Anything found is listed and the build fails.
#
# Copyright (C) 2026  Hark Tech
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import argparse, io, os, re, subprocess, sys, tarfile

SKIP = re.compile(
    # The K2's installer and its own documents
    r"(un)?install\.sh$|creality-update\.sh$|switch-to-\w+\.sh$"
    r"|K2-BUILD-MANIFEST$|OPEN-STACK\.md$|README\.md$"
    r"|CONTRIBUTING\.md$|CHANGELOG\.md$|VERSION$|RELEASE-NOTES-v|\.github/"
    r"|config/(?!mainline_stage2_hi\.cfg$)|orca/Creality K2|host/k2/"
    # (the PC route's web page set-up is used on the Hi too)
    r"|host/linux/(?!nginx-mainsail-k2\.conf$)"
    r"|docs/(HI-README|INSTALL|K2-PLUS|PROJECT-STATUS|README|EXTERNAL-HOST"
    r"|SCREEN-|START-SEQUENCE|img/)"
    r"|harkscreen/bootanim/|tools/(ai-detect|deploy|k2plus|multicolour)"
    r"|tools/orca/make_orca_printer"
    # Notes about one printer, from the port's development
    r"|docs/(HI-AUDIT|HI-FIRST-RUN)")
RENAME = {"docs/HI-README.md": "README.md",
          "CHANGELOG-HI.md": "CHANGELOG.md"}
# Tests of the K2's own files
K2_TESTS = ("test_hi_release", "test_host_relay", "test_issue4_fixes",
            "test_resume_reheat")
PRIVATE = [r"192\.168\.(?![01]\.)\d+\.\d+", r"/Users/\w", r"\bHT-P-\d",
           r"/home/(?!USER\b|me\b|pi\b|user\b)\w"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("ref", nargs="?", default="HEAD")
    ap.add_argument("--private")
    a = ap.parse_args()
    if os.path.isdir(a.out) and os.listdir(a.out):
        sys.exit("%s is not empty" % a.out)
    words = list(PRIVATE)
    if a.private:
        with open(a.private) as f:
            words += [l.strip() for l in f if l.strip()]
    private = re.compile("|".join(words))
    tar = subprocess.run(["git", "archive", "--format=tar", a.ref],
                         check=True, capture_output=True).stdout
    files, found, k2 = {}, [], []
    with tarfile.open(fileobj=io.BytesIO(tar)) as tf:
        for m in tf.getmembers():
            if m.isdir():
                continue
            if not m.isfile():
                sys.exit("unsupported entry (symlink?): %s" % m.name)
            name = RENAME.get(m.name, m.name)
            if m.name not in RENAME and SKIP.match(m.name):
                continue
            data = tf.extractfile(m).read()
            text = None if b"\0" in data else data.decode("utf-8", "replace")
            if name.startswith("tests/") and name[6:-3] in K2_TESTS:
                k2.append(name)
                continue
            # This file and its test name what they look for
            if text and "make_hi_snapshot" not in text:
                for n, line in enumerate(text.split("\n"), 1):
                    hit = private.search(line)
                    if hit:
                        found.append("%s:%d: %s" % (name, n, hit.group(0)))
            files[name] = (m.mode, data)
    if found:
        sys.exit("private details left, nothing written:\n  "
                 + "\n  ".join(found))
    for name, (mode, data) in files.items():
        path = os.path.join(a.out, name)
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        os.chmod(path, mode & 0o777)
    print("%d files in %s; %d K2 tests left out" % (len(files), a.out, len(k2)))
    for name in k2:
        print("  " + name)


if __name__ == "__main__":
    main()
