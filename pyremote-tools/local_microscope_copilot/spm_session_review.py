#!/usr/bin/env python3
"""
spm_session_review.py -- offline review of a GXSM4 AutoSave session folder.

Builds a chronological timeline of scans (NetCDF .nc) and GVP vector-probe actions (.vpdata),
computes simple image/tip-quality metrics per scan and relates every GVP intervention
(one or more GVP actions between two scans) to the scans right before and after it.

READ-ONLY on the data folder. All outputs go to --out (default ./session_review/<folder>).

Notes on GXSM data conventions used here:
  * File numbers are NOT chronological (autosave counter resets and fills gaps) -> order by time stamps.
  * Images are usually scanned TopDown and often stopped early: unscanned rows are exactly 0.
  * Topo:  FloatField * dz = Angstrom.  Pixel (col,row) of scan coords XS,YS (TopDown):
           col = (XS + rangex/2)/dx,  row = (rangey/2 - YS)/dy      (checked vs. GVP header iXS/iYS)
  * GVP header XS/YS are scan coordinates relative to the main Offset X0/Y0 (rotation alpha of the scan frame).

Usage (with the copilot venv, needs numpy netCDF4 matplotlib):
  .venv/bin/python spm_session_review.py /path/to/autosave/folder [--out DIR] [--no-plots]

AI-generated helper -- experimental, review results critically.
"""

import argparse
import datetime as dt
import glob
import json
import math
import os
import re
import sys

# memory hygiene (must precede the numpy import): single-threaded BLAS, few malloc arenas -> small, predictable
# footprint; this is a background job sharing the machine with the live gxsm4 instance
for _k in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_k, "1")
os.environ.setdefault("MALLOC_ARENA_MAX", "2")
# readers must never hold HDF5 file locks: gxsm4 re-writes these .nc files while a scan runs (lock -> EACCES in gxsm)
os.environ.setdefault("HDF5_USE_FILE_LOCKING", "FALSE")

import numpy as np

try:
    import netCDF4
except ImportError:
    sys.exit("netCDF4 missing -- run with the copilot venv: .venv/bin/python spm_session_review.py ...")


# --------------------------------------------------------------------------------------------- helpers

USERS_CFG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "spm_review_users.json")


def load_users_cfg():
    """Load the per-user review configuration spm_review_users.json (next to this script).

    Args:
        None.

    Returns:
        dict: parsed configuration. Main keys: 'bnlbox_root_name' (str), 'review_dir_name' (str),
        'user_roots' (list[str], allow-listed user folder names); optional 'extra_sessions'
        (dict[str, list[str]], user root name -> undated folders to treat as sessions), 'extra_log_dirs'
        (list[str]) and 'influx' (dict, InfluxDB overrides). On any read/parse error a minimal default dict
        with an empty 'user_roots' list is returned."""
    try:
        return json.load(open(USERS_CFG))
    except Exception:
        return {"bnlbox_root_name": "BNLBox2T", "review_dir_name": "_spm-review", "user_roots": []}


# real data sessions (operator convention): YYYYMMDD-Info or YYYY-MM-DD-Info, Info = <Surface>[-<details>],
# e.g. 20261103-Au111-MolA, 2026-08-21-Au111-NiPc. Anything else = test/debug/project files -> ignored.
# YYYYMMDD, YYYY-MM-DD and dash variants like YYYY-MMDD / YYYYMM-DD; bare date (+ 'M' etc.) OK; date must be valid
SESSION_RE = re.compile(r"^(\d{4})-?(\d{2})-?(\d{2})(?:[A-Za-z]{1,3})?(?:[-_](.+))?$")


def _session_match(name):
    """Match a folder name against the session naming convention (leading valid date stamp).

    Args:
        name (str): folder base name, e.g. '20261103-Au111-MolA' or '2026-08-21-Au111-NiPc'.

    Returns:
        re.Match | None: SESSION_RE match (groups: year, month, day, info) if the name starts with a valid
        calendar date in 1990..2100, else None."""
    m = SESSION_RE.match(name)
    if not m:
        return None
    try:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        dt.date(y, mo, d)
        if not 1990 <= y <= 2100:
            return None
    except ValueError:
        return None
    return m
SURFACE_RE = re.compile(r"^([A-Z][a-z]?\d{3}|[A-Z][a-z]?[A-Z]?[a-z]?\(?\d{3}\)?)$")   # Au111, Ag111, Cu110, ...


def session_info(name):
    """Split a session folder name into date, surface and details.

    '20261103-Au111-MolA' -> {'date': '2026-11-03', 'surface': 'Au111', 'details': 'MolA'}

    Args:
        name (str): session folder base name.

    Returns:
        dict: {} if the name is not a session name, else keys 'date' (str, 'YYYY-MM-DD'),
        'surface' (str | None, first info token if it looks like a crystal surface, e.g. 'Au111'),
        'details' (str | None, remaining info tokens joined with '-')."""
    m = _session_match(name)
    if not m:
        return {}
    d = m.group(1) + m.group(2) + m.group(3)
    toks = m.group(4).split("-") if m.group(4) else [""]
    surf = toks[0] if SURFACE_RE.match(toks[0]) else None
    return {"date": f"{d[:4]}-{d[4:6]}-{d[6:8]}", "surface": surf,
            "details": "-".join(toks[1:] if surf else toks) or None}


def find_sessions(user_root):
    """List the data session folders of a user root.

    Data session folders of a user root: direct subfolders named with a leading date stamp that contain
    scan (.nc) or GVP (.vpdata) files. Other (project/non-data) content is ignored.
    Folders listed under 'extra_sessions' in the users config are accepted without date stamp.

    Args:
        user_root (str): path of the user folder (e.g. BNLBox2T/<User-Pnnnn>).

    Returns:
        list[str]: full paths of the session folders, sorted by name."""
    out = []
    extra = set(load_users_cfg().get("extra_sessions", {}).get(os.path.basename(os.path.realpath(user_root)), []))
    for d in sorted(os.listdir(user_root)):
        p = os.path.join(user_root, d)
        if not os.path.isdir(p) or not (_session_match(d) or d in extra):
            continue
        try:
            names = os.listdir(p)
        except OSError:
            continue
        if any(n.endswith((".nc", ".vpdata")) for n in names):
            out.append(p)
    return out


def undated_data_folders(user_root):
    """List sub folders WITHOUT date stamp that nevertheless contain data.

    Listed for operator decision (they are not processed; add them to 'extra_sessions' to include them).
    The review output folder itself is skipped.

    Args:
        user_root (str): path of the user folder.

    Returns:
        list[tuple[str, int]]: (folder name, number of .nc + .vpdata files) per undated data folder."""
    cfg = load_users_cfg()
    extra = set(cfg.get("extra_sessions", {}).get(os.path.basename(os.path.realpath(user_root)), []))
    out = []
    for d in sorted(os.listdir(user_root)):
        p = os.path.join(user_root, d)
        if os.path.isdir(p) and not _session_match(d) and d not in extra and d != cfg["review_dir_name"]:
            try:
                n = sum(1 for x in os.listdir(p) if x.endswith((".nc", ".vpdata")))
            except OSError:
                n = 0
            if n:
                out.append((d, n))
    return out


def session_needs_update(folder):
    """Tell whether a session must be (re)processed in an incremental batch run.

    Incremental batch: action log missing or older than the newest data file / covering event log.
    (The implementation compares action-log.md with the newest .nc / .vpdata modification time only.)

    Args:
        folder (str): session data folder.

    Returns:
        bool: True if action-log.md is missing or older than the newest data file."""
    al = os.path.join(folder, "action-log.md")
    if not os.path.exists(al):
        return True
    t_al = os.path.getmtime(al)
    newest = 0.0
    for n in os.listdir(folder):
        if n.endswith((".nc", ".vpdata")):
            newest = max(newest, os.path.getmtime(os.path.join(folder, n)))
    return newest > t_al


def locate_user_root(folder):
    """Find the allow-listed user root containing a data folder.

    Data folder -> (user_root, session path relative to it) if inside an allow-listed BNLBox2T user folder
    (BNLBox2T/<User-Pnnnn>/...), else (None, None). Per-user review data must stay inside that user's folder
    (Nextcloud read-only share per user).

    Args:
        folder (str): data folder path (symlinks are resolved).

    Returns:
        tuple[str | None, str | None]: (user root path, folder path relative to the user root), or (None, None)."""
    cfg = load_users_cfg()
    real = os.path.realpath(folder)
    parts = real.split(os.sep)
    if cfg["bnlbox_root_name"] in parts:
        i = parts.index(cfg["bnlbox_root_name"])
        if i + 1 < len(parts) and parts[i + 1] in cfg.get("user_roots", []):
            root = os.sep.join(parts[:i + 2])
            return root, os.path.relpath(real, root)
    return None, None

def robust_sigma(a):
    """Robust standard deviation estimate (1.4826 * median absolute deviation).

    Args:
        a (array_like): values of any shape; non-finite entries are ignored.

    Returns:
        float: robust sigma in the units of a; NaN if no finite values."""
    a = np.asarray(a, dtype=float)
    a = a[np.isfinite(a)]
    if a.size == 0:
        return float("nan")
    return float(1.4826 * np.median(np.abs(a - np.median(a))))


def nc_str(f, name):
    """Read a NetCDF character variable as a stripped string.

    Args:
        f (netCDF4.Dataset): open NetCDF file.
        name (str): variable name (e.g. 'comment', 'spm_scancontrol').

    Returns:
        str: decoded string, '' if the variable is missing or cannot be decoded."""
    if name not in f.variables:
        return ""
    try:
        return str(netCDF4.chartostring(f[name][:])).strip()
    except Exception:
        return ""


def nc_num(f, name, default=float("nan")):
    """Read the first element of a NetCDF variable as float.

    Args:
        f (netCDF4.Dataset): open NetCDF file.
        name (str): variable name (e.g. 'rangex', 'dx', 'rpspmc_hwi_Bias').
        default (float, optional): value returned if the variable is missing or unreadable. Defaults to NaN.

    Returns:
        float: value in the variable's native unit (e.g. A, V, nA, s)."""
    if name not in f.variables:
        return default
    try:
        return float(np.asarray(f[name][...]).ravel()[0])
    except Exception:
        return default


def nc_num_any(f, names, default=float("nan")):
    """Return the first finite value of several candidate NetCDF variables.

    First finite value of several candidate variables (RPSPMC names first, then SR-MK2/MK3 'sranger_mk2_hwi_*').

    Args:
        f (netCDF4.Dataset): open NetCDF file.
        names (Sequence[str]): candidate variable names, tried in order.
        default (float, optional): value returned if none is finite. Defaults to NaN.

    Returns:
        float: first finite value found, else default."""
    for n in names:
        v = nc_num(f, n)
        if math.isfinite(v):
            return v
    return default


def fmt_time(t):
    """Format an epoch time stamp as local time string.

    Args:
        t (float | int | None): Unix time in s.

    Returns:
        str: 'YYYY-MM-DD HH:MM:SS' (local time), or '?' if t is falsy or out of range."""
    try:
        return dt.datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M:%S") if t else "?"
    except (OverflowError, ValueError, OSError):
        return "?"


def to_jsonable(o):
    """Recursively convert a result structure into JSON-serialisable Python types.

    Dict keys starting with '_' (private arrays, caches) are dropped, tuples become lists, numpy floats become
    floats rounded to 6 digits (non-finite -> None) and numpy integers become int. Other objects pass unchanged.

    Args:
        o (Any): dict / list / tuple / scalar structure (e.g. scan records, intervention groups).

    Returns:
        Any: converted copy of o."""
    if isinstance(o, dict):
        return {k: to_jsonable(v) for k, v in o.items() if not k.startswith("_")}
    if isinstance(o, (list, tuple)):
        return [to_jsonable(v) for v in o]
    if isinstance(o, (np.floating, float)):
        return None if not math.isfinite(float(o)) else round(float(o), 6)
    if isinstance(o, np.integer):
        return int(o)
    return o


# --------------------------------------------------------------------------------------------- scans

SCAN_RE = re.compile(r"^(?P<stem>.*)(?P<num>\d{3})-(?P<chan>[^-].*)\.nc$")   # greedy: last NNN- is the scan number


def group_scan_files(folder):
    """Group the scan NetCDF files of a folder by scan (stem + 3-digit number) and channel.

    {stem+num: {channel: path}} -- channel e.g. 'M-Xp-ZSmTopo', 'Xp-Current', 'Xp-dFrequency'.

    Args:
        folder (str): data folder.

    Returns:
        dict[str, dict[str, str]]: scan key (file base name up to the scan number) -> {channel name: full path}."""
    groups = {}
    for p in glob.glob(os.path.join(folder, "*.nc")):
        m = SCAN_RE.match(os.path.basename(p))
        if not m:
            continue
        groups.setdefault(m.group("stem") + m.group("num"), {})[m.group("chan")] = p
    return groups


def pick_channel(chans, *keys):
    """Pick a channel name containing all keys, preferring the forward (Xp) direction.

    First channel containing all keys, preferring forward (Xp) direction.

    Args:
        chans (Iterable[str]): channel names (e.g. keys of a {channel: path} dict).
        *keys (str): case-insensitive substrings that must all occur, e.g. 'Topo', 'Current', 'dFreq'.

    Returns:
        str | None: best matching channel name (Xp first, then alphabetical), or None."""
    cands = [c for c in chans if all(k.lower() in c.lower() for k in keys)]
    cands.sort(key=lambda c: (0 if "Xp" in c else 1, c))
    return cands[0] if cands else None


def valid_rows(z):
    """Boolean mask of scanned rows (unscanned rows are exactly zero).

    Args:
        z (np.ndarray, shape (ny, nx)): image data.

    Returns:
        np.ndarray, shape (ny,), bool: True for rows that contain any non-zero value."""
    return ~np.all(z == 0, axis=1)


RAW_LIMIT_V = 10.0   # raw values are controller Volts (before *dz): anything beyond is unphysical (glitch / garbage)


def read_field(path):
    """Read the first layer/frame of a GXSM NetCDF scan channel.

    Returns (dataset, scaled field, unit, valid pixel mask). Invalid: exactly 0 (unscanned) or |raw| > RAW_LIMIT_V
    (the Volt limit applies to RPSPMC files only; SR-MK2/MK3 raw values are DAC counts).

    Args:
        path (str): .nc file path.

    Returns:
        tuple: (f, z, unit, valid)
            f (netCDF4.Dataset): the still OPEN dataset -- the caller must close it.
            z (np.ndarray, shape (ny, nx), float): FloatField[0, 0] * dz, e.g. A for topography, nA for current,
                Hz for dFrequency.
            unit (str): 'var_unit' attribute of FloatField ('' if missing).
            valid (np.ndarray, shape (ny, nx), bool): valid pixel mask."""
    f = netCDF4.Dataset(path)
    raw = np.asarray(f["FloatField"][0, 0].filled(0), dtype=float)
    unit = f["FloatField"].getncattr("var_unit") if "var_unit" in f["FloatField"].ncattrs() else ""
    if "rpspmc_hwi_Bias" in f.variables:     # RPSPMC: raw = controller Volts -> glitch limit applies
        valid = (raw != 0) & (np.abs(raw) <= RAW_LIMIT_V)
    else:                                    # SR-MK2/MK3 (and others): raw = DAC counts (x dz), no Volt limit
        valid = raw != 0
    return f, raw * nc_num(f, "dz", 1.0), unit, valid


def plane_and_line_flatten(z):
    """Subtract a least-squares plane, then per-line offsets (robust row-to-row median).

    z: 2D array of valid rows. Returns (plane subtracted, plane+per-line median subtracted).

    Args:
        z (np.ndarray, shape (ny, nx), float): image (any unit, e.g. A or Hz), valid rows only.

    Returns:
        tuple[np.ndarray, np.ndarray]: (zp, zl), both shape (ny, nx), float, same unit as z:
        zp = plane subtracted, zl = plane and line offsets subtracted, median-centred to 0."""
    # least-squares plane via closed-form normal equations on the regular grid: no N x 3 design matrix
    # (a 4k x 4k scan made lstsq allocate >1 GB of temporaries)
    ny, nx = z.shape
    x = np.arange(nx, dtype=float)
    y = np.arange(ny, dtype=float)
    n = float(nx * ny)
    sx, sy = x.sum() * ny, y.sum() * nx
    N = np.array([[(x * x).sum() * ny, x.sum() * y.sum(), sx],
                  [x.sum() * y.sum(), (y * y).sum() * nx, sy],
                  [sx, sy, n]])
    b = np.array([z.sum(axis=0, dtype=float) @ x, z.sum(axis=1, dtype=float) @ y, z.sum(dtype=float)])
    cx, cy, c0 = np.linalg.lstsq(N, b, rcond=None)[0]      # lstsq: min-norm also for degenerate (1-row/col) crops
    zp = z - (cx * x[None, :] + (cy * y + c0)[:, None])
    # remove row offsets via median of row-to-row differences (robust to step edges running along a row,
    # where a per-row median would jump with the terrace composition and fake a tip change)
    off = np.concatenate([[0.0], np.cumsum(np.median(np.diff(zp, axis=0), axis=1))])
    zl = zp - off[:, None]
    zl -= np.median(zl)
    return zp, zl


def topo_quality(z):
    """Compute simple image-quality metrics of a topography image.

    Simple, content-tolerant quality metrics of a topography image (valid rows only), units Angstrom.

    Args:
        z (np.ndarray, shape (ny, nx), float): topography in A, valid rows only.

    Returns:
        dict: {} if smaller than 8 x 8, else keys 'noise_x_A' (float, in-line white noise), 'noise_interline_A'
        (float, line-to-line noise), 'rms_rough_A' (float, rms after flattening), 'line_jumps' (int, abrupt
        line offsets = tip changes / streaks), 'line_jump_rows' (list[int], first 20 jump rows),
        'line_jump_thr_A' (float, jump threshold)."""
    q = {}
    if z.shape[0] < 8 or z.shape[1] < 8:
        return q
    zp, zl = plane_and_line_flatten(z)
    # white-noise estimate within lines (2nd difference along fast scan axis)
    q["noise_x_A"] = robust_sigma(np.diff(zl, n=2, axis=1)) / math.sqrt(6.0)
    # line-to-line noise (adjacent lines should be nearly identical at typical pixel densities)
    q["noise_interline_A"] = robust_sigma(np.diff(zl, axis=0)) / math.sqrt(2.0)
    q["rms_rough_A"] = float(np.std(zl))
    # abrupt height jumps between consecutive lines -> tip changes / streaks
    d = np.median(np.diff(zp, axis=0), axis=1)
    s = robust_sigma(d)
    thr = max(6.0 * s, 0.3)
    jumps = np.where(np.abs(d - np.median(d)) > thr)[0]
    q["line_jumps"] = int(jumps.size)
    q["line_jump_rows"] = [int(j) + 1 for j in jumps[:20]]
    q["line_jump_thr_A"] = float(thr)
    return q


def double_tip_metric(z, dx, dy, max_px=512, hp_sigma_A=6.0):
    """Detect a double/multiple tip from the autocorrelation of the high-passed image.

    Double/multiple tip indicator: a multi-apex tip images every feature twice at a fixed offset d
    -> strong isolated secondary peak in the autocorrelation of the high-passed image.
    Lattice/superstructure periodicity (e.g. Au(111) herringbone) gives peaks at d, 2d, 3d ... -> 'periodic'.
    Heuristic: returns peak height (rel. to zero-shift), offset vector (A), periodic flag.

    Args:
        z (np.ndarray, shape (ny, nx), float): image (topography in A or dF in Hz), at least 64 x 64.
        dx (float): pixel size in x in A.
        dy (float): pixel size in y in A.
        max_px (int, optional): image is subsampled to at most this many pixels per axis. Defaults to 512.
        hp_sigma_A (float, optional): Gaussian high-pass width in A. Defaults to 6.0.

    Returns:
        dict: {} if scipy is missing, the image is too small or flat; else 'dt_peak' (float, secondary
        autocorrelation peak relative to zero shift), 'dt_dx_A', 'dt_dy_A', 'dt_dist_A' (float, offset vector
        and length in A), 'dt_peak2' (float, value at twice the offset), 'dt_periodic' (bool, peak repeats at 2d)."""
    try:
        from scipy.ndimage import gaussian_filter
    except ImportError:
        return {}
    if z.shape[0] < 64 or z.shape[1] < 64 or not (dx > 0 and dy > 0):
        return {}
    sy, sx = max(1, int(math.ceil(z.shape[0] / max_px))), max(1, int(math.ceil(z.shape[1] / max_px)))
    zs = z[::sy, ::sx]
    pdx, pdy = dx * sx, dy * sy
    _, zl = plane_and_line_flatten(zs)
    sig = max(1.0, hp_sigma_A / min(pdx, pdy))
    h = zl - gaussian_filter(zl, sig)                      # keep features, drop terraces/steps background
    r = robust_sigma(h)
    if not (r > 0):
        return {}
    h = np.clip(h, -6 * r, 6 * r)
    h -= h.mean()
    ny, nx = h.shape
    F = np.fft.rfft2(h, s=(2 * ny, 2 * nx))
    ac = np.fft.fftshift(np.fft.irfft2(np.abs(F) ** 2, s=(2 * ny, 2 * nx)))
    cy, cx = ny, nx
    ac /= ac[cy, cx]
    # normalise for overlap area (unbiased autocorrelation), restrict to shifts with >= 25% overlap
    yy, xx = np.mgrid[-cy:cy, -cx:cx]
    ov = (ny - np.abs(yy)) * (nx - np.abs(xx)) / float(ny * nx)
    ac = np.where(ov > 0.25, ac / np.maximum(ov, 1e-9), 0.0)
    # exclude central peak (feature size) and the scan axes (line noise / streaks correlate along x and y)
    rr = np.hypot(yy * pdy, xx * pdx)
    rad = np.arange(0, 60)
    prof = [ac[(rr >= a * min(pdx, pdy)) & (rr < (a + 1) * min(pdx, pdy))].mean() for a in rad]
    r_c = next((a for a, v in zip(rad, prof) if v < 0.2), 20) * min(pdx, pdy) * 1.5
    m = (rr > max(r_c, 3 * min(pdx, pdy))) & (np.abs(yy) > 4) & (np.abs(xx) > 2) & (yy >= 0)   # wider axis exclusion: line-to-line correlation leaks into |dy|<=3
    if not m.any():
        return {}
    i = np.argmax(np.where(m, ac, -np.inf))
    py, px = np.unravel_index(i, ac.shape)
    oy, ox = py - cy, px - cx
    peak = float(ac[py, px])
    y2, x2 = cy + 2 * oy, cx + 2 * ox
    p2 = float(ac[max(0, y2 - 1):y2 + 2, max(0, x2 - 1):x2 + 2].max()) if 0 <= y2 < 2 * ny and 0 <= x2 < 2 * nx else 0.0
    return {"dt_peak": peak, "dt_dx_A": float(ox * pdx), "dt_dy_A": float(-oy * pdy),
            "dt_dist_A": float(math.hypot(ox * pdx, oy * pdy)), "dt_peak2": p2,
            "dt_periodic": bool(p2 > 0.6 * peak)}


def feature_psf(z, dx, half_A=25.0):
    """Average the image around bright isolated features ('tip portrait').

    'tip portrait': average of the image around bright isolated features, aligned on their peaks and normalised.
    Random neighbours average out; a copy shared by all features (shadow / double tip) adds up. Returns (P, n).
    Uses up to the 60 strongest features (> 6 sigma) of the high-passed image.

    Args:
        z (np.ndarray, shape (ny, nx), float): topography in A, valid rows only.
        dx (float): pixel size in A (square pixels assumed).
        half_A (float, optional): half width of the averaged patch in A. Defaults to 25.0.

    Returns:
        tuple: (P, n)
            P (np.ndarray, shape (2H+1, 2H+1), float | None): normalised feature average (peak = 1),
                H = round(half_A / dx); None if fewer than 6 features or the image is too small.
            n (int): number of features found / used."""
    from scipy.ndimage import gaussian_filter, maximum_filter
    if z.shape[0] < 16 or z.shape[1] < 16 or not dx > 0:
        return None, 0
    _, zl = plane_and_line_flatten(z)
    hp = zl - gaussian_filter(zl, max(1.0, 10.0 / dx))
    sm = gaussian_filter(hp, max(0.6, 0.8 / dx))
    sg = robust_sigma(sm)
    H = int(round(half_A / dx))
    if H < 4 or not sg > 0:
        return None, 0
    pk = (sm == maximum_filter(sm, size=2 * H + 1)) & (sm > 6 * sg)
    ys, xs = np.nonzero(pk)
    keep = [(y, x) for y, x in zip(ys, xs) if H <= y < sm.shape[0] - H and H <= x < sm.shape[1] - H and hp[y, x] > 0]
    keep = sorted(keep, key=lambda q: -sm[q])[:60]
    if len(keep) < 6:
        return None, len(keep)
    return np.mean([hp[y - H:y + H + 1, x - H:x + H + 1] / hp[y, x] for y, x in keep], axis=0), len(keep)


def psf_quality(z, dx):
    """Tip-shape metrics from the feature average (tip portrait).

    Tip-shape metrics from the feature average: aspect (elongated/asymmetric tip) and one-sided tail (shadow).
    Calibration 2026-11-19 (operator labels): good scans tail_asym 0.3..1.3, aspect ~1.0-1.2; shadow example (207)
    tail_asym 6.4; elongated (114) aspect 2.6.

    Args:
        z (np.ndarray, shape (ny, nx), float): topography in A, valid rows only.
        dx (float): pixel size in A.

    Returns:
        tuple: (q, P)
            q (dict): 'psf_n' (int, features used); if a portrait exists also 'psf_aspect' (float, core aspect
                ratio), 'psf_core_diam_A' (float), 'psf_tail_mass' (float, tail weight / core weight),
                'psf_tail_dir_A' (list[float], tail centroid [x, y] in A) and 'psf_tail_asym' (float,
                tail mass * tail distance; > 3 = shadow suspect).
            P (np.ndarray | None): the feature average from feature_psf()."""
    P, n = feature_psf(z, dx)
    q = {"psf_n": n}
    if P is None:
        return q, None
    H = P.shape[0] // 2
    yy, xx = np.mgrid[-H:H + 1, -H:H + 1]
    core = P > 0.5
    if core.sum() < 3:
        return q, P
    ev = np.sort(np.linalg.eigvalsh(np.cov(np.vstack([xx[core], yy[core]]))))[::-1]
    rr = np.hypot(yy, xx) * dx
    rc = math.sqrt(core.sum() / math.pi) * dx
    w = np.where((rr > 1.6 * rc) & (rr < H * dx) & (P > 0.12), P, 0.0)
    m = w.sum()
    cx, cy = ((w * xx).sum() / m * dx, -(w * yy).sum() / m * dx) if m > 0 else (0.0, 0.0)
    tm = float(m / max(P[core].sum(), 1e-9))
    q.update({"psf_aspect": float(math.sqrt(ev[0] / max(ev[1], 1e-9))), "psf_core_diam_A": 2 * rc,
              "psf_tail_mass": tm, "psf_tail_dir_A": [round(cx, 1), round(cy, 1)],
              "psf_tail_asym": float(tm * math.hypot(cx, cy))})
    return q, P


def afm_quality(F):
    """Quality metrics of a constant-height AFM dF image.

    Constant-height AFM: the image is in dF (Hz). noise, contrast, line jumps (tip changes) on the dF image.

    Args:
        F (np.ndarray, shape (ny, nx), float): frequency shift dF in Hz, valid rows only.

    Returns:
        dict: {} if smaller than 8 x 8, else 'afm_noise_x_Hz', 'afm_noise_interline_Hz', 'afm_contrast_Hz'
        (float, 0.5..99.5 percentile span), 'afm_line_jumps' (int), 'afm_jump_rows' (list[int], first 10)."""
    q = {}
    if F.shape[0] < 8 or F.shape[1] < 8:
        return q
    Fp, Fl = plane_and_line_flatten(F)
    q["afm_noise_x_Hz"] = robust_sigma(np.diff(Fl, n=2, axis=1)) / math.sqrt(6.0)
    q["afm_noise_interline_Hz"] = robust_sigma(np.diff(Fl, axis=0)) / math.sqrt(2.0)
    q["afm_contrast_Hz"] = float(np.percentile(F, 99.5) - np.percentile(F, 0.5))
    d = np.median(np.diff(F, axis=0), axis=1)
    thr = max(6.0 * robust_sigma(d), 0.05)
    j = np.where(np.abs(d - np.median(d)) > thr)[0]
    q["afm_line_jumps"] = int(j.size)
    q["afm_jump_rows"] = [int(x) + 1 for x in j[:10]]
    return q


def is_constant_height(q):
    """Tell whether a scan was taken at constant height (Z held).

    Z held (constant height): topography essentially flat in the fresh data.

    Args:
        q (dict): quality dict of topo_quality() (uses 'noise_x_A', 'noise_interline_A').

    Returns:
        bool: True if both topography noise values are tiny (< 0.003 A / < 0.005 A)."""
    return q.get("noise_x_A", 1) < 0.003 and q.get("noise_interline_A", 1) < 0.005


def current_quality(I, setpoint):
    """Feedback tracking metrics of the tunnelling current image.

    Args:
        I (np.ndarray, float): current values of the scanned pixels in nA (any shape, usually flattened).
        setpoint (float): current setpoint in nA (NaN / <= 0 -> only the median is computed).

    Returns:
        dict: {} for empty input, else 'I_median_nA' (float) and with a valid setpoint 'I_rel_median'
        (float, median / setpoint, ~1 when tracking), 'I_track_err_rel' (float, robust sigma / setpoint),
        'I_out_of_band_frac' (float, fraction of pixels < 0.2x or > 3x setpoint)."""
    q = {}
    if I.size == 0:
        return q
    q["I_median_nA"] = float(np.median(I))
    if setpoint and math.isfinite(setpoint) and setpoint > 0:
        q["I_rel_median"] = float(np.median(I)) / setpoint                # ~1 when feedback tracks the setpoint
        q["I_track_err_rel"] = robust_sigma(I) / setpoint            # feedback tracking error
        q["I_out_of_band_frac"] = float(np.mean((I < 0.2 * setpoint) | (I > 3.0 * setpoint)))
    return q


def dfreq_quality(F):
    """Statistics of the frequency shift (dF) image of an STM/AFM scan.

    Args:
        F (np.ndarray, shape (ny, nx), float): dF in Hz of the valid rows (may be empty).

    Returns:
        dict: {} for empty input, else 'dF_median_Hz', 'dF_p1_Hz', 'dF_p99_Hz' (float) and, with more than
        8 rows, 'dF_row_jumps' (int, abrupt changes of the row median)."""
    q = {}
    if F.size == 0:
        return q
    q["dF_median_Hz"] = float(np.median(F))
    q["dF_p1_Hz"], q["dF_p99_Hz"] = (float(v) for v in np.percentile(F, [1, 99]))
    rowmed = np.median(F, axis=1)
    if rowmed.size > 8:
        dd = np.diff(rowmed)
        thr = max(6.0 * robust_sigma(dd), 0.5)
        q["dF_row_jumps"] = int(np.sum(np.abs(dd - np.median(dd)) > thr))
    return q


def read_user_events(f):
    """Read the user parameter-change events stored in a scan file.

    Event_User_<param>_adjust: rows [Z, X, Y, iL, it, values...] -- parameter changes during scan (world XY).

    Args:
        f (netCDF4.Dataset): open scan file.

    Returns:
        dict[str, dict]: parameter name -> {'n': int (number of events), 'first': list[float],
        'last': list[float]} (columns 5:7 of the first / last event row = the adjusted values)."""
    ev = {}
    for v in f.variables:
        m = re.match(r"Event_User_(.+)_adjust$", v)
        if not m:
            continue
        a = np.asarray(f[v][:], dtype=float)
        if a.ndim != 2 or a.shape[0] == 0:
            continue
        ev[m.group(1)] = {"n": int(a.shape[0]), "first": a[0, 5:7].tolist(), "last": a[-1, 5:7].tolist()}
    return ev


TOPO_CACHE_BYTES = 512 * 1024 ** 2    # LRU budget for lazily (re)loaded topo images


def _load_topo(path):
    """Load a topography image with invalid pixels set to 0.

    Args:
        path (str): topography .nc file.

    Returns:
        np.ndarray, shape (ny, nx), float32: topography in A, invalid pixels 0."""
    f, z, _, zvalid = read_field(path)
    f.close()
    return np.where(zvalid, z, 0.0).astype(np.float32)


_topo_cache = {}      # path -> float32 image, insertion order = LRU order


def _topo_cached(path):
    """Return a topography image through the module LRU cache (budget TOPO_CACHE_BYTES).

    Args:
        path (str): topography .nc file.

    Returns:
        np.ndarray, shape (ny, nx), float32: topography in A (see _load_topo)."""
    im = _topo_cache.pop(path, None)
    if im is None:
        im = _load_topo(path)
    _topo_cache[path] = im
    while len(_topo_cache) > 1 and sum(a.nbytes for a in _topo_cache.values()) > TOPO_CACHE_BYTES:
        del _topo_cache[next(iter(_topo_cache))]
    return im


class ScanRec(dict):
    """scan record; s["_topo"] is loaded on demand from s["_topo_src"] through a small LRU cache instead of
    keeping every image in RAM (900-scan sessions with 5k x 5k images exceeded several GB)"""
    def __getitem__(self, k):
        """Dict item access with lazy loading of '_topo'.

        Args:
            k (str): key. '_topo' (if not stored) is loaded from s['_topo_src'] via the LRU cache.

        Returns:
            Any: stored value; for '_topo' an np.ndarray (ny, nx) float32 in A, or zeros if the reload fails.

        Raises:
            KeyError: for any other missing key."""
        if k == "_topo" and not dict.__contains__(self, k):
            try:
                return _topo_cached(dict.__getitem__(self, "_topo_src"))
            except Exception as e:       # re-read failed (damaged file, mmap failure under the memory cap): no image
                print(f"WARN topo reload {dict.get(self, 'name')}: {e}", file=sys.stderr)
                return np.zeros((dict.get(self, "ny") or 1, dict.get(self, "nx") or 1), np.float32)
        return dict.__getitem__(self, k)


def _scan_pixels(chans):
    """Number of pixels of a scan from the NetCDF header only (no data read).

    nx*ny from the NetCDF header only (no data read).

    Args:
        chans (dict[str, str]): {channel name: .nc path} of one scan.

    Returns:
        int: nx * ny of the topography (or first) channel."""
    p = chans.get(pick_channel(chans, "Topo") or sorted(chans)[0])
    with netCDF4.Dataset(p) as f:
        sh = f["FloatField"].shape
    return int(sh[-1]) * int(sh[-2])


def load_scan(key, chans):
    """Load one scan (all channels) and compute its quality metrics and flags.

    The topography image itself is not kept (reloaded on demand, see ScanRec); current and dF channels are read
    for metrics only. Constant-height scans with a dF channel are marked mode 'CH-AFM'.

    Args:
        key (str): scan key from group_scan_files() (base name up to the scan number).
        chans (dict[str, str]): {channel name: .nc path} of this scan.

    Returns:
        ScanRec: scan record. Main keys: 'type' ('scan'), 'name', 'files' (dict channel -> file name),
        't_start', 't_end' (int, Unix s), 'nx', 'ny', 'rows_done' (int), 'complete_frac' (float),
        'direction' (str), 'rangex', 'rangey', 'dx', 'dy', 'offsetx', 'offsety' (float, A), 'alpha' (deg),
        'bias_V', 'setpoint_nA', 'cz_ref_A', 'servo_mode', 'cp_dB', 'ci_dB', 'speed_A_s' (A/s),
        'pac_f_ref_Hz', 'pac_ampl_set_mV', 'comment' (str), 'user_events' (dict), 'topo_channel', 'topo_unit',
        'zav_A_per_V' (A/V), 'glitch_pixels' (int), 'quality' (dict of metrics), 'flags' (list[str]),
        optional 'mode' ('CH-AFM'); private '_topo_src' (str), '_chans' (dict), '_rows' (np.ndarray (ny,), bool).

    Raises:
        Exception: NetCDF read errors propagate (the caller skips the scan with a warning)."""
    topo_c = pick_channel(chans, "Topo") or sorted(chans)[0]
    f, z, unit, zvalid = read_field(chans[topo_c])
    ny, nx = z.shape
    scanned = z != 0
    rows = scanned.mean(axis=1) > 0.5                  # rows that have been scanned (mostly)
    good = zvalid.mean(axis=1) > 0.9                   # rows usable for quality metrics
    direction = nc_str(f, "spm_scancontrol") or "?"
    t_start = int(nc_num(f, "t_start", 0))
    t_end = int(nc_num(f, "t_end", 0))
    scan_time = nc_num(f, "time", float("nan"))
    if not (t_end > t_start) and math.isfinite(scan_time) and scan_time > 0:
        t_end = t_start + int(scan_time)   # t_end not valid (seen as negative durations)
    if not (t_end > t_start):
        t_end = int(os.path.getmtime(chans[topo_c]))
    s = ScanRec({
        "type": "scan", "name": os.path.basename(key), "files": {c: os.path.basename(p) for c, p in chans.items()},
        "t_start": t_start, "t_end": t_end,
        "nx": nx, "ny": ny, "rows_done": int(rows.sum()), "complete_frac": float(rows.mean()),
        "direction": direction,
        "rangex": nc_num(f, "rangex"), "rangey": nc_num(f, "rangey"),
        "dx": nc_num(f, "dx"), "dy": nc_num(f, "dy"),
        "offsetx": nc_num(f, "offsetx"), "offsety": nc_num(f, "offsety"), "alpha": nc_num(f, "alpha", 0.0),
        "bias_V": nc_num_any(f, ("rpspmc_hwi_Bias", "sranger_mk2_hwi_bias")),
        "setpoint_nA": nc_num_any(f, ("rpspmc_hwi_Z_Servo_SetPoint", "sranger_mk2_hwi_mix0_set_point")),
        "cz_ref_A": nc_num(f, "rpspmc_hwi_Z_Servo_CZ_SetPoint"),           # constant-height Z reference (z-map slices)
        "servo_mode": nc_num(f, "rpspmc_hwi_Z_Servo_Transfer_Mode"),
        "cp_dB": nc_num(f, "rpspmc_hwi_Z_Servo_CP_in_dB"), "ci_dB": nc_num(f, "rpspmc_hwi_Z_Servo_CI_in_dB"),
        "speed_A_s": nc_num_any(f, ("rpspmc_hwi_scan_speed_x", "sranger_mk2_hwi_scan_speed_x")),
        "pac_f_ref_Hz": nc_num(f, "rpspmc_hwi_JSON_FREQUENCY_MANUAL"),        # dF reference (operator zeroes this)
        "pac_ampl_set_mV": nc_num(f, "rpspmc_hwi_JSON_AMPLITUDE_FB_SETPOINT"),
        "comment": nc_str(f, "comment"),
        "user_events": read_user_events(f),
        "topo_channel": topo_c, "topo_unit": unit,
        "zav_A_per_V": nc_num(f, "dz"),   # topo raw is controller Volts -> Angstrom per Volt (for GVP dz in V)
        "glitch_pixels": int(np.sum(scanned & ~zvalid)),
    })
    f.close()
    zg = z[good]
    if zg.size:   # remaining isolated invalid pixels -> row median (keeps row statistics sane)
        bad = ~zvalid[good]
        if bad.any():
            zg = np.where(bad, np.median(zg, axis=1, keepdims=True), zg)
    s["quality"] = topo_quality(zg)
    s["quality"].update(double_tip_metric(zg, s["dx"], s["dy"]))
    pq, _ = psf_quality(zg, s["dx"]) if zg.size else ({}, None)
    s["quality"].update(pq)
    s["_topo_src"] = chans[topo_c]                                # image loaded on demand, see ScanRec
    s["_chans"] = chans
    s["_rows"] = good
    ic = pick_channel(chans, "Current")
    if ic:
        fi_, I, _, iv = read_field(chans[ic]); fi_.close()
        s["quality"].update(current_quality(I[iv & rows[:, None]], s["setpoint_nA"]))
    fc = pick_channel(chans, "dFreq")
    if fc:
        ff_, F, _, fv = read_field(chans[fc]); ff_.close()
        fr = rows & (fv.mean(axis=1) > 0.9)
        s["quality"].update(dfreq_quality(np.where(fv[fr], F[fr], np.median(F[fv])) if fr.any() else F[:0]))
        if is_constant_height(s["quality"]) and fr.sum() >= 8:
            s["mode"] = "CH-AFM"
            s["quality"].update(afm_quality(F[fr]))
            s["quality"].update({("afm_" + k): v for k, v in double_tip_metric(F[fr], s["dx"], s["dy"]).items()})
    s["flags"] = scan_flags(s)
    return s


def scan_flags(s):
    """Derive sanity flags of a scan from its quality metrics.

    Sanity flags -- evidence for situations the operator had to deal with (Z out of range, CH-AFM, tip change,
    double tip, shadow, asymmetric tip, contact, current not tracking, incomplete, dF high/ideal, streaks).

    Args:
        s (dict): scan record from load_scan() (uses 'quality', 'rows_done', 'nx', 'ny', 'glitch_pixels',
            'complete_frac', 'mode').

    Returns:
        list[str]: flag strings, e.g. 'double-tip?(0.45@12A)', 'incomplete(120/512)'."""
    q, fl = s["quality"], []
    scanned_px = s["rows_done"] * s["nx"]
    if scanned_px and s["glitch_pixels"] > 0.01 * scanned_px:
        fl.append(f"Z_out_of_range({100.0*s['glitch_pixels']/scanned_px:.0f}%)")
    if s.get("mode") == "CH-AFM":
        fl.append(f"CH-AFM(dF contrast {q.get('afm_contrast_Hz', float('nan')):.1f}Hz, noise {q.get('afm_noise_x_Hz', float('nan')):.3f}Hz)")
        if q.get("afm_line_jumps", 0):
            fl.append(f"tip-change?(rows {','.join(str(x) for x in q.get('afm_jump_rows', [])[:5])})")
        if q.get("afm_dt_peak", 0) > 0.35 and not q.get("afm_dt_periodic"):
            fl.append(f"double-tip?({q['afm_dt_peak']:.2f}@{q['afm_dt_dist_A']:.0f}A)")
        if s["complete_frac"] < 0.95:
            fl.append(f"incomplete({s['rows_done']}/{s['ny']})")
        return fl
    r = q.get("I_rel_median")
    if r is not None and r > 10:
        fl.append(f"contact?(I={r:.0f}xSP)")
    elif r is not None and (r < 0.5 or r > 2):
        fl.append(f"I_not_tracking(I={r:.2f}xSP)")
    if s["complete_frac"] < 0.95:
        fl.append(f"incomplete({s['rows_done']}/{s['ny']})")
    # operator rule (AFM mode on, reference zeroed): |dF| < 4 Hz OK, ~1..2 Hz ideal; higher -> blunt/multi apex
    dfm = q.get("dF_median_Hz")
    if dfm is not None and math.isfinite(dfm):
        if abs(dfm) > 4:
            fl.append(f"dF_high({dfm:.1f}Hz)")
        elif abs(dfm) <= 2:
            fl.append(f"dF_ideal({dfm:.1f}Hz)")
    if q.get("psf_n", 0) >= 6 and q.get("psf_tail_asym") is not None:
        if q["psf_tail_asym"] > 3.0:
            d = q["psf_tail_dir_A"]
            fl.append(f"shadow?(tail {d[0]:+.0f},{d[1]:+.0f} A, {q['psf_tail_asym']:.1f})")
        if q.get("psf_aspect", 1) > 1.8:
            fl.append(f"asymmetric-tip?(aspect {q['psf_aspect']:.1f})")
    if q.get("dt_peak", 0) > 0.35 and not q.get("dt_periodic"):
        fl.append(f"double-tip?({q['dt_peak']:.2f}@{q['dt_dist_A']:.0f}A)")
    if q.get("line_jumps", 0) > 20:
        fl.append(f"streaky({q['line_jumps']} jumps)")
    return fl


def world_to_pixel(scan, xw, yw):
    """Convert world (offset frame) coordinates into scan image pixel coordinates.

    World (Offset frame) Angstrom -> (col,row) in scan image (TopDown row 0 = top). None if outside.

    Args:
        scan (dict): scan record (uses 'alpha', 'offsetx', 'offsety', 'rangex', 'rangey', 'dx', 'dy', 'nx', 'ny').
        xw (float): world X in A.
        yw (float): world Y in A.

    Returns:
        tuple[float, float] | None: (col, row) as fractional pixel indices, or None if outside the image."""
    a = math.radians(scan.get("alpha") or 0.0)
    dxw, dyw = xw - scan["offsetx"], yw - scan["offsety"]
    xs = math.cos(a) * dxw + math.sin(a) * dyw      # inverse rotation into scan frame
    ys = -math.sin(a) * dxw + math.cos(a) * dyw
    col = (xs + scan["rangex"] / 2.0) / scan["dx"]
    row = (scan["rangey"] / 2.0 - ys) / scan["dy"]
    if 0 <= col < scan["nx"] and 0 <= row < scan["ny"]:
        return col, row
    return None


# --------------------------------------------------------------------------------------------- GVP

def parse_vp_date(s):
    """Parse a ctime style date string as used in .vpdata headers and gxsm event logs.

    Args:
        s (str): date, e.g. 'Mon Nov 30 12:34:56 2026' (multiple blanks allowed).

    Returns:
        float | None: Unix time in s (local time), None if not parseable."""
    try:
        return dt.datetime.strptime(" ".join(s.split()), "%a %b %d %H:%M:%S %Y").timestamp()
    except ValueError:
        return None


def load_vp(path):
    """Load a GVP vector-probe file (.vpdata) and derive action metrics.

    Parses the header (position, feedback bias/current), the data table, the vector header list appendix
    (sections) and the feedback-on Z before/after the action; finally classifies the action (classify_vp).

    Args:
        path (str): .vpdata file path.

    Returns:
        dict: GVP record. Main keys: 'type' ('gvp'), 'name', 'file', 't' (float | None, save time, Unix s),
        'X0', 'Y0', 'XS', 'YS', 'ZS' (float | None, A), 'iXS', 'iYS' (int | None, pixel), 'fb_bias_V',
        'fb_current_nA', 'N', 'current_unit' (str), 'channels' (list[str]), 'duration_s' (float),
        'sections' (list[dict]: 'k', 'dt_ms', 'dZ_A', 'z_start', 'z_end', 't0_ms', 't1_ms', 'dX_A', 'dY_A',
        optional 'U_V', 'U0_V', 'U1_V', 'Imax_nA'), 'dZ_min_A', 'dZ_max_A', 'dZ_end_A', 'U_min_V', 'U_max_V',
        'Imax_nA', 'dF_min_Hz', 'dF_max_Hz', 'Z_fb_before_A', 'Z_fb_after_A', 'dZ_fb_A', 'Z_noise_before_A',
        'Z_noise_after_A', 'I_before', 'I_after', 'dF_before', 'dF_after', 'kind' (str, see classify_vp) plus
        the classify_vp side keys ('sts', 'z_action', ...). Private: '_t' (ms), '_Z' (A), '_U' (V),
        '_I' (current unit), '_F' (Hz) as np.ndarray (n,) or None, '_lock' (dict of lock-in arrays),
        '_fbwin' (tuple of 4 floats, ms)."""
    txt = open(path, encoding="utf-8", errors="replace").read()
    hdr, _, rest = txt.partition("#C Data Table")
    rest = rest.split("\n", 1)[1] if "\n" in rest else ""   # skip "  :: data=" remainder
    g = lambda rx, cast=float: (lambda m: cast(m.group(1)) if m else None)(re.search(rx, hdr))
    vp = {"type": "gvp", "name": os.path.basename(path).replace("-VP.vpdata", ""), "file": os.path.basename(path)}
    vp["t"] = parse_vp_date(re.search(r"::\s*date=(.*)", hdr).group(1)) if re.search(r"::\s*date=(.*)", hdr) else None
    vp["X0"], vp["Y0"] = g(r"X0=(\S+) Ang"), g(r"Y0=(\S+) Ang")
    vp["XS"], vp["YS"], vp["ZS"] = g(r"XS=(\S+) Ang"), g(r"YS=(\S+) Ang"), g(r"ZS=(\S+) Ang")
    vp["iXS"], vp["iYS"] = g(r"iXS=(-?\d+) Pix", int), g(r"iYS=(-?\d+) Pix", int)
    vp["fb_bias_V"], vp["fb_current_nA"] = g(r"Bias=(\S+) V,"), g(r"Current=(\S+) nA")
    vp["N"] = g(r"N=(\d+)", int)

    # columns
    m = re.search(r"^#C Index\t(.*)$", rest, re.M)
    cols = [c.strip().strip('"').strip() for c in m.group(1).split("\t")] if m else []
    names = ["Index"] + [re.sub(r"\s*\(.*\)$", "", c).strip() for c in cols]
    rows = vp_numeric_rows(rest.splitlines()) if m else []
    data = np.loadtxt(rows, ndmin=2) if rows else np.zeros((0, 0))
    ch = {}
    for i, n in enumerate(names):
        if i < data.shape[1] and n not in ch:      # first occurrence (Time-Mon appears twice)
            ch[n] = data[:, i]
    cunits = dict(zip(names[1:], [(re.search(r"\(([^)]*)\)\s*$", c) or [None, ""])[1] for c in cols]))
    vp_apply_aliases(ch, cunits)
    vp["current_unit"] = cunits.get("Current", "nA")
    vp["channels"] = [n for n in ch if n not in ("Index", "Block-Start-Index")]

    # vector header list appendix: k, time(ms), dt(ms), X, Y, Z, t
    app = rest.split("START OF HEADER LIST APPENDIX")[-1] if "START OF HEADER LIST APPENDIX" in rest else ""
    hl = []
    for l in app.splitlines():
        if l.startswith("#C") or not l.startswith("#"):
            continue
        try:
            hl.append([float(v) for v in l[1:].split()])
        except ValueError:
            pass
    hl = np.array(hl) if hl else np.zeros((0, 7))

    t = ch.get("Time-Mon", np.arange(data.shape[0], dtype=float))
    # bias axis: prefer commanded "Bias" -- "Bias-Mon" is the monitored bias incl. lock-in modulation (wiggle)
    Z, U, I, F = ch.get("ZS-Topo"), ch.get("Bias", ch.get("Bias-Mon")), ch.get("Current"), ch.get("dFrequency")
    vp["duration_s"] = float((t[-1] - t[0]) / 1000.0) if t.size else 0.0

    # sections from header list (vector k runs from hl[k-1].time to hl[k].time)
    secs = []
    for k in range(1, hl.shape[0]):
        t0, t1 = hl[k - 1, 1], hl[k, 1]
        if t1 <= t0:
            continue
        sel = (t >= t0) & (t <= t1)
        sec = {"k": k, "dt_ms": float(t1 - t0), "dZ_A": float(hl[k, 5] - hl[k - 1, 5]),
               "z_start": float(hl[k - 1, 5]), "z_end": float(hl[k, 5]), "t0_ms": float(t0), "t1_ms": float(t1),
               "dX_A": float(hl[k, 3] - hl[k - 1, 3]), "dY_A": float(hl[k, 4] - hl[k - 1, 4])}
        if U is not None and sel.any():
            sec["U_V"] = float(np.median(U[sel]))
            us = U[sel]
            n5 = max(1, len(us) // 20)
            sec["U0_V"], sec["U1_V"] = float(np.median(us[:n5])), float(np.median(us[-n5:]))
        if I is not None and sel.any():
            sec["Imax_nA"] = float(np.max(np.abs(I[sel])))
        secs.append(sec)
    vp["sections"] = secs

    z0 = vp["ZS"] if vp["ZS"] is not None else (float(Z[0]) if Z is not None and Z.size else 0.0)
    if Z is not None and Z.size:
        vp["dZ_min_A"] = float(np.min(Z) - z0)
        vp["dZ_max_A"] = float(np.max(Z) - z0)
        vp["dZ_end_A"] = float(Z[-1] - z0)
    if U is not None and U.size:
        vp["U_min_V"], vp["U_max_V"] = float(np.min(U)), float(np.max(U))
    if I is not None and I.size:
        vp["Imax_nA"] = float(np.max(np.abs(I)))
    if F is not None and F.size:
        vp["dF_min_Hz"], vp["dF_max_Hz"] = float(np.min(F)), float(np.max(F))
    # Operator's primary readout: Z with feedback ON before (first vector, pc00) vs after (last vector) the action.
    # dZ_fb > 0: tip sits higher at same current -> apex got longer/blunter (picked up material) or pile-up at the spot;
    # dZ_fb < 0: apex lost material / sharper-shorter or a well remains. Also compare noise/current/dF in both windows.
    if Z is not None and Z.size and hl.shape[0] >= 3:
        def win(t0, t1, frac=1.0):
            """Select the trailing fraction of a time window of the GVP trace.

            Args:
                t0 (float): window start in ms (Time-Mon).
                t1 (float): window end in ms.
                frac (float, optional): fraction of the window (from its end) to use. Defaults to 1.0.

            Returns:
                np.ndarray, shape (n,), bool | None: sample mask, None if fewer than 5 samples."""
            sel = (t >= t1 - frac * (t1 - t0)) & (t <= t1)
            return sel if sel.sum() >= 5 else None
        a = win(hl[0, 1], hl[1, 1])                  # first vector (FB on)
        # last vector (FB on): data after the last header-list entry (the list ends at the START of the final vector)
        b = win(hl[-1, 1], float(t[-1]), frac=0.6)   # last 60%: skip settling transient
        if a is not None and b is not None:
            vp["Z_fb_before_A"], vp["Z_fb_after_A"] = float(np.median(Z[a])), float(np.median(Z[b]))
            vp["_fbwin"] = (float(t[a][0]), float(t[a][-1]), float(t[b][0]), float(t[b][-1]))
            vp["dZ_fb_A"] = vp["Z_fb_after_A"] - vp["Z_fb_before_A"]
            vp["Z_noise_before_A"], vp["Z_noise_after_A"] = robust_sigma(Z[a]), robust_sigma(Z[b])
            for nm, arr in (("I", I), ("dF", F)):
                if arr is not None:
                    vp[f"{nm}_before"], vp[f"{nm}_after"] = float(np.median(arr[a])), float(np.median(arr[b]))
    vp["_t"], vp["_Z"], vp["_U"], vp["_I"], vp["_F"] = t, Z, U, I, F
    # dI/dV lock-in channels only: X, Y, Mag (=R); not DC / Phase / *-pass
    vp["_lock"] = {k: c for k, c in ch.items() if re.search(r"LockIn-(X|Y|Mag|R)$", k)}
    vp["kind"] = classify_vp(vp)
    return vp


# older GXSM (SR-MK2 era) .vpdata column names -> current names (operator note 2026-11-24). Only applied if the
# current name is not present. Units are kept (old current 'ADC0-I' is in V = raw preamp output).
VP_ALIASES = [("Time", "Time-Mon"), ("Zmon", "ZS-Topo"), ("ADC0-I", "Current"), ("Umon", "Bias-Mon"),
              ("PLL Exci Frq LP", "dFrequency"), ("PLL Exci Frq", "dFrequency"), ("McBSP Freq", "dFrequency"),
              ("LockIn1stA", "LockIn-X"), ("LockIn A-1st", "LockIn-X"), ("LockIn1stB", "LockIn-Y"), ("LockIn B-1st", "LockIn-Y")]
NUMERIC_LINE = re.compile(r"^\s*[-+]?(\d|\.\d)")


def vp_numeric_rows(lines):
    """Keep only the numeric data rows of a .vpdata file.

    Data rows only (older headers contain multi-line comments like 'Session Date: ...' and lone quotes).

    Args:
        lines (Iterable[str]): file lines.

    Returns:
        list[str]: lines starting with a number."""
    return [l for l in lines if NUMERIC_LINE.match(l)]


def vp_apply_aliases(ch, units=None):
    """Map old (SR-MK2 era) .vpdata column names onto the current names (VP_ALIASES), in place.

    Only applied if the current name is missing. An absolute PLL frequency is converted to a shift vs. the start.

    Args:
        ch (dict[str, np.ndarray]): column label -> data (modified in place).
        units (dict[str, str] | None, optional): column label -> unit (modified in place). Defaults to None.

    Returns:
        dict[str, np.ndarray]: ch."""
    for old, new in VP_ALIASES:
        if old in ch and new not in ch:
            ch[new] = np.asarray(ch[old], dtype=float)
            if units is not None:
                units[new] = units.get(old, "")
            if new == "dFrequency" and ch[new].size and abs(np.median(ch[new])) > 1000:
                n5 = max(1, ch[new].size // 20)              # absolute PLL frequency -> shift vs. start
                ch[new] = ch[new] - np.median(ch[new][:n5])
    return ch


def read_vpdata_dict(path):
    """Read all columns of a .vpdata file into dicts.

    .vpdata -> ({label: column}, {label: unit}) -- same convention as Percy-P0/KPT/plot_vp.py:
    labels/units from the quoted '#C Index' header ("  ZS-Topo (A)" -> label 'ZS-Topo', unit '(A)'), first column 'i'.

    Args:
        path (str): .vpdata file path.

    Returns:
        tuple[dict[str, np.ndarray], dict[str, str]]: (data, unit): label -> column array shape (n,), float;
        label -> unit string (stored without the parentheses, e.g. 'A'). Old column names are aliased."""
    labels, units = ["i"], ["1"]
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if line.startswith("#C Index"):
                for h in re.findall(r'"([^"]*)"', line):
                    m = re.match(r"^\s*(.*?)\s*(?:\(([^)]*)\))?\s*$", h)     # 'PLL Exci Frq LP (Hz)' -> name, unit
                    labels.append(m.group(1)); units.append(m.group(2) or "")
                break
    with open(path, encoding="utf-8", errors="replace") as fh:
        rows = vp_numeric_rows(fh.read().splitlines())
    cols = np.transpose(np.loadtxt(rows, ndmin=2)) if rows else np.zeros((0, 0))
    data, unit = {}, {}
    for l, u, c in zip(labels, units, cols):
        if l not in data:                       # Time-Mon appears twice (x-map) -> keep first
            data[l], unit[l] = c, u
    vp_apply_aliases(data, unit)
    return data, unit


def is_tip_tune(vp):
    """Tell whether a GVP action is a controlled tip tune (Z dip).

    Controlled tip tune: Z driven down and up only (no bias pulse, no lateral move).

    Args:
        vp (dict): GVP record from load_vp() / attach_log().

    Returns:
        bool: True if Z went down by more than 0.5 A, it is no dF(z)/I(z) spectroscopy, no bias pulse and no
        section moved laterally by 0.5 A or more."""
    if vp.get("dZ_min_A") is None or vp["dZ_min_A"] >= -0.5:
        return False
    if (vp.get("z_action") or {}).get("type") in ("dFz", "Iz"):
        return False
    if "bias-pulse" in vp.get("kind", ""):
        return False
    return all(abs(sc.get("dX_A", 0)) < 0.5 and abs(sc.get("dY_A", 0)) < 0.5 for sc in vp.get("sections", []))


def fresh_image(scan, maxpix=320):
    """Flattened image of the freshly scanned region of a scan.

    Flattened image of the FRESH region only (scanned rows, SLS window): dF for constant-height AFM, else topo.
    returns (img, row0, col0, step) or None

    Args:
        scan (dict): scan record (uses '_rows', '_cols', '_chans', '_topo', 'mode', 'nx').
        maxpix (int, optional): maximum image size per axis after subsampling. Defaults to 320.

    Returns:
        tuple | None: (img, row0, col0, step): img (np.ndarray, 2D, float, A or Hz, subsampled by step),
        row0 / col0 (int, pixel origin of the crop in the full scan), step (int, subsampling factor);
        None if fewer than 8 fresh rows."""
    rows = scan["_rows"]
    if rows.sum() < 8:
        return None
    c0, c1 = scan.get("_cols", (0, scan["nx"]))
    r_idx = np.where(rows)[0]
    r0, r1 = int(r_idx[0]), int(r_idx[-1]) + 1
    if scan.get("mode") == "CH-AFM":
        fc = pick_channel(scan["_chans"], "dFreq")
        _, z, _, _ = read_field(scan["_chans"][fc])
    else:
        z = scan["_topo"]
    crop = np.asarray(z[r0:r1, c0:c1], dtype=float)
    _, zl = plane_and_line_flatten(crop)
    step = max(1, int(math.ceil(max(zl.shape) / maxpix)))
    return zl[::step, ::step], r0, c0, step


def assess_outcome(v, before, after, covers_after):
    """Suggest the outcome of a tip action by comparing the scans before and after.

    Suggested outcome of a tip action from before/after scans (operator criteria: double tip = feature doubling /
    shadows; dF toward 1..2 Hz; noise/streaks secondary). A SUGGESTION for the operator to confirm/correct.

    Args:
        v (dict): GVP record of the (last) action.
        before (dict | None): scan record before the action.
        after (dict | None): scan record after the action.
        covers_after (bool): True if the after scan images the action site.

    Returns:
        dict: 'label' (str: 'improved', 'worse', 'mixed', 'improved?', 'worse?', 'unchanged' or 'unknown'),
        'reasons' (list[str]); if the after scan is elsewhere also 'moved_away' (bool) and 'distance_A'
        (float | None, distance of the site from the after-scan centre)."""
    res = {"label": "unknown", "reasons": []}
    if before is None or after is None:
        res["reasons"].append("no before/after scan")
        return res
    w = vp_world_xy(v)
    if not covers_after:
        dist = math.hypot(w[0] - after["offsetx"], w[1] - after["offsety"]) if w else None
        res["moved_away"] = True
        res["distance_A"] = dist
        off0 = abs(after["offsetx"]) < 1 and abs(after["offsety"]) < 1 and not (abs(before["offsetx"]) < 1 and abs(before["offsety"]) < 1)
        res["reasons"].append(("offset reset to 0/0, " if off0 else "") +
                              (f"after-scan elsewhere ({dist:.0f} A from site)" if dist is not None else "after-scan elsewhere") +
                              " -- different area, compare with care")
    qb, qa = before.get("quality", {}), after.get("quality", {})
    tipbad = lambda f: f.startswith(("double-tip", "shadow", "asymmetric-tip"))
    dtb = any(tipbad(f) for f in before.get("flags", []))
    dta = any(tipbad(f) for f in after.get("flags", []))
    verdict = []
    if dta and not dtb:
        verdict.append(("worse", "double tip appeared (feature doubling)"))
    if dtb and not dta:
        verdict.append(("improved", "double tip gone"))
    afm = before.get("mode") == "CH-AFM" or after.get("mode") == "CH-AFM"
    fb, fa = qb.get("dF_median_Hz"), qa.get("dF_median_Hz")
    if not afm and fb is not None and fa is not None and math.isfinite(fb) and math.isfinite(fa):
        if abs(fa) < abs(fb) - 0.5:
            verdict.append(("improved", f"dF {fb:.1f} -> {fa:.1f} Hz (toward 1-2 Hz)"))
        elif abs(fa) > abs(fb) + 0.5:
            verdict.append(("worse", f"dF {fb:.1f} -> {fa:.1f} Hz"))
        else:
            res["reasons"].append(f"dF unchanged ({fb:.1f} -> {fa:.1f} Hz)")
    nb, na = qb.get("noise_x_A"), qa.get("noise_x_A")
    if not afm and nb and na and nb > 0.005:
        r = na / nb
        if r > 1.5:
            verdict.append(("worse?", f"noise x{r:.1f}"))
        elif r < 0.67:
            verdict.append(("improved?", f"noise x{r:.2f}"))
    if any(f.startswith(("streaky", "tip-change")) for f in after.get("flags", [])):
        res["reasons"].append("after-scan has streaks / tip changes")
    lab = [x[0] for x in verdict]
    if "worse" in lab and "improved" in lab:
        res["label"] = "mixed"
    elif "worse" in lab:
        res["label"] = "worse"
    elif "improved" in lab:
        res["label"] = "improved"
    elif "worse?" in lab:
        res["label"] = "worse?"
    elif "improved?" in lab:
        res["label"] = "improved?"
    else:
        res["label"] = "unchanged"
    res["reasons"] = [x[1] for x in verdict] + res["reasons"]
    return res


def plot_before_after(g, before, after, path):
    """Plot before | after thumbnails of an intervention, GVP sites marked.

    Before | after thumbnails of an intervention (one or more GVP actions), GVP sites marked.

    Args:
        g (dict): intervention group (uses 'gvps', list of GVP records).
        before (dict | None): scan record before.
        after (dict | None): scan record after.
        path (str): output PNG path.

    Returns:
        str: path."""
    import matplotlib.pyplot as plt
    fig, axs = plt.subplots(1, 2, figsize=(6.4, 3.4))
    for ax, sc, lab in ((axs[0], before, "before"), (axs[1], after, "after")):
        ax.set_xticks([]); ax.set_yticks([])
        if sc is None:
            ax.text(0.5, 0.5, f"no {lab} scan", ha="center", va="center", transform=ax.transAxes); continue
        fi = fresh_image(sc)
        if fi is None:
            ax.text(0.5, 0.5, f"{sc['name']}: no fresh data", ha="center", va="center", transform=ax.transAxes, fontsize=7); continue
        img, r0, c0, st = fi
        ax.imshow(img, cmap="gray" if sc.get("mode") == "CH-AFM" else "afmhot",
                  vmin=np.percentile(img, 1), vmax=np.percentile(img, 99.5), interpolation="nearest")
        note = ""
        for v in g["gvps"]:
            w = vp_world_xy(v)
            px = world_to_pixel(sc, *w) if w else None
            if px and r0 <= px[1] < r0 + img.shape[0] * st and c0 <= px[0] < c0 + img.shape[1] * st:
                ax.plot((px[0] - c0) / st, (px[1] - r0) / st, "c+", ms=11, mew=1.5)
            elif w:
                cx = sc["offsetx"]; cy = sc["offsety"]
                note = f"site not in view ({math.hypot(w[0] - cx, w[1] - cy):.0f} A from frame centre)"
        q = sc["quality"]
        if sc.get("mode") == "CH-AFM":
            qs = f"CH-AFM dF contrast {q.get('afm_contrast_Hz', float('nan')):.1f} Hz"
        else:
            qs = f"noise {q.get('noise_x_A', float('nan')):.3f} A, dF {q.get('dF_median_Hz', float('nan')):.1f} Hz"
        ax.set_title(f"{lab}: {sc['name'][-6:]} {fmt_time(sc['t_start'])[5:16]}\n{sc['rangex']:.0f} A, {qs}", fontsize=6.5)
        if note:
            ax.set_xlabel(note, fontsize=6)
    fig.tight_layout(); fig.savefig(path, dpi=100); plt.close(fig)
    return path


def plot_tip_tune(vp, folder, path):
    """Plot ZS-Topo(Time-Mon) of a tip-tune GVP run.

    Small ZS-Topo(Time-Mon) plot as in the GXSM GVP view, with FB-on windows and dZ_fb.

    Args:
        vp (dict): GVP record (uses 'file', 'name', 't', '_fbwin', 'dZ_fb_A', 'Z_fb_before_A', 'Z_fb_after_A',
            'recipe', 'kind').
        folder (str): data folder containing vp['file'].
        path (str): output PNG path.

    Returns:
        str | None: path, or None if the file has no ZS-Topo / Time-Mon columns."""
    import matplotlib.pyplot as plt
    d, u = read_vpdata_dict(os.path.join(folder, vp["file"]))
    if "ZS-Topo" not in d or "Time-Mon" not in d:
        return None
    fig, ax = plt.subplots(figsize=(4.6, 2.8))
    ax.plot(d["Time-Mon"], d["ZS-Topo"], "k-", lw=0.7)
    w = vp.get("_fbwin")
    if w and vp.get("dZ_fb_A") is not None:
        for (t0, t1), z, c in (((w[0], w[1]), vp["Z_fb_before_A"], "tab:blue"), ((w[2], w[3]), vp["Z_fb_after_A"], "tab:red")):
            ax.axvspan(t0, t1, color=c, alpha=0.15)
            ax.hlines(z, d["Time-Mon"][0], d["Time-Mon"][-1], colors=c, lw=0.6, linestyles="--")
        ax.text(0.02, 0.04, f"dZ_fb {vp['dZ_fb_A']:+.2f} A  (FB on: before / after)", transform=ax.transAxes, fontsize=7)
    rc = vp.get("recipe")
    sub = f"dip {rc['dip_depth_A']:+.1f} A, ramp {rc['ramp_time_s']:.0f} s, contact {rc['contact_bias_V']:+.2f} V" if rc else vp.get("kind", "")[:60]
    ax.set_title(f"GVP ZS-Topo(Time-Mon)  {vp['name']}\n{fmt_time(vp['t'])}  {sub}", fontsize=7)
    ax.set_xlabel(f"Time-Mon in {u.get('Time-Mon', 'ms')}", fontsize=7)
    ax.set_ylabel(f"ZS-Topo in {u.get('ZS-Topo', 'A')}", fontsize=7)
    ax.tick_params(labelsize=6); ax.grid(True, alpha=0.4)
    fig.tight_layout(); fig.savefig(path, dpi=110); plt.close(fig)
    return path


def sts_sweeps(vp):
    """Find the STS bias sweeps of a GVP run.

    STS: bias ramps (|dU| >= 0.1 V over >= 0.5 s) at FIXED Z (|dZ| < 0.2 A in the section).
    Note: the code requires a section duration >= 1000 ms. Programs with a Z dip (tip actions) yield no sweeps.

    Args:
        vp (dict): GVP record (uses 'sections', 'dZ_min_A').

    Returns:
        list[dict]: the qualifying section dicts (see load_vp 'sections')."""
    out = []
    if (vp.get("dZ_min_A") or 0) < -0.5:        # programs with a Z dip are tip actions, their bias steps are no STS
        return out
    for sc in vp.get("sections") or []:
        if "U0_V" in sc and abs(sc["U1_V"] - sc["U0_V"]) >= 0.1 and sc["dt_ms"] >= 1000 and abs(sc["dZ_A"]) < 0.2:
            out.append(sc)
    return out


def sts_step(vp, sw):
    """Find the strongest dI/dV step in the lock-in channels of STS sweeps.

    Strongest dI/dV step (e.g. Ag(111)/Au(111)/Cu(111) surface-state onset) from the lock-in channel(s):
    sweep-averaged signal binned in bias, position of max |slope|, step height vs. noise. None if not significant.

    Args:
        vp (dict): GVP record (uses '_t' (ms), '_U' (V), '_lock' (dict channel -> np.ndarray)).
        sw (list[dict]): sweep sections from sts_sweeps().

    Returns:
        dict | None: 'U_V' (float, bias of the step in V), 'channel' (str), 'snr' (float, step / noise > 8),
        'step' (float, step height in lock-in units); None if no significant step."""
    t, U, L = vp.get("_t"), vp.get("_U"), vp.get("_lock") or {}
    if U is None or not L:
        return None
    sel = np.zeros(len(t), bool)
    for sc in sw:
        sel |= (t >= sc["t0_ms"]) & (t <= sc["t1_ms"])
    best = None
    for k, y in L.items():
        u, v = U[sel], y[sel]
        if len(u) < 200:
            continue
        edges = np.linspace(u.min(), u.max(), 81)
        idx = np.digitize(u, edges) - 1
        m = np.array([np.median(v[idx == i]) if np.any(idx == i) else np.nan for i in range(80)])
        ok = np.isfinite(m)
        if ok.sum() < 40:
            continue
        uc = 0.5 * (edges[1:] + edges[:-1])
        m = np.interp(uc, uc[ok], m[ok])
        g = np.gradient(np.convolve(m, np.ones(3) / 3, mode="same"))
        i = int(np.argmax(np.abs(g[3:-3]))) + 3
        lo, hi = max(0, i - 12), min(80, i + 12)
        step = abs(np.median(m[i + 3:hi]) - np.median(m[lo:i - 2])) if hi - i > 4 and i - lo > 4 else 0.0
        noise = robust_sigma(np.diff(m)) + 1e-30
        snr = step / noise
        if snr > 8 and (best is None or snr > best["snr"]):
            best = {"U_V": float(uc[i]), "channel": k, "snr": float(snr), "step": float(step)}
    return best


def plot_sts(vp, folder, path):
    """Plot STS sweeps: I(V) and dI/dV per sweep.

    STS: I(V) and dI/dV (lock-in channel if recorded, else smoothed numerical derivative) per sweep.
    Adds 'sts_warnings' (list[str]) to vp if a lock-in channel rails (> 20 % of samples at the extremes).

    Args:
        vp (dict): GVP record (uses 'file', 'name', 't', 'sts').
        folder (str): data folder containing vp['file'].
        path (str): output PNG path.

    Returns:
        str | None: path, or None if no bias or current column."""
    import matplotlib.pyplot as plt
    d, u = read_vpdata_dict(os.path.join(folder, vp["file"]))
    ub = "Bias" if "Bias" in d else ("Bias-Mon" if "Bias-Mon" in d else None)   # commanded bias, no modulation
    if ub is None or "Current" not in d:
        return None
    t = d.get("Time-Mon", np.arange(len(d[ub]), dtype=float))
    # lock-in: X (phase-sensitive, signed -- best for filtering if the phase is set right) and Mag/R (magnitude);
    # plot both when recorded (twin axes, units differ), raw faint + light Savitzky-Golay smoothing
    kx = next((k for k in d if "LockIn-X" in k), None)
    km = next((k for k in d if ("LockIn-Mag" in k or "LockIn-R" in k) and "pass" not in k), None)
    try:
        from scipy.signal import savgol_filter
    except ImportError:
        savgol_filter = None
    def smooth(y):
        """Light Savitzky-Golay smoothing (unchanged if scipy is missing or y is short).

        Args:
            y (np.ndarray, shape (n,), float): signal.

        Returns:
            np.ndarray, shape (n,), float: smoothed signal."""
        if savgol_filter is None or len(y) < 31:
            return y
        return savgol_filter(y, max(11, (len(y) // 60) | 1), 3)
    lks = [k for k in (kx, km) if k]
    fig, axs = plt.subplots(1, 1 + max(1, len(lks)), figsize=(3.6 * (1 + max(1, len(lks))), 2.9))
    a1, lax = axs[0], list(axs[1:])
    def railing(y):
        """Fraction of samples at the extremes (lock-in overload / railing).

        Args:
            y (np.ndarray, shape (n,), float): lock-in signal.

        Returns:
            float: fraction (0..1) of samples within 2 % of min or max; 0.0 for short or constant signals."""
        if len(y) < 50 or np.ptp(y) <= 0:
            return 0.0
        lo, hi = np.min(y), np.max(y); e = 0.02 * (hi - lo)
        return float(np.mean((y < lo + e) | (y > hi - e)))
    cols = ["tab:blue", "tab:red", "tab:green", "tab:orange", "tab:purple", "tab:brown"]
    for i, sc in enumerate(vp["sts"][:6]):
        sel = (t >= sc["t0_ms"]) & (t <= sc["t1_ms"])
        U, I = d[ub][sel], d["Current"][sel]
        c = cols[i % 6]
        a1.plot(U, I, ".", ms=0.8, color=c, alpha=0.35)
        a1.plot(U, smooth(I), "-", lw=0.8, color=c, label=f"{sc['U0_V']:+.2f}->{sc['U1_V']:+.2f}V")
        if lks:
            for ax, k in zip(lax, lks):
                ax.plot(U, d[k][sel], ".", ms=0.6, color=c, alpha=0.2)
                ax.plot(U, smooth(d[k][sel]), "-", lw=0.8, color=c)
        elif len(U) > 50 and savgol_filter is not None:
            w = max(11, (len(U) // 50) | 1)
            Is, Us = savgol_filter(I, w, 3), savgol_filter(U, w, 3)
            lax[0].plot(Us, np.gradient(Is, Us), "-", lw=0.7, color=c)
    if lks:
        for ax, k in zip(lax, lks):
            r = railing(d[k])
            ax.set_ylabel(f"{k} in {u.get(k, '')}", fontsize=7)
            if r > 0.2:
                ax.set_title(f"{k}: {100 * r:.0f}% at extremes -- saturated/railing? (check sensitivity/phase)", fontsize=6, color="tab:red")
                vp.setdefault("sts_warnings", []).append(f"{k} railing {100 * r:.0f}%")
    else:
        lax[0].set_ylabel("dI/dV (numerical, smoothed) nA/V", fontsize=7)
    a1.set_xlabel(f"{ub} in V", fontsize=7); a1.set_ylabel("Current in nA", fontsize=7)
    for ax in lax:
        ax.set_xlabel(f"{ub} in V", fontsize=7)
    for a in [a1] + lax:
        a.tick_params(labelsize=6); a.grid(True, alpha=0.4)
    a1.legend(fontsize=5)
    fig.suptitle(f"STS  {vp['name']}  {fmt_time(vp['t'])}  Z fixed", fontsize=7)
    fig.tight_layout(); fig.savefig(path, dpi=110); plt.close(fig)
    return path


def z_action_type(vp):
    """Classify the Z action of a GVP run: tip crash, dF(z) or I(z) spectroscopy.

    Distinguish Z actions: controlled tip crash (dip BELOW the feedback height, current saturates) vs
    dF(z) force-distance spectroscopy (retract first = 'start high up', slow approach down to ~FB height, pA current).
    z_ref = Z at end of the first (feedback on) vector.

    Args:
        vp (dict): GVP record (uses 'sections', 'Imax_nA', '_F', '_t', '_Z', '_I').

    Returns:
        dict | None: None without at least 2 sections or a downward ramp (dZ < -1 A); else 'type' (str:
        'crash', 'dFz' or 'Iz'), 'z_ref_A', 'bottom_rel_A', 'start_above_A', 'ramp_dZ_A' (float, A),
        'ramp_s' (float, s), 'ramp_Imax_nA' (float), 'ramp_k' (int, section index of the main ramp); for 'dFz'
        also 'dF_min_Hz', 'dF_max_Hz' and optional 'hysteresis_Hz' (float, rms approach/retract difference)
        and 'end_event' (str, unintended Z drop / current at the end)."""
    secs = vp.get("sections") or []
    if len(secs) < 2 or "z_end" not in secs[0]:
        return None
    # reference height: programmed retract as first vector ("start high up", constant height) -> start Z;
    # otherwise end of the first (feedback-on) vector, which may include feedback settling
    zr = secs[0]["z_start"] if secs[0]["dZ_A"] > 1.0 else secs[0]["z_end"]
    ramps = [sc for sc in secs if sc["dZ_A"] < -1.0]           # approach ramps (downward) only
    if not ramps:
        return None
    main = max(ramps, key=lambda sc: sc["dt_ms"])
    bottom = min(main["z_start"], main["z_end"]) - zr
    pre_top = max([sc["z_end"] for sc in secs if sc["k"] < main["k"]] + [zr]) - zr
    ramp_I = main.get("Imax_nA", 0.0)
    res = {"z_ref_A": zr, "bottom_rel_A": bottom, "start_above_A": pre_top, "ramp_dZ_A": main["dZ_A"],
           "ramp_s": main["dt_ms"] / 1000.0, "ramp_Imax_nA": ramp_I, "ramp_k": main["k"]}
    F, t = vp.get("_F"), vp.get("_t")
    # a crash needs contact: ramp current saturating, or going below FB height WITH substantial current
    if F is None:
        # no frequency channel (older STM data): low current on the ramp = I(z) spectroscopy, contact = crash
        res["type"] = "crash" if (ramp_I > 1.0 or (vp.get("Imax_nA") or 0) > 1.0) else "Iz"
        return res
    if ramp_I > 1.0 or (bottom < -1.5 and (vp.get("Imax_nA") or 0) > 0.5):
        res["type"] = "crash"
        return res
    res["type"] = "dFz"
    sel = (t >= main["t0_ms"]) & (t <= main["t1_ms"])
    res["dF_min_Hz"], res["dF_max_Hz"] = float(F[sel].min()), float(F[sel].max())
    # approach/retract hysteresis (tip stability during the measurement): rms dF difference on common Z
    nxt = next((sc for sc in secs if sc["k"] == main["k"] + 1 and abs(sc["dZ_A"]) > 1.0), None)
    Zd = vp.get("_Z")
    if nxt is not None and Zd is not None:
        s2 = (t >= nxt["t0_ms"]) & (t <= nxt["t1_ms"])
        za, fa, zb, fb = Zd[sel], F[sel], Zd[s2], F[s2]
        lo, hi = max(za.min(), zb.min()), min(za.max(), zb.max())
        if hi - lo > 2.0 and len(za) > 20 and len(zb) > 20:
            grid = np.linspace(lo, hi, 60)
            ia, ib = np.argsort(za), np.argsort(zb)
            fa_g = np.interp(grid, za[ia], fa[ia]); fb_g = np.interp(grid, zb[ib], fb[ib])
            res["hysteresis_Hz"] = float(np.sqrt(np.mean((fa_g - fb_g) ** 2)))
    # unintended events after the measurement: Z below FB height or current saturation at the end
    Z, I = vp.get("_Z"), vp.get("_I")
    tail = t >= t[-1] - 0.1 * (t[-1] - t[0])
    msg = []
    if Z is not None and Z[tail].min() - zr < -2.0:
        msg.append(f"Z went {Z[tail].min() - zr:+.1f}A below FB height")
    if I is not None and np.abs(I[tail]).max() > 1.0:
        msg.append(f"current {np.abs(I[tail]).max():.2g}nA")
    if msg:
        res["end_event"] = "unintended? " + ", ".join(msg)
    return res


def plot_dfz(vp, folder, path):
    """Plot a dF(z) force-distance curve.

    dF(z) force-distance curve: approach (main ramp) and following retract, Z relative to FB height.

    Args:
        vp (dict): GVP record (uses 'file', 'name', 't', 'sections', 'z_action').
        folder (str): data folder containing vp['file'].
        path (str): output PNG path.

    Returns:
        str | None: path, or None if the file has no dFrequency / ZS-Topo columns."""
    import matplotlib.pyplot as plt
    zt = vp.get("z_action") or {}
    d, u = read_vpdata_dict(os.path.join(folder, vp["file"]))
    if "dFrequency" not in d or "ZS-Topo" not in d:
        return None
    t, Z, F = d["Time-Mon"], d["ZS-Topo"], d["dFrequency"]
    secs = vp["sections"]
    k = zt.get("ramp_k")
    fig, ax = plt.subplots(figsize=(4.6, 2.9))
    for sc, col, lab in ((next((x for x in secs if x["k"] == k), None), "tab:blue", "approach"),
                         (next((x for x in secs if x["k"] == (k or 0) + 1), None), "tab:red", "retract")):
        if sc is None:
            continue
        sel = (t >= sc["t0_ms"]) & (t <= sc["t1_ms"])
        ax.plot(Z[sel] - zt.get("z_ref_A", 0), F[sel], ".", ms=1.2, color=col, label=lab)
    ax.set_xlabel("Z rel. to feedback height in A", fontsize=7)
    ax.set_ylabel(f"dFrequency in {u.get('dFrequency', 'Hz')}", fontsize=7)
    ax.set_title(f"dF(z)  {vp['name']}  {fmt_time(vp['t'])}" + (f"\nEND: {zt['end_event']}" if zt.get("end_event") else ""), fontsize=7)
    ax.tick_params(labelsize=6); ax.grid(True, alpha=0.4); ax.legend(fontsize=6)
    fig.tight_layout(); fig.savefig(path, dpi=110); plt.close(fig)
    return path


def classify_vp(vp):
    """Heuristic label of a GVP action.

    Heuristic label of a GVP action -- to be refined with operator feedback.
    Recognises STS sweeps (with hysteresis and dI/dV step), bias pulses / holds, I(z) and dF(z) spectroscopy,
    Z dips (controlled tip crash), bias sweeps, Z moves and time spectroscopy.
    Side effects: sets vp['sts'], vp['z_action'] and, if found, vp['sts_hysteresis'] and vp['sts_step'].

    Args:
        vp (dict): GVP record from load_vp() (before 'kind' is set).

    Returns:
        str: comma separated description, e.g. 'Z-dip (controlled tip crash) -3.0A @+0.10V ramp 2.0s, ...'."""
    u0 = vp.get("fb_bias_V") or 0.0
    parts = []
    dzmin, dzmax = vp.get("dZ_min_A"), vp.get("dZ_max_A")
    umin, umax = vp.get("U_min_V"), vp.get("U_max_V")
    secs = vp.get("sections", [])
    sw = sts_sweeps(vp)
    vp["sts"] = sw
    if sw:
        lo = min(min(x["U0_V"], x["U1_V"]) for x in sw); hi = max(max(x["U0_V"], x["U1_V"]) for x in sw)
        lock = any("LockIn" in c for c in vp.get("channels", []))
        parts.append(f"STS bias sweep {lo:+.2f}..{hi:+.2f}V ({len(sw)} sweep{'s' if len(sw) > 1 else ''}, "
                     f"{sum(x['dt_ms'] for x in sw) / 1000:.0f}s, Z fixed{', lock-in dI/dV' if lock else ''})")
        # STS hysteresis: first vs last sweep on the common bias range (|U| > 0.1 V) -- gap/apex change during STS
        t, U, I = vp.get("_t"), vp.get("_U"), vp.get("_I")
        if len(sw) >= 2 and U is not None and I is not None:
            a, b = sw[0], sw[-1]
            sa = (t >= a["t0_ms"]) & (t <= a["t1_ms"]); sb = (t >= b["t0_ms"]) & (t <= b["t1_ms"])
            lo2 = max(min(U[sa]), min(U[sb])); hi2 = min(max(U[sa]), max(U[sb]))
            ma = sa & (U >= lo2) & (U <= hi2) & (np.abs(U) > 0.1); mb = sb & (U >= lo2) & (U <= hi2) & (np.abs(U) > 0.1)
            if ma.sum() > 20 and mb.sum() > 20:
                ia, ib = np.median(np.abs(I[ma])), np.median(np.abs(I[mb]))
                if ia > 1e-6:
                    vp["sts_hysteresis"] = float(ib / ia)
                    parts.append(f"I(V) last/first sweep x{ib / ia:.2g}" +
                                 (" -- gap/tip changed during STS" if not (0.5 <= ib / ia <= 2.0) else ""))
        st = sts_step(vp, sw)
        if st:
            vp["sts_step"] = st
            parts.append(f"dI/dV step at {st['U_V'] * 1000:+.0f} mV ({st['channel']}, step/noise {st['snr']:.0f})")
        swk = {x["k"] for x in sw}
        secs = [x for x in secs if x["k"] not in swk]
    # bias pulses: short sections with bias far from feedback bias
    pulses = [s for s in secs if "U_V" in s and abs(s["U_V"] - u0) > 0.5 and s["dt_ms"] < 2000]
    if sw:   # in STS programs the fast jumps to sweep start/end are no pulses: only beyond the sweep range counts
        ulo = min(min(x["U0_V"], x["U1_V"]) for x in sw) - 0.2; uhi = max(max(x["U0_V"], x["U1_V"]) for x in sw) + 0.2
        pulses = [s for s in pulses if not (ulo <= s["U_V"] <= uhi)]
    holds = [s for s in secs if "U_V" in s and abs(s["U_V"] - u0) > 0.1 and s["dt_ms"] >= 2000]
    if holds and not pulses and not (dzmin is not None and dzmin < -0.5):   # 0 V contact phase of a dip is no 'hold'
        hb = max(holds, key=lambda s: s["dt_ms"])
        parts.append(f"bias-hold {hb['U_V']:+.2f}V/{hb['dt_ms']/1000:.0f}s" + (f" x{len(holds)}" if len(holds) > 1 else ""))
    if pulses:
        p = max(pulses, key=lambda s: abs(s["U_V"]))
        parts.append(f"bias-pulse {p['U_V']:+.2f}V/{p['dt_ms']:.0f}ms" + (f" x{len(pulses)}" if len(pulses) > 1 else ""))
    zt = z_action_type(vp)
    vp["z_action"] = zt
    if zt and zt["type"] == "Iz":
        parts.append(f"I(z) spectroscopy: approach {zt['ramp_dZ_A']:+.1f}A in {zt['ramp_s']:.1f}s, "
                     f"Imax {zt['ramp_Imax_nA']:.3g}{vp.get('current_unit', 'nA')} (no contact)")
        return ", ".join(parts)
    if zt and zt["type"] == "dFz":
        parts.append(f"dF(z) spectroscopy (force-distance): approach {zt['ramp_dZ_A']:+.1f}A in {zt['ramp_s']:.0f}s "
                     f"from {zt['start_above_A']:+.1f}A above FB height down to {zt['bottom_rel_A']:+.1f}A, "
                     f"dF {zt['dF_min_Hz']:.1f}..{zt['dF_max_Hz']:.1f}Hz"
                     + (f", approach/retract hysteresis {zt['hysteresis_Hz']:.2f}Hz" if "hysteresis_Hz" in zt else ""))
        if zt.get("end_event"):
            parts.append(f"END: {zt['end_event']}")
        return ", ".join(parts)
    if dzmin is not None and dzmin < -0.5:
        # the dip is the section ending at the lowest absolute Z (not just the largest downward step:
        # a final return move after a retract can be larger than the dip itself)
        zc = np.cumsum([s["dZ_A"] for s in secs]) if secs else []
        down = [(z, s) for s, z in zip(secs, zc) if s["dZ_A"] < -0.5]
        ud = ""
        if down:
            sd = min(down, key=lambda d: d[0])[1]
            ud = f" @{sd['U_V']:+.2f}V" if "U_V" in sd else ""
            ud += f" ramp {sd['dt_ms']/1000:.1f}s"
        parts.append(f"Z-dip (controlled tip crash) {dzmin:.1f}A{ud}")
    if not parts and umin is not None and (umax - umin) > 0.3:
        parts.append(f"bias-sweep {umin:+.2f}..{umax:+.2f}V")
    if not parts:
        parts.append("time-spectroscopy" if (dzmax is None or abs(dzmax) < 0.5) else f"Z-move {dzmax:+.1f}A")
    if vp.get("dZ_fb_A") is not None and any(p.startswith("Z-dip") for p in parts):
        parts.append(f"dZfb {vp['dZ_fb_A']:+.2f}A (noise {vp['Z_noise_before_A']:.2f}->{vp['Z_noise_after_A']:.2f})")
    if vp.get("Imax_nA") is not None:
        parts.append(f"Imax {vp['Imax_nA']:.3g}{vp.get('current_unit') or 'nA'}")
    return ", ".join(parts)


def vp_world_xy(vp):
    """World position of a GVP action (offset + scan coordinates).

    Assumes scan frame rotation 0 (the .vpdata header has no alpha).

    Args:
        vp (dict): GVP record (uses 'X0', 'Y0', 'XS', 'YS', A).

    Returns:
        tuple[float, float] | None: (x, y) in A, or None if the header position is missing."""
    if vp.get("X0") is None or vp.get("XS") is None:
        return None
    return vp["X0"] + vp["XS"], vp["Y0"] + vp["YS"]   # assumes scan frame rotation 0 (header has no alpha)


# --------------------------------------------------------------------------------------------- gxsm event log

# Log header: ProbeVector Write ** : (n: NNNN, slew: SLEW pts/s, S: SRCS MASK, O: VOPTIONS, rep: REPS, jrvpc:+N),
#   (dU: +-.---- V, dxzy: +-.----, +-.----, +-.---- V, da: +-.---- db: +-.---- V, dAMC: +-.---- dFMC: +-.---- Veq) VX CODE
VEC_RE = re.compile(r"n:\s*(\d+), slew:\s*([\d.]+) pts/s, S:(0x[0-9a-fA-F]+), O:(0x[0-9a-fA-F]+), rep:\s*(\d+), "
                    r"jrvpc:([+-]\d+).*?dU:\s*([+-][\d.]+) V, dxzy:\s*([+-][\d.]+),\s*([+-][\d.]+),\s*([+-][\d.]+) V"
                    r"(?:, da:\s*([+-][\d.]+) db:\s*([+-][\d.]+) V, dAMC:\s*([+-][\d.]+) dFMC:\s*([+-][\d.]+) Veq\))?\s*(.*)$")


# legacy (SR-MK2 DSP) vector format, e.g.
# (n:00751, dnx:00010, 0xe017, 0x0003, r:   0, pc:0, f:1),(dU:0.0000 mV, dxzy:0.0000, 0.0000, 0.0000 mV, dxy0:..., dP:...)
VEC_LEGACY_RE = re.compile(r"n:(\d+), dnx:(\d+), (0x[0-9a-fA-F]+), (0x[0-9a-fA-F]+), r:\s*(\d+), pc:(-?\d+), f:(\d+)\),"
                           r"\(dU:([-+\d.]+) mV, dxzy:([-+\d.]+), ([-+\d.]+), ([-+\d.]+) mV")


def parse_vector(key, val):
    """Parse one logged GVP vector row ([pcNN] line) of the gxsm event log.

    Supports the RPSPMC format (VEC_RE) and the legacy SR-MK2 DSP format (VEC_LEGACY_RE, values in mV,
    durations unknown until the execute time T is seen).

    Args:
        key (str): log key, e.g. 'ProbeVector[pc02] REP' (pc index and trailing flag are used).
        val (str): log value with the vector parameters.

    Returns:
        dict | None: None if not parseable, else 'pc' (int), 'flag' (str, e.g. '', 'SET', 'REP', 'END'),
        'n' (int, points), 'slew' (float, pts/s), 'S', 'O' (str, hex source / option masks), 'rep' (int),
        'jr' (int, jump-relative), 'dU', 'dx', 'dy', 'dz', 'da', 'db', 'dAMC', 'dFMC' (float, V / Veq),
        'vx' (str), 'dur_s' (float, s); legacy rows also 'legacy' (True) and 'w' (int, sample weight)."""
    m = VEC_RE.search(val)
    if not m:
        ml = VEC_LEGACY_RE.search(val)
        if not ml:
            return None
        n, dnx = int(ml.group(1)), int(ml.group(2))
        # durations unknown per vector (no slew): weight = samples, scaled to the run time T at execute
        return {"pc": int(re.search(r"pc(\d+)", key).group(1)), "flag": "END" if n == 0 else "",
                "n": n, "slew": 0.0, "S": ml.group(3), "O": ml.group(4), "rep": int(ml.group(5)), "jr": int(ml.group(6)),
                "dU": float(ml.group(8)) / 1000.0, "dx": float(ml.group(9)) / 1000.0, "dy": float(ml.group(10)) / 1000.0,
                "dz": float(ml.group(11)) / 1000.0, "da": 0.0, "db": 0.0, "dAMC": 0.0, "dFMC": 0.0, "vx": "",
                "legacy": True, "w": n * (dnx + 1) * max(1, int(ml.group(5)) + 1), "dur_s": 0.0}
    n, slew = int(m.group(1)), float(m.group(2))
    return {"pc": int(re.search(r"pc(\d+)", key).group(1)), "flag": key.split("]")[-1].strip(),
            "n": n, "slew": slew, "S": m.group(3), "O": m.group(4), "rep": int(m.group(5)), "jr": int(m.group(6)),
            "dU": float(m.group(7)), "dx": float(m.group(8)), "dy": float(m.group(9)), "dz": float(m.group(10)),
            "da": float(m.group(11) or 0), "db": float(m.group(12) or 0),
            "dAMC": float(m.group(13) or 0), "dFMC": float(m.group(14) or 0),
            "vx": (m.group(15) or "").strip(),          # VX CODE (extended vector opcodes) -- unused so far
            "dur_s": n / slew if slew > 0 else 0.0}


def parse_logs(paths, t_min, t_max):
    """Parse gxsm monitor event logs into time sorted events.

    GXSM monitor log (~/Ev_MonYYYY.log): '<ctime> <key> : <value> :' lines.
    Every 'ProbeVector Write' block is an action -- the vector program [pcNN] defines what the FPGA does:
      gvp          : block followed by 'VectorProbe Execute' (T= duration)
      scan_start   : block right after *StartScan (pc00 SET = move to start, pc01 fwd line, pc02 return,
                     pc03 REP line step)
      scan_update  : block rewritten while scanning (no StartScan) -- e.g. scan speed change
    Returns time sorted events: start, end(reason), save/update(file), gvp, program(kind, vectors)

    Args:
        paths (Iterable[str]): event log files (unreadable files are skipped).
        t_min (float): earliest time to keep, Unix s.
        t_max (float): latest time to keep, Unix s.

    Returns:
        list[dict]: events sorted by 't' (float, Unix s), each with 'ev' (str) in 'startup', 'shutdown',
        'coarse' (plus spm_coarse.parse_coarse fields), 'start', 'end' ('reason'), 'save' / 'update' ('file',
        'dir'), 'gvp' ('program' list[dict], 'T_ms' float | None, 'mode' str) and 'program' ('kind' str in
        'gvp', 'scan_start', 'scan_update', 'program_only'; 'program' list[dict] from parse_vector())."""
    ev, prog, prog_t = [], [], None

    def flush(kind):
        """Close the pending vector program block and append it as a 'program' event.

        Args:
            kind (str | None): program kind; None = infer ('scan_start' within 3 s after a scan start,
                'scan_update' if it has SET/REP vectors, else 'program_only').

        Returns:
            None."""
        nonlocal prog, prog_t
        if prog:
            if kind is None:
                last_start = next((e for e in reversed(ev) if e["ev"] == "start"), None)
                kind = "scan_start" if last_start and prog_t - last_start["t"] < 3 else \
                       ("scan_update" if any(v["flag"] in ("SET", "REP") for v in prog) else "program_only")
            ev.append({"ev": "program", "t": prog_t, "kind": kind, "program": prog})
        prog, prog_t = [], None

    for path in paths:
        try:
            fh = open(path, encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in fh:
            if len(line) < 30 or "GXSM-Vm-Status" in line or "HS-UpTime" in line or "Scan Progress" in line:
                continue
            t = parse_vp_date(line[:24])
            if t is None or t < t_min or t > t_max:
                continue
            key, _, val = line[25:].partition(" : ")
            key, val = key.strip(), val.strip().rstrip(":").strip()
            if prog and not key.startswith("ProbeVector[pc") and key != "VectorProbe Execute":
                flush(None)
            if key == "Monitor" and val.startswith("startup"):
                ev.append({"ev": "startup", "t": t})
            elif key == "GXSM shudown" or key == "GXSM shutdown":
                ev.append({"ev": "shutdown", "t": t})
            if key == "RemoteLogEv" and val.startswith("CoarseMove"):
                import spm_coarse as C                      # HV5 coarse moves (logged since 2026-12-13)
                d = C.parse_coarse(val)
                if d:
                    ev.append({"ev": "coarse", "t": t, **d})
            if key == "*StartScan":
                ev.append({"ev": "start", "t": t})
            elif key == "*EndOfScan":
                ev.append({"ev": "end", "t": t, "reason": val})
            elif key in ("*Save", "*Update"):
                ev.append({"ev": key[1:].lower(), "t": t, "file": os.path.basename(val), "dir": os.path.dirname(val)})
            elif key.startswith("ProbeVector Write"):
                prog, prog_t = [], t
            elif key.startswith("ProbeVector[pc"):
                v = parse_vector(key, val)
                if v:
                    if prog_t is None:                     # legacy logs: no 'ProbeVector Write' header line
                        prog_t = t
                    prog.append(v)
            elif key == "VectorProbe Execute":
                ev.append({"ev": "gvp", "t": t, "program": prog, "T_ms": None, "mode": val.replace("VP:", "").strip()})
                flush("gvp")
            elif key == "VectorProbe" and val.startswith("T="):
                for e in reversed(ev[-3:]):
                    if e["ev"] == "gvp" and e["T_ms"] is None and t - e["t"] < 3:
                        e["T_ms"] = float(re.search(r"T=([\d.]+)", val).group(1))
                        lv = [v for v in e["program"] if v.get("legacy") and v["n"] > 0]
                        if lv:
                            W = sum(v["w"] for v in lv) or 1
                            for v in lv:
                                v["dur_s"] = e["T_ms"] / 1000.0 * v["w"] / W
                        break
        flush(None)
    ev.sort(key=lambda e: e["t"])
    return ev


def program_summary(prog, zav):
    """Summarise a GVP vector program and derive a stable recipe id.

    Compact human readable GVP program + stable id to recognise recurring recipes.
    dz (V, 3rd dxzy component) > 0 moves the tip DOWN: dZ_A = -dz * zav (verified vs. vpdata header list).

    Args:
        prog (list[dict]): vectors from parse_vector().
        zav (float): Z gain in A per V.

    Returns:
        tuple[str, str]: (summary text with ' | ' between vectors, 6-hex-digit md5 id, '-' if empty)."""
    vec = [v for v in prog if v["flag"] != "END" and v["n"] > 0]
    parts, key = [], []
    for v in vec:
        p = f"{v['dur_s']:.3g}s"
        if not v.get("legacy") and int(v["O"], 16) & 1:
            p += "[FBhold]"      # O bit0: Z feedback hold during this vector (confirmed by operator)
        if abs(v["dU"]) > 1e-4:
            p += f" dU{v['dU'] * 1000:+.1f}mV" if v.get("legacy") or abs(v["dU"]) < 0.05 else f" dU{v['dU']:+.2f}V"
        if abs(v["dz"]) > 1e-5:
            p += (f" dZ{v['dz'] * 1000:+.1f}mV(raw)" if v.get("legacy") else f" dZ{-v['dz'] * zav:+.1f}A")
        if abs(v["dx"]) > 1e-5 or abs(v["dy"]) > 1e-5:
            p += f" dXY({v['dx'] * zav:+.0f},{v['dy'] * zav:+.0f})V*"
        for k in ("da", "db", "dAMC", "dFMC"):
            if abs(v.get(k, 0)) > 1e-5:
                p += f" {k}{v[k]:+.3f}"
        if v.get("vx"):
            p += f" VX[{v['vx']}]"
        if v["rep"] > 1:
            p += f" x{v['rep']}"
        parts.append(p)
        key.append((v["n"], round(v["slew"], 2), round(v["dU"], 3), round(v["dz"], 4), round(v["dx"], 4), round(v["dy"], 4), v["rep"], v["jr"],
                    v["O"], round(v.get("da", 0), 4), round(v.get("db", 0), 4), round(v.get("dAMC", 0), 4), round(v.get("dFMC", 0), 4), v.get("vx", "")))
    import hashlib
    pid = hashlib.md5(repr(key).encode()).hexdigest()[:6] if key else "-"
    return " | ".join(parts), pid


def dip_recipe_params(prog, zav):
    """Recover the copilot tip-dip recipe parameters from a logged program.

    Map a logged program onto the copilot recipe parameters of
    MicroscopeController.build_gvp_tip_dip_program (microscope_actions.py):
      row01 du=-scan_bias | row02 dz=dip_depth_A dt=ramp_time_s | row03 du=contact_bias_V | row04 dz=-dip_depth_A
      row05 dz=recovery_depth_A | row06 du=-contact_bias_V | row07 du=+scan_bias | row08 dz=-recovery_depth_A
    Rows are taken by pc index; returns None if the program does not look like a tip dip.

    Args:
        prog (list[dict]): vectors from parse_vector().
        zav (float): Z gain in A per V.

    Returns:
        dict | None: 'scan_bias_V', 'dip_depth_A', 'ramp_time_s', 'contact_bias_V', 'recovery_depth_A' (float),
        'recovery_return_row' (int | None, 8 or 7), 'fb_hold_rows' (list[int], rows with Z feedback hold);
        None for legacy programs or programs that are no tip dip."""
    if any(v.get("legacy") for v in prog):
        return None                                   # legacy DSP programs: Z gain unknown -> no A recipe
    r = {v["pc"]: v for v in prog if v["flag"] != "END"}
    if not all(k in r for k in range(0, 8)):
        return None
    dz = lambda k: -r[k]["dz"] * zav if k in r else 0.0
    if not (dz(2) < -0.5 and abs(dz(2) + dz(4)) < 0.2):
        return None
    ret_row = next((k for k in (8, 7) if k in r and dz(k) < -0.5), None)     # template variants: return on row 08 or 07
    return {"scan_bias_V": -r[1]["dU"], "dip_depth_A": round(dz(2), 2), "ramp_time_s": round(r[2]["dur_s"], 2),
            "contact_bias_V": r[3]["dU"], "recovery_depth_A": round(dz(5), 2),
            "recovery_return_row": ret_row, "fb_hold_rows": [k for k in sorted(r) if int(r[k]["O"], 16) & 1]}


def classify_program(prog, zav):
    """Heuristic label of a logged (possibly unsaved) GVP program.

    Args:
        prog (list[dict]): vectors from parse_vector().
        zav (float): Z gain in A per V.

    Returns:
        str: 'empty', 'scan-like program', or a comma separated description (bias pulse, Z dip,
        time spectroscopy, Z move)."""
    vec = [v for v in prog if v["flag"] != "END" and v["n"] > 0]
    if not vec:
        return "empty"
    if any(v["flag"] in ("SET", "REP") for v in prog) and any(v["rep"] > 1 for v in vec):
        return "scan-like program"
    z = np.cumsum([-v["dz"] * zav for v in vec])
    u = np.cumsum([v["dU"] for v in vec])
    parts = []
    pul = [(uu, v) for uu, v in zip(u, vec) if abs(uu) > 0.5 and v["dur_s"] < 2]
    if pul:
        uu, v = max(pul, key=lambda d: abs(d[0]))
        parts.append(f"bias-pulse dU{uu:+.2f}V/{v['dur_s']*1000:.0f}ms")
    if z.min() < -0.5:
        i = int(np.argmin(z))
        parts.append(f"Z-dip {z.min():.1f}A @dU{u[i]:+.2f}V ramp {vec[i]['dur_s']:.1f}s")
    if not parts:
        parts.append("time-spectroscopy" if abs(z).max() < 0.5 else f"Z-move {z[np.argmax(abs(z))]:+.1f}A")
    return ", ".join(parts)


def scan_program_info(prog, scan):
    """Decode a raster scan vector program.

    Decode a raster scan vector program: line time, lines, XY extent in V -> speed in A/s using scan range.

    Args:
        prog (list[dict]): vectors from parse_vector() of a 'scan_start' / 'scan_update' program.
        scan (dict | None): scan record (uses 'dx', 'dy', 'nx', 'ny', 'rangex', 'rangey').

    Returns:
        dict | None: None without a forward line vector; else 'line_time_s', 'line_period_s' (float, s),
        'points' (int), 'lines' (int | None); with a scan also 'A_per_V_xy' (float), 'speed_A_s'
        (float | None) and for sub-line-scan windows 'sls' (dict 'c0', 'c1', 'r0', 'r1', int pixel bounds)."""
    fwd = next((v for v in prog if v["flag"] == "" and v["S"] != "0x00000000" and abs(v["dx"]) > 0), None)
    rep_ = next((v for v in prog if v["flag"] == "REP"), None)
    if not fwd:
        return None
    # full line period: forward + return + line step (the REP vector) -- used to estimate scanned rows at save time
    ret = next((v for v in prog if v["flag"] == "" and v["S"] == "0x00000000" and abs(v["dx"]) > 0), None)
    period = fwd["dur_s"] + (ret["dur_s"] if ret else 0.0) + (rep_["dur_s"] if rep_ else 0.0)
    info = {"line_time_s": fwd["dur_s"], "line_period_s": period, "points": fwd["n"],
            "lines": (rep_["rep"] + 1) if rep_ else None}
    if scan and scan.get("dx") and abs(fwd["dx"]) > 0:
        A = fwd["n"] * scan["dx"] / abs(fwd["dx"])          # A per V (XY) from line: n px * px size / dx V
        info["A_per_V_xy"] = A
        info["speed_A_s"] = fwd["n"] * scan["dx"] / fwd["dur_s"] if fwd["dur_s"] > 0 else None
        st = next((v for v in prog if v["flag"] == "SET"), None)
        if st and fwd["n"] < scan["nx"] - 2:
            # SLS: sub-line-scan window; SET moves from frame centre to window start (top-left), TopDown
            c0 = int(round((st["dx"] * A + scan["rangex"] / 2.0) / scan["dx"]))
            r0 = int(round((scan["rangey"] / 2.0 - st["dy"] * A) / scan["dy"]))
            info["sls"] = {"c0": max(0, c0), "c1": min(scan["nx"], c0 + fwd["n"]),
                           "r0": max(0, r0), "r1": min(scan["ny"], r0 + (info["lines"] or 0))}
    return info


def attach_log(scans, vps, events):
    """Attach event-log information to scans and GVP records.

    Add scan end reasons, GVP execution times + programs; return unsaved GVP executions as pseudo entries.
    Scans get 'scan_program', 'program_updates', 'end_reason', SLS window / stale-row masking (metrics and flags
    recomputed on the fresh region); saved GVP records are matched to their execution ('t' = execution time,
    'program', 'program_txt', 'program_id', 'recipe', 'vp_mode', 't_saved'). Modifies scans and vps in place.

    Args:
        scans (list[dict]): scan records from load_scan().
        vps (list[dict]): GVP records from load_vp().
        events (list[dict]): events from parse_logs().

    Returns:
        list[dict]: GVP pseudo records of executions without a saved .vpdata file ('name' '(unsaved GVP)',
        'saved' False, 'file' None, 't', 'duration_s', 'kind', 'program', 'program_txt', 'program_id',
        'recipe', empty 'sections', None positions and data arrays)."""
    zav = float(np.nanmedian([s.get("zav_A_per_V", np.nan) for s in scans])) if scans else 189.6
    for s in scans:
        topo = s["files"].get(s["topo_channel"])
        # file names get reused (counter reset) -> only saves within this scan's time span
        saves = [e for e in events if e["ev"] == "save" and e["file"] == topo and s["t_start"] - 5 <= e["t"] <= s["t_end"] + 900]
        progs = [e for e in events if e["ev"] == "program" and e["kind"] in ("scan_start", "scan_update")
                 and s["t_start"] - 3 <= e["t"] <= s["t_end"]]
        if progs:
            s["scan_program"] = scan_program_info(progs[0]["program"], s)
            s["program_updates"] = [{"t": e["t"], **(scan_program_info(e["program"], s) or {})} for e in progs[1:]]
        # autosave writes the whole buffer: rows not yet scanned may hold STALE data of the previous scan
        # (same frame rescanned) instead of zeros -> estimate scanned rows from line period and save time
        sp = s.get("scan_program") or {}
        # rows scanned until 'last' save: integrate over speed segments (operator tweaks speed/bias/... mid-scan,
        # the program is rewritten with same geometry and new slew)
        def rows_until(t_last):
            """Estimate the number of scanned rows until a time, integrating over speed segments.

            Args:
                t_last (float): time of the last save, Unix s.

            Returns:
                int: estimated rows scanned since the scan start."""
            segs = [(s["t_start"], sp.get("line_period_s"))] + [(u["t"], u.get("line_period_s")) for u in (s.get("program_updates") or [])]
            n = 0.0
            for i, (ts, per) in enumerate(segs):
                te = segs[i + 1][0] if i + 1 < len(segs) else t_last
                if per and te > ts:
                    n += (min(te, t_last) - ts) / per
            return int(n)
        last = max([e["t"] for e in events if e["ev"] in ("save", "update") and e["file"] == topo
                    and s["t_start"] - 5 <= e["t"] <= s["t_end"] + 900] or [s["t_end"]])
        if sp.get("sls"):
            s.pop("mode", None)                      # re-decide on the fresh window only
            w = sp["sls"]
            est = min(w["r1"] - w["r0"], rows_until(last)) if sp.get("line_period_s") else w["r1"] - w["r0"]
            w = dict(w, r1=w["r0"] + est)
            s["sls_window"] = w
            s["rows_done"] = est
            s["complete_frac"] = est / float(max(1, sp["sls"]["r1"] - sp["sls"]["r0"]))
            good = np.zeros(s["ny"], bool); good[w["r0"]:w["r1"]] = True
            s["_rows"], s["_cols"] = good, (w["c0"], w["c1"])
            s["quality"] = {}
            if est >= 8:
                s["quality"].update(topo_quality(s["_topo"][w["r0"]:w["r1"], w["c0"]:w["c1"]]))
                s["quality"].update(double_tip_metric(s["_topo"][w["r0"]:w["r1"], w["c0"]:w["c1"]], s["dx"], s["dy"]))
                s["quality"].update(psf_quality(np.asarray(s["_topo"][w["r0"]:w["r1"], w["c0"]:w["c1"]], float), s["dx"])[0])
                ic, fc = pick_channel(s["_chans"], "Current"), pick_channel(s["_chans"], "dFreq")
                if ic:
                    _, I, _, _ = read_field(s["_chans"][ic])
                    s["quality"].update(current_quality(I[w["r0"]:w["r1"], w["c0"]:w["c1"]].ravel(), s["setpoint_nA"]))
                if fc:
                    _, F, _, _ = read_field(s["_chans"][fc])
                    Fw = F[w["r0"]:w["r1"], w["c0"]:w["c1"]]
                    s["quality"].update(dfreq_quality(Fw))
                    if is_constant_height(s["quality"]):
                        s["mode"] = "CH-AFM"
                        s["quality"].update(afm_quality(Fw))
                        s["quality"].update({("afm_" + k): v for k, v in double_tip_metric(Fw, s["dx"], s["dy"]).items()})
            s["flags"] = [f for f in scan_flags(s) if not f.startswith("incomplete")] + \
                         [f"SLS[{w['c0']}-{w['c1']}x{w['r0']}-{w['r0'] + (sp['sls']['r1'] - sp['sls']['r0'])}]"] + \
                         ([f"incomplete({est}/{sp['sls']['r1'] - sp['sls']['r0']})"] if est < sp["sls"]["r1"] - sp["sls"]["r0"] - 1 else [])
        elif sp.get("line_period_s"):
            est = rows_until(last)
            if est + 2 < s["rows_done"]:
                s["stale_rows_from"] = est
                s["rows_done"] = est
                s["complete_frac"] = est / float(s["ny"])
                good = s["_rows"].copy(); good[est:] = False
                s["_rows"] = good
                if good.sum() >= 8:
                    zq = topo_quality(s["_topo"][good])
                    s["quality"].update(zq)
                    s["quality"].update(psf_quality(np.asarray(s["_topo"][good], float), s["dx"])[0])
                s["flags"] = [f for f in scan_flags(s) if not f.startswith("incomplete")] + \
                             [f"incomplete({est}/{s['ny']})", f"stale_rows_masked(>{est})"]   # flags from the masked metrics
        if saves:
            ts = saves[-1]["t"]
            ends = [e for e in events if e["ev"] == "end" and ts - 10 <= e["t"] <= ts + 2]
            s["end_reason"] = ends[-1]["reason"] if ends else "?"
            if s["end_reason"] == "interrupted":
                s["flags"].insert(0, "stopped")
    gv = [e for e in events if e["ev"] == "gvp"]
    used = set()
    for v in vps:
        if not v["t"]:
            continue
        v["t_saved"] = v["t"]
        # vpdata date = save time; saving may happen well after execution (manual save) -> latest execution
        # that finished before the save (allow 10 min), not yet matched
        texp = v["t"] - v.get("duration_s", 0.0)
        cand = [(e["t"], i) for i, e in enumerate(gv) if i not in used and texp - 600 <= e["t"] <= texp + 5]
        if cand:
            _, i = max(cand)
            used.add(i)
            e = gv[i]
            v["t"] = e["t"]                       # timeline at execution time (vpdata date = save time)
            v["program"] = e["program"]
            v["vp_mode"] = e.get("mode")
            v["program_txt"], v["program_id"] = program_summary(e["program"], zav)
            v["recipe"] = dip_recipe_params(e["program"], zav)
    unsaved = []
    for i, e in enumerate(gv):
        if i in used:
            continue
        txt, pid = program_summary(e["program"], zav)
        unsaved.append({"type": "gvp", "name": "(unsaved GVP)", "file": None, "t": e["t"], "saved": False,
                        "duration_s": (e["T_ms"] or 0) / 1000.0, "kind": classify_program(e["program"], zav),
                        "program": e["program"], "program_txt": txt, "program_id": pid, "sections": [],
                        "recipe": dip_recipe_params(e["program"], zav),
                        "iXS": None, "iYS": None, "X0": None, "XS": None, "ZS": None,
                        "_t": None, "_Z": None, "_U": None, "_I": None, "_F": None})
    return unsaved


LOG_DIRS = [os.path.expanduser("~"), os.path.expanduser("~/GXSM-LOGS")] + \
           [os.path.expanduser(d) for d in load_users_cfg().get("extra_log_dirs", [])]   # current + archived event logs


def default_logs(scans):
    """Find the gxsm event logs covering the time span of the scans.

    Ev_<Mon><YYYY>.log files (~ and ~/GXSM-LOGS, plus 'extra_log_dirs') covering the scan time span.

    Args:
        scans (list[dict]): scan records (uses 't_start', 't_end', Unix s); implausible times are ignored.

    Returns:
        list[str]: log file paths sorted by month; per month the larger file if found in several places."""
    if not scans:
        return []
    # ignore implausible time stamps (corrupt/unset t_start/t_end in some older files)
    now = dt.datetime.now().timestamp() + 86400
    ok = lambda t: 631152000 < t < now                     # 1990 .. now
    ts = [s["t_start"] for s in scans if ok(s["t_start"])]
    te = [s["t_end"] for s in scans if ok(s["t_end"])] or ts
    if not ts:
        return []
    t0, t1 = min(ts), max(te)
    # gxsm4 names the log after the month of the *last software start* and keeps writing to it across month
    # boundaries (e.g. Ev_Nov2026.log still active in December) -> select by coverage, not by the scans' months:
    # log month starts before the last scan AND the file was still written after the first scan
    by_month = {}
    for d_ in LOG_DIRS:
        for p in glob.glob(os.path.join(d_, "Ev_*.log")):
            m = re.match(r"Ev_([A-Z][a-z]{2})(\d{4})\.log$", os.path.basename(p))
            if not m:
                continue
            try:
                ms = dt.datetime.strptime(m.group(1) + m.group(2), "%b%Y").timestamp()
            except ValueError:
                continue
            if ms <= t1 and os.path.getmtime(p) >= t0:
                key = m.group(1) + m.group(2)       # same month in both places: take the more complete (larger) file
                if key not in by_month or os.path.getsize(p) > os.path.getsize(by_month[key][1]):
                    by_month[key] = (ms, p)
    return [p for ms, p in sorted(by_month.values())]


# --------------------------------------------------------------------------------------------- event log excerpt

EXCERPT_NOISE = ("GXSM-Vm-Status", "HS-UpTime", "Scan Progress")


def session_windows(folder, scans=None, pad_s=1800):
    """Active time windows of a session.

    Active time windows of a session: scans (t_start..t_end) +- pad; from loaded scans or cheaply from nc headers.

    Args:
        folder (str): session data folder (used if scans is None).
        scans (list[dict] | None, optional): scan records; None = read the times from the .nc headers.
            Defaults to None.
        pad_s (float, optional): padding before / after each scan in s. Defaults to 1800.

    Returns:
        list[tuple[float, float]]: merged, sorted (start, end) windows in Unix s."""
    now = dt.datetime.now().timestamp() + 86400
    ok = lambda t: 631152000 < t < now
    ws = []
    if scans is None:
        for p_ in glob.glob(os.path.join(folder, "*.nc")):
            try:
                f = netCDF4.Dataset(p_)
                t0, t1 = int(nc_num(f, "t_start", 0)), int(nc_num(f, "t_end", 0))
                f.close()
            except Exception:
                continue
            if ok(t0):
                ws.append((t0, t1 if ok(t1) and t1 > t0 else t0 + 600))
    else:
        ws = [(sc["t_start"], sc["t_end"]) for sc in scans if ok(sc["t_start"])]
    ws = sorted((a - pad_s, b + pad_s) for a, b in ws)
    merged = []
    for a, b in ws:
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged


def write_event_excerpt(folder, logs, wins):
    """Write the event log lines belonging to this session into the data folder.

    Verbatim gxsm event log lines of THIS session into the data folder (operator request 2026-11-25):
    lines inside the session windows + saves/updates of this folder's files; noise and lines referring to other
    data folders removed (per-user Nextcloud shares).

    Args:
        folder (str): session data folder (output: gxsm-events-<folder name>.log in it).
        logs (list[str]): event log files.
        wins (list[tuple[float, float]]): active windows (Unix s) from session_windows().

    Returns:
        str | None: path of the written excerpt, None if no line matched."""
    rf = os.path.realpath(folder)
    base = os.path.basename(rf)
    out, n = [], 0
    path_re = re.compile(r"(/\S*BNLBox2T/\S+)")
    for lp in logs:
        keep_prev = False
        try:
            fh = open(lp, encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in fh:
            t = parse_vp_date(line[:24]) if len(line) > 24 else None
            if t is None:                                   # continuation line of a multi-line entry
                if keep_prev and line.strip():
                    out.append(line.rstrip("\n")); n += 1
                continue
            keep_prev = False
            if any(k in line for k in EXCERPT_NOISE):
                continue
            paths = path_re.findall(line)
            if paths:                                       # refers to a data file: only this folder's own files
                if all(os.path.realpath(os.path.dirname(x.rstrip(" :"))) == rf for x in paths):
                    out.append(line.rstrip("\n")); n += 1; keep_prev = True
                continue
            if any(a <= t <= b for a, b in wins):
                out.append(line.rstrip("\n")); n += 1; keep_prev = True
    if not n:
        return None
    path = os.path.join(folder, f"gxsm-events-{base}.log")
    hdr = [f"# GXSM event log excerpt for session {base}",
           f"# generated {dt.datetime.now().strftime('%Y-%m-%d %H:%M')} by spm_session_review.py from: "
           + ", ".join(os.path.basename(l) for l in logs),
           "# scope: lines inside this session's active windows (scans +-30 min) and saves/updates of its own files;",
           "#        periodic status lines removed; lines referring to other data folders removed.", ""]
    open(path, "w", encoding="utf-8").write("\n".join(hdr + out) + "\n")
    return path


def events_only(folder, logs=None):
    """Write only the event log excerpt of a session (fast, no image analysis).

    Args:
        folder (str): session data folder.
        logs (list[str] | None, optional): event log files; None = default_logs() of the session windows.
            Defaults to None.

    Returns:
        str | None: path of the excerpt, None if the session has no scans with valid times or no log lines."""
    wins = session_windows(folder)
    if not wins:
        return None
    if logs is None:
        fake = [{"t_start": a + 1800, "t_end": b - 1800} for a, b in wins]
        logs = default_logs(fake)
    return write_event_excerpt(folder, logs, wins)


# --------------------------------------------------------------------------------------------- timeline

def build_timeline(scans, vps):
    """Sort scans and group GVP actions into interventions between consecutive scans.

    Args:
        scans (list[dict]): scan records.
        vps (list[dict]): GVP records (entries without 't' are ignored).

    Returns:
        tuple[list[dict], list[dict]]: (scans sorted by 't_start', groups). Each group dict has 'key'
        (tuple of prev/next scan names), 'prev', 'next' (dict | None, scans around it), 'gvps' (list[dict]),
        'during_prev_scan' (bool), 'delta' (dict, next - prev numeric quality metrics), 'same_frame' (bool)."""
    scans = sorted(scans, key=lambda s: s["t_start"])
    vps = sorted([v for v in vps if v["t"]], key=lambda v: v["t"])
    # group consecutive GVPs that fall between the same pair of scan starts into one intervention
    groups = []
    for v in vps:
        prev = [s for s in scans if s["t_start"] <= v["t"]]
        nxt = [s for s in scans if s["t_start"] > v["t"]]
        p = prev[-1] if prev else None
        n = nxt[0] if nxt else None
        key = (p["name"] if p else None, n["name"] if n else None)
        if groups and groups[-1]["key"] == key:
            groups[-1]["gvps"].append(v)
        else:
            groups.append({"key": key, "prev": p, "next": n, "gvps": [v]})
    for g in groups:
        g["during_prev_scan"] = bool(g["prev"] and g["gvps"][0]["t"] <= g["prev"]["t_end"])
        pq, nq = (g["prev"] or {}).get("quality", {}), (g["next"] or {}).get("quality", {})
        g["delta"] = {k: nq[k] - pq[k] for k in pq
                      if k in nq and isinstance(pq[k], (int, float)) and isinstance(nq[k], (int, float))}
        g["same_frame"] = bool(g["prev"] and g["next"] and all(
            abs((g["prev"][k] or 0) - (g["next"][k] or 0)) < 1e-3 for k in ("offsetx", "offsety", "rangex", "rangey", "alpha")))
    return scans, groups


# --------------------------------------------------------------------------------------------- action log

EMBED_MAX = 80        # max embedded images per action log (HTML size budget; rest linked as files)
SERIES_MIN = 4        # >= this many consecutive actions with the same program/type -> one summary row


def _series_key(v):
    """Key to group repeated actions into a series: program id, else first word of the kind.

    Args:
        v (dict): GVP record.

    Returns:
        str: series key."""
    return v.get("program_id") or (v.get("kind") or "?").split(" ")[0]


def _flagged(v):
    """Tell whether a GVP run shows something unusual worth a plot.

    Args:
        v (dict): GVP record (uses 'z_action' end_event / hysteresis_Hz > 0.3 Hz, 'sts_hysteresis' outside 0.5..2).

    Returns:
        bool: True if flagged."""
    h = v.get("sts_hysteresis")
    return bool((v.get("z_action") or {}).get("end_event") or (h is not None and not (0.5 <= h <= 2.0))
                or (v.get("z_action") or {}).get("hysteresis_Hz", 0) > 0.3)


def mark_series(groups):
    """Group repeated non-tip actions into series and mark representatives.

    Group consecutive non-tip actions with the same program/type into series; mark representatives
    (first, last, flagged -- max 3) that get plots. Tip actions (crashes) always stay individual.
    Sets v['in_series'] and v['series_rep'] (bool) on the members.

    Args:
        groups (list[dict]): intervention groups from build_timeline().

    Returns:
        list[list[dict]]: series (each >= SERIES_MIN GVP records, time ordered)."""
    allv = sorted([v for g in groups for v in g["gvps"]], key=lambda v: v["t"] or 0)
    series, i = [], 0
    while i < len(allv):
        j = i
        while j + 1 < len(allv) and _series_key(allv[j + 1]) == _series_key(allv[i]) and not is_tip_tune(allv[j + 1]):
            j += 1
        grp = allv[i:j + 1]
        if len(grp) >= SERIES_MIN and not is_tip_tune(grp[0]):
            reps = [grp[0], grp[-1]] + [v for v in grp[1:-1] if _flagged(v)][:1]
            for v in grp:
                v["in_series"] = True
                v["series_rep"] = any(v is r_ for r_ in reps)
            series.append(grp)
        i = j + 1
    return series

ACTION_LOG = "action-log.md"
NOTES_MARK = "## Notes (operator remarks + analysis notes -- preserved on regeneration)"


SECTIONS_FILE = "session-sections.txt"
SECTION_LINE_RE = re.compile(r"^\s*#?\s*(\d+)\s*[:|]\s*(.+?)\s*$")


def _scan_number(name):
    """Scan number of a scan record name (trailing digits, e.g. 'Au111-3F-Chevron2005' -> 2005).

    Args:
        name (str): scan name.

    Returns:
        int | None: the number, None without trailing digits."""
    m = re.search(r"(\d+)$", name or "")
    return int(m.group(1)) if m else None


def read_sections(folder, scans):
    """Read the operator section breaks of a session (data folder file SECTIONS_FILE).

    Operator request 2026-12-22: a clear break in one session folder (e.g. sample re-processed, scan counter
    advanced by hand to 2000) starts a new section of the action log. File format, one break per line:
    '<first scan number>: <description>', e.g. '2000: second anneal ~600 C / 7 min'. Lines starting with '//'
    and blank lines are ignored. The break time is the earliest start of any scan with a number >= the break
    number (scan numbers are not chronological in general, but a manual counter jump is).

    Args:
        folder (str): session data folder.
        scans (list[dict]): scan records (uses 'name', 't_start').

    Returns:
        list[dict]: breaks sorted by number: 'num' (int), 'text' (str), 't' (float | None, None if no scan yet),
        'n_scans' (int, scans in this section)."""
    path = os.path.join(folder, SECTIONS_FILE)
    if not os.path.exists(path):
        return []
    secs = []
    for l in open(path, encoding="utf-8", errors="replace"):
        if l.strip().startswith("//"):
            continue
        m = SECTION_LINE_RE.match(l)
        if m:
            secs.append({"num": int(m.group(1)), "text": m.group(2)})
    secs.sort(key=lambda x: x["num"])
    nums = [(_scan_number(sc.get("name")), sc.get("t_start")) for sc in scans]
    for i, sc_ in enumerate(secs):
        hi = secs[i + 1]["num"] if i + 1 < len(secs) else None
        inside = [t for n, t in nums if n is not None and t and n >= sc_["num"] and (hi is None or n < hi)]
        after = [t for n, t in nums if n is not None and t and n >= sc_["num"]]
        sc_["t"] = min(after) if after else None
        sc_["n_scans"] = len(inside)
    return secs


def sections_summary(secs):
    """Markdown overview of the operator section breaks (top of the action log).

    Args:
        secs (list[dict]): result of read_sections().

    Returns:
        list[str]: markdown lines; [] without breaks."""
    if not secs:
        return []
    L = ["## Session sections (operator breaks, from " + SECTIONS_FILE + ")", "",
         "Data before and after a break are from different sample states: do not mix them in statistics.", "",
         "| section | from scan | started | scans | description |", "|---|---|---|---|---|"]
    for i, s_ in enumerate(secs):
        L.append(f"| {i + 2} | #{s_['num']} | {fmt_time(s_['t'])[:16] if s_.get('t') else '(no scan yet)'} | "
                 f"{s_['n_scans']} | {s_['text']} |")
    return L + ["", "Section 1 = everything before the first break.", ""]


def _ff(x, f="{:.2f}", d="-"):
    """Format a number, with a placeholder for None / non-finite / non-numeric values.

    Args:
        x (Any): value.
        f (str, optional): format string. Defaults to '{:.2f}'.
        d (str, optional): placeholder. Defaults to '-'.

    Returns:
        str: formatted value or d."""
    try:
        return f.format(x) if x is not None and math.isfinite(float(x)) else d
    except (TypeError, ValueError):
        return d


def write_action_log(folder, scans, groups, events, extra_notes=None, best_section=None, sections=None):
    """Write the chronological action log (markdown + HTML) into the data folder.

    Chronological action log in the DATA folder (operator request). Everything above NOTES_MARK is regenerated;
    the notes section below it is preserved and extra_notes (list of '- ...' lines) are appended if new.
    Rows: gxsm starts, coarse moves, dF reference changes, scans, GVP actions / series, overwrite warnings,
    z-map series.

    Args:
        folder (str): session data folder.
        scans (list[dict]): scan records.
        groups (list[dict]): intervention groups from build_timeline().
        events (list[dict]): events from parse_logs().
        extra_notes (list[str] | None, optional): note lines to append. Defaults to None.
        best_section (list[str] | None, optional): markdown lines inserted before the log (prep + best-of).
            Defaults to None.
        sections (list[dict] | None, optional): operator breaks from read_sections(); the chronological log
            gets a sub heading (and a fresh table) at each break time. Defaults to None.

    Returns:
        str: path of action-log.md."""
    path = os.path.join(folder, ACTION_LOG)
    old_notes = []
    if os.path.exists(path):
        txt = open(path, encoding="utf-8").read()
        if NOTES_MARK in txt:
            old_notes = [l for l in txt.split(NOTES_MARK, 1)[1].splitlines() if l.strip()]
    for n in extra_notes or []:
        if n not in old_notes:
            old_notes.append(n)

    items = []
    t0 = min([s["t_start"] for s in scans] or [0]) - 3600
    t1 = max([s["t_end"] for s in scans] or [0]) + 3600
    prev_ev = None
    for e in events:
        if e["ev"] == "startup" and t0 <= e["t"] <= t1:
            gap = (e["t"] - prev_ev["t"]) if prev_ev else 0
            clean = any(x["ev"] == "shutdown" and 0 <= e["t"] - x["t"] < 6 * 3600 for x in events)
            items.append((e["t"], "SYS", "gxsm4 start" + ("" if clean or gap < 600 else
                          f" -- previous session ended WITHOUT shutdown log (last entry {fmt_time(prev_ev['t'])})") +
                          " -- autosave counter restarts from stored value: existing files may be overwritten"))
        if e["ev"] not in ("update",):
            prev_ev = e
    import spm_coarse as C
    for j in C.jumps(events):
        if t0 <= j["t0"] <= t1:
            items.append((j["t0"], "COARSE", C.describe(j)[0].upper() + C.describe(j)[1:]
                          + (" -- NEW SITE: offsets before and after are not comparable" if j["xy"] else
                             " (Z only: approach / retract, same site)")))
    for e in events:
        if e["ev"] == "coarse" and e["op"] == "RESET" and t0 <= e["t"] <= t1:
            items.append((e["t"], "COARSE", "coarse step sum reset to 0,0,0 (new position reference)"))
    fref_prev = None
    for sc in sorted(scans, key=lambda x: x["t_start"]):
        q, sp = sc["quality"], sc.get("scan_program") or {}
        fr = sc.get("pac_f_ref_Hz")
        if fref_prev is not None and fr is not None and abs(fr - fref_prev) > 1e-3:
            items.append((sc["t_start"] - 0.5, "PLL", f"dF reference changed {fref_prev:.3f} -> {fr:.3f} Hz"))
        fref_prev = fr
        w = sc.get("sls_window")
        what = (f"SLS window cols {w['c0']}-{w['c1']} rows {w['r0']}-{w['r1']} in " if w else "") + \
               f"{sc['rangex']:.0f}x{sc['rangey']:.0f} A / {sc['nx']}px, offset ({sc['offsetx']:.0f},{sc['offsety']:.0f}), " \
               f"U {sc['bias_V']:.3f} V, I {sc['setpoint_nA'] * 1000:.1f} pA, " + \
               (f"CZ ref {sc['cz_ref_A']:.2f} A, " if sc.get("cz_ref_A") is not None and math.isfinite(sc["cz_ref_A"]) else "") + \
               (f"{_ff(sp.get('speed_A_s'), '{:.0f}')} A/s ({_ff(sp.get('line_time_s'))} s/line)" if sp else f"{sc['speed_A_s']:.0f} A/s")
        res = (f"end {sc.get('end_reason', '?')}, rows {sc['rows_done']}; noise_x {_ff(q.get('noise_x_A'), '{:.3f}')} A, "
               f"interline {_ff(q.get('noise_interline_A'), '{:.3f}')} A, jumps {q.get('line_jumps', '-')}, "
               f"dF {_ff(q.get('dF_median_Hz'), '{:.1f}')} Hz, Itrk {_ff(q.get('I_track_err_rel'))}")
        upd = sc.get("program_updates") or []
        if upd:
            res += f"; {len(upd)} in-scan program update(s) (speed)"
        th = sc.get("T_head_K")
        if th:
            res += f"; T_head {th['mean']:.2f} K" + (f" ({th['min']:.2f}-{th['max']:.2f})" if th["max"] - th["min"] > 0.05 else "")
        fl = " ".join(f for f in sc["flags"] if not f.startswith(("incomplete", "stale_rows", "SLS")))
        pimg = (f' <img src="{os.path.relpath(os.path.realpath(sc["psf_plot"]), os.path.realpath(folder))}" width="90">'
                if sc.get("psf_plot") else "")
        items.append((sc["t_start"], "SCAN", f"**{sc['name']}**: {what}. Result: {res}" + (f". Flags: {fl}" if fl else "") + pimg))
    rp = lambda p_: os.path.relpath(os.path.realpath(p_), os.path.realpath(folder))
    budget = {"n": EMBED_MAX - sum(1 for sc in scans if sc.get("best_plot"))}

    def pic(p_, w, alt):
        """Embed while the image budget lasts, otherwise link the PNG file.

        Args:
            p_ (str | None): image path.
            w (int): display width in px.
            alt (str): alt / link text.

        Returns:
            str: HTML img tag or markdown link ('' if no path)."""
        if not p_:
            return ""
        if budget["n"] > 0:
            budget["n"] -= 1
            return f'<br><img src="{rp(p_)}" width="{w}" alt="{alt}">'
        return f" [{alt}]({rp(p_)})"

    def gvp_text(v, nxt):
        """Action log text of one GVP run (recipe/kind, site, result, assessment, plots).

        Args:
            v (dict): GVP record.
            nxt (dict | None): scan after the intervention.

        Returns:
            str: markdown/HTML table cell text."""
        rc = v.get("recipe") if (v.get("z_action") or {}).get("type") != "dFz" else None
        prm = (f"Z-dip recipe: depth {rc['dip_depth_A']:+.1f} A, ramp {rc['ramp_time_s']:.0f} s, contact bias {rc['contact_bias_V']:+.2f} V, "
               f"recovery {rc['recovery_depth_A']:+.0f} A" if rc else v.get("kind", "?"))
        site = (f" at px ({v['iXS']},{v['iYS']}) world ({v['X0'] + v['XS']:.0f},{v['Y0'] + v['YS']:.0f}) A"
                if v.get("iXS") is not None and v["iXS"] >= 0 else "")
        out = ""
        if v.get("dZ_fb_A") is not None and is_tip_tune(v):
            out = (f" Result (GVP trace): dZ_fb {v['dZ_fb_A']:+.2f} A, Z noise {_ff(v.get('Z_noise_before_A'), '{:.3f}')}->"
                   f"{_ff(v.get('Z_noise_after_A'), '{:.3f}')} A, dF {_ff(v.get('dF_before'))}->{_ff(v.get('dF_after'))} Hz "
                   f"(GVP end value)")
        if nxt and is_tip_tune(v):
            nq = nxt["quality"]
            out += f". Next scan {nxt['name']}: dF {_ff(nq.get('dF_median_Hz'), '{:.1f}')} Hz, noise_x {_ff(nq.get('noise_x_A'), '{:.3f}')} A"
        asm = v.get("assessment")
        if asm:
            out += f". **Suggested outcome: {asm['label']}**" + (f" ({'; '.join(asm['reasons'])})" if asm["reasons"] else "")
        out += pic(v.get("tiptune_plot"), 360, f"Z(t) {v['name']}") + pic(v.get("sts_plot"), 480, f"STS {v['name']}") + \
               pic(v.get("dfz_plot"), 360, f"dF(z) {v['name']}")
        if v.get("ba_plot"):
            bn, an = v.get("ba_names", (None, None))
            out += f"<br>before/after ({bn or '-'} / {an or '-'}):" + pic(v["ba_plot"], 480, f"before/after {v['name']}")
        md = f"[{v['vp_mode']}] " if v.get("vp_mode") else ""
        return f"**{v['name']}** ({'saved' if v.get('saved', True) else 'NOT saved'}): {md}{prm}{site}.{out}"

    nxt_of = {id(v): g["next"] for g in groups for v in g["gvps"]}
    done = set()
    for grp in mark_series(groups):
        for v in grp:
            done.add(id(v))
        v0, v1 = grp[0], grp[-1]
        kind = re.split(r",| \(", v0.get("kind") or "?")[0]
        stat = []
        steps = [x["sts_step"]["U_V"] * 1000 for x in grp if x.get("sts_step")]
        if steps:
            stat.append(f"dI/dV step in {len(steps)}/{len(grp)}: median {np.median(steps):+.0f} mV "
                        f"(range {min(steps):+.0f}..{max(steps):+.0f})")
        hy = [x["sts_hysteresis"] for x in grp if x.get("sts_hysteresis") is not None]
        if hy:
            stat.append(f"I(V) last/first x{min(hy):.2g}..x{max(hy):.2g}")
        hz = [(x.get("z_action") or {}).get("hysteresis_Hz") for x in grp if (x.get("z_action") or {}).get("hysteresis_Hz") is not None]
        if hz:
            stat.append(f"dF(z) hysteresis {min(hz):.2f}..{max(hz):.2f} Hz")
        nfl = sum(1 for x in grp if _flagged(x))
        if nfl:
            stat.append(f"**{nfl} flagged**")
        names = [x["name"] for x in grp]
        nl = ", ".join(names) if len(names) <= 20 else ", ".join(names[:10]) + f", ... ({len(names) - 15} more) ..., " + ", ".join(names[-5:])
        reps = "".join(pic(x.get("sts_plot") or x.get("dfz_plot") or x.get("tiptune_plot"), 420, f"{x['name']}")
                       for x in grp if x.get("series_rep"))
        items.append((v0["t"], "SERIES",
                      f"**{len(grp)} x {kind}** ({fmt_time(v0['t'])[11:16]}..{fmt_time(v1['t'])[11:16]}"
                      + (f", program #{v0['program_id']}" if v0.get("program_id") else "") + "): "
                      + ("; ".join(stat) + ". " if stat else "") + f"Runs: {nl}. Representative (first/last/flagged):{reps}"))
    for g in groups:
        for v in g["gvps"]:
            if id(v) in done:
                continue
            items.append((v["t"], "GVP", gvp_text(v, nxt_of.get(id(v)))))
    # file number reuse (overwrite) detection: saves of the same file name long before the scan currently in it
    names = {sc["files"].get(sc["topo_channel"]): sc for sc in scans}
    warned = set()
    for e in events:
        sc = names.get(e.get("file")) if e["ev"] == "save" else None
        if sc and e["t"] < sc["t_start"] - 60 and e["file"] not in warned:
            warned.add(e["file"])
            items.append((e["t"], "WARN", f"{e['file']} saved here at this time was later OVERWRITTEN by {sc['name']} "
                                         f"(started {fmt_time(sc['t_start'])}) -- autosave counter reuse"))
    # force-volume / z-map series (e.g. job-zmap.py): consecutive scans, same frame, CZ reference stepping
    ss = sorted(scans, key=lambda x: x["t_start"])
    frame = lambda x: (round(x["rangex"], 2), x["nx"], round(x["offsetx"], 1), round(x["offsety"], 1))
    i = 0
    while i < len(ss):
        j = i
        while j + 1 < len(ss) and frame(ss[j + 1]) == frame(ss[i]) and \
                abs((ss[j + 1].get("cz_ref_A") or 0) - (ss[j].get("cz_ref_A") or 0)) > 0.04:
            j += 1
        if j - i + 1 >= 4:
            cz = np.array([x.get("cz_ref_A") for x in ss[i:j + 1]])
            rel = np.round(cz - cz[0], 2)
            items.append((ss[i]["t_start"] - 0.1, "ZMAP",
                          f"**force-volume z-map series** ({j - i + 1} constant-height slices, {ss[i]['name']} .. {ss[j]['name']}): "
                          f"frame {ss[i]['rangex']:.0f} A / {ss[i]['nx']} px at ({ss[i]['offsetx']:.0f},{ss[i]['offsety']:.0f}), "
                          f"CZ ref start {cz[0]:.2f} A, slice offsets {rel.min():+.1f} .. {rel.max():+.1f} A "
                          f"(sequence: {', '.join(f'{x:+g}' for x in rel[:12])}{' ...' if len(rel) > 12 else ''}), "
                          f"bias {ss[i]['bias_V'] * 1000:.1f} mV, {fmt_time(ss[i]['t_start'])} .. {fmt_time(ss[j]['t_end'])}"))
            i = j + 1
        else:
            i += 1
    items.sort(key=lambda x: x[0])
    seen, L = set(), []
    L += [f"# Action log -- {os.path.basename(folder)}", "",
          f"**Last updated: {dt.datetime.now().strftime('%Y-%m-%d %H:%M')}**", "",
          "Auto-generated by pyremote-tools/local_microscope_copilot/spm_session_review.py from the gxsm4 event log "
          "(~/Ev_*.log) and the data files.",
          "Everything above the Notes section is regenerated; add remarks below the Notes heading.", ""] + \
         (best_section or []) + ["## Chronological log", "", "| time | type | action / result |", "|---|---|---|"]
    brk = [x for x in (sections or []) if x.get("t")]
    if brk:
        L[-4:-2] = ["## Chronological log", "", "### Section 1 (before the first operator break)", ""]
    for t, typ, txt in items:
        key = (int(t), typ, txt[:60])
        if key in seen:
            continue
        seen.add(key)
        while brk and t >= brk[0]["t"] - 1.0:
            b = brk.pop(0)
            k = len([x for x in sections if x.get("t")]) - len(brk) + 1
            L += ["", f"### Section {k}: {b['text']} (from scan #{b['num']}, {fmt_time(b['t'])[:16]})", "",
                  "| time | type | action / result |", "|---|---|---|"]
        L.append(f"| {fmt_time(t)} | {typ} | {txt} |")
    L += ["", NOTES_MARK, ""] + old_notes + [""]
    open(path, "w", encoding="utf-8").write("\n".join(L))
    render_html(path, f"Action log {os.path.basename(folder)}")
    return path


HTML_REFRESH_S = 60   # browser auto-reload of the generated HTML

HTML_CSS = """
body { font-family: sans-serif; max-width: 1600px; margin: 1em auto; font-size: 13px; line-height: 1.35; }
table { border-collapse: collapse; width: 100%; }
th, td { border: 1px solid #ccc; padding: 3px 6px; vertical-align: top; }
tr:nth-child(even) { background: #f6f6f6; }
td:first-child { white-space: nowrap; }
img { max-width: 100%; }
code { background: #eee; }
"""


def render_html(md_path, title):
    """Render a markdown file to HTML with pandoc.

    Self-contained HTML next to the .md (images embedded) for reading in a browser (auto refresh HTML_REFRESH_S).

    Args:
        md_path (str): markdown file.
        title (str): HTML page title.

    Returns:
        str | None: path of the HTML file, None if pandoc is missing or failed."""
    import shutil, subprocess, tempfile
    if not shutil.which("pandoc"):
        return None
    html = os.path.splitext(md_path)[0] + ".html"
    with tempfile.NamedTemporaryFile("w", suffix=".css", delete=False) as cf:
        cf.write(HTML_CSS)
    try:
        hdr = tempfile.NamedTemporaryFile("w", suffix=".html", delete=False)
        hdr.write(f'<meta http-equiv="refresh" content="{HTML_REFRESH_S}">\n'); hdr.close()
        subprocess.run(["pandoc", md_path, "-f", "gfm", "-s", "--embed-resources", "--css", cf.name, "-H", hdr.name,
                        "--resource-path", os.path.dirname(os.path.abspath(md_path)),
                        "--metadata", f"pagetitle={title}", "-o", html],
                       check=True, capture_output=True, timeout=120)
    except Exception as e:
        print(f"WARN html render: {e}", file=sys.stderr)
        return None
    finally:
        os.unlink(cf.name)
        try:
            os.unlink(hdr.name)
        except Exception:
            pass
    return html


# --------------------------------------------------------------------------------------------- best-of / exports

EXPORT_RE = re.compile(r"^(?P<scan>.*\d{3})-(?P<chan>(?:M-)?X[pm]-[^/]+?)\.nc(?P<flag>_\([^)]*\))?.*-snap\.(pdf|png)$", re.I)


def find_exports(folder):
    """Find operator-exported snapshots in a data folder.

    Operator-exported snapshots (GXSM: <scan>-<chan>.nc[_(not_saved)]-VZ...-snap.pdf|png) = 'considered good'.

    Args:
        folder (str): data folder.

    Returns:
        dict[str, list[dict]]: scan name -> list of {'file' (str), 'channel' (str), 'flag' (str),
        'mtime' (float, Unix s)}."""
    out = {}
    for n in os.listdir(folder):
        m = EXPORT_RE.match(n)
        if m:
            out.setdefault(m.group("scan"), []).append({"file": n, "channel": m.group("chan"),
                                                        "flag": (m.group("flag") or "").strip("_()"),
                                                        "mtime": os.path.getmtime(os.path.join(folder, n))})
    return out


def line_consistency(img):
    """Measure spike artifacts between adjacent scan lines.

    Artifact measures between adjacent scan lines (operator-calibrated 2026-11-20 on Udo NiPc picks):
    spike_frac = pixels deviating strongly from BOTH neighbouring lines (streaks, tip instabilities).
    good CH-AFM <= 0.001 (bad 314: 0.009, 799: 0.030); good STM <= 0.006 (bad 196: 0.060).

    Args:
        img (np.ndarray, shape (ny, nx), float): fresh image (topography in A or dF in Hz).

    Returns:
        dict: {} if smaller than 8 x 16, else {'spike_frac': float (0..1)}."""
    from scipy.ndimage import gaussian_filter
    if img.shape[0] < 8 or img.shape[1] < 16:
        return {}
    _, zl = plane_and_line_flatten(img)
    hp = zl - gaussian_filter(zl, (0, max(4.0, img.shape[1] / 12.0)))
    mid = hp[1:-1] - 0.5 * (hp[:-2] + hp[2:])
    rs = robust_sigma(mid)
    return {"spike_frac": float(np.mean(np.abs(mid) > 6 * rs)) if rs > 0 else 0.0}


SPIKE_MAX = {"HR-AFM": 0.005, "STM": 0.015}

BAD_TIP = ("shadow", "asymmetric-tip", "double-tip", "streaky", "Z_out_of_range", "I_not_tracking", "contact", "tip-change")


def best_of(scans, n_each=6):
    """Rank clear, undisturbed images (one per area).

    Rank clear, undisturbed images: HR-AFM (constant height, dF) and STM (topo); one per frame/area (no duplicates).
    Returns {'HR-AFM': [scan...], 'STM': [...]} and sets scan['best_score'] / scan['best_excluded'] (reason).
    Selected scans also get scan['best_rank'] = (category, rank).

    Args:
        scans (list[dict]): scan records with quality metrics and flags.
        n_each (int, optional): maximum images per category. Defaults to 6.

    Returns:
        dict[str, list[dict]]: 'HR-AFM' and 'STM' -> best scans, highest score first."""
    cand = {"HR-AFM": [], "STM": []}
    for sc in scans:
        q, fl = sc.get("quality", {}), sc.get("flags", [])
        afm = sc.get("mode") == "CH-AFM"
        sls = (sc.get("scan_program") or {}).get("sls")
        total = (sls["r1"] - sls["r0"]) if sls else sc["ny"]          # full SLS window or full frame
        full = sc["rows_done"] >= 0.9 * total
        bad = [f for f in fl if f.startswith(BAD_TIP)]
        if not full and not sc.get("exports"):          # operator-exported images count even if partial
            sc["best_excluded"] = "incomplete"; continue
        if bad:
            sc["best_excluded"] = "flags: " + ", ".join(bad); continue
        if q.get("spike_frac", 0) > SPIKE_MAX["HR-AFM" if afm else "STM"]:
            sc["best_excluded"] = f"line spikes/streaks ({100 * q['spike_frac']:.1f}%)"; continue
        if afm:
            if q.get("afm_line_jumps", 0) > 1:
                sc["best_excluded"] = "tip change during scan"; continue
            if q.get("afm_contrast_Hz", 0) < 1.5:      # featureless frame (no molecule / no contrast)
                sc["best_excluded"] = f"low dF contrast ({q.get('afm_contrast_Hz', 0):.1f} Hz)"; continue
            sc["best_score"] = q.get("afm_contrast_Hz", 0) / max(q.get("afm_noise_x_Hz", 1.0), 1e-3)
            cand["HR-AFM"].append(sc)
        else:
            if q.get("line_jumps", 0) > 1 or q.get("noise_interline_A") is None:
                sc["best_excluded"] = "line jumps / no metrics"; continue
            sc["best_score"] = 1.0 / (q["noise_interline_A"] + 0.005) / (1.0 + q.get("psf_tail_asym", 0.0) / 3.0)
            cand["STM"].append(sc)
    res = {}
    for k, lst in cand.items():
        lst.sort(key=lambda x: -x["best_score"])
        seen, pick = [], []
        for sc in lst:
            # same area = same range/pixels and overlapping centre (within 1/4 frame): keep only the best
            dup = next((p for p in seen if abs(p["rangex"] - sc["rangex"]) < 0.05 * sc["rangex"] and p["nx"] == sc["nx"]
                        and math.hypot(p["offsetx"] - sc["offsetx"], p["offsety"] - sc["offsety"]) < 0.25 * sc["rangex"]), None)
            if dup:
                sc["best_excluded"] = f"similar to {dup['name']}"; continue
            seen.append(sc); pick.append(sc)
            if len(pick) >= n_each:
                break
        for i, sc in enumerate(pick):
            sc["best_rank"] = (k, i + 1)
        res[k] = pick
    return res


def best_of_section(folder, scans, best):
    """Markdown 'Best of' section of the action log, plus operator exports with the automatic verdict.

    Args:
        folder (str): data folder (image paths are made relative to it).
        scans (list[dict]): scan records.
        best (dict[str, list[dict]]): result of best_of().

    Returns:
        list[str]: markdown lines."""
    rp = lambda p: os.path.relpath(os.path.realpath(p), os.path.realpath(folder))
    L = ["## Best of (automatic, clear and undisturbed; one per area)", "",
         "Ranking: HR-AFM = dF contrast / noise (constant height, no tip change); STM = low line-to-line noise, round tip "
         "portrait. Excluded: incomplete, tip/shadow/double-tip flags, streaks. EXPORT = operator exported a snapshot "
         "(reference for 'good').", ""]
    for k, lst in best.items():
        if not lst:
            continue
        L += [f"### {k}", "", "| image | scan | details |", "|---|---|---|"]
        for sc in lst:
            q = sc["quality"]
            img = f'<img src="{rp(sc["best_plot"])}" width="220">' if sc.get("best_plot") else ""
            ex = " **EXPORT**" if sc.get("exports") else ""
            if k == "HR-AFM":
                det = (f"CZ ref {_ff(sc.get('cz_ref_A'))} A, bias {sc['bias_V'] * 1000:.0f} mV, dF contrast "
                       f"{_ff(q.get('afm_contrast_Hz'), '{:.1f}')} Hz, noise {_ff(q.get('afm_noise_x_Hz'), '{:.3f}')} Hz")
            else:
                det = (f"U {sc['bias_V']:.3f} V, I {sc['setpoint_nA'] * 1000:.0f} pA, noise {_ff(q.get('noise_x_A'), '{:.3f}')} / "
                       f"{_ff(q.get('noise_interline_A'), '{:.3f}')} A, tip tail {_ff(q.get('psf_tail_asym'), '{:.1f}')}")
            L.append(f"| {img} | #{sc['best_rank'][1]} **{sc['name']}**{ex}<br>{fmt_time(sc['t_start'])}<br>"
                     f"{sc['rangex']:.0f} A / {sc['nx']} px ({sc['offsetx']:.0f},{sc['offsety']:.0f}) | {det}; score {sc['best_score']:.0f} |")
        L.append("")
    exp = [sc for sc in scans if sc.get("exports")]
    if exp:
        L += ["### Operator exports (reference for 'good')", "", "| scan | export(s) | automatic verdict |", "|---|---|---|"]
        for sc in sorted(exp, key=lambda x: x["t_start"]):
            br = sc.get("best_rank")
            ver = f"in Best-of {br[0]} #{br[1]}" if br else f"not selected: {sc.get('best_excluded', 'ranked lower')}"
            L.append(f"| {sc['name']} ({fmt_time(sc['t_start'])}) | {', '.join(e['file'] for e in sc['exports'])} | {ver} |")
        L.append("")
    return L


# --------------------------------------------------------------------------------------------- sample preparation

# operator convention in the NetCDF comment (appended per preparation step):
#   "+10s MolA @600mA"  (+ duration [s, ", min] <material> @ <source heating current mA|A>), optional "p max 2e-8"
#   "anneal @ 488K 10min", "anneal @ 488 K 2 min ... 688K 6min"
DEP_RE = re.compile(r"^\+\s*([\d.]+)\s*(s|sec|\"|''|min|m)\s*(.*?)\s*@\s*([\d.]+)\s*(mA|A)\b(.*)$", re.I)
ANNEAL_RE = re.compile(r"([\d.]+)\s*K\s*([\d.]+)\s*min", re.I)
PRESS_RE = re.compile(r"p\s*(?:max\s*)?=?\s*([\d.]+e[-+]?\d+)", re.I)
DEP_CUR_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(mA|A)?(?=\s*(?:\.\.\.|-|to|mA|A\b))", re.I)   # "650 ... 800mA", "600mA"
DEP_DUR_RE = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s*(s|sec|min|m|\"|'')(?=$|[\s,;)\]])", re.I)


def prep_lines(comment):
    """Extract the preparation notes from a NetCDF comment.

    Preparation notes of a NetCDF comment: drop 'user@host' and 'Session Date:' header lines.

    Args:
        comment (str | None): scan comment.

    Returns:
        list[str]: stripped non-empty note lines."""
    out = []
    for l in (comment or "").splitlines():
        l = l.strip()
        if not l or l.lower().startswith("session date") or re.match(r"^\S+@\S+$", l):
            continue
        out.append(l)
    return out


def parse_prep_line(l):
    """Parse one sample-preparation note line (deposition, anneal or free note).

    Args:
        l (str): note line, e.g. '+10s MolA @600mA', '+Mol-A @ 650 ... 800mA (ramp) 20s', 'anneal @ 488K 10min'.

    Returns:
        dict: 'type' (str) and 'text' (str, the line); for 'deposition' also 'duration_s' (float),
        'material' (str), 'current_mA' (float, maximum of a range), 'extra' (str), 'pressure_mbar'
        (float | None); for 'anneal' also 'steps_K_min' (list[tuple[float, float]], (T in K, duration in min)).
        Type 'note' for anything else."""
    m = DEP_RE.match(l)
    if m:
        dur = float(m.group(1)) * (60.0 if m.group(2).lower() in ("min", "m") else 1.0)
        cur = float(m.group(4)) * (1000.0 if m.group(5) == "A" else 1.0)
        pr = PRESS_RE.search(l)
        return {"type": "deposition", "duration_s": dur, "material": m.group(3).strip() or "?", "current_mA": cur,
                "extra": m.group(6).strip(" /"), "pressure_mbar": float(pr.group(1)) if pr else None, "text": l}
    # free-form deposition (operator style 2026-12-02): "+Mol-A @ 650 ... 800mA (ramp) 20s"
    #   material right after '+', current or current range after '@', duration anywhere (s, sec, min, ", '')
    if l.startswith("+") and "@" in l:
        mat, rest = l[1:].split("@", 1)
        amps = "mA" not in rest and re.search(r"\d\s*A\b", rest)          # unit given once, for the whole range
        curs = [float(x) * (1000.0 if amps else 1.0) for x, u in DEP_CUR_RE.findall(rest)]
        d = DEP_DUR_RE.search(l)
        if curs and d and not re.match(r"^\s*\d+(?:\.\d+)?\s*(?:s|sec|min|m|\"|'')(?:\s|$)", mat):
            dur = float(d.group(1)) * (60.0 if d.group(2).lower() in ("min", "m") else 1.0)
            extra = (f"current ramp {min(curs):g}-{max(curs):g} mA" if len(curs) > 1 else "") + \
                    (" (ramp)" if "ramp" in l.lower() and len(curs) < 2 else "")
            pr = PRESS_RE.search(l)
            return {"type": "deposition", "duration_s": dur, "material": mat.strip() or "?", "current_mA": max(curs),
                    "extra": extra.strip(), "pressure_mbar": float(pr.group(1)) if pr else None, "text": l}
    if "anneal" in l.lower():
        return {"type": "anneal", "steps_K_min": [(float(a), float(b)) for a, b in ANNEAL_RE.findall(l)], "text": l}
    # free-form anneal step without the word "anneal": "200C 475K 5' [0.5A {25.8V}] 488K act. 1230"
    #   (target in C and/or K, duration as N' or N min, actual temperature "NNNK act" preferred when given)
    if re.search(r"\d\s*C\b", l) and re.search(r"\d\s*K\b", l):
        act = re.search(r"([\d.]+)\s*K\s*act", l, re.I)
        tk = act.group(1) if act else re.search(r"([\d.]+)\s*K\b", l).group(1)
        dm = re.search(r"([\d.]+)\s*(?:'|min\b)", l)
        return {"type": "anneal", "steps_K_min": [(float(tk), float(dm.group(1)))] if dm else [], "text": l}
    return {"type": "note", "text": l}


def prep_stages(scans):
    """Derive the sample preparation stages from the scan comments.

    Stages of the sample preparation from the (growing) NetCDF comments, in time order. Scans whose comment has
    no prep lines (e.g. after a gxsm restart the notes were not re-entered) inherit the previous stage.
    Sets scan['prep_stage'] (int, 1-based).

    Args:
        scans (list[dict]): scan records (uses 'comment', 't_start', 'rows_done', 'ny', 'flags').

    Returns:
        list[dict]: stages with 'lines' (list[str], all notes), 'new' (list[dict], parse_prep_line() of the
        added lines), 'scans' (list[dict]), 'final' (dict | None, last good complete scan of the stage)."""
    stages, cur = [], None
    for sc in sorted(scans, key=lambda x: x["t_start"]):
        pl = prep_lines(sc.get("comment"))
        if pl and (cur is None or pl != cur["lines"]):
            new = pl[len(cur["lines"]):] if cur and pl[:len(cur["lines"])] == cur["lines"] else pl
            cur = {"lines": pl, "new": [parse_prep_line(l) for l in new], "scans": []}
            stages.append(cur)
        if cur is not None:
            cur["scans"].append(sc)
            sc["prep_stage"] = len(stages)
    for st in stages:
        good = [x for x in st["scans"] if x["rows_done"] >= 0.9 * x["ny"] and
                not any(f.startswith(BAD_TIP) for f in x.get("flags", []))]
        st["final"] = (good or st["scans"])[-1] if st["scans"] else None
    return stages


def prep_section(folder, stages):
    """Markdown 'Sample preparation' section of the action log (stages, cumulative deposition).

    Args:
        folder (str): data folder (image paths are made relative to it).
        stages (list[dict]): result of prep_stages().

    Returns:
        list[str]: markdown lines; [] if there are no stages."""
    if not stages:
        return []
    rp = lambda p_: os.path.relpath(os.path.realpath(p_), os.path.realpath(folder))
    L = ["## Sample preparation (from the NetCDF comments)", "",
         "Convention: `+10s <material> @600mA` = add 10 s deposition at source heating current 600 mA; "
         "`anneal @ 488K 10min`; optional pressure `p max 2e-8` (mbar).", "", "Notes (latest):", "", "```"] + \
        stages[-1]["lines"] + ["```", ""]
    tot = {}
    L += ["| stage | added step(s) | cumulative deposition | scans in this state | final image of this state |",
          "|---|---|---|---|---|"]
    for i, st in enumerate(stages):
        for d in st["new"]:
            if re.search(r"\bnew\s+prep", d["text"], re.I):     # "New preparation ..." -> fresh/cleaned sample
                tot = {}
            if d["type"] == "deposition":
                key = next((k for k in tot if re.sub(r"[-_\s]", "", k).lower() == re.sub(r"[-_\s]", "", d["material"]).lower()),
                           d["material"])                        # "Mol-A" == "MolA": one material
                tot[key] = tot.get(key, 0.0) + d["duration_s"]
        add = "<br>".join(
            (f"+{d['duration_s']:g} s **{d['material']}** @ {d['current_mA']:g} mA" + (f", p {d['pressure_mbar']:.1e} mbar" if d.get("pressure_mbar") else "")
             + (f" ({d['extra']})" if d.get("extra") else "")) if d["type"] == "deposition" else
            ("**anneal** " + ", ".join(f"{k:g} K {m:g} min" for k, m in d["steps_K_min"]) if d["type"] == "anneal" and d["steps_K_min"] else d["text"])
            for d in st["new"]) or "(repeated notes)"
        cum = ", ".join(f"{k}: {v:g} s" for k, v in tot.items()) or "-"
        fin = st.get("final")
        img = (f'<img src="{rp(fin["prep_plot"])}" width="200"><br>' if fin and fin.get("prep_plot") else "") + \
              (f"{fin['name']} ({fmt_time(fin['t_start'])[5:16]}, {fin['rangex']:.0f} A)" if fin else "-")
        L.append(f"| {i + 1} | {add} | {cum} | {len(st['scans'])} ({fmt_time(st['scans'][0]['t_start'])[5:16]}..) | {img} |")
    L.append("")
    return L


# --------------------------------------------------------------------------------------------- per-user index

def write_user_index(uroot):
    """Write the per-user review index over all reviewed sessions.

    <user>/_spm-review/index.jsonl (+ index.md/html): one record per session / scan / action / series / note,
    aggregated from all <user>/_spm-review/**/timeline.json and the sessions' action-log Notes. Relative paths only.

    Args:
        uroot (str): user root folder.

    Returns:
        str: path of index.jsonl."""
    cfg = load_users_cfg()
    rd = os.path.join(uroot, cfg["review_dir_name"])
    recs, rows = [], []
    for tj in sorted(glob.glob(os.path.join(rd, "**", "timeline.json"), recursive=True)):
        try:
            d = json.load(open(tj))
        except Exception:
            continue
        sess = d.get("folder") or os.path.relpath(os.path.dirname(tj), rd)
        sc, acts = d.get("scans", []), [v for g in d.get("interventions", []) for v in g.get("gvps", [])]
        ts = [x.get("t_start") for x in sc if x.get("t_start")]
        pst = prep_stages([dict(x, flags=x.get("flags") or []) for x in sc if x.get("t_start")]) if sc else []
        recs.append({"type": "session", "session": sess, **session_info(os.path.basename(sess)),
                     "preparation": [{"stage": i + 1, "steps": st["new"], "n_scans": len(st["scans"]),
                                      "final_image": st["final"]["name"] if st.get("final") else None}
                                     for i, st in enumerate(pst)] or None,
                     "t_first": min(ts) if ts else None, "t_last": max(ts) if ts else None,
                     "n_scans": len(sc), "n_actions": len(acts)})
        for x in sc:
            recs.append({"type": "scan", "session": sess, "name": x.get("name"), "t": x.get("t_start"),
                         "frame_A": x.get("rangex"), "px": x.get("nx"), "offset_A": [x.get("offsetx"), x.get("offsety")],
                         "bias_V": x.get("bias_V"), "setpoint_nA": x.get("setpoint_nA"), "cz_ref_A": x.get("cz_ref_A"),
                         "mode": x.get("mode", "STM"), "sls": x.get("sls_window"), "rows_done": x.get("rows_done"),
                         "end": x.get("end_reason"), "quality": x.get("quality"), "flags": x.get("flags"),
                         "exports": [e.get("file") for e in x.get("exports", [])] or None, "best_rank": x.get("best_rank"),
                         "best_excluded": x.get("best_excluded"),
                         "files": x.get("files")})
        for v in acts:
            zt = v.get("z_action") or {}
            kind = ("sts" if v.get("sts") else "dFz" if zt.get("type") == "dFz" else
                    "tip_crash" if zt.get("type") == "crash" or "Z-dip" in (v.get("kind") or "") else
                    "bias_pulse" if "bias-pulse" in (v.get("kind") or "") else
                    "time_spectroscopy" if "time-spectroscopy" in (v.get("kind") or "") else "other")
            recs.append({"type": "action", "session": sess, "name": v.get("name"), "t": v.get("t"),
                         "mode": v.get("vp_mode"), "kind": kind, "label": v.get("kind"),
                         "program_id": v.get("program_id"), "recipe": v.get("recipe"),
                         "site_px": [v.get("iXS"), v.get("iYS")],
                         "outcome": {k: v.get(k) for k in ("dZ_fb_A", "Z_noise_before_A", "Z_noise_after_A",
                                                           "dF_before", "dF_after", "I_before", "I_after",
                                                           "sts_hysteresis") if v.get(k) is not None},
                         "z_action": zt or None, "before_after": v.get("ba_names"),
                         "assessment": v.get("assessment"), "file": v.get("file")})
        al = os.path.join(uroot, sess, ACTION_LOG)
        if os.path.exists(al):
            txt = open(al, encoding="utf-8").read()
            if NOTES_MARK in txt:
                for l in txt.split(NOTES_MARK, 1)[1].splitlines():
                    if l.startswith("- "):
                        recs.append({"type": "note", "session": sess, "text": l[2:]})
        rows.append((sess, recs[-1] if False else None, len(sc), len(acts), ts))
    with open(os.path.join(rd, "index.jsonl"), "w", encoding="utf-8") as fh:
        for r in recs:
            fh.write(json.dumps(r, default=str) + "\n")
    L = [f"# SPM review index -- {os.path.basename(uroot)}", "",
         f"Generated {fmt_time(dt.datetime.now().timestamp())}. Machine-readable: `index.jsonl` (sessions, scans, actions, notes).", "",
         "| session | first | last | scans | actions | action log |", "|---|---|---|---|---|---|"]
    for sess, _, nsc, nac, ts in sorted(rows, key=lambda x: min(x[4]) if x[4] else 0):
        link = os.path.join("..", sess, ACTION_LOG.replace(".md", ".html"))
        L.append(f"| {sess} | {fmt_time(min(ts)) if ts else '-'} | {fmt_time(max(ts)) if ts else '-'} | {nsc} | {nac} | "
                 f"[action-log.html]({link}) |")
    md = os.path.join(rd, "index.md")
    open(md, "w", encoding="utf-8").write("\n".join(L) + "\n")
    render_html(md, f"SPM review {os.path.basename(uroot)}")
    return os.path.join(rd, "index.jsonl")


# --------------------------------------------------------------------------------------------- impact imprint

def _crop_world(scan, xw, yw, half_A, rows_ok=None):
    """Flattened square topography crop around a world position.

    Args:
        scan (dict): scan record.
        xw (float): world X in A.
        yw (float): world Y in A.
        half_A (float): half width of the crop in A.
        rows_ok (np.ndarray | None, optional): (ny,) bool mask of usable rows; None = scan['_rows'].
            Defaults to None.

    Returns:
        np.ndarray | None: crop, shape (2h+1, 2h+1), float, A (h = round(half_A / dx)); None if the site is
        outside the image or not freshly scanned."""
    px = world_to_pixel(scan, xw, yw)
    if px is None:
        return None
    c, r = int(round(px[0])), int(round(px[1]))
    h = int(round(half_A / scan["dx"]))
    if r - h < 0 or c - h < 0 or r + h >= scan["ny"] or c + h >= scan["nx"]:
        return None
    rows = scan["_rows"] if rows_ok is None else rows_ok
    if not rows[r - h:r + h + 1].all():
        return None                                   # site not (freshly) scanned
    crop = scan["_topo"][r - h:r + h + 1, c - h:c + h + 1]
    _, zl = plane_and_line_flatten(crop)
    return zl


def impact_imprint(before, after, xw, yw, half_A=80.0, after_rows=None):
    """Measure the imprint of a tip dip on the surface (after - before around the site).

    Imprint of a tip dip on the surface: after - before around the dip site (drift-registered).
    The imprint is ~ a negative replica of the contacting apex: compact/round = single symmetric apex;
    elongated / multi-lobed = asymmetric or multiple contact or lateral motion.  Units A.

    Args:
        before (dict | None): scan record before the dip.
        after (dict | None): scan record after the dip (same pixel size required).
        xw (float): dip site world X in A.
        yw (float): dip site world Y in A.
        half_A (float, optional): half width of the compared region in A. Defaults to 80.0.
        after_rows (np.ndarray | None, optional): (ny,) bool mask of usable rows of the after scan. Defaults to None.

    Returns:
        dict: {'error': str} if not comparable; else 'drift_px' (list[int], [x, y] registration shift),
        'diff_noise_A', 'thr_A' (float), 'imprint' (str: 'none', 'none near site' or 'found'), '_diff'
        (np.ndarray, 2D, difference image in A); if found also 'height_A', 'area_A2', 'eq_diam_A', 'aspect',
        'offset_A', 'volume_A3' (float) and 'lobes' (int)."""
    from scipy import ndimage
    if before is None or after is None or abs(before["dx"] - after["dx"]) > 1e-3 * before["dx"]:
        return {"error": "need before/after with same pixel size"}
    A = _crop_world(before, xw, yw, half_A)
    B = _crop_world(after, xw, yw, half_A, rows_ok=after_rows)
    if A is None or B is None:
        return {"error": "dip site not covered by fresh data in before/after"}
    # register (drift) by FFT cross-correlation of high-passed crops, integer shift, max 20 A
    hp = lambda z: z - ndimage.gaussian_filter(z, 4)
    cc = np.fft.fftshift(np.real(np.fft.ifft2(np.fft.fft2(hp(A)) * np.conj(np.fft.fft2(hp(B))))))
    cy, cx = np.array(cc.shape) // 2
    lim = int(round(20.0 / before["dx"]))
    win = cc[cy - lim:cy + lim + 1, cx - lim:cx + lim + 1]
    sy, sx = np.unravel_index(np.argmax(win), win.shape)
    sy, sx = int(sy - lim), int(sx - lim)
    Bs = np.roll(np.roll(B, sy, axis=0), sx, axis=1)
    m = max(abs(sy), abs(sx)) + 1
    d = (Bs - A)[m:-m, m:-m]
    d -= np.median(d)
    noise = robust_sigma(d)
    thr = max(4 * noise, 0.3)
    lab, n = ndimage.label(d > thr)
    res = {"drift_px": [sx, sy], "diff_noise_A": noise, "thr_A": thr, "_diff": d}
    if n == 0:
        res["imprint"] = "none"
        return res
    cyx = (np.array(d.shape) - 1) / 2.0
    best, bd = None, 1e9
    for k in range(1, n + 1):
        yy, xx = np.nonzero(lab == k)
        dist = math.hypot(yy.mean() - cyx[0], xx.mean() - cyx[1]) * before["dx"]
        if dist < bd:
            best, bd = k, dist
    if bd > 30:
        res["imprint"] = "none near site"
        return res
    yy, xx = np.nonzero(lab == best)
    cov = np.cov(np.vstack([xx, yy])) if len(xx) > 2 else np.eye(2)
    ev = np.sort(np.linalg.eigvalsh(cov))[::-1]
    reg = np.where(lab == best, d, 0.0)
    pk = (reg == ndimage.maximum_filter(reg, size=max(3, int(round(4.0 / before["dx"]))))) & \
         (reg > thr + 0.5 * (reg.max() - thr))
    res.update({"imprint": "found", "height_A": float(reg.max()), "area_A2": float(len(xx) * before["dx"] ** 2),
                "eq_diam_A": float(2 * math.sqrt(len(xx) / math.pi) * before["dx"]),
                "aspect": float(math.sqrt(ev[0] / max(ev[1], 1e-9))), "lobes": int(pk.sum()),
                "offset_A": float(bd), "volume_A3": float(reg.sum() * before["dx"] ** 2)})
    return res


# --------------------------------------------------------------------------------------------- plots

def display_image(scan, maxpix=900):
    """Flattened full-frame topography for display (unscanned area NaN), subsampled.

    Args:
        scan (dict): scan record (uses '_topo', '_rows', '_cols').
        maxpix (int, optional): maximum size per axis. Defaults to 900.

    Returns:
        tuple[np.ndarray, int]: (img, step): img 2D float in A with NaN outside the fresh region, step (int)
        = subsampling factor."""
    z = scan["_topo"].copy()
    rows = scan["_rows"]
    img = np.full(z.shape, np.nan)
    c0, c1 = scan.get("_cols", (0, z.shape[1]))
    if rows.sum() >= 8:
        zp, zl = plane_and_line_flatten(z[rows][:, c0:c1])
        img[np.ix_(rows, np.arange(c0, c1))] = zl
    step = max(1, int(math.ceil(max(z.shape) / maxpix)))
    return img[::step, ::step], step


def draw_scan(ax, scan, title, markers=()):
    """Draw a scan image with markers, flags and parameters into a matplotlib axis.

    Args:
        ax (matplotlib.axes.Axes): target axis.
        scan (dict): scan record.
        title (str): axis title (flags are appended).
        markers (Iterable[tuple[float, float, str]], optional): (col, row, label) in full-image pixels.
            Defaults to ().

    Returns:
        None."""
    img, step = display_image(scan)
    finite = img[np.isfinite(img)]
    vmin, vmax = (np.percentile(finite, [1, 99]) if finite.size else (0, 1))
    ax.imshow(img, cmap="afmhot", vmin=vmin, vmax=vmax, interpolation="nearest")
    for (c, r, lab) in markers:
        ax.plot(c / step, r / step, "c+", ms=14, mew=2)
        ax.annotate(lab, (c / step, r / step), color="c", fontsize=7, xytext=(4, 4), textcoords="offset points")
    q = scan.get("quality", {})
    ax.set_title(title + ("\n" + " ".join(scan.get("flags", [])) if scan.get("flags") else ""), fontsize=8)
    ax.set_xlabel(f"{scan['rangex']:.0f}x{scan['rangey']:.0f}A  off {scan['offsetx']:.0f},{scan['offsety']:.0f}  "
                  f"U {scan['bias_V']:.3f}V I {scan['setpoint_nA']*1000:.1f}pA\n"
                  f"rows {scan['rows_done']}/{scan['ny']}  noise_x {q.get('noise_x_A', float('nan')):.3f}A  "
                  f"interline {q.get('noise_interline_A', float('nan')):.3f}A  jumps {q.get('line_jumps', '-')}  "
                  f"Itrk {q.get('I_track_err_rel', float('nan')):.2f}", fontsize=7)
    ax.set_xticks([]); ax.set_yticks([])


def plot_scan(scan, path):
    """Save a single-scan overview plot.

    Args:
        scan (dict): scan record.
        path (str): output PNG path.

    Returns:
        None."""
    import matplotlib.pyplot as plt
    fig, ax = plt.subplots(figsize=(6, 6.6))
    draw_scan(ax, scan, f"{scan['name']}  {fmt_time(scan['t_start'])}")
    fig.tight_layout(); fig.savefig(path, dpi=110); plt.close(fig)


def plot_intervention(idx, g, path):
    """Save the intervention figure: before scan | GVP traces (dZ, bias, |I|, dF) | after scan.

    Args:
        idx (int): intervention index (title).
        g (dict): intervention group from build_timeline().
        path (str): output PNG path.

    Returns:
        None."""
    import matplotlib.pyplot as plt
    fig = plt.figure(figsize=(16, 5.8))
    gs = fig.add_gridspec(4, 3, width_ratios=[1, 1.3, 1])
    for col, scan, lab in ((0, g["prev"], "BEFORE"), (2, g["next"], "AFTER")):
        ax = fig.add_subplot(gs[:, col])
        if scan is None:
            ax.text(0.5, 0.5, f"no scan {lab.lower()}", ha="center"); ax.axis("off"); continue
        mk = []
        for v in g["gvps"]:
            w = vp_world_xy(v)
            px = world_to_pixel(scan, *w) if w else None
            if px:
                mk.append((px[0], px[1], v["name"][-5:]))
        draw_scan(ax, scan, f"{lab}: {scan['name']}  {fmt_time(scan['t_start'])}", mk)
    labels = [("_Z", "dZ (A)"), ("_U", "Bias (V)"), ("_I", "|I| (nA)"), ("_F", "dF (Hz)")]
    for r, (k, lab) in enumerate(labels):
        ax = fig.add_subplot(gs[r, 1])
        for v in g["gvps"]:
            y = v[k]
            if y is None or not len(y):
                continue
            t = (v["_t"] - v["_t"][0]) / 1000.0
            if k == "_Z":
                y = y - (v["ZS"] if v["ZS"] is not None else y[0])
            if k == "_I":
                ax.set_yscale("log"); y = np.abs(y) + 1e-5
            ax.plot(t, y, lw=0.8, label=v["name"][-5:])
        ax.set_ylabel(lab, fontsize=7); ax.tick_params(labelsize=6)
        if r == 0:
            ax.set_title(f"#{idx} GVP: " + " | ".join(f"{v['name'][-5:]}: {v['kind']}" for v in g["gvps"][:3]), fontsize=7)
            if len(g["gvps"]) > 1:
                ax.legend(fontsize=6)
        if r == len(labels) - 1:
            ax.set_xlabel("t (s)", fontsize=7)
    d = g["delta"]
    fig.suptitle(f"Intervention #{idx}  {fmt_time(g['gvps'][0]['t'])}  ({len(g['gvps'])} GVP)  "
                 f"Δnoise_x {d.get('noise_x_A', float('nan')):+.3f}A  Δinterline {d.get('noise_interline_A', float('nan')):+.3f}A  "
                 f"Δjumps {d.get('line_jumps', float('nan')):+.0f}  ΔItrk {d.get('I_track_err_rel', float('nan')):+.2f}"
                 + ("   [same frame]" if g["same_frame"] else "") + ("   [GVP during/at end of scan]" if g["during_prev_scan"] else ""),
                 fontsize=9)
    fig.tight_layout(); fig.savefig(path, dpi=100); plt.close(fig)


# --------------------------------------------------------------------------------------------- SPM head temperature
# CryoBox (Createc) values are pushed by ~/PVE-CryoBox/CryoBox2InfluxDB.py into the local InfluxDB 2.
# "4Wire Sensor 1 Temperature" = SPM head + sample temperature (K). Only used for data of the current year.
# Overrides: "influx" dict in spm_review_users.json; token from env SPM_INFLUX_TOKEN or the logger script variable.
INFLUX_DEFAULTS = {"url": "http://localhost:8086", "org": "CryoControl", "bucket": "CryoControl",
                   "measurement": "CryoControl", "field": "4Wire Sensor 1 Temperature",
                   "token_env": "SPM_INFLUX_TOKEN", "token_source": "~/PVE-CryoBox/CryoBox2InfluxDB.py",
                   "token_var": "token_monitoring_cryobox_only", "warn_K": 6.0, "drift_K": 0.5, "every_s": 60}


def _influx_cfg():
    """InfluxDB settings: INFLUX_DEFAULTS updated by the 'influx' dict of the users config.

    Args:
        None.

    Returns:
        dict: keys 'url', 'org', 'bucket', 'measurement', 'field', 'token_env', 'token_source', 'token_var'
        (str), 'warn_K', 'drift_K' (float, K), 'every_s' (int, s)."""
    c = dict(INFLUX_DEFAULTS)
    try:
        c.update(load_users_cfg().get("influx", {}))
    except Exception:
        pass
    return c


def _influx_token(c):
    """Get the InfluxDB read token from the environment or the CryoBox logger script.

    Args:
        c (dict): settings from _influx_cfg().

    Returns:
        str | None: token, None if not found."""
    tok = os.environ.get(c["token_env"])
    if tok:
        return tok
    try:
        src = open(os.path.expanduser(c["token_source"]), errors="replace").read()
        m = re.search(r"^\s*" + re.escape(c["token_var"]) + r"\s*=\s*['\"]([^'\"]+)['\"]", src, re.M)
        return m.group(1) if m else None
    except OSError:
        return None


def _rfc3339_ts(x):
    """Convert an InfluxDB RFC3339 time stamp to epoch seconds.

    InfluxDB RFC3339 time (nanosecond fraction, 'Z') -> epoch seconds.

    Args:
        x (str): time stamp, e.g. '2026-12-01T10:00:00.123456789Z' (UTC).

    Returns:
        float: Unix time in s.

    Raises:
        ValueError: if x is not in the expected format."""
    m = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d+))?Z?$", x.strip())
    if not m:
        raise ValueError(x)
    t = dt.datetime.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S").replace(tzinfo=dt.timezone.utc).timestamp()
    return t + (float("0." + m.group(2)) if m.group(2) else 0.0)


def head_temperature_series(t0, t1):
    """Query the SPM head/sample temperature series from InfluxDB.

    (times[s], T[K]) of the SPM head/sample sensor, 1-min means, or None (no InfluxDB / token / data).
    Restricted to the current year (older sessions: no logger data worth querying).

    Args:
        t0 (float): start, Unix s.
        t1 (float): end, Unix s (clamped to now + 1 h).

    Returns:
        tuple[np.ndarray, np.ndarray] | None: (times in Unix s, temperatures in K), both shape (n,), float,
        sorted by time; None on missing token, failed query or no data."""
    import urllib.request
    c = _influx_cfg()
    year0 = dt.datetime(dt.datetime.now().year, 1, 1).timestamp()
    t0 = max(t0, year0)
    t1 = min(t1, dt.datetime.now().timestamp() + 3600)   # bogus far-future file times (seen: year 2976653) -> clamp
    if t1 <= t0:
        return None
    tok = _influx_token(c)
    if not tok:
        print("WARN head temperature: no InfluxDB token (set SPM_INFLUX_TOKEN)", file=sys.stderr)
        return None
    iso = lambda t: dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    q = (f'from(bucket: "{c["bucket"]}") |> range(start: {iso(t0)}, stop: {iso(t1)}) '
         f'|> filter(fn: (r) => r._measurement == "{c["measurement"]}" and r._field == "{c["field"]}") '
         f'|> aggregateWindow(every: {int(c["every_s"])}s, fn: mean, createEmpty: false) |> keep(columns: ["_time", "_value"])')
    req = urllib.request.Request(f'{c["url"]}/api/v2/query?org={c["org"]}', data=q.encode(), method="POST",
                                 headers={"Authorization": f"Token {tok}", "Accept": "application/csv",
                                          "Content-type": "application/vnd.flux"})
    try:
        txt = urllib.request.urlopen(req, timeout=60).read().decode(errors="replace")
    except Exception as e:
        print(f"WARN head temperature: InfluxDB query failed: {e}", file=sys.stderr)
        return None
    ts, vs, it, iv = [], [], None, None
    for line in txt.splitlines():
        f = line.strip().split(",")
        if "_time" in f and "_value" in f:
            it, iv = f.index("_time"), f.index("_value")
            continue
        if it is None or len(f) <= max(it, iv) or not f[it]:
            continue
        try:
            ts.append(_rfc3339_ts(f[it]))
            vs.append(float(f[iv]))
        except ValueError:
            continue
    if not ts:
        return None
    o = np.argsort(ts)
    return np.asarray(ts)[o], np.asarray(vs)[o]


def annotate_head_temperature(scans, vps):
    """Annotate scans and GVP runs with the SPM head temperature.

    Adds s['T_head_K'] = {mean, min, max} per scan (over the scan time) and v['T_head_K'] per GVP run; flags warm or
    drifting head temperature; returns a report section (list of lines) or [].
    Flags appended to s['flags']: 'T_head(xK)' above warn_K, 'T_drift(dK)' above drift_K.

    Args:
        scans (list[dict]): scan records (modified in place).
        vps (list[dict]): GVP records (modified in place; 'T_head_K' float, K).

    Returns:
        list[str]: markdown lines of the temperature section; [] without scans or temperature data."""
    if not scans:
        return []
    c = _influx_cfg()
    t0 = min(s["t_start"] for s in scans) - 3600
    t1 = max(max(s["t_end"] for s in scans), max((v["t"] for v in vps), default=0)) + 600
    ser = head_temperature_series(t0, t1)
    if ser is None:
        return []
    ts, T = ser

    def window(a, b):
        """Temperatures within a time window (+-30 s), else the nearest value within 5 min.

        Args:
            a (float): window start, Unix s.
            b (float): window end, Unix s.

        Returns:
            np.ndarray | None: temperatures in K, shape (n,); None if no sample is close enough."""
        m = (ts >= a - 30) & (ts <= b + 30)
        if m.any():
            return T[m]
        j = int(np.argmin(np.abs(ts - 0.5 * (a + b))))
        return T[j:j + 1] if abs(ts[j] - 0.5 * (a + b)) < 300 else None
    for s in scans:
        w = window(s["t_start"], max(s["t_end"], s["t_start"]))
        if w is None:
            continue
        s["T_head_K"] = {"mean": float(w.mean()), "min": float(w.min()), "max": float(w.max())}
        if w.max() > c["warn_K"]:
            s["flags"].append(f"T_head({w.max():.1f}K)")
        elif w.max() - w.min() > c["drift_K"]:
            s["flags"].append(f"T_drift({w.max() - w.min():.2f}K)")
    for v in vps:
        w = window(v["t"] - v.get("duration_s", 0.0), v["t"])
        if w is not None:
            v["T_head_K"] = float(w.mean())
    # warm periods (> warn_K) within the session span, e.g. sample transfer after annealing, cryostat refill/warm-up
    warm, cur = [], None
    for t_, v_ in zip(ts, T):
        if v_ > c["warn_K"]:
            cur = [t_, t_, v_, t_] if cur is None else [cur[0], t_, max(cur[2], v_), t_ if v_ >= cur[2] else cur[3]]
        elif cur is not None:
            warm.append(cur); cur = None
    if cur is not None:
        warm.append(cur)
    inscan = [s for s in scans if s.get("T_head_K")]
    L = ["## SPM head / sample temperature (CryoBox, InfluxDB)", "",
         f"Sensor `{c['field']}`, {c['every_s']} s means. Range over the session: {T.min():.2f} – {T.max():.2f} K"
         + (f"; during scans {min(s['T_head_K']['min'] for s in inscan):.2f} – {max(s['T_head_K']['max'] for s in inscan):.2f} K" if inscan else "")
         + f". Flags: `T_head(xK)` = scan with T > {c['warn_K']:g} K, `T_drift(dK)` = T change > {c['drift_K']:g} K during the scan.", ""]
    if warm:
        L += [f"Warm periods (T > {c['warn_K']:g} K):", "", "| from | to | peak | at |", "|---|---|---|---|"]
        L += [f"| {fmt_time(a)} | {fmt_time(b)} | {p:.1f} K | {fmt_time(tp)[11:]} |" for a, b, p, tp in warm[-30:]]
        L.append("")
    return L


# --------------------------------------------------------------------------------------------- report

def write_report(out, folder, scans, groups, vps_unplaced, t_section=None):
    """Write the session review report timeline.md (+ HTML) into the output folder.

    Sections: metric legend, optional temperature section, timeline table of scans and GVP runs, GVP
    interventions before -> after, GVP program catalogue and GVP files without valid date.

    Args:
        out (str): output folder.
        folder (str): data folder (title).
        scans (list[dict]): scan records.
        groups (list[dict]): intervention groups from build_timeline().
        vps_unplaced (list[dict]): GVP records without time stamp.
        t_section (list[str] | None, optional): markdown lines of the temperature section. Defaults to None.

    Returns:
        None."""
    L = [f"# Session review: {folder}", "",
         f"Generated {fmt_time(dt.datetime.now().timestamp())} by spm_session_review.py (read-only analysis).", "",
         "Metrics (topo after plane + line flatten): noise_x = in-line white noise, interline = line-to-line noise,",
         "jumps = abrupt line offsets (tip changes/streaks), Itrk = robust std of current / setpoint (feedback tracking).", "",
         ] + (t_section or []) + ["## Timeline", "",
         "| time | item | what | rows | noise_x Å | interline Å | jumps | Itrk | dF med Hz | flags |",
         "|---|---|---|---|---|---|---|---|---|---|"]
    items = [(s["t_start"], "scan", s) for s in scans] + [(v["t"], "gvp", v) for g in groups for v in g["gvps"]]
    for t, kind, o in sorted(items, key=lambda x: x[0]):
        if kind == "scan":
            q = o["quality"]
            ue = ", ".join(f"{k}x{v['n']}" for k, v in o["user_events"].items() if v["n"] > 1)
            sp, up = o.get("scan_program"), o.get("program_updates") or []
            if sp:
                ue += f" line {sp['line_time_s']:.2f}s"
            if up:
                lt = [u.get("line_time_s") for u in up if u.get("line_time_s")]
                ue += f" prog-updates x{len(up)}" + (f" (line time -> {', '.join(f'{x:.2f}' for x in lt[:4])}s)" if lt else "")
            L.append(f"| {fmt_time(t)} | **{o['name']}** | scan {o['rangex']:.0f}Å {o['nx']}px off({o['offsetx']:.0f},{o['offsety']:.0f}) "
                     f"U={o['bias_V']:.3f}V I={o['setpoint_nA']*1000:.1f}pA v={o['speed_A_s']:.0f}Å/s"
                     + (f" {ue}" if ue else "") + (f" T={o['T_head_K']['mean']:.2f}K" if o.get("T_head_K") else "") +
                     f" | {o['rows_done']}/{o['ny']} | {q.get('noise_x_A', float('nan')):.3f} | {q.get('noise_interline_A', float('nan')):.3f} "
                     f"| {q.get('line_jumps', '-')} | {q.get('I_track_err_rel', float('nan')):.2f} | {q.get('dF_median_Hz', float('nan')):.1f} | {' '.join(o['flags'])} |")
        else:
            px = f" px({o['iXS']},{o['iYS']})" if o.get("iXS") is not None and o["iXS"] >= 0 else ""
            pid = f" prog#{o['program_id']}" if o.get("program_id") else ""
            plot = f'<br><img src="tiptune/{o["name"]}_ZS-Topo.png" width="340">' if o.get("tiptune_plot") else ""
            L.append(f"| {fmt_time(t)} | ↳ {o['name']} | GVP {o['kind']} ({o['duration_s']:.1f}s){px}{pid}{plot} | | | | | | | |")
    L += ["", "## GVP interventions: before → after", ""]
    for i, g in enumerate(groups):
        p, n, d = g["prev"], g["next"], g["delta"]
        L.append(f"### #{i} {fmt_time(g['gvps'][0]['t'])} — {', '.join(v['name'] for v in g['gvps'])}")
        L.append(f"- before: {p['name'] if p else '-'}, after: {n['name'] if n else '-'}"
                 + (" (same frame)" if g["same_frame"] else "") + (" — GVP during/at end of previous scan" if g["during_prev_scan"] else ""))
        for v in g["gvps"]:
            L.append(f"- {fmt_time(v['t'])} {v['name']}: {v['kind']}" +
                     (f"; program #{v['program_id']}: {v['program_txt']}" if v.get("program_txt") else
                      "; sections: " + "; ".join(f"{s['dt_ms']:.0f}ms dZ{s['dZ_A']:+.1f}" + (f" U{s['U_V']:+.2f}" if 'U_V' in s else "") for s in v["sections"])))
        if d:
            L.append("- Δ(after−before): " + ", ".join(f"{k} {v:+.3g}" for k, v in d.items() if k != "line_jump_thr_A"))
        L.append(f"- figure: interventions/intervention_{i:03d}.png")
        L.append("")
    progs = {}
    for g in groups:
        for v in g["gvps"]:
            if v.get("program_id"):
                d = progs.setdefault(v["program_id"], {"n": 0, "saved": 0, "txt": v["program_txt"], "kind": v["kind"], "first": v["t"], "last": v["t"],
                                                       "recipe": v.get("recipe")})
                d["n"] += 1; d["saved"] += 0 if v.get("saved") is False else 1; d["last"] = v["t"]
    if progs:
        L += ["## GVP program catalogue (from gxsm event log)", "",
              "Recipe = parameters of build_gvp_tip_dip_program (copilot) recovered from the logged [pcNN] rows.", "",
              "| prog | runs | saved | kind | recipe | first | last | vectors (duration, dU, dZ; dZ<0 = tip down) |", "|---|---|---|---|---|---|---|---|"]
        for pid, d in sorted(progs.items(), key=lambda x: -x[1]["n"]):
            rc = d.get("recipe")
            rtxt = (f"dip {rc['dip_depth_A']:+.1f}A ramp {rc['ramp_time_s']:.0f}s contact {rc['contact_bias_V']:+.2f}V "
                    f"scan {rc['scan_bias_V']:+.2f}V recov {rc['recovery_depth_A']:+.0f}A (ret row{rc['recovery_return_row']})") if rc else ""
            L.append(f"| {pid} | {d['n']} | {d['saved']} | {d['kind']} | {rtxt} | {fmt_time(d['first'])} | {fmt_time(d['last'])} | {d['txt']} |")
        L.append("")
    if vps_unplaced:
        L += ["## GVP files without valid date", ""] + [f"- {v['name']}" for v in vps_unplaced]
    open(os.path.join(out, "timeline.md"), "w").write("\n".join(L) + "\n")
    render_html(os.path.join(out, "timeline.md"), f"Session review {os.path.basename(folder)}")


def main():
    """Command line entry point: parse arguments, then run events-only, batch, watch or a single review.

    Args:
        None (reads sys.argv; see --help).

    Returns:
        None."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder", nargs="?", help="GXSM AutoSave folder (read only)")
    ap.add_argument("--batch", nargs="*", metavar="USER_ROOT",
                    help="process all date-stamped session folders of the given user roots (BNLBox2T/<User>), "
                         "or of all allow-listed users if none given; incremental (skips unchanged sessions)")
    ap.add_argument("--dry-run", action="store_true", help="with --batch: only list what would be processed")
    ap.add_argument("--events-only", action="store_true",
                    help="only write the session event-log excerpt(s) gxsm-events-<session>.log (fast, no image analysis)")
    ap.add_argument("--force", action="store_true", help="with --batch: re-process even unchanged sessions")
    ap.add_argument("--mem-limit-gb", type=float, default=3.0, help="address-space cap (GB) of the analysis process (per session with --batch; 0 = none)")
    ap.add_argument("--min-avail-gb", type=float, default=8.0, help="with --batch: start a session only if this much RAM is available; with --watch: postpone regeneration below this")
    ap.add_argument("--max-swap-used-gb", type=float, default=12.0, help="with --batch: wait while more swap than this is in use")
    ap.add_argument("--pause-s", type=float, default=30.0, help="with --batch: pause between sessions")
    ap.add_argument("--redo-older-than", help="with --batch: also redo sessions whose review is older than 'YYYY-MM-DD HH:MM'")
    ap.add_argument("--session-timeout-h", type=float, default=3.0, help="with --batch: timeout per session")
    ap.add_argument("--batch-exclude", action="append", help="with --batch: session folder(s) to skip (e.g. live-watched)")
    ap.add_argument("--out", help="output folder (default ./session_review/<folder name>)")
    ap.add_argument("--no-plots", action="store_true")
    ap.add_argument("--log", action="append", help="gxsm event log(s), default ~/Ev_<Mon><YYYY>.log covering the session")
    ap.add_argument("--no-log", action="store_true", help="do not use the gxsm event log")
    ap.add_argument("--max-scan-px", type=int, default=0,
                    help="skip scans larger than N x N pixels (e.g. 2048 while watching a live session); 0 = no limit")
    ap.add_argument("--max-mem-pressure", type=float, default=5.0,
                    help="with --watch: postpone regeneration while memory pressure (PSI some avg10, %%) is above this")
    ap.add_argument("--no-temperature", action="store_true",
                    help="do not query the SPM head temperature (CryoBox InfluxDB, current year only)")
    ap.add_argument("--no-action-log", action="store_true", help=f"do not write {ACTION_LOG} into the data folder")
    ap.add_argument("--note", action="append", help="append a note line to the action log Notes section")
    ap.add_argument("--watch", type=float, default=0, metavar="SEC",
                    help="keep running: regenerate action log / reports whenever data folder or event log change (poll every SEC)")
    a = ap.parse_args()
    a.redo_older_than_ts = dt.datetime.strptime(a.redo_older_than, "%Y-%m-%d %H:%M").timestamp() if a.redo_older_than else 0
    if a.events_only:
        cfg = load_users_cfg()
        base = os.path.join(os.path.expanduser("~"), cfg["bnlbox_root_name"])
        if a.batch is not None:
            roots = [os.path.abspath(r) for r in a.batch] or [os.path.join(base, u) for u in cfg["user_roots"]]
            folders = [x for r in roots if os.path.isdir(r) for x in find_sessions(r)]
        else:
            folders = [os.path.abspath(a.folder)]
        for x in folders:
            try:
                print(os.path.basename(x), "->", events_only(x) or "no log coverage", flush=True)
            except Exception as e:
                print(os.path.basename(x), "ERROR", e, flush=True)
        return
    if a.batch is not None:
        batch(a)
    elif not a.folder:
        ap.error("folder required (or --batch)")
    else:
        _self_mem_limit(a.mem_limit_gb)
        if a.watch > 0:
            watch(a)
        else:
            run_once(a)


def _meminfo():
    """Read /proc/meminfo.

    Args:
        None.

    Returns:
        dict[str, int]: field name (e.g. 'MemAvailable', 'SwapTotal', 'SwapFree') -> value in bytes."""
    m = {}
    for l in open("/proc/meminfo"):
        k, v = l.split(":", 1)
        m[k] = int(v.split()[0]) * 1024
    return m


def _oom_first():
    """Make THIS process the preferred OOM-killer victim, protecting gxsm4, loggers, databases, ...

    Args:
        None.

    Returns:
        None."""
    try:
        with open("/proc/self/oom_score_adj", "w") as f:
            f.write("1000")
    except OSError:
        pass


def _self_mem_limit(gb):
    """Cap the own address space and volunteer as first OOM victim.

    Single/watch run: cap own address space (oversized scans then fail with MemoryError and are skipped with a
    WARN instead of pushing the machine into OOM) and volunteer as first OOM victim. gb <= 0: no cap.

    Args:
        gb (float): address-space limit in GB (0 or less: no cap).

    Returns:
        None."""
    _oom_first()
    if gb and gb > 0:
        import resource
        lim = int(gb * 1024 ** 3)
        soft, hard = resource.getrlimit(resource.RLIMIT_AS)
        if hard != resource.RLIM_INFINITY:
            lim = min(lim, hard)
        resource.setrlimit(resource.RLIMIT_AS, (lim, hard))


def _wait_for_memory(min_avail_gb, max_swap_used_gb, check_s=60):
    """Block until enough memory is available.

    Conservative gate: only start a session when the machine has ample free memory and swap is not filling up.

    Args:
        min_avail_gb (float): required MemAvailable in GB.
        max_swap_used_gb (float): maximum used swap in GB.
        check_s (float, optional): poll interval in s. Defaults to 60.

    Returns:
        None."""
    import time as _t
    waited = False
    while True:
        m = _meminfo()
        avail = m.get("MemAvailable", 0) / 1024 ** 3
        swap_used = (m.get("SwapTotal", 0) - m.get("SwapFree", 0)) / 1024 ** 3
        if avail >= min_avail_gb and swap_used <= max_swap_used_gb:
            if waited:
                print(f"   memory ok again (available {avail:.1f} GB, swap used {swap_used:.1f} GB)", flush=True)
            return
        if not waited:
            print(f"   waiting for memory: available {avail:.1f} GB (need {min_avail_gb}), swap used {swap_used:.1f} GB "
                  f"(max {max_swap_used_gb})", flush=True)
            waited = True
        _t.sleep(check_s)


def batch(a):
    """Process all (changed) session folders of the user roots, one capped subprocess per session.

    Each session runs this script in a subprocess with nice 19, ionice idle, an address-space limit, OOM
    preference and a timeout; sessions start only when enough memory is available.

    Args:
        a (argparse.Namespace): parsed arguments (uses batch, force, redo_older_than_ts, batch_exclude, dry_run,
            mem_limit_gb, min_avail_gb, max_swap_used_gb, session_timeout_h, pause_s).

    Returns:
        None."""
    cfg = load_users_cfg()
    base = os.path.join(os.path.expanduser("~"), cfg["bnlbox_root_name"])
    roots = [os.path.abspath(r) for r in a.batch] if a.batch else \
            [os.path.join(base, u) for u in cfg["user_roots"] if os.path.isdir(os.path.join(base, u))]
    import time as _tt
    _oom_first()
    try:
        os.nice(19)
    except OSError:
        pass
    total = 0
    for root in roots:
        if os.path.basename(os.path.realpath(root)) not in cfg["user_roots"]:
            print(f"SKIP {root}: not in allow-list {USERS_CFG}"); continue
        sess = find_sessions(root)
        def _older(x):
            """Tell whether the review of a session is missing or older than --redo-older-than.

            Args:
                x (str): session folder.

            Returns:
                bool: True if timeline.json is missing or older than a.redo_older_than_ts."""
            tj = os.path.join(os.path.dirname(x.rstrip("/")), load_users_cfg()["review_dir_name"], os.path.basename(x), "timeline.json")
            return not os.path.exists(tj) or os.path.getmtime(tj) < a.redo_older_than_ts
        todo = [x for x in sess if a.force or session_needs_update(x) or (a.redo_older_than_ts and _older(x))]
        print(f"{os.path.basename(root)}: {len(sess)} sessions, {len(todo)} to process")
        und = undated_data_folders(root)
        if und:
            print(f"   ({len(und)} non-session folder(s) with data ignored: test/debug -- see extra_sessions to include)")
        for x in todo:
            total += 1
            if os.path.realpath(x) in {os.path.realpath(e) for e in (a.batch_exclude or [])}:
                print(f"   skip (excluded / live-watched): {os.path.basename(x)}"); continue
            if a.dry_run:
                print("   would process", os.path.basename(x)); continue
            import subprocess, resource, time as _t
            lim = int(a.mem_limit_gb * 1024 ** 3)
            _wait_for_memory(a.min_avail_gb, a.max_swap_used_gb)
            def _pre():
                """Subprocess preexec hook: lowest CPU priority, hard memory cap, first OOM victim.

                Args:
                    None.

                Returns:
                    None."""
                os.nice(19)                                              # lowest CPU priority
                resource.setrlimit(resource.RLIMIT_AS, (lim, lim))      # hard memory cap per session
                _oom_first()                                             # OOM killer takes this first, never others
            cmd = ["ionice", "-c3", sys.executable, "-I", os.path.abspath(__file__), x, "--no-plots",
                   "--mem-limit-gb", str(a.mem_limit_gb)]
            t0 = _t.time()
            try:
                pr = subprocess.run(cmd, preexec_fn=_pre, capture_output=True, text=True, timeout=a.session_timeout_h * 3600)
                st = "OK" if pr.returncode == 0 else f"FAILED rc={pr.returncode} {(pr.stderr or '').strip().splitlines()[-1:] }"
            except subprocess.TimeoutExpired:
                st = "TIMEOUT"
            print(f"   [{_t.strftime('%m-%d %H:%M')}] {os.path.basename(x)}: {st} ({(_t.time() - t0) / 60:.1f} min)", flush=True)
            _tt.sleep(a.pause_s)                                         # breathing space between sessions
    print(f"batch done: {total} session(s){' (dry run)' if a.dry_run else ''}")


def _state(a):
    """Cheap change detector of the watched session.

    Cheap change detector: newest mtime + count of data files, size of event logs.

    Args:
        a (argparse.Namespace): parsed arguments (uses folder).

    Returns:
        tuple: (n_files (int), newest data mtime (float, Unix s), sizes of the last two ~/Ev_*.log files
        (tuple[int, ...], bytes))."""
    folder = os.path.abspath(a.folder)
    files = glob.glob(os.path.join(folder, "*.nc")) + glob.glob(os.path.join(folder, "*.vpdata"))
    newest = max([os.path.getmtime(f) for f in files] or [0])
    logs = sorted(glob.glob(os.path.expanduser("~/Ev_*.log")))
    return (len(files), newest, tuple(os.path.getsize(l) for l in logs[-2:]))


def _mem_ok(min_avail_gb, max_psi10):
    """Live-instrument memory guard.

    Live-instrument guard: enough RAM available and (almost) no memory pressure. Returns (ok, reason).

    Args:
        min_avail_gb (float): required MemAvailable in GB.
        max_psi10 (float): maximum memory pressure (PSI 'some avg10') in %.

    Returns:
        tuple[bool, str]: (ok, reason text; '' if ok)."""
    try:
        avail = _meminfo().get("MemAvailable", 0) / 1024 ** 3
    except OSError:
        return True, ""
    psi = 0.0
    try:
        m = re.search(r"some avg10=([\d.]+)", open("/proc/pressure/memory").read())
        psi = float(m.group(1)) if m else 0.0
    except OSError:
        pass
    if avail < min_avail_gb or psi > max_psi10:
        return False, f"available {avail:.1f} GB (need {min_avail_gb:g}), memory pressure avg10 {psi:.1f} % (max {max_psi10:g})"
    return True, ""


def watch(a, log_min_interval_s=300.0):
    """Keep regenerating the review while a session is running.

    Regenerate on new/changed data files (after they are stable); event-log-only growth (log gets a status
    line every ~10 s) triggers at most every log_min_interval_s. Postponed under memory pressure.
    Runs until interrupted (Ctrl-C).

    Args:
        a (argparse.Namespace): parsed arguments (uses folder, watch (poll interval s), min_avail_gb,
            max_mem_pressure and all run_once() options).
        log_min_interval_s (float, optional): minimum interval in s for log-only triggered runs. Defaults to 300.0.

    Returns:
        None."""
    import time
    last_data, last_log, last_run = None, None, 0.0
    print(f"watching {a.folder} (poll {a.watch:.0f}s, files + ~/Ev_*.log only, no PySHM). Ctrl-C to stop.")
    while True:
        st = _state(a)
        data, log = st[:2], st[2]
        due = data != last_data or (log != last_log and time.time() - last_run > log_min_interval_s)
        if due:
            time.sleep(min(10.0, a.watch))          # files may still be written: require a stable state
            ok, why = _mem_ok(a.min_avail_gb, a.max_mem_pressure)
            if not ok:                              # never compete with the live gxsm4 instance for memory
                print(f"{time.strftime('%H:%M:%S')} regenerate postponed: {why}", flush=True)
                time.sleep(max(60.0, a.watch))
                continue
            if _state(a)[:2] == data:
                try:
                    run_once(a)
                except Exception as e:
                    print(f"WARN regenerate failed: {e}", file=sys.stderr)
                last_data, last_log, last_run = data, log, time.time()
                continue
        time.sleep(a.watch)


def run_once(a):
    """Review one session folder once and write all outputs.

    Loads scans and GVP files, adds head temperature and event-log information, builds the timeline, writes
    plots (tip tune, dF(z), STS, best-of, preparation, tip portrait, before/after), the action log in the
    data folder, timeline.md/json in the output folder and the per-user index.

    Args:
        a (argparse.Namespace): parsed arguments (uses folder, out, max_scan_px, no_temperature, no_log, log,
            no_action_log, note, no_plots).

    Returns:
        None.

    Raises:
        SystemExit: if the output folder would be inside the data folder."""
    folder = os.path.abspath(a.folder)
    uroot, urel = locate_user_root(folder)
    cfg = load_users_cfg()
    if a.out:
        out = os.path.abspath(a.out)
    elif uroot:
        out = os.path.join(uroot, cfg["review_dir_name"], urel)       # self-contained per user folder
    else:
        out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "session_review", os.path.basename(folder))
    if os.path.commonpath([out, folder]) == folder:
        sys.exit("refusing to write into the data folder")
    os.makedirs(out, exist_ok=True)

    scans = []
    for key, chans in sorted(group_scan_files(folder).items()):
        try:
            if a.max_scan_px and _scan_pixels(chans) > a.max_scan_px ** 2:
                print(f"skip {os.path.basename(key)}: larger than {a.max_scan_px}x{a.max_scan_px} px (--max-scan-px)", file=sys.stderr)
                continue
            scans.append(load_scan(key, chans))
        except Exception as e:
            print(f"WARN scan {key}: {e}", file=sys.stderr)
    vps = []
    for p in sorted(glob.glob(os.path.join(folder, "*.vpdata"))):
        try:
            vps.append(load_vp(p))
        except Exception as e:
            print(f"WARN gvp {os.path.basename(p)}: {e}", file=sys.stderr)
    print(f"{len(scans)} scans, {len(vps)} GVP files")
    t_section = [] if a.no_temperature else annotate_head_temperature(scans, vps)

    events = []
    if not a.no_log:
        logs = a.log or default_logs(scans)
        t0 = min(s["t_start"] for s in scans) - 3600 if scans else 0
        t1 = max(s["t_end"] for s in scans) + 3600 if scans else 0
        events = parse_logs(logs, t0, t1)
        # privacy/scoping: the gxsm event log is shared by all users of the instrument. Keep only
        #  - save/update events of files in THIS folder,
        #  - all other events inside this folder's active windows (its scans +- 30 min).
        rf = os.path.realpath(folder)
        wins = sorted((sc["t_start"] - 1800, sc["t_end"] + 1800) for sc in scans)
        inwin = lambda t: any(w0 <= t <= w1 for w0, w1 in wins)
        events = [e for e in events if
                  (os.path.realpath(e.get("dir", "")) == rf if e["ev"] in ("save", "update") else inwin(e["t"]))]
        unsaved = attach_log(scans, vps, events)
        unsaved = [u for u in unsaved if inwin(u["t"])]
        try:
            ex = write_event_excerpt(folder, logs, session_windows(folder, scans))
            if ex:
                print("event log excerpt:", ex)
        except Exception as e_:
            print(f"WARN event excerpt: {e_}", file=sys.stderr)
        print(f"log: {', '.join(os.path.basename(l) for l in logs)}: {len(events)} events, {len(unsaved)} unsaved GVP runs")
        vps = vps + unsaved
    scans, groups = build_timeline(scans, vps)
    mark_series(groups)
    import matplotlib
    matplotlib.use("Agg")
    os.makedirs(os.path.join(out, "tiptune"), exist_ok=True)
    for v in vps:
        if v.get("file") and is_tip_tune(v):
            pth = os.path.join(out, "tiptune", f"{v['name']}_ZS-Topo.png")
            try:
                if not os.path.exists(pth) or os.path.getmtime(pth) < os.path.getmtime(os.path.join(folder, v["file"])):
                    plot_tip_tune(v, folder, pth)
                v["tiptune_plot"] = pth
            except Exception as e:
                print(f"WARN tip-tune plot {v['name']}: {e}", file=sys.stderr)
    for v in vps:
        if v.get("in_series") and not v.get("series_rep"):
            continue
        if v.get("file") and (v.get("z_action") or {}).get("type") == "dFz":
            pth = os.path.join(out, "tiptune", f"{v['name']}_dFz.png")
            try:
                if not os.path.exists(pth) or os.path.getmtime(pth) < os.path.getmtime(os.path.join(folder, v["file"])):
                    plot_dfz(v, folder, pth)
                v["dfz_plot"] = pth
            except Exception as e:
                print(f"WARN dF(z) plot {v['name']}: {e}", file=sys.stderr)
    for v in vps:
        if v.get("in_series") and not v.get("series_rep"):
            continue
        if v.get("file") and v.get("sts"):
            pth = os.path.join(out, "tiptune", f"{v['name']}_STS.png")
            try:
                if not os.path.exists(pth) or os.path.getmtime(pth) < os.path.getmtime(os.path.join(folder, v["file"])):
                    plot_sts(v, folder, pth)
                v["sts_plot"] = pth
            except Exception as e:
                print(f"WARN STS plot {v['name']}: {e}", file=sys.stderr)
    # operator exports (snapshots) -> reference labels; only exports written after the scan started (number reuse)
    exps = find_exports(folder)
    for sc in scans:
        key = sc["name"]
        ex = [e for e in exps.get(key, []) if e["mtime"] >= sc["t_start"] - 60]
        if ex:
            sc["exports"] = ex
    for sc in scans:
        r_ = sc["_rows"]
        if r_.sum() >= 8:
            c0, c1 = sc.get("_cols", (0, sc["nx"]))
            if sc.get("mode") == "CH-AFM":
                fc = pick_channel(sc["_chans"], "dFreq"); _, im, _, _ = read_field(sc["_chans"][fc])
            else:
                im = sc["_topo"]
            sc["quality"].update(line_consistency(np.asarray(im[r_][:, c0:c1], float)))
    best = best_of(scans)
    import matplotlib.pyplot as plt
    os.makedirs(os.path.join(out, "best"), exist_ok=True)
    for k, lst in best.items():
        for sc in lst:
            fi = fresh_image(sc, maxpix=400)
            if fi is None:
                continue
            img = fi[0]
            pth = os.path.join(out, "best", f"{sc['name']}.png")
            fig, ax = plt.subplots(figsize=(2.6, 2.6))
            ax.imshow(img, cmap="gray" if k == "HR-AFM" else "afmhot", vmin=np.percentile(img, 0.5), vmax=np.percentile(img, 99.7))
            ax.set_xticks([]); ax.set_yticks([])
            ax.set_title(f"{sc['name'][-12:]}  {sc['rangex']:.0f} A", fontsize=6)
            fig.tight_layout(pad=0.1); fig.savefig(pth, dpi=110); plt.close(fig)
            sc["best_plot"] = pth
    stages = prep_stages(scans)
    os.makedirs(os.path.join(out, "prep"), exist_ok=True)
    for st in stages:
        fin = st.get("final")
        if not fin:
            continue
        fi = fresh_image(fin, maxpix=360)
        if fi is None:
            continue
        pth = os.path.join(out, "prep", f"{fin['name']}.png")
        fig, ax = plt.subplots(figsize=(2.3, 2.3))
        ax.imshow(fi[0], cmap="gray" if fin.get("mode") == "CH-AFM" else "afmhot",
                  vmin=np.percentile(fi[0], 0.5), vmax=np.percentile(fi[0], 99.7))
        ax.set_xticks([]); ax.set_yticks([])
        fig.tight_layout(pad=0.1); fig.savefig(pth, dpi=100); plt.close(fig)
        fin["prep_plot"] = pth
    # tip portrait (feature average) per STM scan
    import matplotlib.pyplot as plt
    os.makedirs(os.path.join(out, "psf"), exist_ok=True)
    for sc in scans:
        if sc.get("mode") == "CH-AFM" or sc["quality"].get("psf_n", 0) < 6:
            continue
        c0, c1 = sc.get("_cols", (0, sc["nx"]))
        P, n = feature_psf(np.asarray(sc["_topo"][sc["_rows"]][:, c0:c1], float), sc["dx"])
        if P is None:
            continue
        pth = os.path.join(out, "psf", f"{sc['name']}_psf.png")
        fig, ax = plt.subplots(figsize=(1.3, 1.3))
        ax.imshow(P, cmap="afmhot", vmin=-0.1, vmax=0.45); ax.set_xticks([]); ax.set_yticks([])
        ax.set_title(f"tip portrait n={n}", fontsize=5)
        fig.tight_layout(pad=0.1); fig.savefig(pth, dpi=100); plt.close(fig)
        sc["psf_plot"] = pth
    # before/after thumbnails for every intervention containing a tip action (Z-dip / bias pulse)
    os.makedirs(os.path.join(out, "actions"), exist_ok=True)
    ss = sorted(scans, key=lambda x: x["t_start"])
    for g in groups:
        acts = [v for v in g["gvps"] if is_tip_tune(v) or "bias-pulse" in v.get("kind", "")]
        if not acts:
            continue
        t0, t1 = g["gvps"][0]["t"], g["gvps"][-1]["t"]
        def covers(sc, v):
            """GVP site inside the fresh data of scan sc (rows scanned, SLS window).

            Args:
                sc (dict): scan record.
                v (dict): GVP record.

            Returns:
                bool: True if the site pixel is inside the fresh rows / columns of sc."""
            w = vp_world_xy(v)
            px = world_to_pixel(sc, *w) if w else None
            if not px:
                return False
            c0, c1 = sc.get("_cols", (0, sc["nx"]))
            r = int(px[1])
            return c0 <= px[0] < c1 and 0 <= r < sc["ny"] and bool(sc["_rows"][r])
        # prefer scans that image the action site (within 12 h before / 6 h after), else the adjacent scan
        pre = [x for x in reversed(ss) if x["t_start"] <= t0 and x["rows_done"] >= 8 and t0 - x["t_start"] < 12 * 3600]
        post = [x for x in ss if x["t_start"] > t1 and x["rows_done"] >= 20 and x["t_start"] - t1 < 6 * 3600]
        before = next((x for x in pre if covers(x, acts[0])), pre[0] if pre else None)
        after = next((x for x in post[:6] if covers(x, acts[-1])), post[0] if post else None)
        a_ = assess_outcome(acts[-1], before, after, bool(after and covers(after, acts[-1])))
        for v_ in acts:
            v_["assessment"] = a_
        pth = os.path.join(out, "actions", f"{acts[0]['name']}_before_after.png")
        try:
            plot_before_after(g, before, after, pth)
            acts[0]["ba_plot"] = pth
            acts[0]["ba_names"] = (before["name"] if before else None, after["name"] if after else None)
        except Exception as e:
            print(f"WARN before/after {acts[0]['name']}: {e}", file=sys.stderr)
    # remove our own outdated plot files (e.g. per-run STS plots now grouped in series) -- only PNGs we generate
    keep = {os.path.realpath(p_) for v in vps for p_ in (v.get("tiptune_plot"), v.get("dfz_plot"), v.get("sts_plot"), v.get("ba_plot")) if p_}
    keep |= {os.path.realpath(p_) for sc in scans for p_ in (sc.get("best_plot"), sc.get("psf_plot"), sc.get("prep_plot")) if p_}
    for sub in ("tiptune", "actions", "best", "psf", "prep"):
        for f_ in glob.glob(os.path.join(out, sub, "*.png")):
            if os.path.realpath(f_) not in keep:
                os.unlink(f_)
    secs = read_sections(folder, scans)
    for sc in scans:                       # 1-based section number per scan (1 = before the first break)
        n_ = _scan_number(sc.get("name"))
        sc["section"] = 1 + sum(1 for b in secs if n_ is not None and n_ >= b["num"])
    if not a.no_action_log:
        print("action log:", write_action_log(folder, scans, groups, events, [f"- {n}" for n in (a.note or [])],
                                              best_section=sections_summary(secs) + prep_section(folder, stages) +
                                                           best_of_section(folder, scans, best), sections=secs))
    unplaced = [v for v in vps if not v["t"]]
    write_report(out, folder, scans, groups, unplaced, t_section)
    js = json.dumps(to_jsonable({"folder": urel or folder, "user_root": os.path.basename(uroot) if uroot else None,
                                 "scans": scans,
                                 "interventions": [{"prev": g["prev"]["name"] if g["prev"] else None,
                                                    "next": g["next"]["name"] if g["next"] else None,
                                                    "same_frame": g["same_frame"], "during_prev_scan": g["during_prev_scan"],
                                                    "delta": g["delta"], "gvps": g["gvps"]} for g in groups]}), indent=1)
    if uroot:                                   # paths relative to the user folder (self-contained share)
        for rt in {uroot, os.path.realpath(uroot), folder.split(urel)[0].rstrip(os.sep) if urel in folder else uroot}:
            js = js.replace(rt + os.sep, "")
    open(os.path.join(out, "timeline.json"), "w").write(js)
    if uroot:
        print("user index:", write_user_index(uroot))

    if not a.no_plots:
        import matplotlib
        matplotlib.use("Agg")
        os.makedirs(os.path.join(out, "scans"), exist_ok=True)
        os.makedirs(os.path.join(out, "interventions"), exist_ok=True)
        for s in scans:
            plot_scan(s, os.path.join(out, "scans", s["name"] + ".png"))
        for i, g in enumerate(groups):
            plot_intervention(i, g, os.path.join(out, "interventions", f"intervention_{i:03d}.png"))
    print(f"report: {os.path.join(out, 'timeline.md')}")


if __name__ == "__main__":
    main()
