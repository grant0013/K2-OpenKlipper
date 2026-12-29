#!/usr/bin/env python3
# Build k2-openklipper-host.zip for a release tag: the release for an
# external Klipper host (docs/EXTERNAL-HOST.md), installed and updated by
# Moonraker's Update Manager ([update_manager k2-openklipper], type: zip).
#
#   python3 tools/release/make_host_zip.py v0.4.3-alpha.1 k2-openklipper-host.zip
#
# The zip is `git archive <tag>` without the K2's ARM C helper (Klipper builds
# its own on the host's first start), plus release_info.json naming the
# project and version for Moonraker. The release workflow attaches it to every
# published release (.github/workflows/host-release-asset.yml).
#
# With --hi it builds the Creality Hi's zip instead, for the Hi's own
# repository: the same archive without the files that only suit a K2 (its
# installer above all), with the Hi's README and version.
#
#   python3 tools/release/make_host_zip.py --hi v0.1.0-alpha.1 \
#       creality-hi-openklipper-host.zip [ref]
#
# With --hi-board it builds the zip for the Hi's own computer (hi/install.sh),
# with the ARM helper, Moonraker's additions and a SHA256SUMS the installer
# checks:
#
#   python3 tools/release/make_host_zip.py --hi-board v0.1.0-alpha.1 \
#       creality-hi-openklipper.zip [ref]
#
# ref is what to archive when the tag does not exist yet (a trial build).
#
# Copyright (C) 2026  Hark Tech
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import hashlib, io, json, re, stat, subprocess, sys, tarfile, zipfile

ASSET_NAME = "k2-openklipper-host.zip"
# Built for the K2's ARM processor; a host builds its own
SKIP = {"klippy/chelper/c_helper.so"}

HI_ASSET_NAME = "creality-hi-openklipper-host.zip"
# K2 only, or about the Hi's development rather than its use
HI_SKIP = re.compile(
    r"install\.sh$|uninstall\.sh$|creality-update\.sh$|switch-to-\w+\.sh$"
    r"|system-nginx\.conf$|K2-BUILD-MANIFEST$|OPEN-STACK\.md$|README\.md$"
    r"|CONTRIBUTING\.md$|CHANGELOG\.md$|VERSION$"
    r"|RELEASE-NOTES-v|\.github/|tests/|host/k2/"
    r"|config/(?!mainline_stage2_hi\.cfg)"
    r"|orca/Creality K2|system/(?!mainsail/)"
    r"|docs/(HI-AUDIT|HI-BENCH-TEST|HI-FIRST-RUN|HI-README|INSTALL|K2-PLUS|PROJECT-STATUS"
    r"|README|EXTERNAL-HOST|SCREEN-|START-SEQUENCE|img/)"
    r"|tools/(ai-detect|bootanim|deploy|k2plus|motor|multicolour|orca|release)")
HI_BOARD_NAME = "creality-hi-openklipper.zip"
# The same, for the printer itself: without the PC route, with the rest of
# system/ that the installer uses
HI_BOARD_SKIP = re.compile(
    HI_SKIP.pattern.replace(r"system/(?!mainsail/)",
                            r"system/(?!mainsail/|timelapse-ffmpeg\.sh$"
                            r"|moonraker-compat/timelapse\.py$)")
    + r"|host/(?!hi/printer-overrides\.cfg\.example$)"
    r"|harkscreen/(bootanim|themes)/|tools/")
# Files that take another's place in the Hi's zip
HI_RENAME = {"docs/HI-README.md": "README.md",
             "CHANGELOG-HI.md": "CHANGELOG.md"}


def write(zf, name, mode, data, sums=None):
    if sums is not None:
        sums.append("%s  %s\n" % (hashlib.sha256(data).hexdigest(), name))
    zi = zipfile.ZipInfo(name)
    # Moonraker sets each extracted file's mode from these bits
    zi.external_attr = (stat.S_IFREG | (mode & 0o777)) << 16
    zi.compress_type = zipfile.ZIP_DEFLATED
    zf.writestr(zi, data)


def main():
    args = sys.argv[1:]
    board = args[:1] == ["--hi-board"]
    hi = board or args[:1] == ["--hi"]
    if hi:
        args = args[1:]
    if len(args) != 2 and not (hi and len(args) == 3):
        sys.exit("usage: make_host_zip.py <tag> <out.zip>\n"
                 "       make_host_zip.py --hi <version> <out.zip> [ref]\n"
                 "       make_host_zip.py --hi-board <version> <out.zip> [ref]")
    tag, out = args[:2]
    ref = args[2] if len(args) == 3 else tag
    tar_bytes = subprocess.run(["git", "archive", "--format=tar", ref],
                               check=True, capture_output=True).stdout
    info = {"project_name": "Hi-OpenKlipper" if hi else "K2-OpenKlipper",
            "project_owner": "grant0013", "version": tag,
            "asset_name": HI_BOARD_NAME if board else
            HI_ASSET_NAME if hi else ASSET_NAME}
    skip = HI_BOARD_SKIP if board else HI_SKIP
    sums = [] if board else None
    count = 0
    with tarfile.open(fileobj=io.BytesIO(tar_bytes)) as tf, \
            zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        # In the Hi's own repository these two are the Hi's already
        own = {"README.md", "CHANGELOG.md"} if hi and (
            "docs/HI-README.md" not in tf.getnames()) else ()
        for member in tf.getmembers():
            name = member.name
            if (name in SKIP and not board) or name == "release_info.json":
                continue
            if member.isdir():
                continue
            if hi:
                if name in HI_RENAME:
                    name = HI_RENAME[name]
                elif name not in own and skip.match(name):
                    continue
            if not member.isfile():
                sys.exit("unsupported archive entry (symlink?): %s"
                         % member.name)
            write(zf, name, member.mode, tf.extractfile(member).read(),
                  sums)
            count += 1
        if hi:
            write(zf, "VERSION", 0o644, tag.lstrip("v").encode() + b"\n", sums)
            count += 1
        write(zf, "release_info.json", 0o644,
              json.dumps(info, indent=4).encode() + b"\n", sums)
        if board:
            write(zf, "SHA256SUMS", 0o644, "".join(sums))
            count += 1
    print("%s: %d files from %s" % (out, count + 1, ref))


if __name__ == "__main__":
    main()
