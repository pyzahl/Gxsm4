#!/usr/bin/env python3
"""Slide figure: outline map of all scan frames of one sample site (see ../spm_site_map.py).

Usage: make_site_scan_map.py <data folder> <first scan #> <last scan #> <out.png> [agent scans, e.g. 693-728,747-770]
The slide uses a fixed centre detail box; the agent's automatic site maps pick the densest zoom cluster.
Needs netCDF4 + matplotlib (copilot .venv).
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import spm_site_map as M

if len(sys.argv) < 5:
    sys.exit(__doc__)
folder, n0, n1, out = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), sys.argv[4]
scans = M.read_scans(folder, n0, n1)
fr = M.make_map(scans, out, M.parse_ranges(sys.argv[5] if len(sys.argv) > 5 else ''), detail=(-650, -650, 1200, 650),
                title='Whole site: %d scans, %d frames' % (len(scans), len(M._frames(scans, set())[0])),
                detail_title='Centre (dotted box)')
print(M.frame_key_text(fr))
