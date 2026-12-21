#!/usr/bin/env python3
"""Outline map of all scan frames of one sample site (one coarse position), numbered in order of first use.

Frames with the same size and centre are drawn once and labelled with their first-use number. Survey frames
(>= 600 A) thin with the number top left, zooms thick with the number at the centre. A frame is drawn in the agent
colour when the agent started its first scan. The right panel is a detail of the densest zoom cluster (or a given box).

Used by the agent after every coarse XY move (site closed -> SiteMap-<first>-<last>.png in the data folder) and by
slides/make_site_scan_map.py.

CLI:  spm_site_map.py <data folder> <first scan #> <last scan #> <out.png> [agent scans e.g. 693-728,747-770] [goal]
      (with a copilot goal name: its candidates / operator targets of that time span are marked)
Needs netCDF4 + matplotlib (copilot .venv).
"""
import glob
import math
import os
import re
import sys
# readers must never hold HDF5 file locks: gxsm4 re-writes these .nc files while a scan runs (lock -> EACCES in gxsm)
os.environ.setdefault("HDF5_USE_FILE_LOCKING", "FALSE")

OPER, AGENT, ZERO = '#4a4a4a', '#1f6fb4', '#d9822b'
TOPO_RE = re.compile(r'(\d+)-(?:M-)?X[pm]-ZSmTopo\.nc$')


def read_scans(folder, n0=None, n1=None, t0=None, t1=None):
    """topography scans of the folder as (t_start, number, rangex, rangey, offsetx, offsety, alpha_deg), sorted by
    time (alpha = gxsm Rotation, 0 if missing);
    selected by scan number range and/or t_start range [t0, t1) (files older than t0 are skipped by mtime)

    Args:
        folder (str): data folder with *-ZSmTopo.nc files.
        n0 (int | None, optional): first scan number (inclusive). Defaults to None.
        n1 (int | None, optional): last scan number (inclusive). Defaults to None.
        t0 (float | None, optional): earliest t_start, epoch s (inclusive). Defaults to None.
        t1 (float | None, optional): latest t_start, epoch s (exclusive). Defaults to None.

    Returns:
        list[tuple]: (t_start (float, epoch s), number (int), rangex, rangey, offsetx, offsety (float, A),
        alpha_deg (float)) sorted by time. Unreadable files are skipped.
    """
    import netCDF4
    out = []
    for p in glob.glob(os.path.join(folder, '*ZSmTopo.nc')):
        m = TOPO_RE.search(p)
        if not m:
            continue
        n = int(m.group(1))
        if (n0 is not None and n < n0) or (n1 is not None and n > n1):
            continue
        try:
            if t0 is not None and os.path.getmtime(p) < t0:
                continue                                   # written before the site started
            with netCDF4.Dataset(p) as f:
                g = lambda k: float(f[k][...])
                a = float(f['alpha'][...]) if 'alpha' in f.variables else 0.0
                r = (g('t_start'), n, g('rangex'), g('rangey'), g('offsetx'), g('offsety'), a)
        except (OSError, KeyError, ValueError):
            continue
        if (t0 is not None and r[0] < t0) or (t1 is not None and r[0] >= t1):
            continue
        out.append(r)
    out.sort()
    return out


def _frames(scans, agent_scans):
    """Merge scans into unique frames (same size within 3 %, centre within 5 A, rotation within 0.5 deg).

    Args:
        scans (list[tuple]): read_scans() tuples.
        agent_scans (set[int]): scan numbers started by the agent.

    Returns:
        tuple: (frames, groups) -- frames (list[dict]): "key" (rx, ry, ox, oy in A), "alpha" (deg), "n" (list
        of scan numbers), "agent" (bool, first use by the agent), "i" (int, first-use number); groups
        (list[dict]): one label group per shared centre with "x", "y" (A), "ids" (list[int]), "big" (bool,
        range >= 600 A), "key", "agent".
    """
    frames = []
    for t, n, rx, ry, ox, oy, *rest in scans:
        al = float(rest[0]) if rest else 0.0
        for fr in frames:
            k = fr['key']
            if abs(k[0]-rx) <= 0.03*k[0] and abs(k[1]-ry) <= 0.03*k[1] and abs(k[2]-ox) < 5 and abs(k[3]-oy) < 5 \
                    and abs(fr['alpha'] - al) < 0.5:
                fr['n'].append(n)
                break
        else:
            frames.append(dict(key=(rx, ry, ox, oy), alpha=al, n=[n], agent=n in agent_scans))
    for i, fr in enumerate(frames, 1):
        fr['i'] = i
    groups = []   # one label for frames sharing a centre
    for fr in frames:
        rx, ry, ox, oy = fr['key']
        big = rx >= 600
        for g in groups:
            if abs(g['x']-ox) < 20 and abs(g['y']-oy) < 20 and g['big'] == big and g['agent'] == fr['agent']:
                g['ids'].append(fr['i'])
                break
        else:
            groups.append(dict(x=ox, y=oy, ids=[fr['i']], big=big, key=fr['key'], agent=fr['agent']))
    return frames, groups


def corners(fr):
    """world corners of a frame, rotated by its gxsm Rotation (ScanGeometry convention: local +X -> (cos a, -sin a))

    Args:
        fr (dict): frame dict with "key" (rx, ry, ox, oy in A) and optional "alpha" (deg).

    Returns:
        list[tuple[float, float]]: the 4 world (x, y) corners in A.
    """
    rx, ry, ox, oy = fr['key']
    th = math.radians(fr.get('alpha') or 0.0)
    c, s_ = math.cos(th), math.sin(th)
    return [(ox + lx*c + ly*s_, oy - lx*s_ + ly*c) for lx, ly in ((-rx/2, -ry/2), (rx/2, -ry/2), (rx/2, ry/2), (-rx/2, ry/2))]


def auto_detail(frames, link_A=600.0, min_A=300.0):
    """box (x0, y0, x1, y1) around the zoom cluster (< 600 A frames, single-link within link_A) with the most scans;
    None without zooms

    Args:
        frames (list[dict]): frame dicts from _frames().
        link_A (float, optional): single-link distance between zoom centres in A. Defaults to 600.0.
        min_A (float, optional): minimum box size in A. Defaults to 300.0.

    Returns:
        tuple | None: square box (x0, y0, x1, y1) in A (1.5x the cluster extent), or None without zooms.
    """
    zs = [fr for fr in frames if fr['key'][0] < 600]
    if not zs:
        return None
    cl = []
    for fr in zs:
        hit = [c for c in cl if any(abs(o['key'][2]-fr['key'][2]) < link_A and abs(o['key'][3]-fr['key'][3]) < link_A
                                    for o in c)]
        new = [fr]
        for c in hit:
            new += c
            cl.remove(c)
        cl.append(new)
    best = max(cl, key=lambda c: (sum(len(f['n']) for f in c), -min(f['i'] for f in c)))
    P = [p for f in best for p in corners(f)]
    x0 = min(p[0] for p in P); x1 = max(p[0] for p in P)
    y0 = min(p[1] for p in P); y1 = max(p[1] for p in P)
    w = max(min_A, 1.5 * max(x1-x0, y1-y0))
    cx, cy = (x0+x1)/2, (y0+y1)/2
    return (cx-w/2, cy-w/2, cx+w/2, cy+w/2)


# detected features: marker style by status (shape AND colour, so it reads without colour too)
FEAT_STYLE = {   # status -> (marker, face, edge, size, legend label)
    'STM-supported':           ('*', '#c0392b', '#c0392b', 150, 'candidate: STM-supported'),
    'promising (coarse data)': ('*', '#e67e22', '#a04000', 120, 'candidate: promising'),
    'touching pair (STM)':     ('D', '#8e44ad', '#5b2c6f', 42, 'candidate: touching pair'),
    'unclear':                 ('o', 'none', '#8e44ad', 34, 'candidate: unclear'),
    'not touching':            ('x', '#9a9a9a', '#9a9a9a', 30, 'not touching / rejected'),
    'rejected':                ('x', '#9a9a9a', '#9a9a9a', 30, 'not touching / rejected'),
    'shifted (not target)':    ('s', 'none', '#7f8c8d', 34, 'touching, shifted alignment (not target)'),
    'operator target':         ('^', '#2e8b57', '#1d5c39', 60, 'operator target'),
}


def goal_features(goal, t0, t1=None):
    """candidates (P#, with the goal scorer's status) and operator targets (O#) of a copilot goal first seen /
    set in [t0, t1) -> [{id, xy, status}]

    Args:
        goal (str): copilot goal name (spm_goals).
        t0 (float): start of the time span, epoch s.
        t1 (float | None, optional): end of the time span, epoch s; None for open end. Defaults to None.

    Returns:
        list[dict]: features with "id" (str, e.g. "P3" or "O1"), "xy" ([x, y] world A) and "status"
        (str, a FEAT_STYLE key). Empty on errors (reported on stderr).
    """
    import spm_goals as G
    t1 = t1 or 9e99
    out = []
    try:
        st = G.load_state(goal)
        for c in G.assess(goal)['candidates']:
            ts = [o['t'] for o in st['candidates'][c['id']]['obs']]
            if t0 <= min(ts) < t1:
                out.append(dict(id=c['id'], xy=c['xy'], status=c.get('status') or 'unclear'))
        for tg in st.get('operator_targets') or []:
            if tg.get('xy') and t0 <= (tg.get('t') or 0) < t1:
                out.append(dict(id=tg.get('id', 'O'), xy=tg['xy'], status='operator target'))
    except Exception as e:
        print('site map: no features (%s)' % e, file=sys.stderr)
    return out


def make_map(scans, out, agent_scans=(), detail='auto', title=None, detail_title=None, features=()):
    """draw the map of the given scans (read_scans) to out (png); detail: 'auto', None or (x0, y0, x1, y1);
    features: detected features [{id, xy, status}] (goal_features) drawn as labelled markers.
    Returns the frame list (key, scan numbers, agent flag, first-use number).

    Args:
        scans (list[tuple]): read_scans() tuples.
        out (str | Path): output PNG path.
        agent_scans (Iterable[int], optional): scan numbers started by the agent. Defaults to ().
        detail (str | tuple | None, optional): 'auto', None (no detail panel) or a box (x0, y0, x1, y1) in A.
            Defaults to 'auto'.
        title (str | None, optional): left panel title. Defaults to None (automatic).
        detail_title (str | None, optional): detail panel title. Defaults to None (automatic).
        features (Iterable[dict], optional): goal_features() entries. Defaults to ().

    Returns:
        list[dict]: frame dicts from _frames() (empty if there are no scans; then no file is written).
    """
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib.patches import Rectangle, Polygon
    from matplotlib.lines import Line2D
    agent_scans = set(agent_scans)
    frames, groups = _frames(scans, agent_scans)
    if not frames:
        return []
    box = auto_detail(frames) if detail == 'auto' else detail

    def draw(ax, fs, skip=None):
        """Draw all frame outlines and their first-use labels.

        Args:
            ax (matplotlib.axes.Axes): target axes.
            fs (int): label font size.
            skip (tuple | None, optional): box (x0, y0, x1, y1) whose zoom labels are left to the detail panel.
                Defaults to None.

        Returns:
            None.
        """
        for fr in frames:
            rx, ry, ox, oy = fr['key']
            big, zero = rx >= 600, ox == 0 and oy == 0
            c = ZERO if zero else (AGENT if fr['agent'] else OPER)
            ax.add_patch(Polygon(corners(fr), closed=True, fill=False, ec=c,
                                 lw=1.0 if big else 1.8, ls='--' if zero else '-', alpha=0.75 if big else 1.0))
        placed = []
        for g in groups:
            rx, ry, ox, oy = g['key']
            lab = ','.join(map(str, g['ids']))
            if not g['big']:   # nudge zoom labels that would sit on top of each other
                while any(abs(ox-px) < 60 and abs(oy-py) < 28 for px, py in placed):
                    oy -= 30
                placed.append((ox, oy))
            zero = ox == 0 and oy == 0
            c = ZERO if zero else (AGENT if g['agent'] else OPER)
            if skip and skip[0] < ox < skip[2] and skip[1] < oy < skip[3] and not g['big']:
                continue   # labelled in the detail panel
            if g['big']:
                ax.text(ox-rx/2+15, oy+ry/2-15, lab, fontsize=fs-1, color=c, va='top', ha='left', clip_on=True)
            elif features:   # zooms sit on features: number just below the frame
                ax.text(ox, oy-ry/2, lab, fontsize=fs-1, color=c, va='top', ha='center', fontweight='bold',
                        clip_on=True, bbox=dict(boxstyle='round,pad=0.05', fc='white', ec='none', alpha=0.85))
            else:
                ax.text(ox, oy, lab, fontsize=fs, color=c, va='center', ha='center', fontweight='bold', clip_on=True,
                        bbox=dict(boxstyle='round,pad=0.1', fc='white', ec='none', alpha=0.85))
        ax.set_aspect('equal')
        ax.grid(lw=0.3, alpha=0.35)

    def draw_features(ax, fs, skip=None):
        """after the limits are set: markers + id labels, labels nudged apart at this panel's scale

        Args:
            ax (matplotlib.axes.Axes): target axes (limits already set).
            fs (int): base font size.
            skip (tuple | None, optional): box (x0, y0, x1, y1) whose feature labels are left to the detail panel.
                Defaults to None.

        Returns:
            None.
        """
        (x0, x1), (y0, y1) = ax.get_xlim(), ax.get_ylim()
        dx, dy = 0.06 * (x1-x0), 0.025 * (y1-y0)
        placed = []
        for ft in sorted(features, key=lambda f: (-f['xy'][1], f['xy'][0])):
            x, y = ft['xy']
            if not (x0 <= x <= x1 and y0 <= y <= y1):
                continue
            mk, fc, ec, sz, _ = FEAT_STYLE.get(ft['status'], FEAT_STYLE['unclear'])
            if mk == 'x':
                ax.scatter([x], [y], marker=mk, s=sz, c=ec, linewidths=1.2, zorder=5)
            else:
                ax.scatter([x], [y], marker=mk, s=sz, c=fc, edgecolors=ec, linewidths=1.2, zorder=5)
            if skip and skip[0] < x < skip[2] and skip[1] < y < skip[3]:
                continue   # labelled in the detail panel
            ly = y
            while any(abs(x-px) < dx and abs(ly-py) < dy for px, py in placed):
                ly -= dy
            placed.append((x, ly))
            ax.annotate(ft['id'], (x, y), xytext=(x + 0.012*(x1-x0), ly + 0.012*(y1-y0)), fontsize=fs-2,
                        color='#222222', zorder=6, annotation_clip=True,
                        arrowprops=dict(arrowstyle='-', color='0.6', lw=0.5) if ly != y else None,
                        bbox=dict(boxstyle='round,pad=0.05', fc='white', ec='none', alpha=0.7))
        ax.set_xlabel('X [Å]')
        ax.set_ylabel('Y [Å]')

    if box:
        fig, (ax, az) = plt.subplots(1, 2, figsize=(16, 8.4))
    else:
        fig, ax = plt.subplots(1, 1, figsize=(9, 8.4))
    draw(ax, 10, skip=box)
    ax.autoscale_view()
    if features:   # include features outside all frames, keep the panel square-ish
        xs = [f['xy'][0] for f in features] + list(ax.get_xlim())
        ys = [f['xy'][1] for f in features] + list(ax.get_ylim())
        ax.set_xlim(min(xs) - 50, max(xs) + 50)
        ax.set_ylim(min(ys) - 50, max(ys) + 50)
    draw_features(ax, 10, skip=box)
    nums = [s[1] for s in scans]
    ax.set_title(title or 'Site scans %d-%d: %d scans, %d frames' % (min(nums), max(nums), len(scans), len(frames)),
                 fontsize=13)
    if box:
        ax.add_patch(Rectangle(box[:2], box[2]-box[0], box[3]-box[1], fill=False, ec='0.6', ls=':', lw=1.2))
        draw(az, 11)
        az.set_xlim(box[0], box[2])
        az.set_ylim(box[1], box[3])
        draw_features(az, 11)
        inbox = sorted(n for fr in frames if box[0] < fr['key'][2] < box[2] and box[1] < fr['key'][3] < box[3]
                       and fr['key'][0] < 600 for n in fr['n'])
        az.set_title(detail_title or ('Detail (dotted box)' + (': zooms %d-%d' % (inbox[0], inbox[-1]) if inbox else '')),
                     fontsize=13)
    hs = [Line2D([], [], c=OPER, lw=2, label='operator (first use)'),
          Line2D([], [], c=AGENT, lw=2, label='agent (first use)'),
          Line2D([], [], c=ZERO, lw=2, ls='--', label='overview at offset 0,0'),
          Line2D([], [], c='0.4', lw=1, label='survey ≥ 600 Å (number top left)'),
          Line2D([], [], c='0.4', lw=2.2, label='zoom (number %s)' % ('below' if features else 'at centre'))]
    seen = []
    for ft in features:
        sty = FEAT_STYLE.get(ft['status'], FEAT_STYLE['unclear'])
        if sty[4] not in [x[4] for x in seen]:
            seen.append(sty)
    hs += [Line2D([], [], ls='', marker=mk, markersize=8 if mk != '*' else 12, markerfacecolor=fc, markeredgecolor=ec,
                  label=lab) for mk, fc, ec, _, lab in seen]
    rows = 1 + (len(hs) > 5)
    fig.legend(handles=hs, loc='lower center', ncol=5 if box else 3, fontsize=11 if box else 9, frameon=False)
    plt.tight_layout(rect=(0, (0.05 if box else 0.08) * (1.8 if rows > 1 else 1), 1, 1))
    fig.savefig(out, dpi=150)
    plt.close(fig)
    return frames


def frame_key_text(frames):
    """Return a text key of all frames (one line each).

    Args:
        frames (list[dict]): frame dicts from _frames().

    Returns:
        str: lines "<i> <agent|oper> <rx>x<ry> @(<ox>,<oy>) [rot <alpha>] scans [..]".
    """
    return '\n'.join('%3d %-6s %5.0fx%-5.0f @(%7.1f,%7.1f)%s scans %s' % (
        fr['i'], 'agent' if fr['agent'] else 'oper', *fr['key'],
        ' rot %+.0f' % fr['alpha'] if fr.get('alpha') else '', fr['n']) for fr in frames)


def parse_ranges(text):
    """Parse scan number ranges such as "693-728,747-770".

    Args:
        text (str | None): comma-separated numbers or a-b ranges (inclusive).

    Returns:
        set[int]: all scan numbers.

    Raises:
        ValueError: for non-numeric parts.
    """
    s = set()
    for part in (text or '').split(','):
        if part.strip():
            a, _, b = part.partition('-')
            s.update(range(int(a), int(b or a) + 1))
    return s


if __name__ == '__main__':
    if len(sys.argv) < 5:
        sys.exit(__doc__)
    folder, n0, n1, out = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), sys.argv[4]
    scans = read_scans(folder, n0, n1)
    feats = goal_features(sys.argv[6], scans[0][0] - 1, scans[-1][0] + 3600) if len(sys.argv) > 6 and scans else []
    fr = make_map(scans, out, parse_ranges(sys.argv[5] if len(sys.argv) > 5 else ''), features=feats)
    for ft in feats:
        print('    %-5s (%7.1f,%7.1f) %s' % (ft['id'], ft['xy'][0], ft['xy'][1], ft['status']))
    print(frame_key_text(fr))
