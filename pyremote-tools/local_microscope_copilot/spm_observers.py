#!/usr/bin/env python3
"""
spm_observers.py -- deterministic SPM observers for the copilot agent (no LLM, read-only).

Everything here reads saved data (scan .nc files, GVP .vpdata files, the gxsm event log, InfluxDB) and turns it into
interpreted numbers the agent can reason with. Nothing here talks to the live instrument.

Observers (see docs/spm_agent_plan.md, section 3.1):
  gvp_result(path)            what a GVP action did: kind, depth, peak current / limit, contact bias, dF before/after,
                              net Z, PLL frozen flag, dF-zero check, world position
  scan_tip_state(key, chans)  tip state from a scan: gap, at_ref_gap, base dF on FLAT terrace, noise/double-tip flags
  dip_sites(gvps, before_t)   earlier dip sites (world coords) for spacing checks
  thermal(t)                  head temperature at t and the max over the preceding hour (CryoBox InfluxDB)
  session_index(folder)       scans + GVP files of a session folder in time order (headers only, cheap)
"""
import glob
import math
import os
import time

import numpy as np

import spm_session_review as R

REF_BIAS_V, REF_SETPOINT_NA = 0.1, 0.01      # reference gap for base-dF tip quality
REF_SETPOINT_RAW = 0.003331                  # monitor-block setpoint value observed at the 10 pA setpoint
I_LIMIT_NA = 9.5                            # current amplifier limit (~10 nA): Imax above this = limit hit
DF_ZERO_TOL_HZ = 0.3                        # |mean dF| with tip retracted > 50 A must be below this
BASE_T_K = 4.31                             # head base temperature


def _f(x):
    """Convert a value to a finite float.

    Args:
        x (Any): value to convert.

    Returns:
        float | None: the finite float, or None if not convertible or not finite.
    """
    try:
        x = float(x)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------------------------------------------ GVP observer
def gvp_result(path):
    """Interpret one GVP .vpdata file. Returns a dict (None-valued fields when a channel is missing).

    Args:
        path (str): path of a GVP *-VP.vpdata file.

    Returns:
        dict: always "name", "file" (str), "t" (float, epoch s), "fb_bias_V" (V), "fb_current_nA" (nA),
        "world_xy_A" ([x, y] A or None), "kind" ("z_dip", "bias_pulse", "spectroscopy_or_other" or "unknown").
        With a Z channel: "depth_A" (min Z - start Z, A, negative = toward the surface), "net_dZ_A",
        "max_rise_A" (A). With current: "Imax_nA" (nA), "I_at_limit" (bool, > I_LIMIT_NA). With bias:
        "contact_bias_V" (V, median at the dip bottom, or None), "bias_min_V", "bias_max_V" (V). With dF:
        "dF_start_Hz", "dF_end_Hz", "dF_range_Hz" (Hz), "pll_frozen" (bool), "dF_zero_Hz" (Hz | None, mean
        dF with the tip retracted 50..300 A), "dF_zero_ok" (bool | None, |dF_zero| <= DF_ZERO_TOL_HZ).
    """
    vp = R.load_vp(path)
    z, cur, df, u = vp.get("_Z"), vp.get("_I"), vp.get("_F"), vp.get("_U")   # load_vp keeps channels as _Z/_I/_F/_U
    out = {"name": vp.get("name"), "file": vp.get("file"), "t": vp.get("t"),
           "fb_bias_V": vp.get("fb_bias_V"), "fb_current_nA": vp.get("fb_current_nA")}
    w = R.vp_world_xy(vp)
    out["world_xy_A"] = [round(w[0], 1), round(w[1], 1)] if w else None
    if z is None or len(z) < 10:
        out["kind"] = "unknown"
        return out
    z = np.asarray(z, float)
    n = len(z)
    k = max(3, n // 20)
    depth = float(z.min() - z[0])
    out["depth_A"] = round(depth, 2)
    out["net_dZ_A"] = round(float(z[-1] - z[0]), 2)
    out["max_rise_A"] = round(float(z.max() - z[0]), 2)
    if cur is not None:
        cur = np.asarray(cur, float)
        out["Imax_nA"] = round(float(np.nanmax(cur)), 3)
        out["I_at_limit"] = bool(np.nanmax(np.abs(cur)) > I_LIMIT_NA)
    if u is not None:
        u = np.asarray(u, float)
        contact = z <= z.min() + 0.1 * abs(depth) if depth < -1 else np.zeros(n, bool)
        out["contact_bias_V"] = round(float(np.median(u[contact])), 3) if contact.any() else None
        out["bias_min_V"], out["bias_max_V"] = round(float(u.min()), 3), round(float(u.max()), 3)
    if df is not None:
        df = np.asarray(df, float)
        out["dF_start_Hz"] = round(float(np.median(df[:k])), 3)
        out["dF_end_Hz"] = round(float(np.median(df[-k:])), 3)
        out["dF_range_Hz"] = round(float(np.ptp(df)), 3)
        # PLL frozen: dF does not move although the tip went into contact
        out["pll_frozen"] = bool(depth < -2 and np.ptp(df) < 0.05)
        # dF zero check: only if the program retracted the tip by > 50 A somewhere
        rise = z - z[0]
        far = (rise >= 50.0) & (rise <= 300.0)     # plausible retract; > 300 A = glitch (seen: +945 A spike)
        ok_far = far.sum() > max(10, n // 100) and float(np.std(z[far])) < 5.0   # a real retract is a plateau
        out["dF_zero_Hz"] = round(float(np.mean(df[far])), 3) if ok_far else None
        out["dF_zero_ok"] = (abs(out["dF_zero_Hz"]) <= DF_ZERO_TOL_HZ) if out["dF_zero_Hz"] is not None else None
    # kind
    if depth < -1.0:
        out["kind"] = "z_dip"
    elif out.get("bias_max_V") is not None and max(abs(out["bias_max_V"]), abs(out["bias_min_V"])) > 0.8:
        out["kind"] = "bias_pulse"
    else:
        out["kind"] = "spectroscopy_or_other"
    return out


# ------------------------------------------------------------------------------------- scan progress from event log
_PROGRESS = None


def _load_progress():
    """(t, row) of all 'Scan Progress [row]' lines in ~/Ev_*.log, sorted by time (cached, grep-filtered: fast)

    Returns:
        tuple: (ts, rows) -- ts (np.ndarray, shape (n,), float): epoch s; rows (np.ndarray, shape (n,),
        int): reported scan row. Cached in the module global _PROGRESS after the first call.
    """
    global _PROGRESS
    if _PROGRESS is not None:
        return _PROGRESS
    import datetime as dt
    import re
    import subprocess
    rx = re.compile(r"^(\w{3} \w{3} +\d+ \d\d:\d\d:\d\d \d{4}) Scan Progress \[(\d+)\]")
    pts = []
    for f in glob.glob(os.path.expanduser("~/Ev_*.log")):
        try:
            txt = subprocess.run(["grep", "-a", "Scan Progress", f], capture_output=True, text=True,
                                 errors="replace", timeout=60).stdout
        except Exception:
            continue
        for l in txt.splitlines():
            m = rx.match(l)
            if m:
                try:
                    t = dt.datetime.strptime(re.sub(" +", " ", m.group(1)), "%a %b %d %H:%M:%S %Y").timestamp()
                except ValueError:
                    continue
                pts.append((t, int(m.group(2))))
    pts.sort()
    _PROGRESS = (np.array([p[0] for p in pts]), np.array([p[1] for p in pts]))
    return _PROGRESS


def fresh_window(s):
    """(r0, r1, c0, c1) of the pixels actually scanned in this scan: SLS sub-window from the scan's vector program in
    the event log, rows limited by the log's progress lines. Falls back to the full frame.

    Args:
        s (dict): scan dict from spm_session_review.load_scan() with "nx", "ny", "t_start", "t_end" (epoch s).

    Returns:
        tuple: (r0, r1, c0, c1) ints -- row range [r0, r1) and column range [c0, c1) in image pixels
        (row 0 = top line).
    """
    ny, nx = int(s.get("ny") or 0), int(s.get("nx") or 0)
    r0, r1, c0, c1 = 0, ny, 0, nx
    t0, t1 = s.get("t_start"), s.get("t_end")
    try:
        logs = R.default_logs([s])
        ev = R.parse_logs(logs, t0 - 30, t1 + 30) if logs else []
        progs = [e for e in ev if e["ev"] == "program" and e["kind"] in ("scan_start", "scan_update")
                 and t0 - 5 <= e["t"] <= t1]
        info = R.scan_program_info(progs[0]["program"], s) if progs else None
        if info and info.get("sls"):
            w = info["sls"]
            r0, r1, c0, c1 = w["r0"], w["r1"], w["c0"], w["c1"]
        if info and info.get("line_period_s") and t1 and t0 and t1 > t0:
            r1 = min(r1, r0 + int((t1 - t0) / info["line_period_s"]) + 1)   # short scans: no progress lines
    except Exception:
        pass
    n = rows_scanned(t0, t1)
    if n is not None:
        r1 = min(r1, r0 + n)
    return r0, r1, c0, c1


def rows_scanned(t_start, t_end):
    """rows actually scanned between t_start and t_end, from the event log's progress lines (extrapolated to t_end
    with the observed line rate). None if the log has no progress lines for that window.

    Args:
        t_start (float | None): scan start, epoch s.
        t_end (float | None): scan end, epoch s.

    Returns:
        int | None: number of scanned rows, or None.
    """
    ts, rows = _load_progress()
    if not len(ts) or not t_start or not t_end:
        return None
    sel = (ts >= t_start - 5) & (ts <= t_end + 5)
    if sel.sum() == 0:
        return None
    t1, r1 = ts[sel], rows[sel]
    last_t, last_r = t1[-1], r1[-1]
    rate = (r1[-1] - r1[0]) / (t1[-1] - t1[0]) if len(t1) >= 2 and t1[-1] > t1[0] else 0.0
    return int(last_r + max(0.0, rate * (t_end - last_t)))


# ----------------------------------------------------------------------------------------------- scan observer
def _flat_mask(z, frac=0.3):
    """pixels with the lowest local gradient (flat terrace), as a boolean mask

    Args:
        z (np.ndarray, shape (ny, nx), float): line-flattened height in A; NaN = invalid.
        frac (float, optional): quantile of the gradient magnitude kept as flat. Defaults to 0.3.

    Returns:
        np.ndarray, shape (ny, nx), bool: flat pixels (all finite-gradient pixels if fewer than 100 exist).
    """
    gy, gx = np.gradient(z)
    g = np.hypot(gx, gy)                         # NaN next to invalid pixels -> excluded
    ok = np.isfinite(g)
    if ok.sum() < 100:
        return ok
    thr = np.quantile(g[ok], frac)
    return ok & (g <= thr)


def scan_tip_state(key, chans, rows_done=None):
    """Tip state from one scan. rows_done limits the analysis to freshly scanned rows (repeat-mode autosaves).

    Base dF is the median dFrequency on flat terrace pixels of the freshly scanned window.

    Args:
        key (str): scan key (folder path + stem + 3-digit number), as from spm_session_review.group_scan_files().
        chans (dict[str, str]): channel name (e.g. 'M-Xp-ZSmTopo', 'Xp-dFrequency') -> NetCDF file path.
        rows_done (int | None, optional): only use the first rows_done rows of the fresh window. Defaults to None.

    Returns:
        dict: "name", "t_start", "t_end" (epoch s), "bias_V" (V), "setpoint_nA" (nA), "nx", "ny", "range_A"
        ([x, y] A), "offset_A" ([x, y] A), "rows_done", "mode" ("STM" or "CH-AFM", detected from the
        per-line Z residual), "ampl_set_mV" (mV), "flags" (list[str]), "at_ref_gap" (bool, 0.1 V / 10 pA,
        not CH-AFM), "quality" (dict: noise_x_A, noise_interline_A, dt_peak, psf_core_diam_A, line_jumps,
        spike_frac, dF_median_Hz when present), "bad_tip_flags" (list[str]), "unstable" (bool),
        "double_tip" (bool). With a dF channel also "fresh_window" ([r0, r1, c0, c1]), "z_line_residual_A"
        (A), "base_dF_flat_Hz", "dF_flat_spread_Hz", "base_dF_last_Hz", "dF_trend_Hz" (Hz, last minus first
        50 rows), "dF_step_Hz" (Hz) and "dF_step_row" (int) for a persistent in-scan step, or "dF_error" (str).
    """
    s = R.load_scan(key, chans)
    b, i = _f(s.get("bias_V")), _f(s.get("setpoint_nA"))
    out = {"name": s.get("name"), "t_start": s.get("t_start"), "t_end": s.get("t_end"),
           "bias_V": b, "setpoint_nA": i, "nx": s.get("nx"), "ny": s.get("ny"),
           "range_A": [_f(s.get("rangex")), _f(s.get("rangey"))],
           "offset_A": [_f(s.get("offsetx")), _f(s.get("offsety"))],
           "rows_done": s.get("rows_done"), "mode": s.get("mode") or "STM",
           # oscillation amplitude setpoint (mV of the qPlus signal after the 10^8 x 20 amplifier chain;
           # 4 mV ~ 80 pm, calibration to be located). dF depends on it in a
           # complex way -- recorded for later analysis, NOT normalized (operator, 2026-12-07)
           "ampl_set_mV": _f(s.get("pac_ampl_set_mV")),
           "flags": [f for f in (s.get("flags") or []) if not f.startswith("SLS")]}
    out["at_ref_gap"] = bool(b is not None and i is not None and abs(abs(b) - REF_BIAS_V) <= 0.01
                             and abs(i - REF_SETPOINT_NA) <= 0.002 and out["mode"] != "CH-AFM")
    q = s.get("quality") or {}
    out["quality"] = {k: q.get(k) for k in ("noise_x_A", "noise_interline_A", "dt_peak", "psf_core_diam_A",
                                            "line_jumps", "spike_frac", "dF_median_Hz") if q.get(k) is not None}
    # base dF on flat terrace (dFrequency channel + topo gradient mask)
    fc = R.pick_channel(s["_chans"], "dFreq")
    if fc:
        try:
            f_, F, _, Fv = R.read_field(s["_chans"][fc])
            f_.close()
            topo = np.asarray(s["_topo"], float)
            # only pixels scanned in THIS scan: repeat-mode autosaves keep the previous scan in unscanned rows, and
            # SLS sub-window scans keep it outside the window (scan 355, Dec 4: -8.5 Hz outside vs -4 Hz inside)
            r0, r1, c0, c1 = fresh_window(s)
            if rows_done:
                r1 = min(r1, r0 + rows_done)
            out["fresh_window"] = [r0, r1, c0, c1]
            if r1 - r0 < 8 or c1 - c0 < 16:
                raise ValueError("fresh window too small")
            zt, Ft, vt = topo[r0:r1, c0:c1], F[r0:r1, c0:c1], Fv[r0:r1, c0:c1]
            nr = r1 - r0
            # constant-height detection from the data itself: the header bias can be from AFTER the scan
            # (Shift-F3 back to 100 mV before the save; scan 370, Dec 4)
            # residual Z per line after a linear fit: constant height 0.005-0.03 A, STM 0.5-0.6 A (Dec 4 scans)
            xs, res = np.arange(zt.shape[1]), []
            for row in zt[::max(1, nr // 60)]:
                ok_ = row != 0
                if ok_.sum() >= 20:
                    pf = np.polyfit(xs[ok_], row[ok_], 1)
                    res.append(float(np.std(row[ok_] - np.polyval(pf, xs[ok_]))))
            z_res = float(np.median(res)) if res else None
            out["z_line_residual_A"] = None if z_res is None else round(z_res, 4)
            if z_res is not None and z_res < 0.05:
                out["mode"] = "CH-AFM"
                out["at_ref_gap"] = False
            vt = vt & (zt != 0)                  # _topo has invalid/glitch pixels set to exactly 0: never "flat"
            zt = np.where(vt, zt, np.nan)
            zt = zt - np.nanmedian(zt, axis=1, keepdims=True)       # line-flatten for the gradient mask
            m = _flat_mask(zt) & vt
            if m.sum() > 200:
                out["base_dF_flat_Hz"] = round(float(np.median(Ft[m])), 3)
                out["dF_flat_spread_Hz"] = round(float(np.std(Ft[m])), 3)
                # the tip can change DURING a scan: report the latest state and the in-scan trend
                blk = 50
                lastm = m.copy(); lastm[:max(0, nr - blk)] = False
                firstm = m.copy(); firstm[min(nr, blk):] = False
                if lastm.sum() > 50:
                    out["base_dF_last_Hz"] = round(float(np.median(Ft[lastm])), 3)
                if firstm.sum() > 50 and lastm.sum() > 50:
                    out["dF_trend_Hz"] = round(out["base_dF_last_Hz"] - float(np.median(Ft[firstm])), 3)
                rowmed = np.array([np.median(Ft[r][m[r]]) if m[r].sum() > 10 else np.nan for r in range(nr)])
                ok = np.isfinite(rowmed)
                if ok.sum() > 2 * blk:            # largest persistent step in row medians (tip change in this scan)
                    rr = np.where(ok)[0]; v = rowmed[ok]
                    best = (0.0, None)
                    for j in range(20, len(v) - 20):
                        d = np.median(v[j:j + 20]) - np.median(v[j - 20:j])
                        if abs(d) > abs(best[0]):
                            best = (float(d), int(rr[j]))
                    if abs(best[0]) >= 0.5:
                        out["dF_step_Hz"], out["dF_step_row"] = round(best[0], 2), best[1] + r0
        except Exception as e:
            out["dF_error"] = str(e)[:120]
    bad = [f for f in out["flags"] if any(x in f for x in R.BAD_TIP)]
    out["bad_tip_flags"] = bad
    out["unstable"] = any(x in " ".join(bad) for x in ("streaky", "tip-change", "spike", "I_not_tracking"))
    out["double_tip"] = any(x in " ".join(bad) for x in ("double", "shadow", "asymmetric"))
    return out


# ---------------------------------------------------------------------------------------------- feature map
def _smooth(z, k=2):
    """box smoothing (separable), NaN-aware enough for flattened topo with NaN set to 0

    Args:
        z (np.ndarray, shape (ny, nx), float): image (NaN replaced by 0 by the caller).
        k (int, optional): half width of the box in pixels (window 2k+1); k <= 0 returns z unchanged. Defaults to 2.

    Returns:
        np.ndarray, shape (ny, nx), float: smoothed image.
    """
    if k <= 0:
        return z
    w = np.ones(2 * k + 1) / (2 * k + 1)
    # 'full' sliced to the input length: mode='same' returns len(w) when the kernel is longer than the row/column
    # (live scan, first 16 lines, k = 8 -> 17 rows: "operands could not be broadcast (16,200) (17,200)")
    conv = lambda r: np.convolve(r, w, mode="full")[k:k + len(r)]
    z = np.apply_along_axis(conv, 1, z)
    return np.apply_along_axis(conv, 0, z)


def _label(mask):
    """4-connected component labels (numpy + iterative flood fill; no scipy)

    Args:
        mask (np.ndarray, shape (ny, nx), bool): foreground mask.

    Returns:
        tuple: (lab, n) -- lab (np.ndarray, shape (ny, nx), int32): component label per pixel (0 = background,
        1..n); n (int): number of components.
    """
    lab = np.zeros(mask.shape, np.int32)
    n = 0
    ys, xs = np.nonzero(mask)
    for y0, x0 in zip(ys, xs):
        if lab[y0, x0]:
            continue
        n += 1
        stack = [(y0, x0)]
        lab[y0, x0] = n
        while stack:
            y, x = stack.pop()
            for yy, xx in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1)):
                if 0 <= yy < mask.shape[0] and 0 <= xx < mask.shape[1] and mask[yy, xx] and not lab[yy, xx]:
                    lab[yy, xx] = n
                    stack.append((yy, xx))
    return lab, n


def afm_target_refine(s, center, ext_A, height_thr_A=0.8, core_A=3.0):
    """AFM target from the latest STM zoom (operator 2026-12-17, P137: the candidate xy = centre of mass of a bent
    'merged' cluster fell on bare Au, and the SLS windows with it). Returns the point of densest molecular packing
    within reach of the candidate (side-by-side / merged ribbons), snapped to a molecule-core pixel (>= core_A
    inside the molecule mask, so the Shift-F4 Z ref is taken ON a molecule), or None if the image shows no molecule
    there. s = R.load_scan dict; center/ext in world A.

    Args:
        s (dict): scan dict from spm_session_review.load_scan() (or a live scan dict) with "_topo"
            (np.ndarray, shape (ny, nx), float, Z in A; 0 = invalid), "nx", "ny", "dx", "dy" (A/pixel),
            "rangex", "rangey", "offsetx", "offsety" (A), "alpha" (deg), "name".
        center (Sequence[float]): candidate [x, y] in world A.
        ext_A (float): candidate extent (length) in A; sets the search reach and density scale.
        height_thr_A (float, optional): molecule mask threshold above the line median in A. Defaults to 0.8.
        core_A (float, optional): minimum depth inside the molecule mask for the snapped point in A. Defaults to 3.0.

    Returns:
        dict | None: "xy" ([x, y] world A, refined target), "scan" (str, scan name), "orig_on_molecule"
        (bool, the original center lies on the mask), "density" (float 0..1, local molecular fill),
        "shift_A" (float, distance from center in A); None if there are too few valid pixels or no
        molecule core within reach.
    """
    from microscope_coordinates import ScanGeometry
    z = np.asarray(s["_topo"], float)
    z = np.where(z == 0, np.nan, z)
    if np.isfinite(z).sum() < 1000:
        return None
    z = z - np.nanmedian(z, axis=1, keepdims=True)
    nan = ~np.isfinite(z)
    z = np.where(nan, 0.0, z)
    dx, dy = float(s["dx"]), float(s["dy"])
    geo = ScanGeometry.from_settings({"RangeX": s.get("rangex"), "RangeY": s.get("rangey"), "PointsX": s["nx"],
                                      "PointsY": s["ny"], "OffsetX": float(s.get("offsetx") or 0),
                                      "OffsetY": float(s.get("offsety") or 0),
                                      "Rotation": float(s.get("alpha") or 0.0)})
    mask = (_smooth(z, max(1, int(round(1.0 / dx)))) > height_thr_A) & ~nan
    core = _smooth(mask.astype(float), max(1, int(round(core_A / dx)))) > 0.999
    loc = geo.world_to_local(center[0], center[1])
    pp = geo.local_to_pixel(loc.x_A, loc.y_A)
    yy, xx = np.mgrid[:z.shape[0], :z.shape[1]]
    d = np.hypot((xx - pp.px) * dx, (yy - pp.py) * dy)
    reach = d <= max(25.0, ext_A / 2.0) + 10.0
    if (reach & mask).sum() < 20 or not (reach & core).any():
        return None
    dens = _smooth(mask.astype(float), max(1, int(round(ext_A / 4.0 / dx))))
    cy, cx = np.unravel_index(np.argmax(np.where(reach, dens, -1.0)), dens.shape)
    ky, kx = np.nonzero(core & reach)
    j = int(np.argmin(np.hypot(kx - cx, ky - cy)))
    px, py = int(kx[j]), int(ky[j])
    lo = geo.pixel_to_local(px, py)
    w = geo.local_to_world(lo.x_A, lo.y_A)
    ip, jp = int(round(pp.py)), int(round(pp.px))
    on = bool(mask[ip, jp]) if 0 <= ip < mask.shape[0] and 0 <= jp < mask.shape[1] else False
    return {"xy": [round(float(w.x_A), 1), round(float(w.y_A), 1)], "scan": s.get("name"),
            "orig_on_molecule": on, "density": round(float(dens[cy, cx]), 2),
            "shift_A": round(math.hypot(float(w.x_A) - center[0], float(w.y_A) - center[1]), 1)}


HAZARD_HEIGHT_A = 3.5      # taller than molecules (~1.5-2.5 A) and Au steps (2.4 A): a trap for the tip
# flat-topped Au islands (anneal-induced islanding, operator 2026-12-22): one or more monatomic Au(111) layers.
# Tall by height, but a smooth terrace, not a tip trap -> kind "au_island": no hazard, no target, no keep-out
AU_STEP_A = 2.36           # Au(111) monatomic step height
AU_ISLAND_MIN_AREA_A2 = 2000.0
AU_ISLAND_LAYER_TOL_A = 0.7   # plateau height within +-tol of n * AU_STEP_A (n = 1..3)
AU_ISLAND_FLAT_FRAC = 0.7     # fraction of the object's pixels within +-0.8 A of the plateau
AU_ISLAND_MAX_LAYERS = 3


def au_island_plateau(hv):
    """Test whether an object's heights look like a flat monatomic-layer Au island.

    Args:
        hv (np.ndarray, shape (n,), float): smoothed heights (A, above the line-flattened background) of the
            object's pixels.

    Returns:
        tuple[bool, float]: (is_au_island, plateau height in A = median of the upper half of the heights)."""
    hv = np.asarray(hv, float)
    if hv.size < 20:
        return False, float("nan")
    plat = float(np.median(hv[hv >= np.percentile(hv, 50)]))
    layers = round(plat / AU_STEP_A)
    flat = float(np.mean(np.abs(hv - plat) <= 0.8))
    ok = 1 <= layers <= AU_ISLAND_MAX_LAYERS and abs(plat - layers * AU_STEP_A) <= AU_ISLAND_LAYER_TOL_A \
        and flat >= AU_ISLAND_FLAT_FRAC
    return bool(ok), plat


def feature_map(key, chans, dip_xy=None, height_thr_A=0.8, max_px=400, hazard_height_A=HAZARD_HEIGHT_A, scan=None,
                window=None):
    """Features in the freshly scanned part of a topography scan, in WORLD coordinates (A):
       chains (elongated molecular rows), islands (large compact), molecules (medium), dots (small: CO?/adatom/
       debris), mounds (small bumps at earlier dip sites), plus clean flat candidate sites far from everything.
    Herringbone (~0.2-0.5 A) stays below the height threshold. Downsampled to <= max_px for speed.

    Args:
        key (str): scan key (folder path + stem + 3-digit number), as from spm_session_review.group_scan_files().
        chans (dict[str, str]): channel name (e.g. 'M-Xp-ZSmTopo', 'Xp-dFrequency') -> NetCDF file path.
            Both may be None when scan is given.
        dip_xy (list | None, optional): earlier dip sites as [x, y] world A (for "dip_mound" and distances).
            Defaults to None.
        height_thr_A (float, optional): feature height threshold above the line median in A. Defaults to 0.8.
        max_px (int, optional): downsample so the larger window side is <= max_px pixels. Defaults to 400.
        hazard_height_A (float, optional): height in A from which an object is a tip hazard.
            Defaults to HAZARD_HEIGHT_A (3.5).
        scan (dict | None, optional): live scan dict (same keys as load_scan(): "_topo" (np.ndarray, shape
            (ny, nx), A), "nx", "ny", "dx", "dy", "rangex", "rangey", "offsetx", "offsety", "alpha", "name");
            None loads key/chans. Defaults to None.
        window (tuple | None, optional): (r0, r1, c0, c1) pixel window to analyse; None uses fresh_window().
            Defaults to None.

    Returns:
        dict: on success "name" (str), "coords_note" (str), "frame" ({"offset_A", "range_A", "alpha_deg",
        "px" [nx, ny]}), "fresh_window" ([r0, r1, c0, c1]), "pixel_A" (float, analysed pixel size A),
        "counts" (dict kind -> int), "features" (list, largest 25 plus all hazards), "hazards" (list),
        "clean_sites" (best 8) and "clean_sites_all" (list), "steps" ({"present" (bool), "n_points" (int),
        "points_world_A" (list of [x, y])}). Each feature: "kind" ("hazard", "dip_mound", "dot", "chain",
        "island", "molecule_cluster", "au_island" = flat Au layer island, no hazard), "at_edge" (bool), "height_spread" (float), "near_step_A" (float | None),
        "xy" (world A), "local_xy" (local A), "pixel" ([col, row]), "area_A2", "length_A", "width_A",
        "height_A", "bbox_px" ([r_min, r_max, c_min, c_max]); hazards on objects add "on_object": True.
        Each clean site: "xy", "local_xy", "pixel", "dist_feature_A", "dist_dip_A", "roughness_A",
        "dist_step_A". On too few valid pixels: {"name", "error"}.
    """
    # scan/window: a live scan already in memory (agent scan watch: image fetched line by line from the running scan;
    # dict with _topo [A], nx, ny, dx, dy, rangex, rangey, offsetx, offsety, alpha, name) and its scanned window
    import spm_session_review as _R
    s = scan if scan is not None else _R.load_scan(key, chans)
    r0, r1, c0, c1 = window if window is not None else fresh_window(s)
    z = np.asarray(s["_topo"], float)[r0:r1, c0:c1]
    z = np.where(z == 0, np.nan, z)
    if np.isfinite(z).sum() < 1000:
        return {"name": s.get("name"), "error": "too few valid pixels"}
    z = z - np.nanmedian(z, axis=1, keepdims=True)                 # line flatten
    step = max(1, int(math.ceil(max(z.shape) / max_px)))
    z = z[::step, ::step]
    dx, dy = float(s["dx"]) * step, float(s["dy"]) * step
    nan = ~np.isfinite(z)
    z = np.where(nan, 0.0, z)
    zs = _smooth(z, 1)
    mask = (zs > height_thr_A) & ~nan
    lab, n = _label(mask)
    nx, ny, ox, oy = s["nx"], s["ny"], float(s.get("offsetx") or 0), float(s.get("offsety") or 0)
    # the copilot's authoritative transforms (microscope_coordinates.ScanGeometry): local ScanX/ScanY relative
    # to the frame centre (X right, Y up, line 0 = top), world = OffsetX/Y + rotated local
    from microscope_coordinates import ScanGeometry
    geo = ScanGeometry.from_settings({"RangeX": s.get("rangex"), "RangeY": s.get("rangey"), "PointsX": nx,
                                      "PointsY": ny, "OffsetX": ox, "OffsetY": oy,
                                      "Rotation": float(s.get("alpha") or 0.0)})

    def coords(rr, cc):         # rr, cc in the downsampled window -> pixel, local, world
        """Convert a downsampled-window position to pixel, local and world coordinates.

        Args:
            rr (float): row in the downsampled window.
            cc (float): column in the downsampled window.

        Returns:
            tuple: (pixel, local, world) -- pixel ((int, int), full-image column, row); local ((float, float),
            ScanX/ScanY in A); world ((float, float), world x, y in A).
        """
        col, row = c0 + cc * step, r0 + rr * step
        loc = geo.pixel_to_local(col, row)
        w = geo.local_to_world(loc.x_A, loc.y_A)
        return (int(round(col)), int(round(row))), (round(float(loc.x_A), 1), round(float(loc.y_A), 1)), \
               (round(float(w.x_A), 1), round(float(w.y_A), 1))

    def world(rr, cc):
        """Convert a downsampled-window position to world coordinates.

        Args:
            rr (float): row in the downsampled window.
            cc (float): column in the downsampled window.

        Returns:
            tuple[float, float]: world (x, y) in A.
        """
        return coords(rr, cc)[2]

    # --- step edges: plane-flattened (row-median flattening hides terrace jumps), features masked out,
    # local height jump over +-4 A > 1.2 A (Au(111) monatomic step 2.4 A; herringbone ~0.2-0.5 A)
    zraw = np.asarray(s["_topo"], float)[r0:r1, c0:c1][::step, ::step]
    okp = np.isfinite(zraw) & (zraw != 0)
    step_pts = np.zeros((0, 2))
    if okp.sum() > 1000:
        yy_, xx_ = np.mgrid[:zraw.shape[0], :zraw.shape[1]]
        cf = np.linalg.lstsq(np.c_[xx_[okp], yy_[okp], np.ones(okp.sum())], zraw[okp], rcond=None)[0]
        zp = np.where(okp, zraw - (cf[0] * xx_ + cf[1] * yy_ + cf[2]), np.nan)
        featd = _smooth(mask.astype(float), max(2, int(8.0 / dx))) > 0      # features dilated by ~8 A
        zq = _smooth(np.where(np.isfinite(zp), zp, np.nanmedian(zp)), 1)
        k = max(1, int(round(4.0 / dx)))
        jx = np.zeros_like(zq); jy = np.zeros_like(zq)
        jx[:, k:-k] = np.abs(zq[:, 2 * k:] - zq[:, :-2 * k])
        jy[k:-k, :] = np.abs(zq[2 * k:, :] - zq[:-2 * k, :])
        stepm = (np.maximum(jx, jy) > 1.2) & ~featd & okp
        if stepm.sum() > max(20, int(30.0 / dx)):                      # at least ~30 A of edge
            ry_, rx_ = np.nonzero(stepm)
            sel = slice(None, None, max(1, len(ry_) // 400))
            step_pts = np.array([coords(a_, b_)[2] for a_, b_ in zip(ry_[sel], rx_[sel])], float)

    def near_step(xy):
        """Return the distance to the nearest detected step-edge point.

        Args:
            xy (Sequence[float]): world (x, y) in A.

        Returns:
            float | None: distance in A, or None if no step edge was found.
        """
        if not len(step_pts):
            return None
        return round(float(np.min(np.hypot(step_pts[:, 0] - xy[0], step_pts[:, 1] - xy[1]))), 1)

    feats = []
    px_area = dx * dy
    for i in range(1, n + 1):
        yy, xx = np.nonzero(lab == i)
        area = len(yy) * px_area
        if area < 20.0:                                           # < 20 A^2: noise
            continue
        h = float(zs[yy, xx].max())
        cy, cx = yy.mean(), xx.mean()
        cov = np.cov(np.vstack([xx * dx, yy * dy])) if len(yy) > 2 else np.eye(2)
        ev = np.sort(np.linalg.eigvalsh(cov))[::-1]
        length = 4.0 * math.sqrt(max(ev[0], 1e-6))
        width = 4.0 * math.sqrt(max(ev[1], 1e-6))
        elong = length / max(width, 1e-6)
        wx, wy = world(cy, cx)
        near_dip = None
        if dip_xy:
            near_dip = min(math.hypot(wx - d[0], wy - d[1]) for d in dip_xy)
        tall = zs[yy, xx] >= hazard_height_A
        extra_hazard = None
        if h >= hazard_height_A and tall.sum() < 0.3 * len(yy) and area >= 150:
            # a small tall blob touching a larger object (ribbon, bundle): the object keeps its kind, the blob is
            # recorded as its own hazard at the TALL part -- not at the object's centre (2026-12-08, P9 / O3)
            ty, tx = yy[tall], xx[tall]
            extra_hazard = (ty, tx)
            h_obj = float(np.percentile(zs[yy, xx], 90))
        else:
            h_obj = h
        au_isl = False
        if h_obj >= hazard_height_A and extra_hazard is None and area >= AU_ISLAND_MIN_AREA_A2:
            au_isl, _plat = au_island_plateau(zs[yy, xx])
        if au_isl:
            kind = "au_island"                # flat Au terrace island (n x 2.36 A): not a tip trap, not a target
        elif h_obj >= hazard_height_A:
            kind = "hazard"                   # tall bump / cluster / debris: navigate around, never a target
        elif near_dip is not None and near_dip < 40 and area < 1500:
            kind = "dip_mound"
        elif area < 150:
            kind = "dot"                      # CO? / adatom / small debris -- needs a closer look
        elif elong > 2.5 and width < 50:
            kind = "chain"
        elif area > 5000:
            kind = "island"
        else:
            kind = "molecule_cluster"
        pxy, lxy, _w = coords(cy, cx)
        # touches the border of the freshly scanned window (SLS / partial frame): only partly imaged
        at_edge = bool(yy.min() <= 1 or xx.min() <= 1 or yy.max() >= z.shape[0] - 2 or xx.max() >= z.shape[1] - 2)
        hv = zs[yy, xx]
        uniform = float(np.std(hv[hv > 0.5 * h]) / max(h, 1e-6))  # height spread along the feature (0 = even)
        feats.append({"kind": kind, "at_edge": at_edge, "height_spread": round(uniform, 3),
                      "near_step_A": near_step((wx, wy)), "xy": [round(float(wx), 1), round(float(wy), 1)],
                      "local_xy": list(lxy), "pixel": list(pxy), "area_A2": round(float(area)),
                      "length_A": round(length, 1), "width_A": round(width, 1), "height_A": round(h, 2),
                      "bbox_px": [int(r0 + yy.min() * step), int(r0 + yy.max() * step),
                                  int(c0 + xx.min() * step), int(c0 + xx.max() * step)]})
        if extra_hazard is not None:
            ty, tx = extra_hazard
            tcy, tcx = ty.mean(), tx.mean()
            twx, twy = world(tcy, tcx)
            tp, tl, _ = coords(tcy, tcx)
            ext = float(max(np.ptp(tx) * dx, np.ptp(ty) * dy, 2 * dx))
            feats.append({"kind": "hazard", "at_edge": at_edge, "height_spread": 0.0, "on_object": True,
                          "near_step_A": near_step((twx, twy)), "xy": [round(float(twx), 1), round(float(twy), 1)],
                          "local_xy": list(tl), "pixel": list(tp), "area_A2": round(float(len(ty) * px_area)),
                          "length_A": round(ext, 1), "width_A": round(ext, 1), "height_A": round(h, 2),
                          "bbox_px": [int(r0 + ty.min() * step), int(r0 + ty.max() * step),
                                      int(c0 + tx.min() * step), int(c0 + tx.max() * step)]})
    feats.sort(key=lambda f: -f["area_A2"])
    # clean flat candidate sites: grid points far from features (and dips), low local roughness
    cands = []
    fxy = [f["xy"] for f in feats]
    g = max(4, int(40.0 / dx))                                     # ~40 A grid
    rough = _smooth(np.abs(z - zs), 3)
    for rr in range(g, z.shape[0] - g, g):
        for cc in range(g, z.shape[1] - g, g):
            if nan[rr, cc] or mask[max(0, rr - g):rr + g, max(0, cc - g):cc + g].any():
                continue
            wx, wy = world(rr, cc)
            dfeat = min([math.hypot(wx - p[0], wy - p[1]) for p in fxy] or [1e9])
            dhaz = min([math.hypot(wx - f["xy"][0], wy - f["xy"][1]) - f["length_A"] / 2
                        for f in feats if f["kind"] == "hazard"] or [1e9])
            if dhaz < 150:                                         # never tune/approach close to a hazard
                continue
            ns = near_step((wx, wy))
            if ns is not None and ns < 50:                         # clean terrace only, not at a step edge
                continue
            ddip = min([math.hypot(wx - d[0], wy - d[1]) for d in (dip_xy or [])] or [1e9])
            pxy, lxy, _w = coords(rr, cc)
            cands.append({"xy": [round(float(wx), 1), round(float(wy), 1)], "local_xy": list(lxy),
                          "pixel": list(pxy), "dist_feature_A": round(min(dfeat, 1e6), 1),
                          "dist_dip_A": round(min(ddip, 1e6), 1), "roughness_A": round(float(rough[rr, cc]), 3),
                          "dist_step_A": None if ns is None else round(float(ns), 1)})
    cands.sort(key=lambda c: (-min(c["dist_feature_A"], 400), c["roughness_A"]))
    counts = {}
    for f in feats:
        counts[f["kind"]] = counts.get(f["kind"], 0) + 1
    return {"name": s.get("name"), "coords_note": "xy = absolute world A (OffsetX/Y + rotated local); "
            "local_xy = ScanX/ScanY in A relative to the frame centre (X right, Y up); pixel = (column, line from top)",
            "frame": {"offset_A": [ox, oy], "range_A": [s.get("rangex"), s.get("rangey")],
                      "alpha_deg": float(s.get("alpha") or 0), "px": [nx, ny]},
            "fresh_window": [r0, r1, c0, c1], "pixel_A": round(dx, 2), "counts": counts,
            "features": feats[:25] + [f for f in feats[25:] if f["kind"] == "hazard"],
            "hazards": [f for f in feats if f["kind"] == "hazard"], "clean_sites": cands[:8],
            "clean_sites_all": cands,
            "steps": {"present": bool(len(step_pts)), "n_points": int(len(step_pts)),
                      "points_world_A": [[round(float(a_), 1), round(float(b_), 1)] for a_, b_ in step_pts[::8]]}}


def scan_frame(key, chans):
    """frame of a scan from the NetCDF header only (cheap): offset, range, alpha, time

    Args:
        key (str): scan key (folder path + stem + number); its basename becomes "name".
        chans (dict[str, str]): channel name -> NetCDF file path; the Topo channel (else the first) is read.

    Returns:
        dict: "name" (str), "offset_A" ([x, y] A), "range_A" ([x, y] A), "alpha_deg" (deg), "t_start",
        "t_end" (epoch s), "points" (int | None, nx), "pixel_A" (float | None, A).
    """
    import netCDF4
    import spm_session_review as _R
    p = chans.get(_R.pick_channel(chans, "Topo") or sorted(chans)[0])
    with netCDF4.Dataset(p) as f:
        g = lambda k: _R.nc_num(f, k)
        nx = len(f.dimensions["dimx"]) if "dimx" in f.dimensions else None
        rx = g("rangex")
        return {"name": os.path.basename(key), "offset_A": [g("offsetx"), g("offsety")],
                "range_A": [rx, g("rangey")], "alpha_deg": g("alpha") if "alpha" in f.variables else 0.0,
                "t_start": g("t_start"), "t_end": g("t_end"), "points": nx,
                "pixel_A": round(float(rx) / nx, 3) if nx and rx else None}


# ---------------------------------------------------------------------------------------------- spacing / map
def dip_sites(gvps, before_t=None):
    """world positions of earlier dips (and their depth), optionally only those before a time

    Args:
        gvps (Iterable[dict]): gvp_result() dicts.
        before_t (float | None, optional): only dips with t < before_t (epoch s). Defaults to None.

    Returns:
        list[dict]: "name" (str), "xy" ([x, y] world A), "depth_A" (float, A), "t" (float, epoch s).
    """
    out = []
    for g in gvps:
        if g.get("kind") != "z_dip" or not g.get("world_xy_A"):
            continue
        if before_t is not None and (g.get("t") or 0) >= before_t:
            continue
        out.append({"name": g["name"], "xy": g["world_xy_A"], "depth_A": g.get("depth_A"), "t": g.get("t")})
    return out


def min_distance_A(xy, sites):
    """Return the distance from a point to the nearest site.

    Args:
        xy (Sequence[float] | None): [x, y] world A.
        sites (list[dict] | None): sites with "xy" ([x, y] world A), e.g. from dip_sites().

    Returns:
        float | None: minimum distance in A (rounded to 0.1), or None if xy or sites is empty.
    """
    if not xy or not sites:
        return None
    return round(min(math.hypot(xy[0] - s["xy"][0], xy[1] - s["xy"][1]) for s in sites), 1)


# ------------------------------------------------------------------------------------------------ live monitor
SHM_MONITORS = "/dev/shm/gxsm4rpspmc_monitors"   # read-only block written by the RPSPMC plugin (never opened for write)


def live_state(n=10, dt_s=0.25):
    """median of n passive reads of the RPSPMC monitor block (about 2.5 s): bias, current, dF, amplitude, Z.
    This is NOT the PySHM command channel -- it is a plain file read of shared memory, no request to gxsm4.
    at_ref_gap: bias 100 mV and current near 10 pA (feedback on). The tip LOCATION is unknown here (it may be over a
    molecule or a mound) -- treat live dF as provisional, the scan-based value on flat terrace stays the reference.

    Args:
        n (int, optional): number of reads (>= 1). Defaults to 10.
        dt_s (float, optional): pause between reads in s. Defaults to 0.25.

    Returns:
        dict: "available" (bool); on success "t" (epoch s), "bias_V" (V), "current_pA" (pA, monitor reads
        low), "dF_Hz", "dF_std_Hz" (Hz), "amplitude_mon", "z_mon_V" (V), "zservo_mode" (int), "setpoint_raw"
        (float, raw monitor value), "at_ref_gap" (bool), "gap_vs_ref" ("ref", "closer", "farther", "mixed"),
        "dF_frozen" (bool). On a read error "error" (str).
    """
    import struct
    vals = []
    for _ in range(max(1, n)):
        try:
            with open(SHM_MONITORS, "rb") as f:
                d = struct.unpack("<101d", f.read(808))
        except Exception as e:
            return {"available": False, "error": str(e)[:80]}
        vals.append((d[10], d[19] * 1000.0, d[43], d[44], d[7], d[50], d[100], d[51]))
        time.sleep(dt_s)
    a = np.array(vals)
    med = np.median(a, axis=0)
    bias, i_pA, dF, ampl, z_V, zmode, t_fpga, set_raw = (float(x) for x in med)
    out = {"available": True, "t": time.time(), "bias_V": round(bias, 4), "current_pA": round(i_pA, 2),
           "dF_Hz": round(dF, 3), "dF_std_Hz": round(float(np.std(a[:, 2])), 3),
           "amplitude_mon": round(ampl, 3), "z_mon_V": round(z_V, 5), "zservo_mode": int(round(zmode))}
    # the monitored current reads well below the setpoint (2-5 pA at a 10 pA setpoint, 2026-12-07), so the gap is
    # judged from the SETPOINT: raw monitor value 0.003331 after sf3.py set 10 pA (Dec 4 and Dec 7)
    out["setpoint_raw"] = set_raw
    out["at_ref_gap"] = bool(abs(abs(bias) - REF_BIAS_V) <= 0.005 and abs(set_raw - REF_SETPOINT_RAW) <= 0.1 * REF_SETPOINT_RAW)
    # gap relative to the reference: lower |bias| or higher setpoint = closer -> dF more negative than at the
    # reference gap (operator, 2026-12-07). A dF measured CLOSER is a lower bound: reference dF is at least as good.
    closer = abs(bias) <= REF_BIAS_V + 0.005 and set_raw >= 0.9 * REF_SETPOINT_RAW
    farther = abs(bias) >= REF_BIAS_V - 0.005 and set_raw <= 1.1 * REF_SETPOINT_RAW
    out["gap_vs_ref"] = "ref" if out["at_ref_gap"] else ("closer" if closer else ("farther" if farther else "mixed"))
    # frozen dF over the sampling window while the FPGA clock advances: possible PLL problem
    out["dF_frozen"] = bool(np.ptp(a[:, 2]) == 0.0 and np.ptp(a[:, 6]) > 0)
    return out


# ------------------------------------------------------------------------------------------------ thermal
def thermal(t, lookback_s=3600):
    """head temperature at time t and max over the lookback window; None if InfluxDB/token unavailable

    Args:
        t (float): time in epoch s.
        lookback_s (float, optional): window before t for the maximum in s. Defaults to 3600.

    Returns:
        dict | None: "T_head_K" (K, sample nearest t), "T_max_1h_K" (K, max over the window), "above_base_K"
        (K, relative to BASE_T_K); None without data.
    """
    try:
        ser = R.head_temperature_series(t - lookback_s, t + 60)
    except Exception:
        ser = None
    if ser is None or len(ser[0]) == 0:
        return None
    ts, Ts = np.asarray(ser[0]), np.asarray(ser[1])
    j = int(np.argmin(np.abs(ts - t)))
    return {"T_head_K": round(float(Ts[j]), 3), "T_max_1h_K": round(float(Ts.max()), 3),
            "above_base_K": round(float(Ts[j] - BASE_T_K), 3)}


# --------------------------------------------------------------------------------------------- session index
SHARP_RULES = {"block_A": 100.0, "min_block_rows": 30, "min_features": 6, "blur_ratio": 1.3, "blur_abs_A": 2.5,
               "sharpen_ratio": 0.8, "sharpen_abs_A": 1.5, "shadow_asym": 3.0}


def scan_sharpness_blocks(key, chans, rows_done=None):
    """tip sharpness along the scan: the feature-PSF core diameter and tail asymmetry (shadow) per block of ~100 A of
    fresh rows (TopDown order). A slowly degrading tip (obstacles) shows as a growing core / a shadow appearing;
    a CO pickup as sudden, persistent sharpening (often with a Z/dF step). Returns {blocks:[...], blur, sharpen}.
    blur/sharpen = None or {row, from_A, to_A, why}: judged on the last TWO valid blocks vs the best of the first ones
    (persistent, not one noisy block). Read-only on the autosaved file.

    Args:
        key (str): scan key (folder path + stem + 3-digit number), as from spm_session_review.group_scan_files().
        chans (dict[str, str]): channel name (e.g. 'M-Xp-ZSmTopo', 'Xp-dFrequency') -> NetCDF file path.
        rows_done (int | None, optional): only use the first rows_done rows of the fresh window. Defaults to None.

    Returns:
        dict: "name" (str), "block_rows" (int), "blocks" (list of {"rows" [a, b], "n" (int, features),
        "core_A" (float | None, PSF core diameter A), "asym" (float | None, tail asymmetry)}), "blur" and
        "sharpen" (None or {"row" (int), "from_A", "to_A" (float, A), "why" (str)}).
    """
    import numpy as np
    s = R.load_scan(key, chans)
    z = np.asarray(s["_topo"], float)
    nx = int(s.get("nx") or z.shape[1])
    dx = float(s.get("rangex") or 0) / nx if nx else 0
    r0, r1, c0, c1 = fresh_window(s)
    if rows_done:
        r1 = min(r1, r0 + rows_done)
    P = SHARP_RULES
    ny = int(s.get("ny") or z.shape[0])
    nb = max(P["min_block_rows"], ny // 4)                 # window = a quarter frame, stepped by half a window
    out = {"name": s.get("name"), "blocks": [], "blur": None, "sharpen": None, "block_rows": nb}
    if not dx > 0:
        return out
    for a in range(r0, r1 - nb + 1, max(1, nb // 2)):
        blk = z[a:a + nb, c0:c1]
        if blk.size == 0 or (blk != 0).mean() < 0.95:
            break
        try:
            q, _ = R.psf_quality(blk, dx)
        except Exception:
            q = {}
        out["blocks"].append({"rows": [a, a + nb], "n": q.get("psf_n", 0),
                              "core_A": round(q["psf_core_diam_A"], 2) if q.get("psf_core_diam_A") else None,
                              "asym": round(q["psf_tail_asym"], 2) if q.get("psf_tail_asym") is not None else None})
    V = [b for b in out["blocks"] if b["core_A"] and b["n"] >= P["min_features"]]
    if len(V) < 3:
        return out
    base = min(b["core_A"] for b in V[:2])
    base_asym = min((b["asym"] for b in V[:2] if b["asym"] is not None), default=0.0)
    l1, l2 = V[-2], V[-1]
    if all(b["core_A"] >= max(base * P["blur_ratio"], base + P["blur_abs_A"]) for b in (l1, l2)):
        out["blur"] = {"row": l1["rows"][0], "from_A": base, "to_A": l2["core_A"],
                       "why": f"feature core {base:.1f} -> {l1['core_A']:.1f}/{l2['core_A']:.1f} A (blurring)"}
    elif base_asym < 2.0 and all((b["asym"] or 0) > P["shadow_asym"] for b in (l1, l2)):
        out["blur"] = {"row": l1["rows"][0], "from_A": base, "to_A": l2["core_A"],
                       "why": f"shadow appeared (tail asymmetry {l1['asym']:.1f}/{l2['asym']:.1f}, was {base_asym:.1f})"}
    first = V[0]["core_A"]
    if all(b["core_A"] <= min(first * P["sharpen_ratio"], first - P["sharpen_abs_A"]) for b in (l1, l2)):
        out["sharpen"] = {"row": l1["rows"][0], "from_A": first, "to_A": l2["core_A"],
                          "why": f"feature core {first:.1f} -> {l1['core_A']:.1f}/{l2['core_A']:.1f} A (sudden sharpening)"}
    return out


def session_index(folder, since_t=None, until_t=None):
    """scans and GVP files of a session folder in time order. Cheap: GVP files are parsed fully (small), scans are
    listed with their file mtime only; call scan_tip_state() for the ones you need.

    Args:
        folder (str): session data folder.
        since_t (float | None, optional): skip files with mtime before this (epoch s). Defaults to None.
        until_t (float | None, optional): skip GVP files with mtime > until_t + 1 h and scans with
            mtime > until_t + 6 h (epoch s). Defaults to None.

    Returns:
        tuple: (scans, gvps) -- scans (list[dict]): "key" (str), "chans" (dict channel -> path), "mtime"
        (epoch s), "name" (str), sorted by mtime; gvps (list[dict]): gvp_result() dicts (or {"name", "file",
        "kind": "unreadable", "error"}) with "t" set, sorted by time.
    """
    gv = []
    for p in sorted(glob.glob(os.path.join(folder, "*-VP.vpdata"))):
        mt = os.path.getmtime(p)
        if (since_t and mt < since_t) or (until_t and mt > until_t + 3600):
            continue
        try:
            g = gvp_result(p)
        except Exception as e:
            g = {"name": os.path.basename(p), "file": os.path.basename(p), "kind": "unreadable", "error": str(e)[:80]}
        g["t"] = g.get("t") or mt
        gv.append(g)
    sc = []
    for key, chans in sorted(R.group_scan_files(folder).items()):
        topo = chans.get(R.pick_channel(chans, "Topo") or sorted(chans)[0])
        mt = os.path.getmtime(topo)
        if (since_t and mt < since_t) or (until_t and mt > until_t + 6 * 3600):
            continue
        sc.append({"key": key, "chans": chans, "mtime": mt, "name": os.path.basename(key)})
    gv.sort(key=lambda g: g.get("t") or 0)
    sc.sort(key=lambda s: s["mtime"])
    return sc, gv


if __name__ == "__main__":
    import json, sys
    for p in sys.argv[1:]:
        print(json.dumps(gvp_result(p), indent=1, default=str))


# ------------------------------------------------------------------------------------------------ map picture
def plot_map(key, chans, fmap, proposal=None, out_png=None, dip_sites_world=None, candidates=None):
    """picture of the sample map: flattened topo of the fresh window in LOCAL ScanX/ScanY (A, frame centre = 0,
    as in the copilot scan view), features colour-coded, hazards red, clean sites green, dip sites x,
    proposed target / patch in yellow. Returns a matplotlib figure (and saves it if out_png).

    Args:
        key (str): scan key (folder path + stem + 3-digit number), as from spm_session_review.group_scan_files().
        chans (dict[str, str]): channel name (e.g. 'M-Xp-ZSmTopo', 'Xp-dFrequency') -> NetCDF file path.
        fmap (dict): feature_map() result ("frame", "fresh_window", "features", "clean_sites", "steps").
        proposal (dict | None, optional): agent proposal with "action" and "parameters" ("center_xy_A" or
            "target_xy_A" in world A, optional "range_A"). Defaults to None.
        out_png (str | Path | None, optional): save to this PNG file. Defaults to None.
        dip_sites_world (list | None, optional): earlier dip sites as [x, y] world A. Defaults to None.
        candidates (list[dict] | None, optional): numbered objects with "xy" (world A), "rank" (int),
            "length_A" and optional "score". Defaults to None.

    Returns:
        matplotlib.figure.Figure: the map figure.
    """
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Rectangle
    from microscope_coordinates import ScanGeometry
    import spm_session_review as _R
    s = _R.load_scan(key, chans)
    r0, r1, c0, c1 = fmap.get("fresh_window") or fresh_window(s)
    z = np.asarray(s["_topo"], float)[r0:r1, c0:c1]
    z = np.where(z == 0, np.nan, z)
    z = z - np.nanmedian(z, axis=1, keepdims=True)
    fr = fmap["frame"]
    geo = ScanGeometry.from_settings({"RangeX": fr["range_A"][0], "RangeY": fr["range_A"][1], "PointsX": fr["px"][0],
                                      "PointsY": fr["px"][1], "OffsetX": fr["offset_A"][0],
                                      "OffsetY": fr["offset_A"][1], "Rotation": fr["alpha_deg"]})
    tl, br = geo.pixel_to_local(c0, r0), geo.pixel_to_local(c1, r1)
    fig, ax = plt.subplots(figsize=(6.4, 6.0), constrained_layout=True)
    lo, hi = np.nanpercentile(z, [1, 99.5])
    ax.imshow(z, cmap="gray", vmin=lo, vmax=hi, extent=(tl.x_A, br.x_A, br.y_A, tl.y_A), origin="upper")
    col = {"chain": "#00e5ff", "molecule_cluster": "#7cfc00", "island": "#ff9f1c", "au_island": "#9aa0a6", "dot": "#ff4fd8",
           "dip_mound": "#bbbbbb", "hazard": "#ff2020"}
    seen = set()
    for f in fmap.get("features") or []:
        lx, ly = f["local_xy"]
        lab = f["kind"] if f["kind"] not in seen else None
        seen.add(f["kind"])
        r = max(f["length_A"], 15) / 2
        ax.add_patch(plt.Circle((lx, ly), r, fill=False, ec=col.get(f["kind"], "w"),
                                lw=2.5 if f["kind"] == "hazard" else 1.3, label=lab))
        if f["kind"] == "hazard":
            ax.text(lx, ly, f"!{f['height_A']:.1f}A", color="#ff2020", fontsize=8, ha="center", va="center",
                    weight="bold")
    for c in candidates or []:                    # numbered objects: pick one by number
        l = geo.world_to_local(*c["xy"])
        top = c["rank"] <= 3 and c.get("score", 0) > 0
        ax.text(l.x_A + max(c["length_A"], 15) / 2, l.y_A, f"{c['rank']}", color="#ffdc00" if top else "white",
                fontsize=13 if top else 10, weight="bold", va="center",
                bbox={"facecolor": "black", "alpha": 0.55, "pad": 1, "edgecolor": "none"})
    if (fmap.get("steps") or {}).get("present"):
        pts = [geo.world_to_local(*p_) for p_ in fmap["steps"]["points_world_A"]]
        ax.plot([p_.x_A for p_ in pts], [p_.y_A for p_ in pts], ".", color="#ff8c00", ms=2, label="step edge")
    for i, c in enumerate(fmap.get("clean_sites") or []):
        ax.plot(*c["local_xy"], "s", ms=5, mfc="none", mec="#2ecc40", label="clean site" if i == 0 else None)
    for i, d in enumerate(dip_sites_world or []):
        l = geo.world_to_local(*d)
        ax.plot(l.x_A, l.y_A, "x", color="#ffdc00", ms=7, mew=2, label="earlier dip" if i == 0 else None)
    if proposal:
        par = proposal.get("parameters") or {}
        c = par.get("center_xy_A") or par.get("target_xy_A")
        if c:
            l = geo.world_to_local(*c)
            if par.get("range_A"):
                w = float(par["range_A"])
                ax.add_patch(Rectangle((l.x_A - w / 2, l.y_A - w / 2), w, w, fill=False, ec="#ffdc00", lw=2,
                                       ls="--", label="proposed patch"))
            ax.plot(l.x_A, l.y_A, "*", color="#ffdc00", ms=16, mec="k", label="proposed target")
    rx, ry = fr["range_A"]                         # always show the whole frame (targets may lie outside the window)
    ax.set_xlim(-rx / 2, rx / 2)
    ax.set_ylim(-ry / 2, ry / 2)
    ax.add_patch(Rectangle((-rx / 2, -ry / 2), rx, ry, fill=False, ec="#888888", lw=1, ls=":"))
    ax.set_facecolor("#202020")
    ax.set_xlabel("ScanX local (A), frame centre = 0")
    ax.set_ylabel("ScanY local (A), up")
    ttl = (f"{fmap.get('name')}  frame centre (world) ({fr['offset_A'][0]:.0f}, {fr['offset_A'][1]:.0f}) A, "
           f"{rx:.0f} A")
    if proposal:
        ttl += f"\nproposal: {proposal.get('action')}"
    ax.set_title(ttl, fontsize=9)
    ax.legend(loc="upper right", fontsize=7, framealpha=0.7)
    if out_png:
        fig.savefig(out_png, dpi=90)
    return fig


# ------------------------------------------------------------------------------------------- ribbon pairs (goals)
def _axis(xs, ys):
    """centre, unit axis (along), unit normal of a point cloud (A)

    Args:
        xs (np.ndarray, shape (n,), float): x coordinates in A.
        ys (np.ndarray, shape (n,), float): y coordinates in A.

    Returns:
        tuple: (c, a, nrm) -- each np.ndarray, shape (2,), float: centre (A), unit major axis, unit normal.
    """
    c = np.array([xs.mean(), ys.mean()])
    cov = np.cov(np.vstack([xs - c[0], ys - c[1]]))
    w, v = np.linalg.eigh(cov)
    a = v[:, np.argmax(w)]
    return c, a, np.array([-a[1], a[0]])


def _peaks_1d(p, min_sep):
    """indices of local maxima of a 1D profile, separated by >= min_sep samples, strongest first

    Args:
        p (np.ndarray, shape (n,), float): profile (NaN allowed, never a peak).
        min_sep (int): minimum separation between kept peaks in samples.

    Returns:
        list[int]: peak indices, strongest first.
    """
    idx = [i for i in range(1, len(p) - 1) if p[i] >= p[i - 1] and p[i] >= p[i + 1] and np.isfinite(p[i])]
    idx.sort(key=lambda i: -p[i])
    keep = []
    for i in idx:
        if all(abs(i - k) >= min_sep for k in keep):
            keep.append(i)
    return keep


def ribbon_pairs(key, chans, scan=None, window=None, height_thr_A=0.8, max_pair_gap_A=45.0, max_angle_deg=12.0):
    """Pairs of neighbouring, parallel ribbons in a topography scan -- the observable for ribbon-pair goals.
    For every pair: centre-line spacing across the pair (A), overlap length along the pair, height of the seam
    relative to the ribbons, and the strongest periodicity of the height along the seam.
    Two kinds: 'separate' = two ribbons with a gap above the height threshold, 'merged' = one blob whose
    cross-section shows two ridges (closely joined pair). Coordinates: world A (as on GXSM).

    Also reports isolated single ribbons and tall hazards (>= HAZARD_HEIGHT_A).

    Args:
        key (str): scan key (folder path + stem + 3-digit number), as from spm_session_review.group_scan_files().
        chans (dict[str, str]): channel name (e.g. 'M-Xp-ZSmTopo', 'Xp-dFrequency') -> NetCDF file path.
            Both may be None when scan is given.
        scan (dict | None, optional): live scan dict (as for feature_map()); None loads key/chans. Defaults to None.
        window (tuple | None, optional): (r0, r1, c0, c1) pixel window; None uses fresh_window(). Defaults to None.
        height_thr_A (float, optional): ribbon mask threshold above the line median in A. Defaults to 0.8.
        max_pair_gap_A (float, optional): maximum gap between two separate ribbons in A. Defaults to 45.0.
        max_angle_deg (float, optional): maximum angle between paired ribbons in deg. Defaults to 12.0.

    Returns:
        dict: "name" (str), "n_ribbons" (int), "ribbon_widths_A" (list[float]), "calibration"
        ({"single_width_A", "single_period_A" (A | None), "single_period_n" (int)}), "pairs" (list, sorted by
        spacing), "singles" (list of {"xy", "length_A", "width_A"}), "hazards" (list of {"xy", "h_A",
        "size_A"}), "pixel_A" (float), "frame" ({"range_A", "offset_A", "alpha_deg"}). Each pair: "kind"
        ("separate" or "merged"), "ribbons" (list[int] label ids), "angle_deg", "spacing_A", "overlap_A",
        "seam_depth_A" (A | None), "seam" (seam_period() dict | None, plus "period_vs_single"), "registry"
        (axial_offset() dict | None), "xy" (world A), "width_A" (list), "at_edge" (bool). On too few valid
        pixels: {"name", "error", "pairs": []}.
    """
    import spm_session_review as _R
    s = scan if scan is not None else _R.load_scan(key, chans)
    r0, r1, c0, c1 = window if window is not None else fresh_window(s)
    z = np.asarray(s["_topo"], float)[r0:r1, c0:c1]
    z = np.where(z == 0, np.nan, z)
    if np.isfinite(z).sum() < 1000:
        return {"name": s.get("name"), "error": "too few valid pixels", "pairs": []}
    z = z - np.nanmedian(z, axis=1, keepdims=True)
    dx, dy = float(s["dx"]), float(s["dy"])
    nan = ~np.isfinite(z)
    z0 = np.where(nan, 0.0, z)
    zs = _smooth(z0, 1)
    lab, n = _label((zs > height_thr_A) & ~nan)
    from microscope_coordinates import ScanGeometry
    nx, ny = s["nx"], s["ny"]
    geo = ScanGeometry.from_settings({"RangeX": s.get("rangex"), "RangeY": s.get("rangey"), "PointsX": nx,
                                      "PointsY": ny, "OffsetX": float(s.get("offsetx") or 0),
                                      "OffsetY": float(s.get("offsety") or 0), "Rotation": float(s.get("alpha") or 0)})

    def world(xA, yA):          # window-local A (x right, y down in rows) -> world A
        """Convert window-local coordinates to world coordinates.

        Args:
            xA (float): x in A from the window's left edge (columns).
            yA (float): y in A from the window's top edge (rows, downward).

        Returns:
            list[float]: [x, y] world A, rounded to 0.1.
        """
        loc = geo.pixel_to_local(c0 + xA / dx, r0 + yA / dy)
        w = geo.local_to_world(loc.x_A, loc.y_A)
        return [round(float(w.x_A), 1), round(float(w.y_A), 1)]

    hazards = []
    for i in range(1, n + 1):                 # tall objects: navigation keeps frames and tip actions away from them
        yy, xx = np.nonzero(lab == i)
        if len(yy) >= 4 and float(zs[yy, xx].max()) >= HAZARD_HEIGHT_A:
            t = zs[yy, xx] >= HAZARD_HEIGHT_A               # position and size of the TALL part, not of the whole object
            ty, tx = yy[t], xx[t]
            hazards.append({"xy": world(float(tx.mean()) * dx, float(ty.mean()) * dy),
                            "h_A": round(float(zs[yy, xx].max()), 1),
                            "size_A": round(float(max(np.ptp(tx) * dx, np.ptp(ty) * dy, 2 * dx)), 1)})
    yy_all, xx_all = np.mgrid[:z.shape[0], :z.shape[1]]
    X, Y = xx_all * dx, yy_all * dy
    rib = []
    for i in range(1, n + 1):
        yy, xx = np.nonzero(lab == i)
        if len(yy) * dx * dy < 300:
            continue
        c, a, nrm = _axis(xx * dx, yy * dy)
        u = (xx * dx - c[0]) * a[0] + (yy * dy - c[1]) * a[1]
        v = (xx * dx - c[0]) * nrm[0] + (yy * dy - c[1]) * nrm[1]
        L, W = float(np.ptp(u)), float(np.ptp(v))
        if L < 2.0 * W or L < 40:
            continue
        h = float(np.percentile(zs[yy, xx], 90))
        if h >= HAZARD_HEIGHT_A:
            continue
        edge = bool(yy.min() <= 1 or xx.min() <= 1 or yy.max() >= z.shape[0] - 2 or xx.max() >= z.shape[1] - 2)
        rib.append({"id": i, "c": c, "a": a, "n": nrm, "u": (float(u.min()), float(u.max())), "W": W, "L": L, "h": h,
                    "edge": edge})

    def cross_profile(c, a, nrm, ulim, vlim, step=0.5):
        """Median height profile across a ribbon axis.

        Args:
            c (np.ndarray, shape (2,)): profile centre in window A.
            a (np.ndarray, shape (2,)): unit axis along the ribbon.
            nrm (np.ndarray, shape (2,)): unit normal across the ribbon.
            ulim (tuple[float, float]): along-axis range in A.
            vlim (float): half width across in A.
            step (float, optional): bin width across in A. Defaults to 0.5.

        Returns:
            tuple: (v, prof) -- v (np.ndarray, shape (m,), float): bin centres across in A; prof (np.ndarray,
            shape (m,), float): median smoothed height per bin in A (NaN for sparse bins). (None, None) if fewer
            than 50 pixels are selected.
        """
        u = (X - c[0]) * a[0] + (Y - c[1]) * a[1]
        v = (X - c[0]) * nrm[0] + (Y - c[1]) * nrm[1]
        sel = (u >= ulim[0]) & (u <= ulim[1]) & (np.abs(v) <= vlim) & ~nan
        if sel.sum() < 50:
            return None, None
        bins = np.arange(-vlim, vlim + step, step)
        k = np.digitize(v[sel], bins)
        prof = np.array([np.median(zs[sel][k == j]) if (k == j).sum() >= 3 else np.nan for j in range(1, len(bins))])
        return bins[:-1] + step / 2, prof

    def seam_period(c, a, nrm, ulim, voff, step=0.5):
        """height along the seam line (offset voff across) -> strongest period (A) and its relative amplitude

        Args:
            c (np.ndarray, shape (2,)): reference centre in window A.
            a (np.ndarray, shape (2,)): unit axis along the ribbon(s).
            nrm (np.ndarray, shape (2,)): unit normal.
            ulim (tuple[float, float]): along-axis range in A.
            voff (float): offset of the seam line across the axis in A.
            step (float, optional): sampling step along the line in A. Defaults to 0.5.

        Returns:
            dict | None: "period_A" (float, A, 6..40 A search), "rel_amp" (float, peak over median spectrum),
            "seam_rms_A" (float, A); None if the line is too short or outside the window.
        """
        us = np.arange(ulim[0], ulim[1], step)
        if len(us) < 40:
            return None
        px = (c[0] + us * a[0] + voff * nrm[0]) / dx
        py = (c[1] + us * a[1] + voff * nrm[1]) / dy
        ok = (px >= 0) & (py >= 0) & (px < z.shape[1] - 1) & (py < z.shape[0] - 1)
        if ok.sum() < 40:
            return None
        line = zs[py[ok].astype(int), px[ok].astype(int)]
        line = line - np.polyval(np.polyfit(np.arange(len(line)), line, 1), np.arange(len(line)))
        nfft = 4096                                             # zero padding: period resolution ~0.1 A
        f = np.abs(np.fft.rfft(line * np.hanning(len(line)), n=nfft))
        fr = np.fft.rfftfreq(nfft, d=step)
        okf = (fr > 1 / 40.0) & (fr < 1 / 6.0)                 # periods 6..40 A
        if not okf.any():
            return None
        j = np.argmax(np.where(okf, f, 0))
        # sub-harmonic guard: a clear peak at half the period means the true period is the shorter one
        jh = int(round(2 * j))
        if jh < len(f) and okf[min(jh, len(f) - 1)]:
            win = slice(max(0, jh - 8), min(len(f), jh + 9))
            jj = win.start + int(np.argmax(f[win]))
            if f[jj] >= 0.4 * f[j]:
                j = jj
        return {"period_A": round(float(1 / fr[j]), 1),
                "rel_amp": round(float(f[j] / (np.median(f[okf]) + 1e-9)), 2),
                "seam_rms_A": round(float(np.std(line)), 3)}

    def axial_offset(c, a, nrm, ulim, v1, v2, step=0.25):
        """registry of the two ribbons of a pair along their axis: height along each ribbon's centre line (offsets
        v1, v2 across from c) -> the common unit period (strongest in the summed spectrum, 6..40 A) -> phase of that
        period on each line -> axial shift between the ribbons (A, and as a fraction of the period, in -0.5..0.5).
        ~0 = the units sit exactly opposite (mirror registry); a clear fraction = shifted. Needs a fine pixel.

        Args:
            c (np.ndarray, shape (2,)): reference centre in window A.
            a (np.ndarray, shape (2,)): unit axis along the pair.
            nrm (np.ndarray, shape (2,)): unit normal.
            ulim (tuple[float, float]): along-axis overlap range in A.
            v1 (float): offset of ribbon 1's centre line across the axis in A.
            v2 (float): offset of ribbon 2's centre line across the axis in A.
            step (float, optional): sampling step along the lines in A. Defaults to 0.25.

        Returns:
            dict | None: "period_A" (float, A), "offset_A" (float, A), "offset_frac" (float, -0.5..0.5),
            "offset_se" (float | None, standard error of offset_frac), "n_sections" (int), "rel_amp" (list of 2
            floats), "clear" (bool, both rel_amp >= 3); {"note": str} if the pixel is too coarse (> 2.6 A);
            None if the overlap is too short or leaves the window.
        """
        if dx > 2.6:                             # unit period ~17 A needs >= ~6.5 px per period
            return {"note": f"pixel {dx:.2f} A too coarse for the registry (<= 2.6 A)"}
        us = np.arange(ulim[0], ulim[1], step)
        if len(us) * step < 30:
            return None
        nfft = 8192
        F = []
        for v in (v1, v2):                       # a few lines across each ribbon's core, spectra summed (complex)
            acc = None
            for dv in (-1.5, -0.75, 0.0, 0.75, 1.5):
                px = (c[0] + us * a[0] + (v + dv) * nrm[0]) / dx
                py = (c[1] + us * a[1] + (v + dv) * nrm[1]) / dy
                ok = (px >= 0) & (py >= 0) & (px < z.shape[1] - 1) & (py < z.shape[0] - 1)
                if ok.mean() < 0.9:
                    return None
                ln = np.full(len(us), np.nan)
                ln[ok] = zs[py[ok].astype(int), px[ok].astype(int)]
                ln = np.where(np.isfinite(ln), ln, np.nanmedian(ln))
                ln = ln - np.polyval(np.polyfit(us, ln, 1), us)
                f_ = np.fft.rfft(ln * np.hanning(len(ln)), n=nfft)
                acc = f_ if acc is None else acc + f_
            F.append(acc)
        fr = np.fft.rfftfreq(nfft, d=step)
        # the unit period: from the single-ribbon calibration (+-20 %), else 13..24 A -- a free 6..40 A search locks
        # onto the double period (~35-40 A) in real zooms
        Pc = calib.get("single_period_A") if isinstance(calib, dict) else None
        lo_p, hi_p = (0.8 * Pc, 1.2 * Pc) if Pc and 10 < Pc < 30 else (13.0, 24.0)
        okf = (fr > 1 / hi_p) & (fr < 1 / lo_p)
        spec = np.abs(F[0]) * np.abs(F[1])                       # period present on BOTH ribbons
        if not okf.any():
            return None
        j = int(np.argmax(np.where(okf, spec, 0)))
        P = float(1 / fr[j])
        broad = (fr > 1 / 40.0) & (fr < 1 / 6.0)                # contrast against the broad 6..40 A spectrum
        rel = [float(np.abs(f_[j]) / (np.median(np.abs(f_[broad])) + 1e-12)) for f_ in F]
        dphi = float(np.angle(F[0][j] * np.conj(F[1][j])))
        frac = dphi / (2 * np.pi)                                # -0.5..0.5 of the period: AVERAGE over the overlap
        # uncertainty of that average (operator 2026-12-14: "we want zero AVERAGE phase error over the feature"):
        # phase difference in sections of 2 periods -> spread -> standard error of the mean
        sec = []
        L2 = 2.0 * P
        u0 = us[0]
        while u0 + L2 <= us[-1] + 1e-9:
            m = (us >= u0) & (us < u0 + L2)
            if m.sum() >= 8:
                X = []
                for v in (v1, v2):
                    acc = 0j
                    for dv in (-0.75, 0.0, 0.75):
                        px = (c[0] + us[m] * a[0] + (v + dv) * nrm[0]) / dx
                        py = (c[1] + us[m] * a[1] + (v + dv) * nrm[1]) / dy
                        ok = (px >= 0) & (py >= 0) & (px < z.shape[1] - 1) & (py < z.shape[0] - 1)
                        if not ok.all():
                            break
                        ln = zs[py.astype(int), px.astype(int)]
                        ln = ln - ln.mean()
                        acc += np.sum(ln * np.exp(-2j * np.pi * us[m] / P))
                    X.append(acc)
                if len(X) == 2 and abs(X[0]) > 0 and abs(X[1]) > 0:
                    sec.append(X[0] * np.conj(X[1]) / (abs(X[0]) * abs(X[1])))
            u0 += L2
        se = None
        if len(sec) >= 2:
            R = abs(np.mean(sec))                              # circular statistics of the section phases
            circ_sd = np.sqrt(max(0.0, -2.0 * np.log(max(R, 1e-9)))) / (2 * np.pi)
            se = round(float(circ_sd / np.sqrt(len(sec))), 3)
        return {"period_A": round(P, 2), "offset_A": round(frac * P, 2), "offset_frac": round(frac, 3),
                "offset_se": se, "n_sections": len(sec),
                "rel_amp": [round(r, 1) for r in rel], "clear": bool(min(rel) >= 3.0)}

    # calibration from single ribbons: apparent width and the period along the centre line (backbone period)
    wsingle = sorted(r["W"] for r in rib)
    w1 = float(np.median([w for w in wsingle if w <= 1.3 * wsingle[0]] or [0])) if wsingle else 0.0
    per = []
    for R_ in rib:
        R_["single"] = w1 > 0 and R_["W"] < 1.4 * w1
        if R_["single"]:
            sp = seam_period(R_["c"], R_["a"], R_["n"], R_["u"], 0.0)
            if sp and sp["rel_amp"] >= 4:
                per.append(sp["period_A"])
    calib = {"single_width_A": round(w1, 1), "single_period_A": round(float(np.median(per)), 2) if per else None,
             "single_period_n": len(per)}
    pairs = []
    # separate ribbons, parallel and close
    for i in range(len(rib)):
        for j in range(i + 1, len(rib)):
            A_, B_ = rib[i], rib[j]
            ang = math.degrees(math.acos(min(1.0, abs(float(A_["a"] @ B_["a"])))))
            if ang > max_angle_deg:
                continue
            d = B_["c"] - A_["c"]
            sep = abs(float(d @ A_["n"]))
            if sep > max_pair_gap_A + 0.5 * (A_["W"] + B_["W"]):
                continue
            ub = float(d @ A_["a"])
            lo, hi = max(A_["u"][0], ub + B_["u"][0]), min(A_["u"][1], ub + B_["u"][1])
            if hi - lo < 30:
                continue
            mid = A_["c"] + 0.5 * sep * A_["n"] * np.sign(float(d @ A_["n"]))
            umid = (lo + hi) / 2 - float((mid - A_["c"]) @ A_["a"])
            ul = (umid - (hi - lo) / 2, umid + (hi - lo) / 2)
            vs, prof = cross_profile(mid, A_["a"], A_["n"], ul, sep / 2 + max(A_["W"], B_["W"]) / 2 + 5)
            seam_h = None
            if prof is not None:
                pk = _peaks_1d(prof, int(max(6, sep * 0.6) / 0.5))[:2]
                if len(pk) == 2:
                    sep = abs(vs[pk[0]] - vs[pk[1]])
                    lo_, hi_ = sorted(pk)
                    seam_h = round(float(np.nanmin(prof[lo_:hi_ + 1]) - 0.5 * (prof[lo_] + prof[hi_])), 2)
            pairs.append({"kind": "separate", "ribbons": [A_["id"], B_["id"]], "angle_deg": round(ang, 1),
                          "spacing_A": round(float(sep), 1), "overlap_A": round(hi - lo, 1), "seam_depth_A": seam_h,
                          "seam": seam_period(mid, A_["a"], A_["n"], ul, 0.0),
                          "registry": axial_offset(mid, A_["a"], A_["n"], ul, float((A_["c"] - mid) @ A_["n"]),
                                                   float((B_["c"] - mid) @ A_["n"])),
                          "xy": world(*mid), "width_A": [round(A_["W"], 1), round(B_["W"], 1)],
                          "at_edge": bool(A_["edge"] or B_["edge"])})
    # merged blobs with two ridges
    for R_ in rib:
        if R_["single"] or not w1 or R_["W"] < 1.6 * w1:
            continue                         # a single kinked ribbon can show two ridges -- not a pair
        vs, prof = cross_profile(R_["c"], R_["a"], R_["n"], R_["u"], R_["W"] / 2 + 3)
        if prof is None:
            continue
        pk = _peaks_1d(prof, int(6 / 0.5))[:2]
        if len(pk) < 2:
            continue
        lo_, hi_ = sorted(pk)
        dip = float(np.nanmin(prof[lo_:hi_ + 1]) - 0.5 * (prof[lo_] + prof[hi_]))
        if dip > -0.15 or abs(vs[hi_] - vs[lo_]) < 0.6 * w1:                      # no real dip between the ridges: one wide ribbon, not a pair
            continue
        voff = float(vs[lo_ + int(np.nanargmin(prof[lo_:hi_ + 1]))])
        pairs.append({"kind": "merged", "ribbons": [R_["id"]], "angle_deg": 0.0,
                      "spacing_A": round(float(abs(vs[hi_] - vs[lo_])), 1), "overlap_A": round(R_["L"], 1),
                      "seam_depth_A": round(dip, 2), "seam": seam_period(R_["c"], R_["a"], R_["n"], R_["u"], voff),
                      "registry": axial_offset(R_["c"], R_["a"], R_["n"], R_["u"], float(vs[lo_]), float(vs[hi_])),
                      "xy": world(*(R_["c"] + voff * R_["n"])), "width_A": [round(R_["W"], 1)], "at_edge": R_["edge"]})
    pairs.sort(key=lambda p: p["spacing_A"])
    # isolated single ribbons (baseline / reference targets): single width, not part of a pair, >= 60 A long
    in_pair = {i for p_ in pairs for i in p_["ribbons"]}
    singles = [{"xy": world(*R_["c"]), "length_A": round(R_["L"], 1), "width_A": round(R_["W"], 1)}
               for R_ in rib if R_["single"] and R_["id"] not in in_pair and R_["L"] >= 60]
    for p_ in pairs:                         # seam period relative to the period of the single ribbons
        if calib["single_period_A"] and p_.get("seam"):
            p_["seam"]["period_vs_single"] = round(p_["seam"]["period_A"] / calib["single_period_A"], 3)
    return {"name": s.get("name"), "n_ribbons": len(rib), "ribbon_widths_A": [round(r["W"], 1) for r in rib],
            "calibration": calib, "pairs": pairs, "singles": singles, "hazards": hazards, "pixel_A": round(dx, 2),
            "frame": {"range_A": [s.get("rangex"), s.get("rangey")],
                      "offset_A": [float(s.get("offsetx") or 0), float(s.get("offsety") or 0)],
                      "alpha_deg": float(s.get("alpha") or 0)}}


def side_by_side_pairs(key, chans, scan=None, height_thr_A=0.8, length_A=55.0, spacing_A=(15.0, 33.0),
                       flank_A=17.0, min_score=0.8, max_n=4):
    """Side-by-side ribbon stretches, also inside connected ribbon networks (loose search for curiosity detours).

    ribbon_pairs() needs separate, elongated blobs. On dense samples touching ribbons form one large connected
    island and it finds nothing. This is a matched filter instead: at every position and angle, two parallel
    ridges over length_A with a lower seam between them and free ground on both outer sides (so no bundles of
    three). It is only a hint where to look closer: no registry, no seam period, spacing within ~2 A.

    Args:
        key (str): scan key, as for ribbon_pairs().
        chans (dict[str, str]): channel name -> NetCDF file path.
        scan (dict | None, optional): loaded scan dict; None loads key/chans. Defaults to None.
        height_thr_A (float, optional): ribbon mask threshold above the line median (A). Defaults to 0.8.
        length_A (float, optional): length of the stretch (A). Defaults to 55.
        spacing_A (tuple[float, float], optional): centre-line spacing range (A). Defaults to (15, 33).
        flank_A (float, optional): distance of the outer free ground from the ridges (A). Defaults to 17.
        min_score (float, optional): lowest score reported (about 0.5 = poor, > 1 = clear pair). Defaults to 0.8.
        max_n (int, optional): at most this many per scan, best first. Defaults to 4.

    Returns:
        list[dict]: "kind" ("loose"), "xy" (world A), "score" (float), "angle_deg" (float, in the image),
        "spacing_A" (float), "overlap_A" (float), "at_edge" (False), "pixel_A" (float, of the scan). Empty
        without scipy, for scans coarser than 3 A/px and for frames smaller than about 120 A."""
    try:
        from scipy.ndimage import shift as _shift
    except ImportError:
        return []
    import spm_session_review as _R
    from microscope_coordinates import ScanGeometry
    s = scan if scan is not None else _R.load_scan(key, chans)
    r0, r1, c0, c1 = fresh_window(s)
    z = np.asarray(s["_topo"], float)[r0:r1, c0:c1]
    dx, dy = float(s["dx"]), float(s["dy"])
    if dx > 3.0 or abs(dy / dx - 1) > 0.1 or min(z.shape) * dx < 100:
        return []
    z = np.where(z == 0, np.nan, z)
    if np.isfinite(z).sum() < 1000:
        return []
    med = np.nanmedian(np.where(np.isfinite(z).any(axis=1, keepdims=True), z, 0.0), axis=1, keepdims=True)
    z = np.nan_to_num(z - med)
    f = max(1, int(round(1.8 / dx)))                       # work at ~2 A/px
    ny, nx = z.shape[0] // f, z.shape[1] // f
    z = z[:ny * f, :nx * f].reshape(ny, f, nx, f).mean(axis=(1, 3))
    px = dx * f
    mask = z > height_thr_A
    if mask.mean() < 0.002:
        return []
    zn = np.clip(z / float(np.median(z[mask])), -0.3, 1.3)
    # sub-pixel shifts along the line; whole-pixel shifts across it (fast)
    pad = int(math.ceil((spacing_A[1] / 2 + flank_A) / px)) + 1

    def at(padded, vx, vy):
        """Padded image sampled at a whole-pixel offset (vx, vy).

        Args:
            padded (np.ndarray): image with a zero border of pad pixels.
            vx (float): x offset (px).
            vy (float): y offset (px).

        Returns:
            np.ndarray, shape (ny, nx): the shifted image."""
        ix, iy = int(round(vx)), int(round(vy))
        return padded[pad + iy:pad + iy + ny, pad + ix:pad + ix + nx]

    best = np.full(zn.shape, -9.0)
    b_ang, b_sp = np.zeros(zn.shape), np.zeros(zn.shape)
    half = max(2, int(round(length_A / 2 / px)))
    steps = np.arange(-half, half + 1)
    for ang in np.arange(0.0, 180.0, 7.5):
        ux, uy = math.cos(math.radians(ang)), math.sin(math.radians(ang))
        mean, low = np.zeros(zn.shape), np.full(zn.shape, 9.0)
        for part in np.array_split(steps, 3):              # the ridge must be there in every third of the length
            m = sum(_shift(zn, (-k * uy, -k * ux), order=1, mode="constant", cval=0.0) for k in part) / len(part)
            mean += m * len(part) / len(steps)
            low = np.minimum(low, m)
        P_mean, P_low = np.pad(mean, pad), np.pad(low, pad)
        for sp in np.arange(spacing_A[0], spacing_A[1] + 0.1, 2.0):
            d, o = sp / 2 / px, (sp / 2 + flank_A) / px
            ridge = np.minimum(at(P_low, -uy * d, ux * d), at(P_low, uy * d, -ux * d))
            top = np.minimum(at(P_mean, -uy * d, ux * d), at(P_mean, uy * d, -ux * d))
            flank = np.maximum(at(P_mean, -uy * o, ux * o), at(P_mean, uy * o, -ux * o))
            seam = top - mean
            sc = np.where((ridge > 0.6) & (flank < 0.4) & (seam > 0.04), ridge - flank + 0.5 * np.minimum(seam, 0.4), -9.0)
            up = sc > best
            best[up], b_ang[up], b_sp[up] = sc[up], ang, sp
    rim = int(math.ceil(30.0 / px))                        # cut by the frame edge: not judged here
    best[:rim], best[-rim:], best[:, :rim], best[:, -rim:] = -9.0, -9.0, -9.0, -9.0
    geo = ScanGeometry.from_settings({"RangeX": s.get("rangex"), "RangeY": s.get("rangey"), "PointsX": s["nx"],
                                      "PointsY": s["ny"], "OffsetX": float(s.get("offsetx") or 0),
                                      "OffsetY": float(s.get("offsety") or 0), "Rotation": float(s.get("alpha") or 0)})
    out = []
    yy, xx = np.ogrid[:ny, :nx]
    while len(out) < max_n:
        y, x = np.unravel_index(int(np.argmax(best)), best.shape)
        if best[y, x] < min_score:
            break
        loc = geo.pixel_to_local(c0 + (x + 0.5) * f, r0 + (y + 0.5) * f)
        w = geo.local_to_world(loc.x_A, loc.y_A)
        out.append({"kind": "loose", "xy": [round(float(w.x_A), 1), round(float(w.y_A), 1)],
                    "score": round(float(best[y, x]), 2), "angle_deg": float(b_ang[y, x]),
                    "spacing_A": float(b_sp[y, x]), "overlap_A": float(length_A), "at_edge": False,
                    "pixel_A": round(dx, 2)})
        best[(yy - y) ** 2 + (xx - x) ** 2 < (60.0 / px) ** 2] = -9.0
    return out
