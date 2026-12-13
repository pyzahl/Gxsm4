#!/usr/bin/env python3
"""Outline map of all scan frames of one sample site (one coarse position), numbered in order of first use.

Usage: make_site_scan_map.py <data folder> <first scan #> <last scan #> <out.png> [agent scans, e.g. 693-728,747-770]
Frames with the same size and centre are drawn once and labelled with their first-use number.
Survey frames (>= 600 A) thin, zooms thick; a frame is drawn in the agent colour when the agent chose it first (scan # in the agent ranges).
Needs netCDF4 + matplotlib (copilot .venv).
"""
import glob, re, sys
import netCDF4
import matplotlib; matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle
from matplotlib.lines import Line2D

folder, n0, n1, out = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), sys.argv[4]
AGENT_SCANS = set()
for part in (sys.argv[5].split(',') if len(sys.argv) > 5 else []):
    a, _, b = part.partition('-')
    AGENT_SCANS.update(range(int(a), int(b or a) + 1))
OPER, AGENT, ZERO = '#4a4a4a', '#1f6fb4', '#d9822b'

scans = []
for p in glob.glob(folder + '/*ZSmTopo.nc'):
    m = re.search(r'(\d+)-(?:M-)?X[pm]-ZSmTopo\.nc$', p)
    if not m or not n0 <= int(m.group(1)) <= n1:
        continue
    try:
        with netCDF4.Dataset(p) as f:
            g = lambda k: float(f[k][...])
            scans.append((g('t_start'), int(m.group(1)), g('rangex'), g('rangey'), g('offsetx'), g('offsety')))
    except (OSError, KeyError):
        continue
scans.sort()

frames = []
for t, n, rx, ry, ox, oy in scans:
    for fr in frames:
        k = fr['key']
        if abs(k[0]-rx) <= 0.03*k[0] and abs(k[1]-ry) <= 0.03*k[1] and abs(k[2]-ox) < 5 and abs(k[3]-oy) < 5:
            fr['n'].append(n); break
    else:
        frames.append(dict(key=(rx, ry, ox, oy), n=[n], agent=n in AGENT_SCANS))
for i, fr in enumerate(frames, 1):
    fr['i'] = i

groups = []   # one label for frames sharing a centre
for fr in frames:
    rx, ry, ox, oy = fr['key']; big = rx >= 600
    for g in groups:
        if abs(g['x']-ox) < 20 and abs(g['y']-oy) < 20 and g['big'] == big and g['agent'] == fr['agent']:
            g['ids'].append(fr['i']); break
    else:
        groups.append(dict(x=ox, y=oy, ids=[fr['i']], big=big, key=fr['key'], agent=fr['agent']))

DETAIL = (-650, -650, 1200, 650)   # centre detail box (x0, y0, x1, y1)

def draw(ax, fs, skip_detail=False):
    for fr in frames:
        rx, ry, ox, oy = fr['key']; big = rx >= 600
        zero = ox == 0 and oy == 0
        c = ZERO if zero else (AGENT if fr['agent'] else OPER)
        ax.add_patch(Rectangle((ox-rx/2, oy-ry/2), rx, ry, fill=False, ec=c,
                               lw=1.0 if big else 1.8, ls='--' if zero else '-', alpha=0.75 if big else 1.0))
    placed = []
    for g in groups:
        rx, ry, ox, oy = g['key']; lab = ','.join(map(str, g['ids']))
        if not g['big']:   # nudge zoom labels that would sit on top of each other
            while any(abs(ox-px) < 60 and abs(oy-py) < 28 for px, py in placed):
                oy -= 30
            placed.append((ox, oy))
        zero = ox == 0 and oy == 0
        c = ZERO if zero else (AGENT if g['agent'] else OPER)
        if skip_detail and DETAIL[0] < ox < DETAIL[2] and DETAIL[1] < oy < DETAIL[3]:
            continue   # labelled in the detail panel
        if g['big']:
            ax.text(ox-rx/2+15, oy+ry/2-15, lab, fontsize=fs-1, color=c, va='top', ha='left', clip_on=True)
        else:
            ax.text(ox, oy, lab, fontsize=fs, color=c, va='center', ha='center', fontweight='bold', clip_on=True,
                    bbox=dict(boxstyle='round,pad=0.1', fc='white', ec='none', alpha=0.85))
    ax.set_aspect('equal'); ax.grid(lw=0.3, alpha=0.35)
    ax.set_xlabel('X [Å]'); ax.set_ylabel('Y [Å]')

fig, (ax, az) = plt.subplots(1, 2, figsize=(16, 8.4))
draw(ax, 10, skip_detail=True); ax.autoscale_view()
ax.add_patch(Rectangle((-650, -650), 1850, 1300, fill=False, ec='0.6', ls=':', lw=1.2))
ax.set_title('Whole site: %d scans, %d frames' % (len(scans), len(frames)), fontsize=13)
draw(az, 11); az.set_xlim(-650, 1200); az.set_ylim(-650, 650)
az.set_title('Centre (dotted box)', fontsize=13)
fig.legend(handles=[Line2D([], [], c=OPER, lw=2, label='operator (first use)'),
                   Line2D([], [], c=AGENT, lw=2, label='agent (first use)'),
                   Line2D([], [], c=ZERO, lw=2, ls='--', label='overview at offset 0,0'),
                   Line2D([], [], c='0.4', lw=1, label='survey ≥ 600 Å (number top left)'),
                   Line2D([], [], c='0.4', lw=2.2, label='zoom (number at centre)')],
          loc='lower center', ncol=5, fontsize=11, frameon=False)
plt.tight_layout(rect=(0, 0.05, 1, 1)); plt.savefig(out, dpi=150)
for fr in frames:
    rx, ry, ox, oy = fr['key']
    print('%3d %-6s %5.0fx%-5.0f @(%7.1f,%7.1f) scans %s' % (fr['i'], 'agent' if fr['agent'] else 'oper', rx, ry, ox, oy, fr['n']))
