"""Coarse motion (Createc HV5) record: log lines, integrated step sum, jump detection.

Contract shared with plug-ins/hard/CreatecHVC/createc_hvc.py (the operator's HVC tool):
  * log line (via gxsm.logev -> 'RemoteLogEv' in ~/Ev_<Mon><YYYY>.log and the AutoSave gxsm-session-events.log):
        CoarseMove START axis=Y- steps=33 volts=80 period=1000 [src=copilot] sum X=0 Y=-33 Z=0
        CoarseMove STOP axis=Y sum X=.. Y=.. Z=..
        CoarseMove RESET step count (was sum X=.. Y=.. Z=..)
        CoarseMove SUMMARY axis=Z- steps=420 src=copilot-approach sum X=.. Y=.. Z=..   (many bursts in one line)
  * integrated step sum per controller axis, ~/.config/gxsm4/hv5-coarse-steps.json, updated read-modify-write
    under an flock (both the HVC tool and the copilot add to the same sum). Full bursts are counted.
Logged since 2026-12-13 10:02; older data has no coarse record (operator 'new site' marks only).
"""
import fcntl
import glob
import json
import os
import re
import subprocess
import time

STEPS_FILE = os.path.expanduser("~/.config/gxsm4/hv5-coarse-steps.json")
LOCK_FILE = STEPS_FILE + ".lock"
LOCAL_LOG = os.path.expanduser("~/gxsm-coarse-moves.log")
AXES = "XYZ"


# ------------------------------------------------------------------------------------------ step sum (shared file)
def _read():
    """Read the shared HV5 step-sum file.

    Returns:
        tuple: (steps, reset) -- steps (list[int], length 3): integrated step sum for X, Y, Z (zeros if
        the file is missing or invalid); reset (str): time text of the last reset ("" if unknown).
    """
    try:
        with open(STEPS_FILE) as f:
            d = json.load(f)
        return [int(d["steps"][k]) for k in range(3)], d.get("reset", "")
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return [0, 0, 0], ""


def read_steps():
    """Return the current shared HV5 step sum.

    Returns:
        list[int]: [X, Y, Z] integrated coarse step counts.
    """
    return _read()[0]


def add_steps(axis, n):
    """add n (signed) steps on axis 'X'|'Y'|'Z' (or 0..2) to the shared sum; returns the new sum

    Args:
        axis (str | int): "X", "Y", "Z" or axis index 0..2.
        n (int): signed number of steps (negative = minus direction).

    Returns:
        list[int]: the new [X, Y, Z] step sum.

    Raises:
        ValueError: for an unknown axis letter.
        OSError: if the steps file cannot be written.
    """
    k = AXES.index(axis) if isinstance(axis, str) else int(axis)
    os.makedirs(os.path.dirname(STEPS_FILE), exist_ok=True)
    with open(LOCK_FILE, "a") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        steps, reset = _read()
        steps[k] += int(n)
        tmp = STEPS_FILE + ".tmp"
        with open(tmp, "w") as f:
            json.dump({"steps": steps, "axes": AXES, "reset": reset or time.ctime(), "updated": time.ctime()}, f)
        os.replace(tmp, STEPS_FILE)
    return steps


def sum_text(steps=None):
    """Format the step sum for log lines.

    Args:
        steps (list[int] | None, optional): [X, Y, Z] sum; None (or empty) reads the shared file. Defaults to None.

    Returns:
        str: "sum X=<x> Y=<y> Z=<z>".
    """
    return "sum X={} Y={} Z={}".format(*(steps or read_steps()))


def log_move(text, logev=None):
    """'CoarseMove <text>' to ~/gxsm-coarse-moves.log and (if given) gxsm.logev; never raises

    Args:
        text (str): record text after "CoarseMove ", e.g. "START axis=Y- steps=33 volts=80 ...".
        logev (Callable[[str], Any] | None, optional): gxsm.logev-like function. Defaults to None.

    Returns:
        str: the full line "CoarseMove <text>".
    """
    line = "CoarseMove " + text
    try:
        with open(LOCAL_LOG, "a") as f:
            f.write(f"{time.ctime()} {line} :\n")
    except OSError:
        pass
    if logev:
        try:
            logev(line)
        except Exception:
            pass
    return line


# ------------------------------------------------------------------------------------------ parsing / jumps
_KV = re.compile(r"(\w+)=([^\s]+)")


def parse_coarse(val):
    """value part of a 'RemoteLogEv : CoarseMove ...' line -> dict (op, axis, dir, steps, sum, src ...) or None

    Args:
        val (str | None): text after the log time stamp, containing "CoarseMove <OP> key=value ...".

    Returns:
        dict | None: "op" (str, upper case: START/STOP/RESET/SUMMARY), the raw key=value fields (str), and
        if present "axis" (str, "X"/"Y"/"Z"), "dir" (int, +1/-1), "steps" (int), "sum" (list[int], [X, Y, Z]
        after the move; not for RESET's "was" sum). None if no CoarseMove record is found.
    """
    m = re.search(r"CoarseMove\s+(\w+)\s*(.*)", val or "")
    if not m:
        return None
    op, rest = m.group(1).upper(), m.group(2)
    d = {"op": op}
    sm = re.search(r"sum X=(-?\d+) Y=(-?\d+) Z=(-?\d+)", rest)
    if sm and "(was" not in rest[:sm.start()]:
        d["sum"] = [int(x) for x in sm.groups()]
    head = rest[:sm.start()] if sm else rest
    for k, v in _KV.findall(head):
        d[k] = v
    ax = d.get("axis", "")
    if ax:
        d["axis"], d["dir"] = ax[0], (-1 if ax.endswith("-") else 1)
    if "steps" in d:
        try:
            d["steps"] = int(d["steps"])
        except ValueError:
            d.pop("steps")
    return d


def scan_logs(paths, t_min=0.0, t_max=float("inf")):
    """fast (grep) pass over gxsm event logs: CoarseMove records and *StartScan times, time sorted.
    returns [{'t', 'ev': 'coarse', ...parse_coarse} | {'t', 'ev': 'start'}]

    Args:
        paths (Iterable[str]): gxsm event log files (~/Ev_*.log).
        t_min (float, optional): earliest event time, epoch s. Defaults to 0.0.
        t_max (float, optional): latest event time, epoch s. Defaults to inf.

    Returns:
        list[dict]: time-sorted events; each has "t" (float, epoch s) and "ev" ("coarse" or "start");
        coarse events also carry the parse_coarse() keys.
    """
    from spm_session_review import parse_vp_date
    out = []
    for p in paths:
        try:
            lines = subprocess.run(["grep", "-a", "-E", r"RemoteLogEv : CoarseMove|\*StartScan :", p],
                                   capture_output=True, text=True, errors="replace", timeout=60).stdout.splitlines()
        except Exception:
            continue
        for line in lines:
            t = parse_vp_date(line[:24])
            if t is None or not t_min <= t <= t_max:
                continue
            if "*StartScan" in line:
                out.append({"t": t, "ev": "start"})
            else:
                d = parse_coarse(line[25:])
                if d:
                    out.append({"t": t, "ev": "coarse", **d})
    out.sort(key=lambda e: e["t"])
    return out


def jumps(events):
    """group coarse STARTs/SUMMARYs into jumps: all moves between two scan starts form one jump.
    returns [{'t0', 't1', 'n', 'steps': {'X': dx, 'Y': dy, 'Z': dz}, 'xy': bool, 'sum': [..] | None, 'src': set}]

    Args:
        events (list[dict]): time-sorted events from scan_logs().

    Returns:
        list[dict]: jumps with "t0", "t1" (float, epoch s of first/last burst), "n" (int, bursts),
        "steps" (dict axis -> signed int steps), "xy" (bool, any X/Y motion), "sum" (list[int] | None,
        last logged step sum), "src" (set[str], sources, "hvc" if unlabelled).
    """
    out, cur = [], None
    for e in events:
        if e["ev"] == "start":
            cur = None
            continue
        if e["ev"] != "coarse" or e["op"] not in ("START", "SUMMARY") or "axis" not in e:
            continue
        if cur is None:
            cur = {"t0": e["t"], "t1": e["t"], "n": 0, "steps": {"X": 0, "Y": 0, "Z": 0}, "sum": None, "src": set()}
            out.append(cur)
        cur["t1"], cur["n"] = e["t"], cur["n"] + 1
        cur["steps"][e["axis"]] += e.get("dir", 1) * e.get("steps", 0)
        cur["sum"] = e.get("sum") or cur["sum"]
        cur["src"].add(e.get("src", "hvc"))
    for j in out:
        j["xy"] = bool(j["steps"]["X"] or j["steps"]["Y"])
    return out


def describe(j):
    """Describe a coarse jump in one line.

    Args:
        j (dict): jump record from jumps().

    Returns:
        str: e.g. "coarse XY move: X +10, Y -33 steps (2 bursts, sum after X=.. Y=.. Z=..)".
    """
    s = j["steps"]
    moved = ", ".join(f"{a} {s[a]:+d}" for a in AXES if s[a]) or "0 steps"
    return (f"coarse {'XY' if j['xy'] else 'Z'} move: {moved} steps ({j['n']} burst{'s' if j['n'] != 1 else ''}"
            + (f", sum after X={j['sum'][0]} Y={j['sum'][1]} Z={j['sum'][2]}" if j.get("sum") else "") + ")")


def current_logs():
    """the gxsm event log(s) written now: newest ~/Ev_*.log

    Returns:
        list[str]: list with the newest ~/Ev_*.log path, or empty if none exists.
    """
    ls = sorted(glob.glob(os.path.expanduser("~/Ev_*.log")), key=os.path.getmtime)
    return ls[-1:]


def latest_xy_jump(after_t, logs=None):
    """newest XY coarse jump that started after 'after_t' (s), or None

    Args:
        after_t (float): epoch time in s; only jumps starting later count.
        logs (list[str] | None, optional): event log paths; None uses current_logs(). Defaults to None.

    Returns:
        dict | None: the newest XY jump record (see jumps()), or None.
    """
    logs = logs or current_logs()
    ev = scan_logs(logs, t_min=after_t - 6 * 3600)         # a little history: a jump may straddle after_t
    js = [j for j in jumps(ev) if j["xy"] and j["t0"] > after_t]
    return js[-1] if js else None
