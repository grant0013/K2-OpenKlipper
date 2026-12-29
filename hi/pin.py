#!/usr/bin/env python3
"""pin.py CPU NICE COMMAND...: run COMMAND on one processor core.

The Hi's firmware has no taskset. What COMMAND starts stays on that core too.

Copyright (C) 2026  Hark Tech
This file may be distributed under the terms of the GNU GPLv3 license.
"""
import os, sys

try:
    os.sched_setaffinity(0, {int(sys.argv[1])})
except (AttributeError, OSError) as e:
    sys.stderr.write("pin.py: %s\n" % e)    # unpinned is better than not at all
os.nice(int(sys.argv[2]))
os.execvp(sys.argv[3], sys.argv[3:])
