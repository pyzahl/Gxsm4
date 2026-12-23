"""Scan channel role map: which gxsm4 scan channel holds topography, current, dF, ... (operator request 2026-12-22).

The channel assignment in the gxsm4 Channel Selector is NOT fixed (the operator's default is set "B": 0 ZS-Topo,
1 Current, 2 dFrequency, 3 Excitation, 4 Amplitude, 5 Phase, 6 Time-Mon). The signal names come from the
hardware interface (HwI) and are set up at scan start, so a role map is valid only once a scan has started.

Sources, best first:
  1. gxsm.chinfo() (gxsm4 from 2026-12-22 on): HwI source name, direction, AS (autosave) flag per channel.
  2. gxsm.chfname(ch): the channel's file name '<base>NNN-[M-]X[p|m]-<type>.nc' (type = scan title with
     '+' -> 'p', '-' -> 'm', ' ' -> '-').
  3. DEFAULT_ROLES (set B) when nothing could be read (no scan yet, dry run).

Role names are matched in the file-name form (see name_key), so 'Time-Mon' (chinfo) and 'TimemMon' (file name)
compare equal. The role name table can be extended in agent/knowledge/scan_channels.md, section
'## Role names' (rows '| role | name, name, ... |').
"""

import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
KNOWLEDGE_MD = os.path.join(HERE, "agent", "knowledge", "scan_channels.md")

ROLES = ("topo", "current", "df", "excitation", "amplitude", "phase", "time")
DEFAULT_ROLES = {"topo": 0, "current": 1, "df": 2, "excitation": 3, "amplitude": 4, "phase": 5, "time": 6}
ROLE_NAMES = {
    "topo": ["ZS-Topo", "Topo", "Z-Topo", "ZS", "Z"],
    "current": ["Current", "I", "Tunnel-Current", "IT"],
    "df": ["dFrequency", "dFreq", "dF", "Frequency-Shift"],
    "excitation": ["Excitation", "Exec", "Dissipation"],
    "amplitude": ["Amplitude", "Ampl"],
    "phase": ["Phase"],
    "time": ["Time-Mon", "Time", "Pixel-Time"],
}


def name_key(name):
    """Comparable key of a signal name, in the gxsm file-name form.

    Args:
        name (str): signal name ('ZS-Topo', 'X+ Current') or file-name type ('ZSmTopo').

    Returns:
        str: lower-case key with '+' -> 'p', '-' -> 'm' and spaces removed (as gxsm StorageManager.set_type)."""
    s = (name or "").strip().replace("+", "p").replace("-", "m").replace(" ", "")
    return s.lower()


def load_role_names(path=KNOWLEDGE_MD):
    """Role -> accepted signal names: built-in table plus rows of '## Role names' in the knowledge md.

    Args:
        path (str, optional): markdown file. Defaults to KNOWLEDGE_MD.

    Returns:
        dict[str, list[str]]: names per role (md names first)."""
    names = {r: list(v) for r, v in ROLE_NAMES.items()}
    try:
        txt = open(path, encoding="utf-8").read()
    except OSError:
        return names
    sec = re.search(r"^## Role names\s*$(.*?)(?=^## |\Z)", txt, re.M | re.S)
    for line in (sec.group(1) if sec else "").splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) >= 2 and cells[0].strip("`").lower() in names:
            add = [n.strip().strip("`") for n in cells[1].split(",") if n.strip()]
            r = cells[0].strip("`").lower()
            names[r] = add + [n for n in names[r] if n not in add]
    return names


FNAME_RE = re.compile(r"\d{3}-(M-)?X([pm])-(.+?)\.nc", re.I)


def parse_chfname(fname):
    """Parse a gxsm channel file name.

    Args:
        fname (str): result of gxsm.chfname(ch), e.g. '.../Au111-3F-Chevron2015-M-Xp-ZSmTopo.nc'.

    Returns:
        dict | None: 'source_key' (str, name_key of the signal), 'dir' ('->' for Xp, '<-' for Xm),
        'master' (bool), 'filename' (str); None if not a scan file name (e.g. 'EE: invalid channel')."""
    if not fname or fname.startswith("EE"):
        return None
    m = FNAME_RE.search(os.path.basename(fname.split()[0]))
    if not m:
        return None
    return {"source_key": m.group(3).lower(), "dir": "->" if m.group(2).lower() == "p" else "<-",
            "master": bool(m.group(1)), "filename": fname.split()[0]}


def resolve(entries, role_names=None):
    """Assign roles to channels.

    Args:
        entries (list[dict]): one per channel with 'ch' (int), 'source_key' (str), optional 'dir' ('->' preferred
            over other directions), 'as' (int | None, autosave flag), 'title' (str).
        role_names (dict | None, optional): load_role_names() result. Defaults to None (loads it).

    Returns:
        dict: 'roles' ({role: ch}), 'stored' ({role: bool | None}, AS flag if known), 'unmatched'
        (list[(ch, source_key)])."""
    rn = role_names or load_role_names()
    keys = {r: [name_key(n) for n in ns] for r, ns in rn.items()}
    roles, stored, used = {}, {}, set()
    for r in ROLES:
        best = None
        for k in keys.get(r, []):                       # name priority first, then forward direction, then ch
            cands = [e for e in entries if e.get("source_key") == k and e["ch"] not in used]
            cands.sort(key=lambda e: (e.get("dir") not in (None, "->"), e["ch"]))
            if cands:
                best = cands[0]
                break
        if best is not None:
            roles[r], stored[r] = best["ch"], best.get("as")
            used.add(best["ch"])
    unmatched = [(e["ch"], e.get("source_key")) for e in entries if e["ch"] not in used]
    return {"roles": roles, "stored": stored, "unmatched": unmatched}
