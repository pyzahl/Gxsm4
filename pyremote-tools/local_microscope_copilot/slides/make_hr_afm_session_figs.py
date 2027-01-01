#!/usr/bin/env python3
"""Figures of the HR-AFM session of 2026-12-27 for the slides, drawn from the original GXSM scans (read only).

    python make_hr_afm_session_figs.py <data folder> [figures/hrafm]
"""
import glob
import os
import sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.patches import Circle, Rectangle
from netCDF4 import Dataset
from scipy.ndimage import gaussian_filter as gf

DATA = sys.argv[1]
OUT = sys.argv[2] if len(sys.argv) > 2 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "figures/hrafm")
C1, C2, C3 = "#257de0", "#f47230", "#00b894"        # validated for all pairs on white
INK, MUTED = "#191919", "#666666"
plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 9, "text.color": INK, "axes.edgecolor": MUTED,
                     "axes.labelcolor": INK, "xtick.color": MUTED, "ytick.color": MUTED})


def read(n, ch):
    """Read one channel of a scan. Lines that were not scanned (raw memory) are cut off.

    Args:
        n (int): scan number.
        ch (str): channel name in the file name, e.g. "ZSmTopo" or "dFrequency".

    Returns:
        tuple[np.ndarray, np.ndarray, np.ndarray]: data (Hz, nA or A), x (A), y (A).
    """
    d = Dataset(glob.glob(os.path.join(DATA, f"*Chevron{n}-*{ch}.nc"))[0])
    v = d["FloatField"]
    v.set_auto_mask(False)
    a = np.array(v[0, 0], float)
    if ch == "ZSmTopo":
        a *= float(np.ravel(d["dz"][:])[0])
    x, y = np.array(d["dimx"][:], float), np.array(d["dimy"][:], float)
    ok = (np.abs(a).max(1) < 1e4) & (a != 0).any(1)
    last = len(ok) if ok.all() else int(np.argmin(ok))
    return a[:last], x, y[:last]


def flat(z):
    """Remove a plane fitted to the lower half of the heights (the Au terrace).

    Args:
        z (np.ndarray): heights (A).

    Returns:
        np.ndarray: flattened heights, terrace at 0 (A).
    """
    y, x = np.mgrid[:z.shape[0], :z.shape[1]]
    m = np.ones(z.shape, bool)
    for _ in range(5):
        c = np.linalg.lstsq(np.c_[x[m], y[m], np.ones(m.sum())], z[m], rcond=None)[0]
        q = z - (c[0] * x + c[1] * y + c[2])
        m = q < np.percentile(q, 50)
    return q - np.median(q[m])


def show(ax, q, x, y, lo=1, hi=99.5, cmap="gray", lim=None):
    """Draw an image without ticks.

    Args:
        ax (matplotlib.axes.Axes): axes.
        q (np.ndarray): image.
        x (np.ndarray): x axis (A).
        y (np.ndarray): y axis (A).
        lo (float, optional): lower percentile of the gray scale. Defaults to 1.
        hi (float, optional): upper percentile. Defaults to 99.5.
        cmap (str, optional): colormap. Defaults to "gray".
        lim (tuple[float, float] | None, optional): fixed limits instead of percentiles. Defaults to None.

    Returns:
        matplotlib.image.AxesImage: the image.
    """
    a, b = lim or np.percentile(q, [lo, hi])
    im = ax.imshow(q, cmap=cmap, vmin=a, vmax=b, extent=[x[0], x[-1], y[-1], y[0]], interpolation="bicubic")
    ax.set_xticks([]), ax.set_yticks([])
    return im


def bar(ax, length, x0=.05, y0=.05, color="white"):
    """Draw a scale bar.

    Args:
        ax (matplotlib.axes.Axes): axes.
        length (float): length (A).
        x0 (float, optional): left end, fraction of the axes. Defaults to 0.05.
        y0 (float, optional): height, fraction of the axes. Defaults to 0.05.
        color (str, optional): color. Defaults to "white".

    Returns:
        None.
    """
    xl, yl = ax.get_xlim(), ax.get_ylim()
    x, y = xl[0] + x0 * (xl[1] - xl[0]), yl[0] + y0 * (yl[1] - yl[0])
    for c, w in (("black", 5), (color, 3)):
        ax.plot([x, x + length], [y, y], color=c, lw=w, solid_capstyle="butt")
    ax.text(x + length / 2, y + .02 * (yl[1] - yl[0]), f"{length:g} Å", color=color, ha="center", va="bottom", fontsize=9,
            path_effects=halo())
    ax.set_xlim(xl), ax.set_ylim(yl)


def halo(c="black"):
    """Outline that keeps text readable on an image.

    Args:
        c (str, optional): outline color. Defaults to "black".

    Returns:
        list: matplotlib path effects.
    """
    from matplotlib.patheffects import withStroke
    return [withStroke(linewidth=2, foreground=c)]


def label(ax, x, y, t, **k):
    """Write text with a halo on an image.

    Args:
        ax (matplotlib.axes.Axes): axes.
        x (float): x (A).
        y (float): y (A).
        t (str): text.
        **k: further arguments of Axes.text (color and fontsize have defaults).

    Returns:
        None.
    """
    ax.text(x, y, t, color=k.pop("color", "white"), fontsize=k.pop("fontsize", 9), path_effects=halo(), **k)


def save(f, name):
    """Save a figure in OUT and close it.

    Args:
        f (matplotlib.figure.Figure): figure.
        name (str): file name.

    Returns:
        None.
    """
    f.savefig(os.path.join(OUT, name), dpi=200, bbox_inches="tight", pad_inches=.03, facecolor="white")
    plt.close(f)


def overview():
    """STM overview and close-up with the AFM window marked -> overview.png.

    Returns:
        None.
    """
    f, ax = plt.subplots(1, 2, figsize=(8.2, 4.05))
    z, x, y = read(2245, "ZSmTopo")
    show(ax[0], flat(z), x, y, 1, 99)
    # frames are given in world coordinates; this frame is centered at (1961, -1533)
    for (cx, cy, w, h), c in (((1945, -1523, 76, 82), C3), ((1925.5, -1491.5, 56, 38), C2)):
        ax[0].add_patch(Rectangle((cx - 1961 - w / 2, cy + 1533 - h / 2), w, h, fill=False, ec=c, lw=2))
    for px, py in ((-190, 145), (-192, 93), (-140, 138), (-90, 185)):
        ax[0].add_patch(Circle((px, py), 13, fill=False, ec="white", lw=1.2, ls="--"))
    label(ax[0], -170, 60, "4 tip dips", va="top")
    label(ax[0], 60, 28, "target: aligned\ndouble row", va="center")
    bar(ax[0], 100)
    ax[0].set_title("#2245: STM, 400 Å, 75 mV / 15 pA", fontsize=9)
    z, x, y = read(2250, "ZSmTopo")
    show(ax[1], flat(z), x, y, 1, 99.8)
    ax[1].add_patch(Rectangle((1925.5 - 1945 - 28, -1491.5 + 1523 - 19), 56, 38, fill=False, ec=C2, lw=2))
    label(ax[1], -36, 6, "final AFM window", va="top")
    bar(ax[1], 20)
    ax[1].set_title("#2250: STM close-up, 76 × 82 Å", fontsize=9)
    f.tight_layout(w_pad=.6)
    save(f, "overview.png")


def mound():
    """The Au mound left by the misplaced dip -> mound.png.

    Returns:
        None.
    """
    f, ax = plt.subplots(figsize=(3.6, 3.7))
    z, x, y = read(2284, "ZSmTopo")
    q = flat(z)
    show(ax, q, x, y, lim=(-.2, 3))
    j, i = np.unravel_index(np.argmax(q), q.shape)
    label(ax, x[i] + 14, y[j] + 6, f"Au mound,\nabout {q.max():.0f} Å high", va="bottom")
    bar(ax, 20, x0=.7)
    ax.set_title("#2284: STM, 130 Å, after the misplaced dip", fontsize=9)
    save(f, "mound.png")


def looks():
    """CO molecules seen with three tip states -> looks.png.

    Returns:
        None.
    """
    f, ax = plt.subplots(1, 3, figsize=(9, 2.5))
    for a, (n, t, s) in zip(ax, ((2254, "contaminated", "weak bright centre"), (2318, "clean metal", "plain dark dots"),
                                 (2343, "CO on the tip", "sharp bright dots"))):
        z, x, y = read(n, "ZSmTopo")
        q = gf(flat(z), .5)
        q -= np.median(q)
        show(a, q, x, y, lim=(-.12, .17))
        a.set_title(f"{t}: {s} (#{n})", fontsize=8.5)
        bar(a, 10)
    f.tight_layout(w_pad=.5)
    save(f, "looks.png")


def pickup():
    """The scan in which the tip picked up a CO -> pickup.png.

    Returns:
        None.
    """
    z, x, y = read(2342, "ZSmTopo")
    f, ax = plt.subplots(figsize=(7.6, 3.4))
    q = gf(flat(z), .5)
    q -= np.median(q, 1, keepdims=True)
    show(ax, q, x, y, lim=(-.13, .22))
    bar(ax, 50, x0=.03, y0=.06)
    t = y[84]                                   # line of the tip change
    ax.annotate("tip change: CO jumps on", (x[48], t), (-70, t + 16), color="white", fontsize=9, path_effects=halo(),
                arrowprops=dict(arrowstyle="->", color="white", lw=1.4), va="center")
    for px, py in ((102, 138), (127, 129), (233, 142), (276, 136)):
        ax.add_patch(Circle((x[px], y[py]), 7, fill=False, ec=C2, lw=1.6))
    label(ax, 10, y[118], "below: COs show as bright dots", va="center")
    ax.set_title(f"#2342: fresh ground, {len(z)} of 400 lines, 90 mV / 15 pA, 380 Å/s, 1 Å/px (scan goes down)", fontsize=9)
    save(f, "pickup.png")


def steps(n, z0, cols, rows, ok_iqr=None):
    """Median dF for each tip height of a stepped constant-height scan.

    Args:
        n (int): scan number.
        z0 (float): Z at the STM height (A).
        cols (tuple[int, int]): pixel columns used.
        rows (tuple[int, int]): lines used.
        ok_iqr (None, optional): not used. Defaults to None.

    Returns:
        np.ndarray: rows of (height relative to z0 (A), dF (Hz)), highest first.
    """
    z, _, _ = read(n, "ZSmTopo")
    d, _, _ = read(n, "dFrequency")
    z, d = z[rows[0]:rows[1], cols[0]:cols[1]], d[rows[0]:rows[1], cols[0]:cols[1]]
    keep = np.abs(z - np.median(z, 1, keepdims=True)).mean(1) < .05          # constant height, no step in the line
    rel = np.round(np.median(z, 1) - z0, 1)
    out = []
    for u in np.unique(rel[keep])[::-1]:
        m = keep & (rel == u)
        if m.sum() >= 2:
            out.append((u, np.median(d[m])))
    return np.array(out)


def approach():
    """dF against tip height for three tips -> approach.png.

    Returns:
        None.
    """
    f, ax = plt.subplots(figsize=(5.2, 3.5))
    for (n, z0, c, r, t), col, dy in (((2316, -674.64, (200, 500), (130, 297), "clean metal\n(#2316)"), C1, 0),
                                      ((2251, -675.48, (150, 590), (362, 619), "contaminated\n(#2251)"), C2, 0),
                                      ((2345, -674.95, (0, 280), (0, 106), "CO tip\n(#2345)"), C3, 0)):
        s = steps(n, z0, c, r)
        print(n, s.tolist())
        ax.plot(-s[:, 0], s[:, 1], color=col, lw=2, marker="o", ms=5, mec="white", mew=.8)
        ax.text(-s[-1, 0] + .06, s[-1, 1] + dy, t, fontsize=8.5, va="center", color=INK)
    ax.axvline(1.1, color=MUTED, lw=1, ls=":")
    ax.text(1.07, -8.85, "CO tip\nlevels off", fontsize=8.5, color=INK, va="center", ha="right")
    ax.axvspan(1.6, 1.8, color="#dddddd", zorder=0, lw=0)
    ax.text(1.7, -4.3, "rings", fontsize=8.5, ha="center", color=INK)
    ax.set_xlabel("tip lowered from the STM height (Å)"), ax.set_ylabel("dF, median per height (Hz)")
    ax.grid(color="#e6e6e6", lw=.6), ax.set_axisbelow(True)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    ax.set_xlim(-.1, 2.75), ax.set_xticks(np.arange(0, 2.1, .5))
    save(f, "approach.png")


def ladder():
    """The same window at five heights -> ladder.png.

    Returns:
        None.
    """
    f, ax = plt.subplots(2, 5, figsize=(10.4, 3.0))
    for i, (n, rel, last) in enumerate(((2346, -1.3, 115), (2347, -1.6, 115), (2348, -1.8, 115), (2349, -1.9, 115), (2350, -2.0, None))):
        z, x, y = read(n, "ZSmTopo")
        d, _, _ = read(n, "dFrequency")
        z, d = z[70:115, 55:135], d[70:115, 55:135]
        want = -674.95 + rel
        m = np.abs(np.median(z, 1) - want) < .06
        d = d[:len(m) if m.all() else int(np.argmin(m))]
        ex, ey = x[55:135], y[70:70 + len(d)]
        hp = gf(d, 1.0) - gf(d, 6)
        for a, q in ((ax[0, i], gf(d, .6)), (ax[1, i], hp)):
            show(a, q, ex, ey, 1, 99)
            a.set_ylim(y[114], y[70])
        ax[0, i].set_title(f"{rel:.1f} Å  (#{n})".replace("-", "−"), fontsize=9)
        print(n, rel, d.shape, "hp std mHz", round(1e3 * hp.std()))
    ax[0, 0].set_ylabel("dF"), ax[1, 0].set_ylabel("dF, high-pass")
    f.tight_layout(w_pad=.4, h_pad=.3)
    save(f, "ladder.png")


def final(n, name, cmap, cut=None, scale=10, w=8.4):
    """Figure of a final image: dF and high-pass filtered dF side by side.

    Args:
        n (int): scan number.
        name (str): file name.
        cmap (str): colormap of the dF panel.
        cut (tuple[slice, slice] | None, optional): lines and columns shown. Defaults to None (all).
        scale (float, optional): scale bar (A). Defaults to 10.
        w (float, optional): figure width (inch). Defaults to 8.4.

    Returns:
        None.
    """
    d, x, y = read(n, "dFrequency")
    if cut:
        d, x, y = d[cut[0], cut[1]], x[cut[1]], y[cut[0]]
    f, ax = plt.subplots(1, 2, figsize=(w, w / 2 * (len(y) / len(x)) + .35))
    im = show(ax[0], gf(d, 1.0), x, y, .5, 99.5, cmap)
    show(ax[1], gf(d, 1.6) - gf(d, 11), x, y, .7, 99.3)
    lo, hi = im.get_clim()
    ax[0].set_title(f"dF, {lo:.1f} … {hi:.1f} Hz".replace("-", "−"), fontsize=9)
    ax[1].set_title("high-pass filtered: ring network", fontsize=9)
    for a in ax:
        bar(a, scale)
    f.tight_layout(w_pad=.5)
    save(f, name)


def timeline():
    """Times from the instrument log of the session and the scan files."""
    h = lambda t: int(t[:2]) + int(t[3:]) / 60
    rows = (("STM: CO passes, checks", (("12:51", "13:03"), ("13:09", "13:23"), ("13:29", "13:59"), ("14:18", "14:26"),
                                     ("14:36", "14:44"), ("14:48", "15:15"), ("15:25", "15:41"), ("15:49", "15:58"))),
            ("AFM: test, approach", (("14:00", "14:17"), ("14:28", "14:32"), ("15:18", "15:24"), ("15:42", "15:48"), ("15:59", "16:18"))),
            ("AFM: images", (("16:18", "17:00"), ("17:01", "17:17"), ("17:19", "18:59"))))
    f, ax = plt.subplots(figsize=(10, 2.35))
    for i, (_, bl) in enumerate(rows):
        for a, b in bl:
            ax.barh(-i, h(b) - h(a) - .012, left=h(a), height=.52, color=C1)
    dips = ("13:05", "13:07", "13:24", "13:26", "14:33", "14:35")
    ax.plot([h(t) for t in dips], [-3] * 6, ls="", marker="v", ms=8, color=C1, mec="white")
    ax.plot([h("14:46")], [-3], ls="", marker="X", ms=10, color=C2, mec="white")
    ax.text(h("14:46") + .07, -3, "refused move, dip beside the target", va="center", fontsize=8.5)
    ax.axvline(h("15:54"), color=C3, lw=2, zorder=0)
    ax.text(h("15:54") + .05, -2.45, "CO pickup, ~15:54", fontsize=8.5, va="center")
    for t, n in (("16:39", "#2352"), ("18:09", "#2356 (operator's settings)")):
        ax.text(h(t), -2, n, color="white", ha="center", va="center", fontsize=8.5, weight="bold")
    ax.set_yticks([0, -1, -2, -3], [r[0] for r in rows] + ["tip dips"], color=INK)
    ax.set_xticks(range(13, 20), [f"{k}:00" for k in range(13, 20)])
    ax.set_xlim(12.7, 19.1), ax.set_ylim(-3.6, .5)
    ax.grid(axis="x", color="#e6e6e6", lw=.6), ax.set_axisbelow(True), ax.tick_params(length=0)
    for k in ax.spines.values():
        k.set_visible(False)
    save(f, "timeline.png")


if __name__ == "__main__":
    os.makedirs(OUT, exist_ok=True)
    overview(), mound(), looks(), pickup(), approach(), ladder(), timeline()
    final(2352, "final-2352.png", "gray", (slice(0, 379), slice(8, 490)))
    final(2356, "final-2356.png", "inferno")
