#!/usr/bin/env python3
"""Scientific goals for the SPM agent: hypotheses, evidence, candidates, and the reasoning about what to do next.

A goal is a Markdown file in agent/goals/<name>.md with a YAML front matter block (hypotheses, measurable
signatures, stages, success criteria, constraints; written by the operator) and free text for the reasoning model.
Per goal the agent keeps, in agent/goals/<name>/:
  state.json     candidates (persistent ids, world positions), processed scans, calibration
  ledger.jsonl   every observation and operator verdict, with the hypothesis it favours and its weight
  notebook.md    the agent's reasoning entries (what was seen, what it means, what next, and why)

The split of work:
  observer (deterministic)  -> measurements per scan (e.g. spm_observers.ribbon_pairs for ribbon-pair goals)
  scorer   (deterministic)  -> evidence items per candidate: transparent rules from the goal's signatures
  options  (deterministic)  -> what could be done next, with value, cost and risk
  deliberation (LLM or rules) -> reads all of it plus the goal text and model image, weighs the options, picks one,
                               says what result would change its mind; the gateway validates, the operator confirms
"""
import base64
import datetime as dt
import glob
import json
import math
import os
import sys
import threading
import time

import yaml

import spm_observers as O
import spm_library as LIB
import recognition as REC

HERE = os.path.dirname(os.path.abspath(__file__))
GOAL_DIR = os.path.join(HERE, "agent", "goals")
MERGE_RADIUS_A = 35.0          # observations within this distance belong to the same candidate


# ------------------------------------------------------------------------------------------------ goal files
def list_goals():
    """List the goals that exist on disk.

    A goal = a folder agent/goals/<name>/ with goal.md (free text by the operator).

    Returns:
        list[str]: goal names (folder names under GOAL_DIR that contain a goal.md), sorted."""
    return sorted(os.path.basename(os.path.dirname(p)) for p in glob.glob(os.path.join(GOAL_DIR, "*", "goal.md")))


def safe_name(name):
    """Turn a free-text name into a safe file/folder name.

    Runs of characters other than letters, digits, '_' and '-' become '_'; leading/trailing '_' are removed,
    the result is cut to 60 characters and lower-cased.

    Args:
        name (str | None): free-text name (e.g. a goal title or a discussion title).

    Returns:
        str: the sanitised lower-case name; '' when nothing usable is left."""
    import re
    n = re.sub(r"[^A-Za-z0-9_-]+", "_", (name or "").strip()).strip("_")[:60]
    return n.lower()


def create_goal(name, text=""):
    """Create a new goal folder with goal.md and a first discussion.

    goal.md is only written if it does not exist yet (an existing goal is left untouched); a new goal also gets
    the discussion "first plan".

    Args:
        name (str): goal title; the folder name is safe_name(name).
        text (str, optional): initial goal.md content. Defaults to "" (a short template asking for the goal).

    Returns:
        str: the goal name (folder name) as used by all other functions.

    Raises:
        ValueError: if safe_name(name) is empty."""
    n = safe_name(name)
    if not n:
        raise ValueError("empty goal name")
    p = goal_path(n, "goal.md")
    if not os.path.exists(p):
        open(p, "w").write(text or f"# Goal: {name}\n\nWhat do you want to find out or achieve? What do you already know, "
                                   f"what do you suspect, what would count as success?\n")
        new_discussion(n, "first plan")
    return n


def load_goal(name):
    """Read goal.md: YAML front matter (if any) and the free text.

    The optional measurement modules 'observer' and 'scorer' of the plan.md front matter (if a plan exists)
    override those of goal.md.

    Args:
        name (str): goal name (folder under agent/goals/).

    Returns:
        tuple: (meta, text).
            meta (dict): front matter of goal.md (e.g. 'hypotheses', 'signatures', 'success', 'created'
            ('YYYY-MM-DD'), 'knowledge' (list[str] sample files), 'substrate' (str)), always with 'goal' (str)
            and, if set in plan.md, 'observer' (str) and 'scorer' (str).
            text (str): the body after the front matter if meta has 'hypotheses', else the whole file.

    Raises:
        FileNotFoundError: if agent/goals/<name>/goal.md does not exist."""
    txt = open(goal_path(name, "goal.md")).read()
    meta, body = {}, txt
    if txt.startswith("---\n") and "\n---\n" in txt[4:]:
        end = txt.index("\n---\n", 4)
        meta = yaml.safe_load(txt[4:end]) or {}
        body = txt[end + 5:]
    meta.setdefault("goal", name)
    # optional measurement modules (named in the goal or plan front matter); a goal without them still works:
    # map coverage, tip state, operator checks and verdicts
    pm = (load_playbook(name)[0] or {}) if os.path.exists(goal_path(name, "plan.md")) else {}
    for k in ("observer", "scorer"):
        if pm.get(k):
            meta[k] = pm[k]
    return meta, txt if not meta.get("hypotheses") else body


def goal_path(name, *parts):
    """Path of a file inside a goal folder; creates the folder (and sub folders) as needed.

    Args:
        name (str): goal name.
        *parts (str): path components below agent/goals/<name>/ (e.g. "discussions", "001-x.md"); all but the
            last are created as directories.

    Returns:
        str: absolute path agent/goals/<name>/<parts...> (the goal folder itself if no parts are given)."""
    d = os.path.join(GOAL_DIR, name)
    os.makedirs(d, exist_ok=True)
    if len(parts) > 1:
        os.makedirs(os.path.join(d, *parts[:-1]), exist_ok=True)
    return os.path.join(d, *parts)


_STATE_LOCK = threading.RLock()     # serialises save_state (GUI handlers, scan watch, map refresh threads)


def load_state(name):
    """Load the goal's persistent state (state.json), or a fresh empty state.

    Args:
        name (str): goal name.

    Returns:
        dict: the state. Always present: 'goal' (str), 'candidates' (dict id -> {'id', 'xy' [x, y] world A,
        'first_seen' (scan name), 'obs' (list[dict] observer sightings), optional 'damaged', 'afm_spot'}),
        'processed' (dict scan name -> file mtime, epoch s), 'calibration' (list[dict] per scan:
        'single_width_A', 'single_period_A', 'single_period_n', 'pixel_A', 'scan'), 'next_id' (int).
        Optional keys written elsewhere in this module: 'dips', 'frames' (scan name -> {'range_A', 'offset_A',
        'alpha_deg', 't', 'pixel_A'}), 'last_frame', 'hazards', 'singles', 'tip', 'tip_ref_prev',
        'tip_operator', 'tip_checked_t', 'tip_check_pending', 'sites', 'playbook', 'operator_targets',
        'operator_afm', 'curiosity', 'co_pick', 'co_tip', 'discussion', 'executor'."""
    p = goal_path(name, "state.json")
    if os.path.exists(p):
        with open(p) as f:
            txt = f.read()
        try:
            return json.loads(txt)
        except json.JSONDecodeError as e:
            # self-heal (2026-12-22: two concurrent writers left 'Extra data' behind a complete state): keep the first
            # complete JSON object, save the broken file next to it, rewrite the state
            try:
                st, end = json.JSONDecoder().raw_decode(txt)
            except json.JSONDecodeError:
                raise e
            bad = p + time.strftime(".corrupt-%Y%m%d-%H%M%S")
            with open(bad, "w") as f:
                f.write(txt)
            print(f"[spm_goals] {p}: {e} -- recovered the first {end} of {len(txt)} chars, broken copy: {bad}",
                  file=sys.stderr)
            save_state(name, st)
            return st
    return {"goal": name, "candidates": {}, "processed": {}, "calibration": [], "next_id": 1}


def save_state(name, st):
    """Write the goal state atomically (state.json.tmp, then rename).

    Args:
        name (str): goal name.
        st (dict): the state as returned by load_state (values that JSON cannot encode are written as str).

    Returns:
        None."""
    p = goal_path(name, "state.json")
    # one writer at a time, a temp file of its own, closed (flushed) before the rename -- a shared .tmp written by
    # two threads at once interleaved into 'Extra data' (2026-12-22)
    tmp = f"{p}.{os.getpid()}.{threading.get_ident()}.tmp"
    with _STATE_LOCK:
        with open(tmp, "w") as f:
            json.dump(st, f, indent=1, default=str)
        os.replace(tmp, p)


def ledger_add(name, rec):
    """Append one record to the goal's ledger (ledger.jsonl) with a 'logged' time stamp.

    Args:
        name (str): goal name.
        rec (dict): the record; by convention with 'kind' (str, e.g. 'verdict', 'deliberation', 'tip_flag',
            'tip_tune_dip', 'step_done', 'new_site', 'curiosity_detour', ...) and kind-specific fields such as
            'candidate' (str id). Not modified: a copy gets 'logged' (local ISO time, seconds).

    Returns:
        None."""
    rec = dict(rec, logged=dt.datetime.now().isoformat(timespec="seconds"))
    with open(goal_path(name, "ledger.jsonl"), "a") as f:
        f.write(json.dumps(rec, default=str) + "\n")


def ledger(name):
    """Read the whole ledger of a goal.

    Args:
        name (str): goal name.

    Returns:
        list[dict]: all records of ledger.jsonl in file order (each with 'kind' and 'logged' (ISO time str));
        [] if there is no ledger yet."""
    p = goal_path(name, "ledger.jsonl")
    if not os.path.exists(p):
        return []
    return [json.loads(l) for l in open(p) if l.strip()]


# ------------------------------------------------------------------------------------------------ observation
def _nearest(cands, xy):
    """Nearest candidate to a world position.

    Args:
        cands (dict[str, dict]): candidate id -> candidate state with 'xy' ([x, y] world A).
        xy (Sequence[float]): position [x, y] in world A.

    Returns:
        tuple: (candidate id (str), distance (float, A)), or (None, None) if cands is empty."""
    best, bd = None, 1e9
    for cid, c in cands.items():
        d = math.hypot(c["xy"][0] - xy[0], c["xy"][1] - xy[1])
        if d < bd:
            best, bd = cid, d
    return (best, bd) if best is not None else (None, None)


def _update_loose(name, st, scans, max_n=6):
    """Add loose pair sightings of the current site (curiosity rule 'nonperfect' in plan.md).

    Runs spm_observers.side_by_side_pairs on scans of this site not searched yet, newest first. A sighting
    becomes a candidate with an observation of kind 'loose': the scorer calls it 'unclear', so the plan steps
    ignore it and only the curiosity rule uses it. Places the regular observer already knows are skipped.

    Args:
        name (str): goal name.
        st (dict): goal state (modified: 'candidates', 'next_id', 'loose_seen').
        scans (list[dict]): scans from spm_observers.session_index ('name', 'key', 'chans', 'mtime').
        max_n (int, optional): at most this many scans per call (about 1-2 s each). Defaults to 6.

    Returns:
        int: number of new sightings."""
    rule = ((load_playbook(name)[0] or {}).get("curiosity") or {}).get("nonperfect")
    if not rule:
        return 0
    import spm_navigation as N
    t0 = N.site_start(st)
    seen = {k: t for k, t in (st.get("loose_seen") or {}).items() if t >= t0}
    todo = [s for s in scans if s["mtime"] >= t0 and seen.get(s["name"]) != s["mtime"]
            and st["processed"].get(s["name"]) == s["mtime"]][-max_n:]
    n = 0
    for s in reversed(todo):
        seen[s["name"]] = s["mtime"]
        try:
            found = O.side_by_side_pairs(s["key"], s["chans"], min_score=float(rule.get("min_score", 0.8)))
        except Exception as e:
            ledger_add(name, {"kind": "observer_error", "scan": s["name"], "error": f"loose pairs: {e}"[:160]})
            continue
        for p in found:
            # only candidates of this site: coordinates from before a coarse move mean another place
            here = {k: c for k, c in st["candidates"].items() if max(o["t"] for o in c["obs"]) >= t0}
            cid, d = _nearest(here, p["xy"])
            if cid is None or d > MERGE_RADIUS_A:
                cid = f"P{st['next_id']}"
                st["next_id"] += 1
                st["candidates"][cid] = {"id": cid, "xy": p["xy"], "first_seen": s["name"], "obs": []}
            obs = st["candidates"][cid]["obs"]
            if any(o.get("scan") == s["name"] or o.get("kind") != "loose" for o in obs):
                continue
            obs.append(dict(p, scan=s["name"], t=s["mtime"]))
            n += 1
    st["loose_seen"] = seen
    return n


_UPDATE_LOCK = __import__("threading").RLock()      # GUI plan step and the background map refresh both update


def update(name, folder, since_t=None, max_scans=60):
    """Process new scans into the goal state (thread-safe).

    Locked wrapper: one state update at a time (load -> process new scans -> save); see _update.

    Args:
        name (str): goal name.
        folder (str): session data folder (AutoSave folder with the .nc scans and .vpdata GVP files).
        since_t (float | None, optional): only scans newer than this (epoch s). Defaults to None (goal
            'created' date minus 14 days, else now minus 14 days).
        max_scans (int, optional): process at most this many (the newest) unprocessed scans. Defaults to 60.

    Returns:
        dict: 'scans_processed' (int), 'observations_added' (int), 'candidates' (int, total)."""
    with _UPDATE_LOCK:
        return _update(name, folder, since_t, max_scans)


def _update(name, folder, since_t=None, max_scans=60):
    """Process scans not processed yet: map frames and tip state (every goal), plus the goal's observer.

    Scans not processed yet: map frames and tip state (every goal), plus the goal's observer if it names one
    (e.g. ribbon_pairs -> candidate pairs). Files younger than 20 s are left for the next call (gxsm may still
    be writing channels). Also refreshes st['dips'] from the GVP files, merges hazards / singles / pair
    sightings (pairs within MERGE_RADIUS_A join an existing candidate, else a new id 'P<n>'), and runs the
    'tip_state' recognition task on the newest scan (base dF, jump between reference-gap scans).
    Observer errors are logged to the ledger (kind 'observer_error') and the scan is marked processed.

    Args:
        name (str): goal name.
        folder (str): session data folder.
        since_t (float | None, optional): only scans newer than this (epoch s). Defaults to None (goal
            'created' date minus 14 days, else now minus 14 days).
        max_scans (int, optional): process at most this many (the newest) unprocessed scans. Defaults to 60.

    Returns:
        dict: 'scans_processed' (int), 'observations_added' (int, pair sightings), 'candidates' (int, total)."""
    meta, _ = load_goal(name)
    st = load_state(name)
    if since_t is None:
        created = meta.get("created")
        since_t = time.mktime(time.strptime(str(created), "%Y-%m-%d")) - 14 * 86400 if created else time.time() - 14 * 86400
    scans, gvps = O.session_index(folder, since_t=since_t)
    st["dips"] = [{"xy": d["xy"], "depth_A": d.get("depth_A"), "t": d.get("t")} for d in O.dip_sites(gvps)]
    # files written in the last 20 s may still be incomplete (gxsm writes the channels one after another):
    # leave them for the next update instead of marking them processed with partial data
    new = [s for s in scans if st["processed"].get(s["name"]) != s["mtime"] and time.time() - s["mtime"] > 20][-max_scans:]
    added = 0
    obs_fn = OBSERVERS.get(meta.get("observer") or "")
    for s in new:
        try:
            if obs_fn is None:                    # generic goal: only the frame (map coverage)
                fr = O.scan_frame(s["key"], s["chans"])
                rp = {"frame": {"range_A": fr["range_A"], "offset_A": fr["offset_A"], "alpha_deg": fr.get("alpha_deg") or 0.0},
                      "pairs": [], "singles": [],
                      "pixel_A": fr.get("pixel_A")}
            else:
                rp = obs_fn(s["key"], s["chans"])
        except Exception as e:
            st["processed"][s["name"]] = s["mtime"]
            ledger_add(name, {"kind": "observer_error", "scan": s["name"], "error": str(e)[:160]})
            continue
        st["processed"][s["name"]] = s["mtime"]
        cal = dict(rp.get("calibration") or {}, scan=s["name"], pixel_A=rp.get("pixel_A"))
        if rp.get("frame") and (not st.get("last_frame") or s["mtime"] >= st["last_frame"].get("t", 0)):
            st["last_frame"] = dict(rp["frame"], scan=s["name"], t=s["mtime"])
        if rp.get("frame"):
            st.setdefault("frames", {})[s["name"]] = dict(rp["frame"], t=s["mtime"], pixel_A=rp.get("pixel_A"))
        for hz in rp.get("hazards") or []:
            hl = st.setdefault("hazards", [])
            if not any(math.hypot(x["xy"][0] - hz["xy"][0], x["xy"][1] - hz["xy"][1]) < 20 for x in hl):
                hl.append(dict(hz, scan=s["name"], t=s["mtime"]))
        for sg in rp.get("singles") or []:
            sl = st.setdefault("singles", [])
            if not any(math.hypot(x["xy"][0] - sg["xy"][0], x["xy"][1] - sg["xy"][1]) < MERGE_RADIUS_A for x in sl):
                sl.append(dict(sg, scan=s["name"], pixel_A=rp.get("pixel_A"), t=s["mtime"]))
        st["calibration"] = [c for c in st["calibration"] if c.get("scan") != s["name"]] + [cal]
        for p in rp.get("pairs") or []:
            cid, d = _nearest(st["candidates"], p["xy"])
            if cid is None or d > MERGE_RADIUS_A:
                cid = f"P{st['next_id']}"
                st["next_id"] += 1
                st["candidates"][cid] = {"id": cid, "xy": p["xy"], "first_seen": s["name"], "obs": []}
            c = st["candidates"][cid]
            c["obs"] = [o for o in c["obs"] if o.get("scan") != s["name"]]
            c["obs"].append(dict(p, scan=s["name"], t=s["mtime"], pixel_A=rp.get("pixel_A"),
                                 single_width_A=cal.get("single_width_A"),
                                 single_period_A=cal.get("single_period_A")))
            # position = mean of observations (drift between scans is small compared with the merge radius)
            c["xy"] = [round(sum(o["xy"][0] for o in c["obs"]) / len(c["obs"]), 1),
                       round(sum(o["xy"][1] for o in c["obs"]) / len(c["obs"]), 1)]
            added += 1
    added += _update_loose(name, st, scans)
    # tip state from the newest scan (the playbook's tip rules use it)
    if scans:
        s = scans[-1]
        if (st.get("tip") or {}).get("name") != s["name"] or (st.get("tip") or {}).get("mtime") != s["mtime"]:
            try:
                ts = REC.run("tip_state", s["key"], s["chans"])
                old = st.get("tip") or {}
                ref = st.get("tip_ref_prev") or {}
                if old.get("at_ref_gap") and old.get("base_dF_flat_Hz") is not None and old.get("name") != s["name"]:
                    ref = {"name": old["name"], "base_dF_Hz": old["base_dF_flat_Hz"], "mtime": old.get("mtime")}
                    st["tip_ref_prev"] = ref
                st["tip"] = {"name": s["name"], "mtime": s["mtime"], "mode": ts.get("mode"),
                             "at_ref_gap": ts.get("at_ref_gap"), "base_dF_last_Hz": ts.get("base_dF_last_Hz"),
                             "base_dF_flat_Hz": ts.get("base_dF_flat_Hz"), "unstable": ts.get("unstable"),
                             "double_tip": ts.get("double_tip"), "dF_step_Hz": ts.get("dF_step_Hz")}
                if st.pop("tip_check_pending", False):
                    st["tip"]["is_check"] = True            # the tip-check scan itself: the new reference, no jump
                elif ts.get("at_ref_gap") and ts.get("base_dF_flat_Hz") is not None and ref.get("base_dF_Hz") is not None:
                    # tip change BETWEEN scans (picked up / dropped something): either sign counts
                    st["tip"]["jump_Hz"] = round(ts["base_dF_flat_Hz"] - ref["base_dF_Hz"], 2)
                    st["tip"]["jump_from"] = ref["name"]
            except Exception as e:
                st["tip"] = {"name": s["name"], "mtime": s["mtime"], "error": str(e)[:100]}
    save_state(name, st)
    return {"scans_processed": len(new), "observations_added": added, "candidates": len(st["candidates"])}


def ribbon_period(st):
    """Session calibration: median single-ribbon period.

    Session calibration: median single-ribbon period over scans with >= 2 measured ribbons.

    Args:
        st (dict): goal state (uses 'calibration' entries with 'single_period_A' and 'single_period_n').

    Returns:
        float | None: median period (A, 2 decimals), or None without qualifying scans."""
    v = [c["single_period_A"] for c in st.get("calibration") or []
         if c.get("single_period_A") and (c.get("single_period_n") or 0) >= 2]
    v.sort()
    return round(v[len(v) // 2], 2) if v else None


def ribbon_width(st):
    """Session calibration: median single-ribbon width from fine frames.

    Session calibration: median single-ribbon width from fine frames (<= 1.1 A/px, plausible 15..40 A); the
    per-scan value at survey pixels is unreliable (2026-12-18: 12 A at 2.26 A/px for ~20 A chevrons).

    Args:
        st (dict): goal state (uses 'calibration' entries with 'single_width_A' and 'pixel_A').

    Returns:
        float | None: median width (A, 1 decimal), or None with fewer than 3 qualifying scans."""
    v = sorted(c["single_width_A"] for c in st.get("calibration") or []
               if c.get("single_width_A") and (c.get("pixel_A") or 9) <= 1.1 and 15.0 <= c["single_width_A"] <= 40.0)
    return round(v[len(v) // 2], 1) if len(v) >= 3 else None


PAIR_MIN_WIDTH_FRAC = 1.4      # a pair (two ribbons side by side) is at least ~1.4 single widths wide in total


def _pair_width_check(c, sc, ref_w):
    """Demote a 'pair' that is too narrow to be two ribbons.

    P140 (2026-12-18): one chevron ribbon at 2.26 A/px read as a 'merged pair' (two zigzag edges 8 A apart,
    total width 22 A). Every pair sighting narrower than PAIR_MIN_WIDTH_FRAC x the session ribbon width ->
    single ribbon. Operator verdicts keep their status.

    Args:
        c (dict): candidate state (uses 'obs': sightings with 'kind' ('merged' | 'separate') and 'width_A'
            (list[float], A)).
        sc (dict): scorer result ('status', 'score', 'evidence', ...).
        ref_w (float | None): session single-ribbon width (A) from ribbon_width; None disables the check.

    Returns:
        dict: sc unchanged, or a copy with status 'single ribbon (pair implausible)', score -2.0 and one
        added evidence item ({'w': -2.0, 'what': str})."""
    if not ref_w or sc.get("status") in ("rejected", "STM-supported", "AFM-confirmed (four-membered ring)"):
        return sc
    pairs = [o for o in c.get("obs") or [] if o.get("kind") in ("merged", "separate")]
    # only 'merged' sightings carry ONE total width; a 'separate' sighting is two regions (width_A = each ribbon)
    if not pairs or any(o["kind"] != "merged" or not o.get("width_A") for o in pairs):
        return sc
    ws = [max(o["width_A"]) for o in pairs]
    if max(ws) >= PAIR_MIN_WIDTH_FRAC * ref_w:
        return sc
    return dict(sc, status="single ribbon (pair implausible)", score=-2.0,
                evidence=list(sc.get("evidence") or []) + [
                    {"w": -2.0, "what": f"total width {max(ws):.0f} A < {PAIR_MIN_WIDTH_FRAC} x the session ribbon "
                                        f"width {ref_w:.0f} A: one ribbon (its two edges), not a pair"}])


# ------------------------------------------------------------------------------------------------ scoring
def score_pair_contact(c, st, verdicts, period=None):
    """Built-in scorer for ribbon_pairs candidates.

    Generic built-in scorer for ribbon_pairs candidates: touching vs separate, spacing reproducibility, pixel
    size, operator verdicts (weights from the plan's verdicts_positive / verdicts_negative). Goal-specific
    scorers live in the goal folder (scorer_<name>.py, see get_scorer).

    Args:
        c (dict): candidate state; 'obs' sightings with 'kind' ('merged' | 'separate'), 'spacing_A' (A),
            'pixel_A' (A/px), 'single_width_A' (A).
        st (dict): goal state (uses 'goal').
        verdicts (list[dict]): ledger 'verdict' records for this candidate ('verdict', 'method', 'logged').
        period (float | None, optional): session ribbon period (A); not used by this scorer. Defaults to None.

    Returns:
        dict: 'status' (str: 'not touching', 'rejected', 'STM-supported', 'promising (coarse data)',
        'touching pair (STM)' or 'unclear'), 'score' (float, sum of evidence weights), 'evidence'
        (list[dict] {'w': float, 'what': str}), 'flags' (list[str]), 'best_pixel_A' (float, finest A/px)."""
    obs = c["obs"]
    merged = [o for o in obs if o["kind"] == "merged"]
    sep = [o for o in obs if o["kind"] == "separate"]
    best_px = min((o.get("pixel_A") or 9) for o in obs)
    ev, flags = [], []
    if sep and not merged and min(o["spacing_A"] for o in sep) > 1.6 * (sep[0].get("single_width_A") or 25):
        return {"status": "not touching", "score": -3.0, "evidence": [
            {"w": -3.0, "what": f"ribbons {min(o['spacing_A'] for o in sep):.0f} A apart with a gap: not in contact"}],
            "flags": [], "best_pixel_A": best_px}
    if merged:
        sp = [o["spacing_A"] for o in merged]
        ev.append({"w": 0.5, "what": f"two ribbons joined without a visible gap in {len(merged)} scan(s), ridge "
                                     f"spacing {min(sp):.1f}-{max(sp):.1f} A"})
        if len(sp) >= 2 and max(sp) - min(sp) <= 1.5:
            ev.append({"w": 0.3, "what": f"spacing reproducible within {max(sp) - min(sp):.1f} A over {len(sp)} scans"})
    if best_px > 0.75:
        flags.append(f"finest pixel so far {best_px:.2f} A -- zoom at 0.7 A/px")
    pos, neg = _verdict_sets(st["goal"])
    for v in verdicts:
        w = 2.0 if v["verdict"] in pos else -3.0 if v["verdict"] in neg else 0.0
        ev.append({"w": w, "what": f"operator verdict ({v.get('method', '?')}, {v['logged'][:16]}): {v['verdict']}"})
    score = round(sum(e["w"] for e in ev), 2)
    status = ("rejected" if any(v["verdict"] in neg for v in verdicts) else "STM-supported" if score >= 1.0 and best_px <= 0.75
              else "promising (coarse data)" if score >= 0.8 else "touching pair (STM)" if merged else "unclear")
    return {"status": status, "score": score, "evidence": ev, "flags": flags, "best_pixel_A": best_px}


def _verdict_sets(name):
    """Positive and negative verdict words of the goal's plan.

    (positive, negative) verdict words from the plan front matter: verdicts_positive / verdicts_negative.

    Args:
        name (str): goal name.

    Returns:
        tuple: (positive (set[str]), negative (set[str])); both empty without a plan."""
    pm = (load_playbook(name)[0] or {}) if os.path.exists(goal_path(name, "plan.md")) else {}
    return set(pm.get("verdicts_positive") or []), set(pm.get("verdicts_negative") or [])


def get_scorer(name, scorer):
    """Look up the evidence scorer of a goal.

    Built-in scorer, or agent/goals/<goal>/scorer_<scorer>.py (function score) -- project-specific scoring
    stays with the goal (and out of the public code).

    Args:
        name (str): goal name.
        scorer (str | None): scorer name from the goal/plan front matter.

    Returns:
        Callable | None: score(candidate_state, goal_state, verdicts, period) -> dict (see
        score_pair_contact), or None if there is no such scorer."""
    if scorer in SCORERS:
        return SCORERS[scorer]
    p = goal_path(name, f"scorer_{scorer}.py")
    if not os.path.exists(p):
        return None
    import importlib.util
    spec = importlib.util.spec_from_file_location(f"goal_scorer_{name}_{scorer}", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.score


SCORERS = {"pair_contact": score_pair_contact}
OBSERVERS = REC.TaggedTasks("goal_observer")   # goal.md `observer:` = a recognition task tagged goal_observer


def assess(name):
    """Score every candidate of the goal and rank them.

    Each candidate is scored by the goal's scorer (candidates are skipped if there is none), checked with
    _pair_width_check, and ranked: current coarse site first, then rank_score (score minus 0.1 per 1000 A
    distance from the newest frame centre), then newest sighting.

    Args:
        name (str): goal name.

    Returns:
        dict: 'goal' (str), 'ribbon_period_A' (float | None, A), 'n_scans_processed' (int), 'candidates'
        (list[dict], best first): 'id' (str), 'xy' ([x, y] world A), 'n_scans' (int), 'last_scan' (str),
        'last_t' (float, epoch s), 'length_A' (float, longest overlap, A), the scorer keys ('status',
        'score', 'evidence', 'flags', 'best_pixel_A'), 'this_site' (bool), 'dist_A' (int | None, A from the
        newest frame centre), 'rank_score' (float)."""
    meta, _ = load_goal(name)
    st = load_state(name)
    L = ledger(name)
    out = []
    ref_w = ribbon_width(st)
    for cid, c in st["candidates"].items():
        verdicts = [r for r in L if r.get("kind") == "verdict" and r.get("candidate") == cid]
        fn = get_scorer(name, meta.get("scorer"))
        if fn is None:
            continue
        sc = fn(c, st, verdicts, ribbon_period(st))
        sc = _pair_width_check(c, sc, ref_w)
        last = max(c["obs"], key=lambda o: o["t"])
        out.append({"id": cid, "xy": c["xy"], "n_scans": len(c["obs"]), "last_scan": last["scan"], "last_t": last["t"],
                    "length_A": max(o.get("overlap_A") or 0 for o in c["obs"]), **sc})
    import spm_navigation as N
    t0 = N.site_start(st)
    for x in out:
        x["this_site"] = x["last_t"] >= t0 - 1
    # travel cost: distance from the current frame centre; similar evidence -> the nearer candidate first
    # (0.1 score per 1000 A; far areas may be out of reach after coarse moves)
    lf = (st.get("last_frame") or {}).get("offset_A")
    for x in out:
        x["dist_A"] = round(math.hypot(x["xy"][0] - lf[0], x["xy"][1] - lf[1])) if lf else None
        x["rank_score"] = round(x["score"] - 0.1 * (x["dist_A"] or 0) / 1000.0, 3)
    out.sort(key=lambda x: (not x["this_site"], -x["rank_score"], -x["last_t"]))
    return {"goal": name, "ribbon_period_A": ribbon_period(st), "candidates": out,
            "n_scans_processed": len(st["processed"])}


# ------------------------------------------------------------------------------------------------ options
def options(name, assessment, tip=None):
    """List the possible next moves toward the goal.

    Next moves toward the goal with rough value/cost/risk. 'value' = how much the result can change the
    assessment; 'cost' = minutes of instrument time; risk = what can be lost.

    Args:
        name (str): goal name.
        assessment (dict): result of assess(name).
        tip (dict | None, optional): tip info; 'co_tip' (bool) = a CO tip is on. Defaults to None.

    Returns:
        list[dict]: options, each with 'action' ('survey' | 'zoom' | 'get_co_tip' | 'hrafm' | 'ask_operator'),
        'value' (str), 'cost_min' (int, minutes), 'risk' (str), 'why' (str) and, where it applies,
        'candidate' (str id), 'target_xy_A' ([x, y] world A), 'params' (dict: 'range_A', 'pixel_A')."""
    meta, _ = load_goal(name)
    C = [c for c in assessment["candidates"] if c["status"] not in ("not touching", "rejected", "shifted (not target)")]
    best = C[0] if C else None
    co_tip = bool(tip and tip.get("co_tip"))
    opts = []
    if best is None or len(C) < 3:
        opts.append({"action": "survey", "value": "high" if best is None else "medium", "cost_min": 25, "risk": "low",
                     "why": "no touching pair yet" if best is None else
                            f"only {len(C)} touching pair(s): more pairs give the spacing statistics (fixed vs "
                            f"variable spacing) and backup candidates",
                     "params": {"range_A": 800, "pixel_A": 1.5}})
    if best is not None:
        if best["best_pixel_A"] > 0.75:
            rng = round(max(120.0, best["length_A"] * 1.5), 0)
            opts.append({"action": "zoom", "candidate": best["id"], "target_xy_A": best["xy"],
                         "value": "high", "cost_min": round(rng / 0.5 * rng / 0.5 * 0.004 / 60 * 2 + 3),
                         "risk": "low",
                         "why": f"{best['id']} ({best['status']}, score {best['score']}): measure it at 0.7 A/px -- "
                                f"decides whether it is worth a CO tip",
                         "params": {"range_A": rng, "pixel_A": 0.7}})
        if best["status"] == "STM-supported" and not co_tip:
            opts.append({"action": "get_co_tip", "candidate": best["id"], "value": "high (unlocks the decisive test)",
                         "cost_min": 90, "risk": "medium: tip conditioning, keep >= "
                         f"{DIP_RULES['min_from_candidates_A']:.0f} A from candidates",
                         "why": "bond-resolved AFM is the decisive test"})
        if co_tip:
            opts.append({"action": "hrafm", "candidate": best["id"], "target_xy_A": best["xy"],
                         "value": "decisive", "cost_min": 40, "risk": "medium: tip/CO loss",
                         "why": f"constant-height AFM over one link of {best['id']}"})
        opts.append({"action": "ask_operator", "value": "medium", "cost_min": 1, "risk": "none",
                     "why": f"operator judgement on {best['id']} from the images (the signatures named in the goal)"})
    return opts


def baseline_choice(assessment, opts):
    """Deterministic choice among the options.

    Deterministic reference reasoning (also the fallback when no model is available): the first offered
    action in the order hrafm, zoom, get_co_tip, survey, ask_operator.

    Args:
        assessment (dict): result of assess (not used by the rule itself).
        opts (list[dict]): options from options().

    Returns:
        dict: the chosen option, or {'action': 'ask_operator', 'why': 'nothing to do'} if none matches."""
    # cheap and informative first: a fine zoom (minutes) before a CO tip (1-2 h); the decisive AFM once a CO tip
    # and a well-supported candidate exist
    pref = ["hrafm", "zoom", "get_co_tip", "survey", "ask_operator"]
    for a in pref:
        for o in opts:
            if o["action"] == a:
                return o
    return {"action": "ask_operator", "why": "nothing to do"}


# ------------------------------------------------------------------------------------------------ deliberation
DELIB_SCHEMA = {
    "assessment": "2-4 sentences: where the goal stands, in plain words",
    "evidence": {"H1": "what supports the goal hypothesis H1 (cite candidate ids and numbers)",
                 "H0": "what supports the null hypothesis H0", "H2": "what supports an alternative", "missing": "what is not known yet"},
    "options_considered": [{"action": "one of the offered options", "for": "why", "against": "why not"}],
    "choice": {"action": "one offered action", "candidate": "id or null", "why": "the reason, with numbers"},
    "would_change_my_mind": "which result of the chosen step would make you switch plans",
    "question_for_operator": "one question, or null",
    "note": "a lesson worth keeping for later as {'topic': 'tip | co | afm | explore', 'text': 'one sentence'}, or null (normal)",
}
ACTION_TOPICS = {"survey": "explore", "zoom": "explore", "get_co_tip": "co", "hrafm": "afm", "tip_tune": "tip", "tip_check": "tip"}
OLLAMA_CTX = 12288                       # context of _ollama (tokens)


def build_prompt(name, assessment, opts, tip=None, extra=None, ask=None):
    """Build the deliberation prompt for the local reasoning model.

    Args:
        name (str): goal name.
        assessment (dict): result of assess(name); the first 8 candidates are included.
        opts (list[dict]): offered next moves (the first one is the playbook's).
        tip (dict | None, optional): tip info, included as JSON. Defaults to None ('unknown').
        extra (str | None, optional): additional text placed before the answer section. Defaults to None.
        ask (Callable[[str], dict] | None, optional): one call of the local model; then the model first chooses what it
            reads (spm_library.consult). Defaults to None (coded choice by the offered moves).

    Returns:
        str: the prompt (background knowledge, goal text, hypotheses, signatures, success criteria,
        measurements, tip, playbook steps, offered moves, answer schema DELIB_SCHEMA)."""
    meta, body = load_goal(name)
    cands = [{k: c[k] for k in ("id", "xy", "status", "score", "n_scans", "best_pixel_A", "length_A")} |
             {"evidence": [f"{e['w']:+.1f} {e['what']}" for e in c["evidence"]], "flags": c["flags"]}
             for c in assessment["candidates"][:8]]
    topics = tuple(dict.fromkeys(ACTION_TOPICS[o["action"]] for o in opts if o.get("action") in ACTION_TOPICS)) or ("explore",)
    KN = "@@KNOWLEDGE@@"
    txt = "\n".join([
        "You are the reasoning part of an SPM (LT-STM/qPlus-AFM) agent working toward a scientific goal.",
        "Deterministic code has measured the scans and listed the possible next moves. Your job: weigh the evidence",
        "honestly (say when it is weak), choose ONE of the offered moves, and say what would change your mind.",
        "Do not invent measurements or positions; cite candidate ids and numbers from the data below.",
        "", "## Background knowledge (key points)", KN,
        "", "## Goal (operator-written)", body.strip(),
        "", "## Hypotheses", json.dumps(meta.get("hypotheses"), indent=1),
        "", "## Signatures", json.dumps(meta.get("signatures"), indent=1),
        "", "## Success criteria", json.dumps(meta.get("success"), indent=1),
        "", "## Measurements", f"ribbon period from single ribbons (session): {assessment.get('ribbon_period_A')} A; "
                                f"scans processed: {assessment.get('n_scans_processed')}",
        "candidates (best first):", json.dumps(cands, indent=1),
        "", "## Tip", json.dumps(tip or {"note": "unknown"}),
        "", "## Playbook (followed step by step; the first offered move is the playbook's)",
        json.dumps((load_playbook(name)[0] or {}).get("steps"), indent=1)[:2500],
        "", "## Offered next moves", json.dumps(opts, indent=1),
        "", (extra or ""),
        "", "## Answer", "One JSON object with exactly these keys:", json.dumps(DELIB_SCHEMA, indent=1),
    ])
    rules = len(LIB.select((), 0))
    budget = max(4000, min(16000, local_prompt_budget(OLLAMA_CTX) - len(txt) - rules - 1000))
    kw = {"samples": meta.get("knowledge"), "substrate": meta.get("substrate")}
    if ask is None:
        return txt.replace(KN, LIB.select(topics, budget, **kw))
    q = ("Which of the offered next moves is best for this goal?\nGoal: " + body.strip()[:1500] + "\nOffered moves: "
         + json.dumps(opts, default=str)[:2500] + "\nTip: " + json.dumps(tip, default=str)[:400])
    kn, note = LIB.consult(ask, q, topics, budget, goal=name, **kw)
    LIB.log_read("next move", note)
    return txt.replace(KN, kn)


def _ollama(prompt, images=(), model=None, cpu_only=False, timeout=900, host=None):
    """One JSON-format chat call to an Ollama server (non-streaming).

    Host and model come from the arguments, else local_microscope_copilot_config.json ('ollama_host',
    'agent_model'), else http://127.0.0.1:11434 and gemma3:12b.

    Args:
        prompt (str): the user message.
        images (Iterable[str], optional): image file paths sent base64-encoded (missing files are skipped).
            Defaults to ().
        model (str | None, optional): Ollama model name. Defaults to None (config / gemma3:12b).
        cpu_only (bool, optional): run without GPU (num_gpu 0). Defaults to False.
        timeout (float, optional): HTTP timeout (s). Defaults to 900.
        host (str | None, optional): Ollama base URL. Defaults to None (config / localhost).

    Returns:
        dict: the model's JSON answer (or {'raw': first 2000 chars} if it is not JSON) plus '_backend'
        (str, 'ollama:<model>[ (cpu)]') and '_latency_s' (float, s).

    Raises:
        urllib.error.URLError: if the server cannot be reached or answers with an HTTP error (not caught)."""
    import urllib.request
    cfg = {}
    try:
        cfg = json.load(open(os.path.join(HERE, "local_microscope_copilot_config.json")))
    except Exception:
        pass
    host = host or cfg.get("ollama_host") or "http://127.0.0.1:11434"
    model = model or cfg.get("agent_model") or "gemma3:12b"
    opts = {"temperature": 0.2, "num_ctx": OLLAMA_CTX, "num_thread": 6}
    if cpu_only:
        opts["num_gpu"] = 0
    msg = {"role": "user", "content": prompt}
    imgs = [base64.b64encode(open(p, "rb").read()).decode() for p in images if p and os.path.exists(p)]
    if imgs:
        msg["images"] = imgs                  # gemma3 is multimodal: model picture + candidate crop
    body = {"model": model, "stream": False, "format": "json", "options": opts, "keep_alive": 0, "messages": [msg]}
    req = urllib.request.Request(host.rstrip("/") + "/api/chat", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        resp = json.loads(r.read().decode())
    txt = (resp.get("message") or {}).get("content", "")
    try:
        out = json.loads(txt)
    except Exception:
        out = {"raw": txt[:2000]}
    out["_backend"] = f"ollama:{model}{' (cpu)' if cpu_only else ''}"
    out["_latency_s"] = round(time.time() - t0, 1)
    return out


def validate_choice(out, opts):
    """Gateway check of the model's choice.

    The model may only pick an offered move; otherwise fall back to the deterministic choice. A candidate id
    that does not belong to the chosen action is replaced in place (out['choice']['candidate']) by the
    action's own candidate.

    Args:
        out (dict | None): model answer with 'choice' ({'action', 'candidate', 'why'}).
        opts (list[dict]): offered options.

    Returns:
        tuple: (ok (bool), reason (str, '' when ok))."""
    ch = (out or {}).get("choice") or {}
    acts = {o["action"] for o in opts}
    if ch.get("action") not in acts:
        return False, f"model chose '{ch.get('action')}', not an offered move"
    cid = ch.get("candidate")
    if cid and not any(o.get("candidate") == cid for o in opts if o["action"] == ch["action"]):
        ch["candidate"] = next((o.get("candidate") for o in opts if o["action"] == ch["action"]), None)
    return True, ""


def deliberate(name, folder, backend="baseline", tip=None, images=(), cpu_only=False):
    """One reasoning round: update, assess, list options, choose, write the notebook.

    The playbook step (if a plan exists) provides the first option and wins over a different model choice
    (the deviation is written to the discussion). With backend != 'baseline' the local model is asked
    (_ollama) and its choice validated; on failure the deterministic choice is used. Appends a notebook
    entry and a ledger record (kind 'deliberation').

    Args:
        name (str): goal name.
        folder (str): session data folder.
        backend (str, optional): 'baseline' (rules only) or any other value for the local Ollama model.
            Defaults to "baseline".
        tip (dict | None, optional): tip info ('co_tip' (bool), ...). Defaults to None.
        images (Iterable[str], optional): image paths for the multimodal model. Defaults to ().
        cpu_only (bool, optional): run the model without GPU. Defaults to False.

    Returns:
        dict: 'update' (dict, from update), 'assessment' (dict, from assess), 'options' (list[dict]),
        'reasoning' (dict, model or baseline answer with 'choice' and '_backend'), 'chosen' (dict, the option
        to execute), 'problems' (list[str], gateway notes), 'notebook_md' (str), 'playbook' (dict | None,
        from playbook_state)."""
    upd = update(name, folder)
    A = assess(name)
    opts = options(name, A, tip)
    base = baseline_choice(A, opts)
    pbres = playbook_state(name, A, tip)
    if pbres:
        base = pbres["action"]
        opts = [base] + [o for o in opts if o["action"] != base["action"]]
    out = {"_backend": "baseline"}
    problems = []
    if backend != "baseline":
        try:
            prompt = build_prompt(name, A, opts, tip, ask=None if cpu_only else _ollama)
            out = _ollama(prompt, images=images, cpu_only=cpu_only)
            LIB.note_from_answer(out, prompt, f"{out.get('_backend')}, next move")
            ok, why = validate_choice(out, opts)
            if not ok:
                problems.append(why)
        except Exception as e:
            problems.append(f"model call failed: {e}")
    if backend == "baseline" or problems:
        out.setdefault("choice", {"action": base["action"], "candidate": base.get("candidate"), "why": base["why"]})
        if problems:
            out["choice"] = {"action": base["action"], "candidate": base.get("candidate"),
                             "why": base["why"] + " (deterministic fallback)"}
    chosen = next((o for o in opts if o["action"] == out["choice"]["action"]
                   and (not out["choice"].get("candidate") or o.get("candidate") in (None, out["choice"]["candidate"]))),
                  base)
    if pbres and out.get("choice", {}).get("action") != base["action"]:
        problems.append(f"model preferred '{out['choice'].get('action')}' -- playbook step {pbres['step']['id']} "
                        f"says '{base['action']}'; kept the playbook, noted in the discussion")
        discussion_add(name, f"local agent ({out.get('_backend')})",
                       f"I would deviate from the playbook: {out['choice'].get('action')} -- {out['choice'].get('why')}")
        out["choice"] = {"action": base["action"], "candidate": base.get("candidate"), "why": base.get("why")}
        chosen = base
    entry = notebook_entry(name, upd, A, opts, out, chosen, problems)
    if pbres:
        entry = playbook_md(pbres) + "\n\n" + entry
    ledger_add(name, {"kind": "deliberation", "backend": out.get("_backend"), "choice": out.get("choice"),
                      "problems": problems, "top": A["candidates"][:3]})
    return {"update": upd, "assessment": A, "options": opts, "reasoning": out, "chosen": chosen,
            "problems": problems, "notebook_md": entry, "playbook": pbres}


def notebook_entry(name, upd, A, opts, out, chosen, problems):
    """Write one notebook entry (Markdown) for a deliberation and append it to notebook.md.

    Args:
        name (str): goal name.
        upd (dict): result of update ('scans_processed').
        A (dict): result of assess (candidates table and evidence of the best one).
        opts (list[dict]): offered options (not used in the text).
        out (dict): model or baseline answer ('_backend', 'assessment', 'evidence', 'options_considered',
            'choice', 'would_change_my_mind', 'question_for_operator').
        chosen (dict): the option to execute ('params', 'target_xy_A').
        problems (list[str]): gateway notes.

    Returns:
        str: the Markdown entry as appended."""
    L = [f"## {dt.datetime.now().strftime('%Y-%m-%d %H:%M')} -- {out.get('_backend')}", ""]
    L.append(f"Scans processed: {A['n_scans_processed']} (+{upd['scans_processed']} new); ribbon period "
             f"{A.get('ribbon_period_A')} A; candidates: {len(A['candidates'])}")
    L.append("")
    L.append("| id | world xy (A) | status | score | dist (A) | scans | finest px (A) | flags |")
    L.append("|---|---|---|---|---|---|---|---|")
    for c in A["candidates"][:6]:
        L.append(f"| {c['id']} | ({c['xy'][0]:.0f}, {c['xy'][1]:.0f}) | {c['status']} | {c['score']} | {c.get('dist_A')} | {c['n_scans']} "
                 f"| {c['best_pixel_A']} | {'; '.join(c['flags'])} |")
    if A["candidates"]:
        L += ["", f"**Evidence for {A['candidates'][0]['id']}:**"] + \
             [f"- {e['w']:+.1f} {e['what']}" for e in A["candidates"][0]["evidence"]]
    if out.get("assessment"):
        L += ["", f"**Assessment:** {out['assessment']}"]
    if isinstance(out.get("evidence"), dict):
        L += [f"- **{k}:** {v}" for k, v in out["evidence"].items()]
    if out.get("options_considered"):
        L += ["", "**Options considered:**"] + [f"- {o.get('action')}: for -- {o.get('for')}; against -- "
                                                f"{o.get('against')}" for o in out["options_considered"]]
    ch = out.get("choice") or {}
    L += ["", f"**Choice:** {ch.get('action')} {ch.get('candidate') or ''} -- {ch.get('why')}"]
    if chosen.get("params"):
        L.append(f"  parameters: {chosen['params']}" + (f", target {chosen.get('target_xy_A')}" if chosen.get("target_xy_A") else ""))
    if out.get("would_change_my_mind"):
        L.append(f"\n**Would change my mind:** {out['would_change_my_mind']}")
    if out.get("question_for_operator"):
        L.append(f"\n**Question:** {out['question_for_operator']}")
    if problems:
        L.append(f"\n_Gateway: {'; '.join(problems)}_")
    md = "\n".join(L) + "\n\n"
    with open(goal_path(name, "notebook.md"), "a") as f:
        f.write(md)
    return md


def add_verdict(name, candidate, verdict, method, comment=""):
    """Record an operator verdict on a candidate in the ledger (kind 'verdict').

    Args:
        name (str): goal name.
        candidate (str): candidate id (e.g. 'P12').
        verdict (str): verdict word (see the plan's 'verdicts', e.g. 'feature_seen', 'baseline_ok').
        method (str): how it was judged (e.g. 'STM', 'AFM'); 'AFM' in it marks an AFM verdict.
        comment (str, optional): free text. Defaults to "".

    Returns:
        None."""
    ledger_add(name, {"kind": "verdict", "candidate": candidate, "verdict": verdict, "method": method,
                      "comment": comment})


# ------------------------------------------------------------------------------------------------ picture
def candidate_figure(name, folder, cid=None, out_png=None):
    """Picture of a candidate in its scan.

    Newest scan containing the candidate, with all candidate pairs marked (world-coordinate labels). The
    scan with the finest pixel (then the newest) among the candidate's sightings is shown, line-levelled,
    afmhot, in world A (scan rotation ignored).

    Args:
        name (str): goal name.
        folder (str): session data folder with the scan files.
        cid (str | None, optional): candidate id. Defaults to None (the best-ranked candidate).
        out_png (str | None, optional): if given, the figure is also saved there (90 dpi). Defaults to None.

    Returns:
        matplotlib.figure.Figure | None: the figure, or None if there are no candidates, the candidate is
        unknown or its scan is not in the folder."""
    import numpy as np
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import spm_session_review as R
    st = load_state(name)
    A = assess(name)
    if not A["candidates"]:
        return None
    cid = cid or A["candidates"][0]["id"]
    c = st["candidates"].get(cid)
    if not c:
        return None
    scan = max(c["obs"], key=lambda o: (-(o.get("pixel_A") or 9), o["t"]))["scan"]
    groups = R.group_scan_files(folder)
    key = next((k for k in groups if os.path.basename(k) == scan), None)
    if not key:
        return None
    s = R.load_scan(key, groups[key])
    z = np.asarray(s["_topo"], float)
    z = np.where(z == 0, np.nan, z)
    z = z - np.nanmedian(z, axis=1, keepdims=True)
    rx, ry = float(s["rangex"]), float(s["rangey"])
    ox, oy = float(s.get("offsetx") or 0), float(s.get("offsety") or 0)
    ext = (ox - rx / 2, ox + rx / 2, oy - ry / 2, oy + ry / 2)       # world A (rotation ignored for the picture)
    lo, hi = np.nanpercentile(z, [1, 99.5])
    fig, ax = plt.subplots(figsize=(6.4, 6.2), constrained_layout=True)
    ax.imshow(z, cmap="afmhot", vmin=lo, vmax=hi, extent=ext, origin="upper", interpolation="nearest")
    for cc in A["candidates"]:
        col = {"STM-supported": "#30ff60", "promising (coarse data)": "#a0ff60", "touching pair (STM)": "#30e0ff", "not touching": "#888888",
               "rejected": "#ff3030"}.get(cc["status"], "#ffdc00")
        if ext[0] <= cc["xy"][0] <= ext[1] and ext[2] <= cc["xy"][1] <= ext[3]:
            ax.plot(*cc["xy"], "o", mfc="none", mec=col, ms=18, mew=2 if cc["id"] == cid else 1)
            ax.text(cc["xy"][0] + rx * 0.03, cc["xy"][1], f"{cc['id']} {cc['score']:+.1f}", color=col, fontsize=9,
                    weight="bold")
    ax.set_title(f"{scan}: goal {name}, pairs marked (score)", fontsize=9)
    ax.set_xlabel("world X (A)")
    ax.set_ylabel("world Y (A)")
    if out_png:
        fig.savefig(out_png, dpi=90)
    return fig



# ================================================================================================ playbook
# Written by a large model (or the operator) from the goal discussion; followed step by step by the local agent.
# The code evaluates every test; the local model only narrates, explains and asks.
TOUCHING = ("touching pair (STM)", "promising (coarse data)", "STM-supported")


def load_playbook(name):
    """Read the goal's plan.md (playbook).

    Args:
        name (str): goal name.

    Returns:
        tuple: (playbook (dict | None), text (str)). playbook = the YAML front matter ('steps', 'interrupts',
        'observer', 'scorer', 'verdicts*', 'curiosity', ...), text = the Markdown after it. (None, "") without
        plan.md; (None, whole text) if there is no front matter or the YAML does not parse."""
    p = goal_path(name, "plan.md")
    if not os.path.exists(p):
        return None, ""
    txt = open(p).read()
    ytxt, rest = split_front_matter(txt)
    if ytxt is None:
        return None, txt
    try:
        return yaml.safe_load(ytxt) or {}, rest
    except Exception:
        return None, txt


def _zoom_obs(c_state, max_px=0.75):
    """Fine 'merged' sightings of a candidate.

    Args:
        c_state (dict): candidate state with 'obs'.
        max_px (float, optional): largest pixel size counted (A/px). Defaults to 0.75.

    Returns:
        list[dict]: sightings of kind 'merged' with pixel_A <= max_px."""
    return [o for o in c_state["obs"] if (o.get("pixel_A") or 9) <= max_px and o["kind"] == "merged"]


def _empty_zoom(c, st):
    """Did a later fine frame on the candidate fail to see it again?

    A fine frame (<= 0.75 A/px) centred on the candidate, taken after its last sighting, did not see it again:
    the candidate is not there (e.g. it belongs to an earlier coarse site) -- do not zoom on it again.
    A candidate only ever seen cut by a frame edge gets a CONTEXT frame first (spm_navigation.zoom_frame: 2x
    length at ~1 A/px); that frame counts too: if it does not show the pair again, the pair is not there
    (2026-12-12: 30 identical 200 A context frames on P93 -- the observer saw a single ribbon there, and no
    rule ended the loop)

    Args:
        c (dict): assessed candidate ('id', 'xy' world A, 'last_t' epoch s).
        st (dict): goal state ('candidates', 'frames').

    Returns:
        bool: True if such a frame (pixel <= 0.75 A, or <= 1.05 A for edge-only candidates; newer than the
        last sighting + 60 s; centre within 0.25 x range of the candidate) exists."""
    last = c.get("last_t") or 0
    obs = (st.get("candidates", {}).get(c["id"]) or {}).get("obs") or []
    edge_only = bool(obs) and all(o.get("at_edge") for o in obs)
    px_max = 1.05 if edge_only else 0.75
    for f in (st.get("frames") or {}).values():
        if (f.get("pixel_A") or 9) > px_max or (f.get("t") or 0) <= last + 60:
            continue
        r = float((f.get("range_A") or [0])[0] or 0)
        if math.hypot(f["offset_A"][0] - c["xy"][0], f["offset_A"][1] - c["xy"][1]) <= 0.25 * r:
            return True
    return False


def zoom_no_progress(name, cid, why):
    """Mark a candidate's zoom as failed (loop guard).

    The agent's loop guard: the same frame was planned again and again without progress -> this candidate's
    zoom counts as failed, the playbook moves on (next pair or new ground). Saves the state and logs a
    'zoom_no_progress' ledger record.

    Args:
        name (str): goal name.
        cid (str): candidate id.
        why (str): reason for the ledger.

    Returns:
        None."""
    st = load_state(name)
    pb = st.setdefault("playbook", {})
    pb.setdefault("zoomed", {})[cid] = "failed"
    if pb.get("candidate") == cid:
        pb.pop("candidate", None)
    save_state(name, st)
    ledger_add(name, {"kind": "zoom_no_progress", "candidate": cid, "why": why})


def _pick(how, A, st, pb):
    """Choose the target candidate of a playbook step.

    For 'best_unzoomed_touching' candidates whose fine zoom found nothing are marked 'absent' in pb['zoomed']
    (and logged as 'candidate_absent'); the plan's current candidate is kept while it is still open.
    Candidates rejected by a negative verdict, from other coarse sites or marked damaged are never picked.

    Args:
        how (str): 'best_unzoomed_touching', 'single_reference' or 'best_supported'.
        A (dict): result of assess.
        st (dict): goal state.
        pb (dict): playbook progress st['playbook'] ('zoomed', 'candidate'); 'zoomed' is updated in place.

    Returns:
        dict | None: assessed candidate (or a single-ribbon reference from _single_ref), or None."""
    zoomed = pb.setdefault("zoomed", {})
    L = ledger(st["goal"])
    pos, neg = _verdict_sets(st["goal"])
    sup = {r["candidate"] for r in L if r.get("kind") == "verdict" and r["verdict"] in pos}
    rej = {r["candidate"] for r in L if r.get("kind") == "verdict" and r["verdict"] in neg}
    C = [c for c in A["candidates"] if c["id"] not in rej and c.get("this_site", True)
         and not (st["candidates"].get(c["id"]) or {}).get("damaged")]       # buried / altered: never a target again
    if how == "best_unzoomed_touching":
        for c in C:
            if zoomed.get(c["id"]) not in ("failed", "absent") and _empty_zoom(c, st):
                zoomed[c["id"]] = "absent"
                ledger_add(st["goal"], {"kind": "candidate_absent", "candidate": c["id"], "xy": c["xy"],
                                        "note": "fine zoom on its position found nothing -- not at this place"
                                        if all(not o.get("at_edge") for o in (st.get("candidates", {}).get(c["id"])
                                                                             or {}).get("obs") or [{}])
                                        else "context frame on it shows no pair there (edge-cut sighting only)"})
        C = [c for c in C if c["status"] in TOUCHING and zoomed.get(c["id"]) not in ("failed", "absent")]
        cur = pb.get("candidate")
        if cur and any(c["id"] == cur for c in C) and zoomed.get(cur) not in ("failed", "absent"):
            return next(c for c in C if c["id"] == cur)
        C = [c for c in C if c["id"] not in zoomed] or C
    elif how == "single_reference":
        return _single_ref(st)
    elif how == "best_supported":
        want = [c for w in st.get("operator_afm") or [] for c in C if c["id"] == w]
        C = want + [c for c in C if (c["id"] in sup or c["status"] == "STM-supported") and c not in want]
    return C[0] if C else None


def _single_ref(st):
    """Nearest isolated single ribbon as a reference target.

    Nearest isolated single ribbon to the current frame (baseline / reference target).

    Args:
        st (dict): goal state ('singles': [{'xy', 'length_A', ...}], 'last_frame').

    Returns:
        dict | None: {'id': 'S<n>', 'xy' ([x, y] world A), 'length_A' (A), 'status': 'single ribbon
        (reference)', 'score': 0.0}, or None without singles."""
    sl = st.get("singles") or []
    lf = (st.get("last_frame") or {}).get("offset_A") or [0, 0]
    if not sl:
        return None
    i, sg = min(enumerate(sl), key=lambda t: math.hypot(t[1]["xy"][0] - lf[0], t[1]["xy"][1] - lf[1]))
    return {"id": f"S{i + 1}", "xy": sg["xy"], "length_A": sg["length_A"], "status": "single ribbon (reference)",
            "score": 0.0}


def _afm_done_since_co(L, cid):
    """Has the candidate had an AFM verdict since the newest 'CO tip on'?

    Args:
        L (list[dict]): ledger records.
        cid (str): candidate id.

    Returns:
        bool: True if a 'verdict' record with 'AFM' in its method, logged at or after the newest ledger
        'co_tip' record with 'on' set, exists for cid."""
    t_co = max((r["logged"] for r in L if r.get("kind") == "co_tip" and r.get("on")), default="")
    return any(r.get("kind") == "verdict" and r.get("candidate") == cid and "AFM" in (r.get("method") or "")
               and r["logged"] >= t_co for r in L)


def _best_relevant_for_afm(A, st):
    """Best AFM target while the CO tip lasts.

    Any relevant target while the CO tip lasts: supported/touching pairs not yet imaged with this CO tip, best
    first; if none, a single ribbon as the AFM baseline (until the baseline exists). Candidates the operator
    requested (st['operator_afm']) come first.

    Args:
        A (dict): result of assess.
        st (dict): goal state.

    Returns:
        dict | None: assessed candidate, a single-ribbon reference (_single_ref), or None."""
    L = ledger(st["goal"])
    neg = _verdict_sets(st["goal"])[1]
    rej = {r["candidate"] for r in L if r.get("kind") == "verdict" and r["verdict"] in neg}
    want = st.get("operator_afm") or []                 # the operator asked for AFM on these: first, in order
    for cid in want:
        c = next((c for c in A["candidates"] if c["id"] == cid), None)
        if c and not _afm_done_since_co(L, cid) and not (st["candidates"].get(cid) or {}).get("damaged"):
            return c
    C = [c for c in A["candidates"] if c["status"] in TOUCHING and c["id"] not in rej and c.get("this_site", True)
         and not _afm_done_since_co(L, c["id"])]
    if C:
        return C[0]
    if not any(r.get("kind") == "verdict" and r["verdict"] == "baseline_ok" for r in L):
        return _single_ref(st)
    return None


_WHY = {}          # reason of the last _when() evaluation per condition (shown with the interrupt, logged)


def _tip_degraded(v, st, t):
    """Judge whether the tip is degraded (interrupt condition tip_degraded).

    Tip judgement from the indirect hints (base dF at the reference gap, its drift within a scan, stability).
    Rule of thumb (operator): base dF better than -4 Hz is a good metal apex; -4 .. -4.5 Hz is marginal --
    case by case from the image (clear edges, no shadows), not a reason to tune by itself; worse than
    dF_worse_than_Hz -> tune. A dF drop within a scan only counts when it ends below the marginal line.
    Returns (True/False/None, reason with the numbers).

    While an agent tip tune is in progress (st['tip_operator']['state'] == 'tuning') the next reference-gap
    scan decides; on recovery the operator flag is cleared, the state saved and a 'tip_flag' record logged.
    An operator flag 'degraded'/'ok' wins over the measurements.

    Args:
        v (dict): condition parameters: 'dF_marginal_Hz' (default -4.0), 'dF_worse_than_Hz' (default -4.5),
            'dF_drop_Hz' (default 99), 'target_tol_Hz' (default 0.3), 'use_double_tip_flag' (bool).
        st (dict): goal state ('tip_operator', 'goal'); may be modified and saved (see above).
        t (dict): tip state of the newest scan st['tip'] ('name', 'mode', 'at_ref_gap', 'base_dF_last_Hz',
            'unstable', 'dF_step_Hz', 'double_tip', 'mtime').

    Returns:
        tuple: (degraded (bool | None, None = cannot judge, e.g. a constant-height AFM scan), reason (str))."""
    op = st.get("tip_operator") or {}
    marg = float(v.get("dF_marginal_Hz", -4.0))
    nm = t.get("name") or "?"
    if op.get("state") == "tuning":                  # after an agent dip: judged by the next reference-gap scan
        t_dip = op.get("t_dip") or op.get("t") or 0
        t_scan = max(float(t.get(x) or 0) for x in ("t_end", "t_start", "mtime"))   # t_end may be missing/invalid
        done = t.get("at_ref_gap") and t_scan > t_dip and t.get("base_dF_last_Hz") is not None
        if not done:
            return True, "tip tune in progress: waiting for a scan at the reference gap after the dip"
        tgt = op.get("target_dF_Hz")
        tol = float(v.get("target_tol_Hz", 0.3))
        d = t["base_dF_last_Hz"]
        if tgt is not None and d < tgt - tol and d < marg:
            return True, f"after the dip: base dF {d} Hz in {nm}, not back to {tgt} Hz and worse than {marg} Hz"
        st.pop("tip_operator", None)                 # recovered: measurements decide again
        save_state(st["goal"], st)
        ledger_add(st["goal"], {"kind": "tip_flag", "state": "auto",
                                "note": f"recovered: base dF {d} Hz in {nm} (target {tgt}, good above {marg})"})
        return False, f"recovered: base dF {d} Hz in {nm}"
    if op.get("state") in ("degraded", "ok"):        # the operator's judgement wins until it is cleared
        return op["state"] == "degraded", f"operator set the tip to '{op['state']}'" + \
            (f" ({op.get('note')})" if op.get("note") else "")
    if t.get("mode") == "CH-AFM":
        return None, "constant-height AFM scan: no tip judgement"
    if not t.get("at_ref_gap"):
        return False, f"{nm} not at the reference gap: no tip judgement"
    d = t.get("base_dF_last_Hz")
    worse = float(v.get("dF_worse_than_Hz", -4.5))
    if t.get("unstable"):
        return True, f"unstable tip in {nm} (base dF {d} Hz)"
    if d is not None and d < worse:
        return True, f"base dF {d} Hz in {nm} is worse than {worse} Hz"
    step = t.get("dF_step_Hz")
    if step is not None and step <= -float(v.get("dF_drop_Hz", 99)) and d is not None and d < marg:
        return True, f"dF dropped {step} Hz within {nm} to {d} Hz (below {marg} Hz)"
    # the review's double-tip flag reacts to image asymmetry -- asymmetric molecules trigger it; only with use_flags
    if t.get("double_tip") and v.get("use_double_tip_flag"):
        return True, f"double-tip flag in {nm}"
    if d is not None and d < marg:
        return False, f"marginal: base dF {d} Hz in {nm} (between {worse} and {marg} Hz) -- judge by the image"
    return False, f"ok: base dF {d} Hz in {nm}" + (f", dF step {step} Hz in the scan" if step else "")


def _when(cond, A, st, tip):
    """Evaluate one interrupt condition.

    Interrupt conditions; None = cannot tell. The reason of a 'tip_degraded' evaluation is stored in _WHY.

    Args:
        cond (dict): one condition {name: value}: {'tip_degraded': params}, {'tip_changed': {'jump_Hz': Hz}}
            or {'co_tip': bool}.
        A (dict): result of assess (not used by the current conditions).
        st (dict): goal state ('tip', 'tip_check_pending', 'tip_checked_t', 'co_tip').
        tip (dict | None): tip info ('co_tip').

    Returns:
        bool | None: True if the condition holds, False if not, None for an unknown condition or when
        tip_degraded cannot judge."""
    k, v = next(iter(cond.items()))
    t = st.get("tip") or {}
    if k == "tip_degraded":
        r, why = _tip_degraded(v, st, t)
        _WHY[k] = why
        return r
    if k == "tip_changed":
        # the base dF jumped between two reference-gap scans (>= jump_Hz, either sign): the tip picked up or dropped
        # material. Until a tip check on clean terrace (far from all candidates) has run after it, do not scan objects
        # of interest again -- the tip can drop its load onto them (2026-12-08, P9).
        if t.get("mode") == "CH-AFM" or t.get("jump_Hz") is None or t.get("is_check"):
            return False
        if st.get("tip_check_pending"):
            return True                                  # check scan started, not measured yet
        if abs(t["jump_Hz"]) < float((v or {}).get("jump_Hz", 1.0)):
            return False
        return float(st.get("tip_checked_t") or 0) < float(t.get("mtime") or 0)
    if k == "co_tip":
        return bool((tip or {}).get("co_tip") or st.get("co_tip")) == bool(v)
    return None


DIP_RULES = {"min_from_features_A": 150.0, "min_from_candidates_A": 300.0, "min_from_dips_A": 50.0,
             "min_from_step_A": 80.0, "min_from_frame_edge_A": 60.0,
             "first_depth_A": 5.0, "step_A": 2.0, "auto_max_A": 7.0, "max_A": 20.0}


def _tip_dF(t):
    """Base dF of a tip state: the flat-part value if known, else the last value.

    Args:
        t (dict): tip state ('base_dF_flat_Hz', 'base_dF_last_Hz', Hz).

    Returns:
        float | None: base dF (Hz), or None."""
    v = t.get("base_dF_flat_Hz") if t.get("base_dF_flat_Hz") is not None else t.get("base_dF_last_Hz")
    return None if v is None else float(v)


def _gentle_next_depth(mine, tip_now, R):
    """Depth of the next tip-tune dip (gentle ladder).

    The operator's gentle ladder (learned from the manual tunes 12-18/12-19, Au(111)): 5 A at 0 V first; the
    same depth again while a dip still helps (>= 0.15 Hz better at the reference gap, small steps add up);
    without gain one step deeper, up to auto_max_A (7 A) -- repeated there; only after two no-gain dips at 7 A
    the next step goes deeper (operator's click, auto_ok False).

    Args:
        mine (list[dict]): ledger 'tip_tune_dip' records of this tune episode, oldest first ('depth_A' (A),
            'dF_before_Hz' (Hz)).
        tip_now (dict): current tip state st['tip'] (base dF and 'at_ref_gap').
        R (dict): dip rules (DIP_RULES): 'first_depth_A', 'step_A', 'auto_max_A', 'max_A' (A), optional
            'gain_keep_Hz' (Hz, default 0.15).

    Returns:
        float: next dip depth (A, positive)."""
    if not mine:
        return R["first_depth_A"]
    last = abs(float(mine[-1].get("depth_A") or R["first_depth_A"]))
    before, after = mine[-1].get("dF_before_Hz"), (_tip_dF(tip_now) if tip_now.get("at_ref_gap") else None)
    gain = (abs(before) - abs(after)) if before is not None and after is not None else None
    if gain is None or gain >= R.get("gain_keep_Hz", 0.15):     # helped, or not measurable: never escalate blind
        return min(last, R["auto_max_A"])
    if last < R["auto_max_A"] - 0.1:
        return min(R["auto_max_A"], last + R["step_A"])
    at_cap = [r for r in mine[-2:] if abs(float(r.get("depth_A") or 0)) >= R["auto_max_A"] - 0.3]
    if len(at_cap) < 2:
        return R["auto_max_A"]
    return min(R["max_A"], last + R["step_A"])


def choose_dip_site(name, folder, depth_A=None):
    """Choose a tip fine-tune dip site and depth.

    Tip fine tune: dip site + depth, deterministic. Site = clean flat Au in the newest scan (feature_map
    clean_sites: no step edge within 50 A, no hazard within 150 A) that is >= 150 A from every feature
    (molecules), >= DIP_RULES min_from_candidates_A (300 A) from the goal's candidates and >= 50 A from earlier
    dips (last 48 h). Depth: 5 A at
    0 V, +2 A per dip of this tune episode (since the tip was flagged degraded) that did not help; above 7 A
    the operator confirms.
    Candidates (objects of interest) get 300 A: tip-tune debris must never bury them (operator, 2026-12-08).
    Also >= 80 A from step edges and >= 60 A inside the frame; flattest site first, then the shortest tip
    move. The limits used are those of DIP_RULES. Only scans of the current coarse site are used (up to 3
    scans of the newest frame, then overview frames >= 600 A); 'feature_map' runs via the recognition
    registry. Reads files only; does not touch the instrument.

    Args:
        name (str): goal name.
        folder (str): session data folder.
        depth_A (float | None, optional): fixed dip depth (A). Defaults to None (gentle ladder,
            _gentle_next_depth).

    Returns:
        dict: 'scan' (str), 'frame' (dict, feature_map frame: 'range_A', 'offset_A', 'px', 'alpha_deg'),
        'site_xy_A' ([x, y] world A), 'site_local_A' ([x, y] frame-local A), 'depth_A' (float, A),
        'contact_bias_V' (0.0 V), 'auto_ok' (bool, depth <= auto_max_A), 'n_dips_episode' (int), 'spacing'
        (dict: 'dist_feature_A', 'dist_candidate_A', 'dist_dip_A', 'dist_step_A', 'roughness_A'),
        'n_sites_ok' (int), 'dips_world' (list of [x, y] A), 'candidates_world' (list of [x, y] A), 'key'
        (str), 'chans' (dict), 'fmap' (dict, feature_map result); or {'error': str[, 'scan': str]}."""
    R = DIP_RULES
    since = time.time() - 48 * 3600
    sc, gvps = O.session_index(folder, since_t=since)
    if not sc:
        return {"error": "no scan in the last 48 h"}
    import spm_navigation as N
    t_site = N.site_start(load_state(name))
    sc = [x for x in sc if x["mtime"] >= t_site]           # never a site from a scan of an earlier coarse site
    if not sc:
        return {"error": "no scan at this coarse site yet -- map first"}
    dips = O.dip_sites(gvps)
    fr_new = O.scan_frame(sc[-1]["key"], sc[-1]["chans"])
    same = [x for x in reversed(sc[-6:]) if O.scan_frame(x["key"], x["chans"])["offset_A"] == fr_new["offset_A"]
            and O.scan_frame(x["key"], x["chans"])["range_A"] == fr_new["range_A"]][:3]
    # also the recent overview frames of this coarse site (a small zoom frame rarely has a site 300 A from candidates)
    import spm_navigation as N
    t0 = N.site_start(load_state(name))
    for x in reversed(sc):
        if len(same) >= 6 or x["mtime"] < t0:
            break
        f_ = O.scan_frame(x["key"], x["chans"])
        if x not in same and float((f_.get("range_A") or [0])[0] or 0) >= 600:
            same.append(x)
    A = assess(name)
    cands = [c["xy"] for c in A["candidates"] if c.get("this_site", True)]
    tried, best = [], None
    for s in same:                     # newest first; a scan in progress covers only part of the frame
        fm = REC.run("feature_map", s["key"], s["chans"])
        feats = [f["xy"] for f in fm.get("features") or [] if f["kind"] != "dip_mound"]
        fr = fm.get("frame") or {}
        half = [float(r) / 2 for r in fr.get("range_A") or [0, 0]]
        ok_sites, why_not = [], {}
        for cs in fm.get("clean_sites_all") or fm.get("clean_sites") or []:
            xy, lxy = cs["xy"], cs["local_xy"]
            d_f = min([math.hypot(xy[0] - p[0], xy[1] - p[1]) for p in feats] or [1e9])
            d_c = min([math.hypot(xy[0] - p[0], xy[1] - p[1]) for p in cands] or [1e9])
            d_d = min([math.hypot(xy[0] - d["xy"][0], xy[1] - d["xy"][1]) for d in dips] or [1e9])
            d_e = min(half[0] - abs(lxy[0]), half[1] - abs(lxy[1]))
            d_s = cs.get("dist_step_A")
            bad = [k for k, ok in (("feature", d_f >= R["min_from_features_A"]),
                                   ("candidate", d_c >= R["min_from_candidates_A"]), ("dip", d_d >= R["min_from_dips_A"]),
                                   ("step", d_s is None or d_s >= R["min_from_step_A"]),
                                   ("frame edge", d_e >= R["min_from_frame_edge_A"])) if not ok]
            for k in bad:
                why_not[k] = why_not.get(k, 0) + 1
            if not bad:
                ok_sites.append(dict(cs, dist_feature_A=round(d_f, 1), dist_candidate_A=round(min(d_c, 1e6), 1),
                                     dist_dip_A=round(min(d_d, 1e6), 1), dist_step_A=d_s))
        # flattest first; among similar ones the shortest tip move (frame centre)
        ok_sites.sort(key=lambda c: (round(c["roughness_A"] / 0.02), math.hypot(*c["local_xy"])))
        best = ok_sites[0] if ok_sites else None
        tried.append(f"{s['name']}: rejected {why_not or 'no clean sites'}")
        if best is not None:
            break
    if best is None:
        return {"error": "no clean site meets the spacing rules (" + "; ".join(tried) + ") -- move to a cleaner area "
                         "or choose the site by hand", "scan": sc[-1]["name"]}
    # depth ladder within this tune episode
    L = ledger(name)
    t_flag = max((r["logged"] for r in L if r.get("kind") == "tip_flag" and r.get("state") == "degraded"), default="")
    mine = [r for r in L if r.get("kind") == "tip_tune_dip" and r["logged"] >= t_flag]
    d = float(depth_A or _gentle_next_depth(mine, load_state(name).get("tip") or {}, R))
    return {"scan": s["name"], "frame": fm.get("frame"), "site_xy_A": best["xy"], "site_local_A": best["local_xy"],
            "depth_A": round(d, 1), "contact_bias_V": 0.0, "auto_ok": d <= R["auto_max_A"], "n_dips_episode": len(mine),
            "spacing": {k: best[k] for k in ("dist_feature_A", "dist_candidate_A", "dist_dip_A", "dist_step_A",
                                              "roughness_A")}, "n_sites_ok": len(ok_sites),
            "dips_world": [x["xy"] for x in dips], "candidates_world": cands, "key": s["key"], "chans": s["chans"],
            "fmap": fm}


def dip_site_figure(site):
    """Picture of the chosen dip site.

    The newest scan with the chosen dip site (yellow star + 50 A keep-out ring), earlier dips (x), goal
    candidates (purple, DIP_RULES min_from_candidates_A = 300 A keep-out rings). The rings are drawn with DIP_RULES min_from_dips_A and
    min_from_candidates_A.

    Args:
        site (dict): result of choose_dip_site (without 'error'): 'key', 'chans', 'fmap', 'frame',
            'site_xy_A', 'depth_A', 'dips_world', 'candidates_world'.

    Returns:
        matplotlib.figure.Figure: the map figure (spm_observers.plot_map) with the annotations."""
    import matplotlib.pyplot as plt
    from microscope_coordinates import ScanGeometry
    fig = O.plot_map(site["key"], site["chans"], site["fmap"],
                     proposal={"action": "z_dip", "parameters": {"target_xy_A": site["site_xy_A"]}},
                     dip_sites_world=site["dips_world"])
    ax = fig.axes[0]
    fr = site["frame"]
    geo = ScanGeometry.from_settings({"RangeX": fr["range_A"][0], "RangeY": fr["range_A"][1], "PointsX": fr["px"][0],
                                      "PointsY": fr["px"][1], "OffsetX": fr["offset_A"][0],
                                      "OffsetY": fr["offset_A"][1], "Rotation": fr["alpha_deg"]})
    l = geo.world_to_local(*site["site_xy_A"])
    ax.add_patch(plt.Circle((l.x_A, l.y_A), DIP_RULES["min_from_dips_A"], fill=False, ec="#ffdc00", lw=1.2, ls="--"))
    ax.text(l.x_A + 12, l.y_A + 12, f"DIP {site['depth_A']:.0f} A @ 0 V", color="#ffdc00", fontsize=10, weight="bold",
            bbox={"facecolor": "black", "alpha": 0.6, "pad": 1, "edgecolor": "none"})
    for i, c in enumerate(site["candidates_world"]):
        lc = geo.world_to_local(*c)
        ax.add_patch(plt.Circle((lc.x_A, lc.y_A), DIP_RULES["min_from_candidates_A"], fill=False, ec="#c070ff", lw=1,
                                ls=":", label=f"candidate ({DIP_RULES['min_from_candidates_A']:.0f} A keep-out)"
                                if i == 0 else None))
    ax.set_title(ax.get_title() + f"\ndip site ({site['site_xy_A'][0]:.0f}, {site['site_xy_A'][1]:.0f}) A world", fontsize=9)
    ax.legend(loc="upper right", fontsize=7, framealpha=0.7)
    return fig


def record_tip_dip(name, site, result):
    """Record an executed agent tip-tune dip.

    An agent tip-tune dip was executed: ledger + tip state 'tuning' (the next reference-gap scan decides).

    Args:
        name (str): goal name.
        site (dict): the dip site from choose_dip_site ('site_xy_A', 'depth_A', optional 'contact_bias_V').
        result (Any): execution result; its str (first 300 chars) goes into the ledger.

    Returns:
        None."""
    st = load_state(name)
    op = st.get("tip_operator") or {}
    st["tip_operator"] = dict(op, state="tuning", t_dip=time.time())
    save_state(name, st)
    tp = st.get("tip") or {}
    ledger_add(name, {"kind": "tip_tune_dip", "t": time.time(), "xy": site["site_xy_A"], "depth_A": site["depth_A"],
                      "contact_bias_V": site.get("contact_bias_V", 0.0), "result": str(result)[:300],
                      "dF_before_Hz": _tip_dF(tp) if tp.get("at_ref_gap") else None, "tip_scan": tp.get("name")})


def record_tip_check(name, xy):
    """Record that a tip-check frame was started.

    A tip-check frame (clean terrace, far from candidates) was started: the tip_changed interrupt is satisfied
    once a scan newer than this has been measured. Sets st['tip_checked_t'] (epoch s) and
    st['tip_check_pending'].

    Args:
        name (str): goal name.
        xy (Sequence[float]): frame centre [x, y] (world A), for the ledger.

    Returns:
        None."""
    st = load_state(name)
    st["tip_checked_t"] = time.time()
    st["tip_check_pending"] = True
    save_state(name, st)
    ledger_add(name, {"kind": "tip_check", "xy": xy})


def add_operator_target(name, xy, length_A=100.0, note="", range_A=None, marker_xy=None, size_A=None):
    """Add an operator target to zoom on next.

    The operator points at something to look at closer (e.g. 'object 5 in the live picture'): it is zoomed
    next, before further mapping, in the order given. Id O1, O2, ...

    Args:
        name (str): goal name.
        xy (Sequence[float]): target position [x, y] (world A).
        length_A (float, optional): object size (A) used for the frame. Defaults to 100.0.
        note (str, optional): operator note. Defaults to "".
        range_A (float | None, optional): frame size drawn by the operator (A); used as is. Defaults to None.
        marker_xy (Sequence[float] | None, optional): position of the operator's marker [x, y] (world A).
            Defaults to None.
        size_A (Sequence[float] | None, optional): drawn rectangle [width, height] (A). Defaults to None.

    Returns:
        str: the new target id ('O<n>')."""
    st = load_state(name)
    T = st.setdefault("operator_targets", [])
    tid = f"O{len(T) + 1}"
    T.append({"id": tid, "xy": [round(float(xy[0]), 1), round(float(xy[1]), 1)], "length_A": float(length_A),
              "note": note, "t": time.time(), "status": "pending"})
    if range_A:
        T[-1]["range_A"] = float(range_A)
    if marker_xy:
        T[-1]["marker_xy"] = [round(float(marker_xy[0]), 1), round(float(marker_xy[1]), 1)]
    if size_A:                                             # drawn rectangle: width x height as drawn (A)
        T[-1]["size_A"] = [round(float(size_A[0]), 1), round(float(size_A[1]), 1)]
    save_state(name, st)
    ledger_add(name, {"kind": "operator_target", "candidate": tid, "xy": T[-1]["xy"], "note": note})
    return tid


def set_operator_target_status(name, tid, status, why=""):
    """Set the status of an operator target.

    E.g. 'afm_here': imaged as an AFM window in the current frame -> no STM zoom on it any more. Only
    targets with status 'pending' are zoomed by the playbook.

    Args:
        name (str): goal name.
        tid (str): target id ('O<n>').
        status (str): new status (e.g. 'afm_here', 'zoomed', 'done').
        why (str, optional): reason for the ledger. Defaults to "".

    Returns:
        bool: True if the target exists (state saved, ledger record written), else False."""
    st = load_state(name)
    for t in st.get("operator_targets") or []:
        if t["id"] == tid:
            t["status"] = status
            save_state(name, st)
            ledger_add(name, {"kind": "operator_target_status", "candidate": tid, "status": status, "why": why})
            return True
    return False


def _operator_target_frame(tg, st, params):
    """Zoom frame on an operator target.

    Zoom frame on an operator target: the target + margin; shifted (target kept inside with >= 15 A) so that
    known tall objects stay outside the frame where possible. An operator-drawn frame (tg['range_A']) is never
    shifted, only warned about. Only hazards of the current coarse site count.

    Args:
        tg (dict): operator target ('id', 'xy' world A, 'length_A' A, optional 'range_A' A).
        st (dict): goal state ('hazards', 'sites').
        params (dict | None): zoom step params ('pixel_A', 'margin_frac', 'min_range_A', ...) for
            spm_navigation.zoom_frame.

    Returns:
        dict: spm_navigation.zoom_frame result ('range_A', 'pixel_A', 'why', ...) plus 'center' ([x, y]
        world A) and 'warn' (list[str], tall objects still inside)."""
    import spm_navigation as N
    zf = N.zoom_frame({"id": tg["id"], "length_A": tg["length_A"]}, None, params)
    if tg.get("range_A"):                                  # the operator drew the frame (GXSM rectangle): use it as is
        zf.update(range_A=float(tg["range_A"]), why=f"operator frame {float(tg['range_A']):.0f} A")
    r, cx, cy = zf["range_A"], tg["xy"][0], tg["xy"][1]
    half_t = tg["length_A"] / 2 + 15
    moved = []
    t0 = N.site_start(st)
    hz = [h for h in st.get("hazards") or [] if N._t_of(st, h) >= t0]          # this coarse site only
    if tg.get("range_A"):                                  # operator-drawn frame: never shifted, only warned
        inside = [h for h in hz if abs(h["xy"][0] - cx) < r / 2 and abs(h["xy"][1] - cy) < r / 2]
        zf.update(center=[cx, cy], warn=[f"tall object at ({h['xy'][0]:.0f}, {h['xy'][1]:.0f}) A inside the drawn "
                                         "frame -- watch the scan" for h in inside])
        return zf
    for h in hz:
        hx, hy = h["xy"]
        hr = min(30.0, float(h.get("size_A") or 20) / 2) + 10     # big step-like 'hazards' must not inflate this
        for k, (c, hc, tc) in enumerate(((cx, hx, tg["xy"][0]), (cy, hy, tg["xy"][1]))):
            if abs(hx - cx) < r / 2 + hr and abs(hy - cy) < r / 2 + hr:
                need = (r / 2 + hr) - abs(hc - c)            # push the frame away from the hazard along this axis
                d = -need if hc > c else need
                lim = r / 2 - half_t                           # the target must stay inside
                new = max(tc - lim, min(tc + lim, c + d))
                if k == 0:
                    cx = new
                else:
                    cy = new
        if abs(hx - cx) < r / 2 + hr and abs(hy - cy) < r / 2 + hr:
            moved.append(f"tall object at ({hx:.0f}, {hy:.0f}) A still inside -- watch the scan")
    zf.update(center=[round(cx, 1), round(cy, 1)], warn=moved)
    return zf


def request_afm(name, cid, note=""):
    """Queue a candidate for AFM (operator request).

    The operator wants AFM on this candidate: the AFM steps (CO-tip interrupt, strong-evidence step) take it
    first. The candidate moves to the front of st['operator_afm'].

    Args:
        name (str): goal name.
        cid (str): candidate id.
        note (str, optional): operator note for the ledger. Defaults to "".

    Returns:
        bool: True if the candidate exists (queued), else False."""
    st = load_state(name)
    if cid not in st["candidates"]:
        return False
    w = [x for x in st.get("operator_afm") or [] if x != cid]
    st["operator_afm"] = [cid] + w
    save_state(name, st)
    ledger_add(name, {"kind": "operator_afm", "candidate": cid, "note": note})
    return True


def nearest_candidate(name, xy, max_A=40.0):
    """Id of the candidate nearest to a position, within a radius.

    Args:
        name (str): goal name.
        xy (Sequence[float]): position [x, y] (world A).
        max_A (float, optional): largest accepted distance (A). Defaults to 40.0.

    Returns:
        str | None: candidate id, or None if none lies within max_A."""
    st = load_state(name)
    best = min(((math.hypot(c["xy"][0] - xy[0], c["xy"][1] - xy[1]), cid) for cid, c in st["candidates"].items()
                if c.get("xy")), default=None)
    return best[1] if best and best[0] <= max_A else None


def set_afm_spot(name, cid, xy, range_A=60.0, note="", avoid=()):
    """Set the AFM target spot and frame size of a candidate.

    The AFM target inside a candidate (world A) + frame size; 'avoid' = tall objects that must stay outside
    the constant-height frame. The AFM prep plan uses it instead of the candidate centre.

    Args:
        name (str): goal name.
        cid (str): candidate id.
        xy (Sequence[float]): spot [x, y] (world A).
        range_A (float, optional): AFM frame size (A). Defaults to 60.0.
        note (str, optional): operator note. Defaults to "".
        avoid (Iterable[Sequence[float]], optional): positions [x, y] (world A) of tall objects that must be
            more than 15 A outside the frame. Defaults to ().

    Returns:
        tuple: (ok (bool), message (str)); not ok for an unknown candidate or an object inside the frame."""
    st = load_state(name)
    c = st["candidates"].get(cid)
    if c is None:
        return False, f"unknown candidate {cid}"
    r = float(range_A)
    for a_ in avoid or []:
        if abs(a_[0] - xy[0]) < r / 2 + 15 and abs(a_[1] - xy[1]) < r / 2 + 15:
            return False, f"object at {a_} would be inside (or within 15 A of) the {r:.0f} A AFM frame -- move the spot"
    c["afm_spot"] = {"xy": [round(float(xy[0]), 1), round(float(xy[1]), 1)], "range_A": r, "note": note,
                     "avoid": [list(map(float, a_)) for a_ in avoid or []], "t": time.time()}
    save_state(name, st)
    ledger_add(name, {"kind": "afm_spot", "candidate": cid, "xy": c["afm_spot"]["xy"], "range_A": r, "note": note})
    return True, f"AFM spot of {cid}: ({xy[0]:.0f}, {xy[1]:.0f}) A, {r:.0f} A frame" + (f" -- {note}" if note else "")


def set_tip_flag(name, state, note=""):
    """Set the operator's tip judgement.

    Operator's tip judgement: 'degraded' (fires tip_degraded interrupts), 'ok' (overrides the measured
    flags), or 'auto' (clear: measurements decide). 'tuning' is also accepted (agent dip in progress). With
    'degraded' the target base dF for the recovery check is kept from an earlier degraded/tuning flag, else
    taken from the newest reference-gap scan.

    Args:
        name (str): goal name.
        state (str): 'degraded', 'ok', 'tuning' or anything else (e.g. 'auto') to clear.
        note (str, optional): operator note. Defaults to "".

    Returns:
        str: confirmation text."""
    st = load_state(name)
    if state == "degraded":
        prev = st.get("tip_operator") or {}
        tgt = prev.get("target_dF_Hz") if prev.get("state") in ("degraded", "tuning") else None
        if tgt is None:          # good tip before the degradation: best base dF of the newest scan (start of it)
            t = st.get("tip") or {}
            tgt = t.get("base_dF_flat_Hz") if t.get("at_ref_gap") else None
        st["tip_operator"] = {"state": state, "t": time.time(), "note": note, "target_dF_Hz": tgt}
    elif state in ("ok", "tuning"):
        st["tip_operator"] = dict(st.get("tip_operator") or {}, state=state, t=time.time(), note=note)
    else:
        st.pop("tip_operator", None)
    save_state(name, st)
    ledger_add(name, {"kind": "tip_flag", "state": state, "note": note})
    return f"Tip state (operator): {state}" + (f" -- {note}" if note else "")


def _interrupt(pbdef, A, st, tip):
    """First playbook interrupt whose conditions all hold.

    At a new coarse site without any frame yet, tip_tune and tip_check interrupts are skipped (map first).
    An interrupt with a 'pick' is skipped if no target is found.

    Args:
        pbdef (dict): playbook ('interrupts': list of {'id', 'title', 'when', 'do', 'pick', ...}).
        A (dict): result of assess.
        st (dict): goal state.
        tip (dict | None): tip info ('co_tip').

    Returns:
        tuple: (interrupt (dict | None), candidate (dict | None))."""
    import spm_navigation as N
    site_mapped = bool(N._frames(st))            # any scan at the current coarse site yet?
    for it in pbdef.get("interrupts") or []:
        if it.get("do") in ("tip_tune", "tip_check") and not site_mapped:
            continue                             # new site: map first -- dip / check sites come from this site's scans
        if all(_when({k: v}, A, st, tip) for k, v in (it.get("when") or {}).items()):
            cand = _best_relevant_for_afm(A, st) if it.get("pick") == "best_relevant_for_afm" else None
            if it.get("pick") and cand is None:
                continue
            return it, cand
    return None, None


def _tests(step, cand, A, st, pb, tip):
    """Evaluate the step's pass tests.

    Evaluate the step's pass tests. value None = no data yet (pending, not failed). Test names not in
    KNOWN_TESTS (and 'operator_check') are operator checkpoints: they pass once a 'step_done' ledger record
    for the step exists.

    Args:
        step (dict): playbook step ('id', 'pass': {test: needed value}, 'params').
        cand (dict | None): the step's target candidate (assessed, with 'id').
        A (dict): result of assess.
        st (dict): goal state.
        pb (dict): playbook progress ('zoomed').
        tip (dict | None): tip info ('co_tip').

    Returns:
        list[dict]: one per test: 'test' (str), 'value' (measured value or None), 'need' (the plan's
        value), 'ok' (bool | None, None = pending)."""
    out = []
    L = ledger(st["goal"])
    cs = st["candidates"].get(cand["id"]) if cand else None
    zo = _zoom_obs(cs) if cs else []
    P = ribbon_period(st)
    for k, need in (step.get("pass") or {}).items():
        v, ok = None, None
        if k == "touching_candidates_min":
            v = sum(1 for c in A["candidates"] if c["status"] in TOUCHING)
            ok = v >= need
        elif k == "best_pixel_max_A" and cs:
            v = min((o.get("pixel_A") or 9) for o in cs["obs"])
            ok = v <= need
        elif k == "spacing_spread_max_A" and zo:
            sp = [o["spacing_A"] for o in zo]
            v = round(max(sp) - min(sp), 2) if len(sp) >= 2 else 0.0
            ok = v <= need
        elif k == "seam_depth_max_A" and zo:
            d = [o["seam_depth_A"] for o in zo if o.get("seam_depth_A") is not None]
            v = round(min(d), 2) if d else None
            ok = None if v is None else v <= need
        elif k == "seam_period_ratio" and zo and P:
            r = [o["seam"]["period_A"] / P for o in zo if o.get("seam")]
            v = round(sorted(r)[len(r) // 2], 3) if r else None
            ok = None if v is None else need[0] <= v <= need[1]
        elif k == "verdict_any" and cand:
            vs = [r["verdict"] for r in L if r.get("kind") == "verdict" and r.get("candidate") == cand["id"]]
            v = vs[-1] if vs else None
            ok = None if v is None else v in need
        elif k == "co_tip":
            v = bool((tip or {}).get("co_tip") or st.get("co_tip"))
            # CO tip present: pass if wanted. No CO tip: pending if wanted (fetch one), pass if 'co_tip: false'.
            ok = bool(need) if v else (None if need else True)
        elif k == "map_frames_min":
            import spm_navigation as N
            v = len(N._frames(st))
            ok = v >= need
        elif k == "map_area_min_A2":
            fr = list((st.get("frames") or {}).values())
            v = round(sum(float(f["range_A"][0] or 0) * float(f["range_A"][1] or 0) for f in fr))   # overlaps counted
            ok = v >= need
        elif k == "single_reference_px_max_A":
            px = [c.get("pixel_A") for c in st.get("calibration") or [] if c.get("single_period_A") and c.get("pixel_A")]
            v = min(px) if px else None
            ok = None if v is None else v <= need
        elif k in ("edge_to_edge_pairs_min", "touching_open_min"):
            # touching pairs still worth a zoom: not zoomed without success, not rejected by a verdict
            v = sum(1 for c in A["candidates"] if c["status"] in TOUCHING and c.get("this_site", True)
                    and (pb.get("zoomed") or {}).get(c["id"]) != "failed")
            ok = v >= need
        elif k in ("frontier_cells_min", "explored_fraction_min"):
            import spm_navigation as N
            cov = N.coverage(st, step.get("params"))
            v = cov["n_frontier"] if k == "frontier_cells_min" else cov["explored_fraction"]
            ok = v >= need
        elif k == "baseline_afm_done":
            v = any(r.get("kind") == "verdict" and r["verdict"] == "baseline_ok" for r in L)
            ok = v if v else None
        elif k == "verdict_count_min":           # {verdict: n, ...}: every listed verdict recorded n times
            cnt = {w: sum(1 for r in L if r.get("kind") == "verdict" and r["verdict"] == w) for w in need}
            v = cnt
            ok = all(cnt[w] >= n for w, n in need.items()) if any(cnt.values()) else None
        elif k == "operator_check" or k not in KNOWN_TESTS:
            # not measurable by code: the operator confirms it ('Mark step done' in the GUI)
            done = [r for r in L if r.get("kind") == "step_done" and r.get("step") == step["id"]]
            v = done[-1].get("comment") or "confirmed" if done else None
            ok = True if done else None
            k = k if k == "operator_check" else f"{k} (operator check)"
        out.append({"test": k, "value": v, "need": need, "ok": ok})
    return out


KNOWN_TESTS = ("touching_candidates_min", "best_pixel_max_A", "spacing_spread_max_A", "seam_depth_max_A",
               "seam_period_ratio", "verdict_any", "co_tip", "verdict_count_min", "map_frames_min",
               "map_area_min_A2", "single_reference_px_max_A", "edge_to_edge_pairs_min", "baseline_afm_done",
               "touching_open_min", "frontier_cells_min", "explored_fraction_min", "operator_check")


def new_site(name, start_scan=None, label="", start_t=None):
    """Start a new coarse site.

    Coarse move: a new site starts now, at start_t (e.g. the logged CoarseMove time), or with the given scan
    (number or name) -- frames, candidates, hazards of earlier sites no longer count for navigation and
    targeting (they stay in the record). Also drops the playbook's current candidate.

    Args:
        name (str): goal name.
        start_scan (str | int | None, optional): scan name or number (matched against processed frames).
            Defaults to None.
        label (str, optional): site label. Defaults to "" (the scan name, 'now' or 'the coarse move').
        start_t (float | None, optional): start time (epoch s); wins over start_scan. Defaults to None.

    Returns:
        tuple: (ok (bool), message (str)); not ok if start_scan is not among the processed scans."""
    st = load_state(name)
    t0, what = time.time(), "now"
    if start_t:
        t0, what = float(start_t), "the coarse move"
    elif start_scan:
        key = str(start_scan).strip()
        hits = [(n, f["t"]) for n, f in (st.get("frames") or {}).items() if n == key or n.endswith(key.zfill(3))]
        if not hits:
            return False, f"scan '{key}' not found among the processed scans"
        what, t0 = hits[0][0], hits[0][1]
    st.setdefault("sites", []).append({"start_t": t0, "label": label or what, "set": time.time()})
    st.get("playbook", {}).pop("candidate", None)
    save_state(name, st)
    ledger_add(name, {"kind": "new_site", "start_t": t0, "label": label or what})
    return True, f"new site from {what} ({time.strftime('%Y-%m-%d %H:%M', time.localtime(t0))})"


def mark_step_done(name, step_id, comment=""):
    """Record that the operator confirmed a playbook step (ledger kind 'step_done').

    Args:
        name (str): goal name.
        step_id (str): playbook step id.
        comment (str, optional): operator comment. Defaults to "" ('confirmed by the operator').

    Returns:
        None."""
    ledger_add(name, {"kind": "step_done", "step": step_id, "comment": comment or "confirmed by the operator"})


def _action(step, cand, st, A=None):
    """Turn a playbook step (or interrupt) into an executable action.

    Zoom frames come from spm_navigation.zoom_frame, survey frames from spm_navigation.next_survey_frame (an
    exhausted area turns the survey into ask_operator); hrafm uses the candidate's AFM spot if set.

    Args:
        step (dict): step or interrupt ('id', 'do', 'title', 'params', 'question').
        cand (dict | None): target candidate ('id', 'xy' world A, ...).
        st (dict): goal state.
        A (dict | None, optional): result of assess (candidates for the survey choice). Defaults to None.

    Returns:
        dict: 'action' (str), 'step' (str), 'why' (str), 'params' (dict, e.g. 'range_A' A, 'pixel_A' A/px),
        'value', 'risk', 'cost_min' (int | None, minutes) and, where it applies, 'candidate' (str | None),
        'target_xy_A' ([x, y] world A), 'nav' (str), 'question' (str)."""
    import spm_navigation as N
    do = step.get("do")
    p = dict(step.get("params") or {})
    a = {"action": do, "step": step["id"], "why": step.get("title"), "params": p, "value": "playbook",
         "risk": "see playbook", "cost_min": None}
    if cand:
        a["candidate"] = cand["id"]
        a["target_xy_A"] = cand["xy"]
    spot = (st["candidates"].get(cand["id"]) or {}).get("afm_spot") if cand else None
    if do == "hrafm" and spot:
        # operator-set AFM spot inside the candidate (e.g. the clean touching part, clear of a blob)
        a["target_xy_A"] = spot["xy"]
        p["range_A"] = spot.get("range_A") or p.get("range_A")
        a["nav"] = f"AFM spot of {cand['id']}: {spot.get('note') or ''}"
    if do == "zoom" and cand:
        zf = N.zoom_frame(cand, st["candidates"].get(cand["id"]), p)
        p.update(range_A=zf["range_A"], pixel_A=zf["pixel_A"])
        a["nav"] = zf["why"]
        a["cost_min"] = round((p["range_A"] / p["pixel_A"]) ** 2 * 0.004 / 60 * 2 + 3)
    if do == "survey":
        nf = N.next_survey_frame(st, p, (A or {}).get("candidates") or [])
        if nf["exhausted"]:
            a.update(action="ask_operator", question=nf["why"], nav=nf["why"])
        else:
            p.update(range_A=nf["range_A"], pixel_A=nf["pixel_A"])
            a.update(target_xy_A=nf["center_xy_A"], nav=nf["why"], candidate=None)
            a["cost_min"] = round((nf["range_A"] / nf["pixel_A"]) ** 2 * 0.004 / 60 * 2 + 2)
    if do == "ask_operator":
        a["question"] = (step.get("question") or "").replace("{candidate}", cand["id"] if cand else "?")
    return a


def playbook_state(name, A=None, tip=None, advance=True):
    """Current playbook step with its tests and the action to take.

    Current step of the playbook with its tests; advances over passed steps, follows fail_next on failure.
    Order of precedence: interrupts, pending operator targets, a curiosity detour, then the plan steps. The
    progress (st['playbook']: 'step', 'tries', 'zoomed', 'history', 'candidate', 'force_survey') is saved.

    Args:
        name (str): goal name.
        A (dict | None, optional): result of assess. Defaults to None (computed).
        tip (dict | None, optional): tip info ('co_tip'). Defaults to None.
        advance (bool, optional): move on over passed/failed steps; False only evaluates the current step.
            Defaults to True.

    Returns:
        dict | None: None without a playbook; else 'step' (dict), 'candidate' (dict | None), 'tests'
        (list[dict], see _tests), 'status' (str: 'pending', 'passed', 'failed', 'interrupt', 'goal reached'
        or 'failed <n>x -- ...'), 'action' (dict, see _action), 'trail' (list[str]) and, for interrupts /
        operator targets / detours, 'resumes' (str step id), 'reason' (str), 'curiosity' (str)."""
    pbdef, _ = load_playbook(name)
    if not pbdef:
        return None
    steps = {s["id"]: s for s in pbdef["steps"]}
    order = [s["id"] for s in pbdef["steps"]]
    st = load_state(name)
    A = A or assess(name)
    pb = st.setdefault("playbook", {"step": order[0], "tries": {}, "zoomed": {}, "history": []})
    trail = []
    it, icand = _interrupt(pbdef, A, st, tip)
    if it:
        cur = steps.get(pb["step"]) or steps[order[0]]
        why = "; ".join(_WHY.get(k, "") for k in (it.get("when") or {}) if _WHY.get(k))
        act = _action(it, icand, st, A)
        if why:
            act["why"] = f"{act.get('why') or it.get('title')} -- {why}"
        res = {"step": dict(it, title=f"{it.get('title')} (interrupts {cur['id']})"), "candidate": icand,
               "reason": why,
               "tests": [{"test": k, "value": True, "need": v, "ok": True} for k, v in (it.get("when") or {}).items()],
               "status": "interrupt", "action": act, "trail": [f"interrupt {it['id']}" + (f": {why}" if why else "")],
               "resumes": cur["id"]}
        save_state(name, st)
        return res
    # operator targets ('look closer at object 5'): zoom on them first, in order
    zstep = next((s for s in pbdef["steps"] if s.get("do") == "zoom"), {"params": {"pixel_A": 0.7, "margin_frac": 0.25,
                                                                                  "min_range_A": 120}})
    for tg in st.get("operator_targets") or []:
        if tg["status"] != "pending":
            continue
        zf = _operator_target_frame(tg, st, zstep.get("params"))
        done = [f for f in (st.get("frames") or {}).values() if (f.get("pixel_A") or 9) <= 0.75 and
                (f.get("t") or 0) > tg["t"] and math.hypot(f["offset_A"][0] - zf["center"][0],
                                                            f["offset_A"][1] - zf["center"][1]) < 0.25 * zf["range_A"]]
        if done:
            tg["status"] = "zoomed"
            ledger_add(name, {"kind": "operator_target_zoomed", "candidate": tg["id"], "xy": tg["xy"]})
            continue
        a = {"action": "zoom", "step": "OP_zoom", "candidate": tg["id"], "target_xy_A": zf["center"],
             "params": {"range_A": zf["range_A"], "pixel_A": zf["pixel_A"], "margin_frac": 0.0},
             "nav": f"operator target {tg['id']} ({tg.get('note') or ''}): {zf['range_A']:.0f} A frame"
                    + (", shifted to keep tall objects out" if zf["center"] != tg["xy"] else "")
                    + ("; " + "; ".join(zf["warn"]) if zf["warn"] else ""),
             "why": f"operator target {tg['id']}", "value": "operator", "risk": "low", "cost_min": None}
        save_state(name, st)
        return {"step": {"id": "OP_zoom", "title": f"Zoom on operator target {tg['id']} -- {tg.get('note') or ''}",
                         "do": "zoom"}, "candidate": {"id": tg["id"], "xy": tg["xy"], "length_A": tg["length_A"]},
                "tests": [], "status": "pending", "action": a, "trail": [f"operator target {tg['id']}"],
                "resumes": pb.get("step")}
    # curiosity (optional, operator setting): a short detour to something interesting that is not the goal's target
    cur = _curiosity_detour(name, pbdef, A, st, pb)
    if cur:
        save_state(name, st)
        return cur
    for _ in range(len(order) + 2):
        step = steps.get(pb["step"]) or steps[order[0]]
        cand = _pick(step.get("pick"), A, st, pb) if step.get("pick") else None
        if not step.get("pick") and step["do"] not in ("survey",) and pb.get("candidate"):
            # steps without their own pick (operator look, CO tip, ...) continue on the plan's current candidate
            cand = next((c for c in A["candidates"] if c["id"] == pb["candidate"]), None)
        if step.get("pick") and cand is None and step["do"] == "zoom":
            # nothing left to zoom: back to the nearest earlier scouting step (zoom out, new ground)
            i = order.index(step["id"])
            back = next((order[k] for k in range(i - 1, -1, -1) if steps[order[k]].get("do") == "survey"), order[0])
            pb["step"] = back
            pb.setdefault("force_survey", {})[back] = True
            trail.append(f"{step['id']}: no candidate left to zoom -> {back} (zoom out, scout new ground)")
            res = {"step": steps[back], "candidate": None, "tests": [], "status": "pending",
                   "action": _action(steps[back], None, st, A)}
            break
        if cand:
            pb["candidate"] = cand["id"]
        tests = _tests(step, cand, A, st, pb, tip)
        known = [t for t in tests if t["ok"] is not None]
        if tests and len(known) == len(tests) and all(t["ok"] for t in tests):
            status = "passed"
        elif known and any(t["ok"] is False for t in known) and len(known) == len(tests):
            status = "failed"
        else:
            status = "pending"
        res = {"step": step, "candidate": cand, "tests": tests, "status": status, "action": _action(step, cand, st, A)}
        if status == "passed" and pb.get("force_survey", {}).get(step["id"]):
            # came back here because nothing was left to zoom: scout at least one new frame before passing again
            nfr = len(st.get("frames") or {})
            if pb["force_survey"][step["id"]] is True:
                pb["force_survey"][step["id"]] = nfr
            if nfr <= pb["force_survey"][step["id"]]:
                res["status"] = status = "pending"
                trail.append(f"{step['id']}: scouting a new frame first")
            else:
                pb["force_survey"].pop(step["id"], None)
        if not advance or status == "pending":
            break
        if status == "passed":
            i = order.index(step["id"])
            if step["do"] == "zoom" and cand:
                pb["zoomed"][cand["id"]] = "passed"
            pb["history"].append({"t": time.time(), "step": step["id"], "status": "passed",
                                  "candidate": cand["id"] if cand else None})
            trail.append(f"{step['id']} passed")
            if i + 1 >= len(order):
                res["status"] = "goal reached"
                break
            pb["step"] = order[i + 1]
            continue
        # failed
        if step["do"] == "zoom" and cand:
            pb["zoomed"][cand["id"]] = "failed"
        pb["tries"][step["id"]] = pb["tries"].get(step["id"], 0) + 1
        pb["history"].append({"t": time.time(), "step": step["id"], "status": "failed",
                              "candidate": cand["id"] if cand else None})
        trail.append(f"{step['id']} failed ({cand['id'] if cand else '-'})")
        nxt = step.get("fail_next") or step["id"]
        if pb["tries"][step["id"]] >= int(step.get("max_tries", 99)):
            res["status"] = f"failed {pb['tries'][step['id']]}x -- ask the operator / revise the playbook"
            break
        pb["step"] = nxt
        if nxt == step["id"]:
            continue
    res["trail"] = trail
    save_state(name, st)
    return res


# ------------------------------------------------------------------------------------------------ curiosity
# Operator idea (2026-12-16): when the agent finds something "nice and interesting" that is not the goal's target,
# it may temporarily leave the plan for a short look (zoom, optionally AFM) and then come back to the plan step.
# Not for odd blobs: only structures the observer recognised (e.g. two ribbons with a measured spacing), clear of tall
# objects. WHAT is interesting is goal-specific: plan.md front matter 'curiosity:' (statuses, note) and/or a function
# curious(candidate_state, goal_state, verdicts, period, assessed) in the goal's scorer file returning
# {"interest": w > 0, "why": text} or None. The operator switches it (off / look / look+afm) with a daily budget.
CURIOSITY_MODES = ("off", "look", "look+afm")
CURIOSITY_DEFAULTS = {"mode": "off", "max_per_day": 3, "max_min": 45}


def curiosity_cfg(name):
    """Current curiosity settings of a goal.

    Args:
        name (str): goal name.

    Returns:
        dict: 'mode' (str, one of CURIOSITY_MODES), 'max_per_day' (int), 'max_min' (float, minutes per
        detour), 'today' (int, detours started in the last 24 h)."""
    cur = load_state(name).get("curiosity") or {}
    cfg = {k: cur.get(k, v) for k, v in CURIOSITY_DEFAULTS.items()}
    cfg["today"] = sum(1 for v in (cur.get("visits") or {}).values() if time.time() - v.get("t", 0) < 86400)
    return cfg


def set_curiosity(name, mode=None, max_per_day=None, max_min=None):
    """Change the curiosity settings (operator switch) and log them.

    Args:
        name (str): goal name.
        mode (str | None, optional): 'off', 'look' or 'look+afm'. Defaults to None (unchanged).
        max_per_day (int | None, optional): detours per 24 h (>= 0). Defaults to None (unchanged).
        max_min (float | None, optional): time budget per detour (minutes, >= 5). Defaults to None (unchanged).

    Returns:
        dict: the new settings (see curiosity_cfg).

    Raises:
        ValueError: if mode is not one of CURIOSITY_MODES."""
    st = load_state(name)
    cur = st.setdefault("curiosity", {})
    if mode is not None:
        if mode not in CURIOSITY_MODES:
            raise ValueError(f"curiosity mode must be one of {CURIOSITY_MODES}")
        cur["mode"] = mode
    if max_per_day is not None:
        cur["max_per_day"] = max(0, int(max_per_day))
    if max_min is not None:
        cur["max_min"] = max(5.0, float(max_min))
    save_state(name, st)
    cfg = curiosity_cfg(name)
    ledger_add(name, {"kind": "curiosity_setting", **{k: cfg[k] for k in CURIOSITY_DEFAULTS}})
    return cfg


def _goal_hook(name, fn_name):
    """Optional function of the goal's scorer file.

    Optional function of the goal's scorer file (agent/goals/<goal>/scorer_<scorer>.py), or None. The file is
    imported (executed) on every call.

    Args:
        name (str): goal name.
        fn_name (str): function name (e.g. 'curious').

    Returns:
        Callable | None: the function, or None without a scorer file or without that function."""
    meta, _ = load_goal(name)
    p = goal_path(name, f"scorer_{meta.get('scorer')}.py")
    if not meta.get("scorer") or not os.path.exists(p):
        return None
    import importlib.util
    spec = importlib.util.spec_from_file_location(f"goal_hooks_{name}", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return getattr(mod, fn_name, None)


def curious_candidates(name, A=None, st=None, pbdef=None):
    """Candidates worth a curiosity detour.

    [(interest, assessed candidate, why)], most interesting first -- structures only, this site, clear of tall
    objects, not damaged. Interest comes from the plan's curiosity 'statuses' (weight 1.0) and/or the goal
    hook curious(candidate_state, goal_state, verdicts, period, assessed) -> {'interest', 'why'} | None; hook
    errors are logged ('curiosity_error').

    Args:
        name (str): goal name.
        A (dict | None, optional): result of assess. Defaults to None (computed).
        st (dict | None, optional): goal state. Defaults to None (loaded).
        pbdef (dict | None, optional): playbook ('curiosity': {'statuses', 'hazard_clear_A' (A, default
            30), 'nonperfect': {'min_score' (default 0.8), 'interest' (default 0.5)} = also touching pairs and
            loose side-by-side stretches not zoomed yet, for a zoom only ('look_only' set on them)}).
            Defaults to None (loaded).

    Returns:
        list[tuple]: (interest (float > 0), assessed candidate (dict), why (str)), sorted by interest, then
        distance."""
    st = st or load_state(name)
    A = A or assess(name)
    pbdef = pbdef if pbdef is not None else (load_playbook(name)[0] or {})
    rule = pbdef.get("curiosity") or {}
    statuses = set(rule.get("statuses") or [])
    clear = float(rule.get("hazard_clear_A", 30.0))
    try:
        fn = _goal_hook(name, "curious")
    except Exception:
        fn = None
    loose_rule = rule.get("nonperfect") or {}
    L = ledger(name)
    out = []
    for a in A["candidates"]:
        cs = st["candidates"].get(a["id"]) or {}
        if not a.get("this_site", True) or cs.get("damaged"):
            continue
        # a fine zoom on it found no pair, or the 'pair' is one ribbon (P140, 2026-12-18): no curiosity
        if a["status"] == "single ribbon (pair implausible)" or \
                (st.get("playbook") or {}).get("zoomed", {}).get(a["id"]) in ("failed", "absent") or _empty_zoom(a, st):
            continue
        # not odd blobs: the observer recognised a structure (pair of ribbons with a measured spacing)
        # (or, with the plan's 'nonperfect' rule, a loose side-by-side stretch)
        loose = max((o.get("score") or 0 for o in cs.get("obs") or [] if o.get("kind") == "loose"), default=0)
        if not any(o.get("kind") in ("merged", "separate") and o.get("spacing_A") for o in cs.get("obs") or []) \
                and not (loose_rule and loose):
            continue
        if any(math.hypot(h["xy"][0] - a["xy"][0], h["xy"][1] - a["xy"][1]) < clear for h in st.get("hazards") or []):
            continue
        w, why = 0.0, None
        if a["status"] in statuses:
            w, why = 1.0, f"status '{a['status']}'"
        if fn:
            try:
                r = fn(cs, st, [v for v in L if v.get("kind") == "verdict" and v.get("candidate") == a["id"]],
                       ribbon_period(st), a)
            except Exception as e:
                r = None
                ledger_add(name, {"kind": "curiosity_error", "candidate": a["id"], "error": str(e)[:160]})
            if r is not None:
                w, why = float(r.get("interest", 1.0)), r.get("why") or why
        if loose_rule and not why and (a.get("best_pixel_A") or 9) > 0.75:
            # not perfect, but worth a look (operator 2026-12-30). Zoom only: what the zoom confirms goes on in the plan
            base = float(loose_rule.get("interest", 0.5))
            if a["status"] in TOUCHING:
                w, why = base + 0.2, f"not perfect, but worth a look: {a['status']}"
            elif loose >= float(loose_rule.get("min_score", 0.8)):
                w, why = base + 0.1 * min(loose, 1.5), f"not perfect, but worth a look: side-by-side stretch (match {loose:.2f})"
            if why:                            # similar matches: the nearer one first (0.1 per 1000 A)
                w = max(0.05, w - 0.1 * (a.get("dist_A") or 0) / 1000.0)
            a["look_only"] = bool(why)
        if why and w > 0:
            out.append((w, a, why))
    out.sort(key=lambda t: (-t[0], t[1].get("dist_A") or 0))
    return out


def _covered_since(st, xy, t0, max_px):
    """Is there a fine frame on a position newer than a time?

    A frame with pixel <= max_px, newer than t0, whose centre lies within a quarter of its range of xy.

    Args:
        st (dict): goal state ('frames').
        xy (Sequence[float]): position [x, y] (world A).
        t0 (float): earliest frame time (epoch s, exclusive).
        max_px (float): largest pixel size (A/px).

    Returns:
        bool: True if such a frame exists."""
    return any((f.get("pixel_A") or 9) <= max_px and (f.get("t") or 0) > t0 and
               math.hypot(f["offset_A"][0] - xy[0], f["offset_A"][1] - xy[1]) < 0.25 * float(f["range_A"][0] or 0)
               for f in (st.get("frames") or {}).values())


def _curiosity_detour(name, pbdef, A, st, pb):
    """Advance an open curiosity detour or start a new one.

    An open detour (stage 'zoom' or 'afm') advances when its frame exists (zoom -> afm in mode 'look+afm',
    else done; no AFM if the zoom did not confirm the pair) or ends after max_min minutes. A new detour is
    started within the daily budget from curious_candidates. Stage changes are logged ('curiosity_detour',
    'curiosity_done') and stored in st['curiosity']['visits'] (st is modified, not saved here).

    Args:
        name (str): goal name.
        pbdef (dict): playbook (steps used for the detour's zoom/hrafm params).
        A (dict): result of assess.
        st (dict): goal state (modified in place).
        pb (dict): playbook progress ('step', the step to resume).

    Returns:
        dict | None: a playbook result for the detour (see _curiosity_res), or None (curiosity off, budget
        used up or nothing interesting)."""
    cur = st.get("curiosity") or {}
    cfg = {k: cur.get(k, v) for k, v in CURIOSITY_DEFAULTS.items()}
    if cfg["mode"] not in CURIOSITY_MODES[1:]:
        return None
    visits = cur.setdefault("visits", {})
    now = time.time()
    L = None
    # 1. an open detour: advance its stage (zoom -> afm -> done), or give up after its time budget
    for cid, v in visits.items():
        if v.get("stage") not in ("zoom", "afm"):
            continue
        if now - v["t"] > cfg["max_min"] * 60:
            v["stage"] = "timeout"
            ledger_add(name, {"kind": "curiosity_done", "candidate": cid, "result": "time budget used up"})
            continue
        if v["stage"] == "zoom" and _covered_since(st, v["xy"], v["stage_t"], 0.75):
            a0 = next((c for c in A["candidates"] if c["id"] == cid), None)
            if a0 is None or a0["status"] == "single ribbon (pair implausible)" or _empty_zoom(a0, st):
                # the zoom did not confirm the pair (P140, 2026-12-18: 992/993 show one ribbon) -> no AFM
                v["stage"] = "done"
                st.setdefault("playbook", {}).setdefault("zoomed", {})[cid] = "absent"
                ledger_add(name, {"kind": "curiosity_done", "candidate": cid,
                                  "result": "not confirmed at zoom -- no AFM"})
                continue
            if cfg["mode"] == "look+afm" and not v.get("look_only"):
                v.update(stage="afm", stage_t=now)
                ledger_add(name, {"kind": "curiosity_detour", "candidate": cid, "stage": "afm", "why": v["why"]})
            else:
                v["stage"] = "done"
                ledger_add(name, {"kind": "curiosity_done", "candidate": cid, "result": "zoomed"})
                continue
        if v["stage"] == "afm":
            L = L if L is not None else ledger(name)
            if _covered_since(st, v["xy"], v["stage_t"], 0.3) or any(
                    r.get("kind") == "verdict" and r.get("candidate") == cid and r["logged"] >=
                    time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(v["stage_t"])) for r in L):
                v["stage"] = "done"
                ledger_add(name, {"kind": "curiosity_done", "candidate": cid, "result": "AFM done"})
                continue
        a = next((c for c in A["candidates"] if c["id"] == cid), None)
        if a is None:
            v["stage"] = "lost"
            continue
        return _curiosity_res(pbdef, a, v, st, A, pb)
    # 2. a new detour, within the daily budget
    if sum(1 for v in visits.values() if now - v.get("t", 0) < 86400) >= cfg["max_per_day"]:
        return None
    for w, a, why in curious_candidates(name, A, st, pbdef):
        if a["id"] in visits:
            continue
        zoomed = (a.get("best_pixel_A") or 9) <= 0.75
        if zoomed and (cfg["mode"] == "look" or a.get("look_only")):
            continue                       # already seen closely: nothing new to look at without AFM
        if zoomed and _covered_since(st, a["xy"], 0, 0.3):
            continue                       # an AFM-fine frame on it exists already (verdict perhaps not recorded)
        v = {"t": now, "stage_t": now, "xy": a["xy"], "why": why, "interest": w,
             "stage": "afm" if zoomed else "zoom"}
        if a.get("look_only"):
            v["look_only"] = True
        visits[a["id"]] = v
        ledger_add(name, {"kind": "curiosity_detour", "candidate": a["id"], "stage": v["stage"], "why": why,
                          "interest": w, "resumes": pb.get("step")})
        return _curiosity_res(pbdef, a, v, st, A, pb)
    return None


def _curiosity_res(pbdef, a, v, st, A, pb):
    """Playbook result for a curiosity detour step.

    Args:
        pbdef (dict): playbook ('steps'; the first zoom / hrafm step provides the params).
        a (dict): assessed candidate ('id', 'xy' world A, ...).
        v (dict): detour record ('stage' ('zoom' | 'afm'), 'why').
        st (dict): goal state.
        A (dict): result of assess.
        pb (dict): playbook progress ('step').

    Returns:
        dict: 'step' (dict, id 'CUR_zoom' or 'CUR_hrafm'), 'candidate' (dict), 'tests' ([]), 'status'
        ('pending'), 'action' (dict, see _action, value 'curiosity'), 'trail' (list[str]), 'resumes' (str),
        'curiosity' (str, why)."""
    do = "zoom" if v["stage"] == "zoom" else "hrafm"
    base = next((s for s in pbdef["steps"] if s.get("do") == do), None) or \
        {"params": {"pixel_A": 0.7, "margin_frac": 0.25, "min_range_A": 120} if do == "zoom" else {"range_A": 60}}
    step = {"id": f"CUR_{do}", "do": do, "params": dict(base.get("params") or {}),
            "title": f"Curiosity detour: {'zoom on' if do == 'zoom' else 'AFM on'} {a['id']} -- {v['why']}"}
    act = _action(step, a, st, A)
    act.update(value="curiosity", why=step["title"])
    return {"step": step, "candidate": a, "tests": [], "status": "pending", "action": act,
            "trail": [f"curiosity detour {a['id']} ({v['stage']})"], "resumes": pb.get("step"), "curiosity": v["why"]}


def playbook_md(res):
    """Markdown summary of a playbook result (step, tests, next action).

    Args:
        res (dict | None): result of playbook_state.

    Returns:
        str: Markdown text; '_No playbook for this goal yet._' for None."""
    if not res:
        return "_No playbook for this goal yet._"
    s, c = res["step"], res["candidate"]
    L = [f"**Step {s['id']}: {s['title']}** -- {res['status']}" + (f" (candidate {c['id']} at ({c['xy'][0]:.0f}, "
                                                                     f"{c['xy'][1]:.0f}) A)" if c else "")]
    for t in res["tests"]:
        mark = "pending" if t["ok"] is None else ("ok" if t["ok"] else "FAIL")
        L.append(f"- {t['test']}: {t['value']} (need {t['need']}) -> {mark}")
    a = res["action"]
    L.append(f"\nNext action: **{a['action']}** {a.get('params') or ''}" + (f" target {a['target_xy_A']}" if a.get("target_xy_A") else ""))
    if a.get("nav"):
        L.append(f"\n_navigation: {a['nav']}_")
    if a.get("question"):
        L.append(f"\n**Question for you:** {a['question']}")
    if res.get("resumes"):
        L.append(f"\n_(then back to step {res['resumes']})_")
    if res.get("trail"):
        L.append(f"\n_progress: {'; '.join(res['trail'])}_")
    if s.get("note"):
        L.append(f"\n> {s['note']}")
    return "\n".join(L)


# ================================================================================================ discussion
def list_discussions(name):
    """File names of the goal's discussions.

    Args:
        name (str): goal name.

    Returns:
        list[str]: discussion file names ('NNN-<title>.md') in discussions/, sorted."""
    return sorted(os.path.basename(p) for p in glob.glob(goal_path(name, "discussions", "*.md")))


def new_discussion(name, title=""):
    """Start a new discussion file and make it the current one.

    Args:
        name (str): goal name.
        title (str, optional): discussion title. Defaults to "" ('discussion').

    Returns:
        str: the new file name ('NNN-<safe title>.md')."""
    n = len(list_discussions(name)) + 1
    fn = f"{n:03d}-{safe_name(title) or 'discussion'}.md"
    p = goal_path(name, "discussions", fn)
    open(p, "w").write(f"# Discussion {n}: {title or 'discussion'} ({dt.datetime.now().strftime('%Y-%m-%d')})\n")
    st = load_state(name)
    st["discussion"] = fn
    save_state(name, st)
    return fn


def current_discussion(name, disc=None):
    """File name of the discussion to use.

    Args:
        name (str): goal name.
        disc (str | None, optional): wanted discussion file name; used if it exists. Defaults to None.

    Returns:
        str: disc, else the state's current discussion, else the newest one; a new 'first plan' discussion
        is created if there is none."""
    ds = list_discussions(name)
    if disc and disc in ds:
        return disc
    cur = load_state(name).get("discussion")
    return cur if cur in ds else (ds[-1] if ds else new_discussion(name, "first plan"))


def discussion_add(name, who, text, disc=None):
    """Append one contribution to a discussion.

    Args:
        name (str): goal name.
        who (str): author label (e.g. 'operator', 'local agent (...)', 'large model (...)', 'system').
        text (str): Markdown text.
        disc (str | None, optional): discussion file name. Defaults to None (current discussion).

    Returns:
        None."""
    with open(goal_path(name, "discussions", current_discussion(name, disc)), "a") as f:
        f.write(f"\n### {who} -- {dt.datetime.now().strftime('%Y-%m-%d %H:%M')}\n\n{text.strip()}\n")


def discussion_text(name, max_chars=None, disc=None, all_discussions=False):
    """Text of the current (or a given) discussion, or of all discussions.

    Args:
        name (str): goal name.
        max_chars (int | None, optional): keep only the last max_chars characters. Defaults to None (all).
        disc (str | None, optional): discussion file name. Defaults to None (current discussion).
        all_discussions (bool, optional): all discussions joined, oldest first. Defaults to False.

    Returns:
        str: Markdown text ('' if the file does not exist)."""
    if all_discussions:
        t = "\n\n".join(open(goal_path(name, "discussions", d)).read() for d in list_discussions(name))
    else:
        p = goal_path(name, "discussions", current_discussion(name, disc))
        t = open(p).read() if os.path.exists(p) else ""
    return t[-max_chars:] if max_chars else t


def discussion_messages(name, disc=None):
    """The discussion as chat messages.

    The discussion as chat messages: operator = user, everyone else = assistant (name shown).

    Args:
        name (str): goal name.
        disc (str | None, optional): discussion file name. Defaults to None (current discussion).

    Returns:
        list[dict]: {'role': 'user' | 'assistant', 'content': str}; assistant contents start with
        '**<who>** (HH:MM)'."""
    import re
    t = discussion_text(name, disc=disc)
    out = []
    for m in re.finditer(r"^### (.+?) -- (\d{4}-\d\d-\d\d \d\d:\d\d)\n(.*?)(?=^### |\Z)", t, re.S | re.M):
        who, when, body = m.group(1), m.group(2), m.group(3).strip()
        role = "user" if who.startswith("operator") else "assistant"
        out.append({"role": role, "content": (f"**{who}** ({when[11:]})\n\n" if role == "assistant" else "") + body})
    return out


def _chat_images(name, n=3):
    """Newest operator reference images of the goal.

    Newest operator images (max n) for the multimodal local model.

    Args:
        name (str): goal name.
        n (int, optional): maximum number of images. Defaults to 3.

    Returns:
        list[str]: absolute image paths from refs/index.json, oldest first."""
    return [p for p in (goal_path(name, r["file"]) for r in refs(name) if r["kind"] == "image")][-n:]


def _with_images(msg, paths):
    """Attach images (base64) to a chat message and name them in its text.

    Args:
        msg (dict): chat message {'role', 'content'}; modified in place.
        paths (list[str]): image file paths (may be empty).

    Returns:
        dict: msg, with 'images' (list[str], base64) and a note appended to 'content' if paths is not empty."""
    if paths:
        msg["images"] = [base64.b64encode(open(p, "rb").read()).decode() for p in paths]
        msg["content"] += ("\n\nAttached images, in order: " + ", ".join(os.path.basename(p) for p in paths)
                           + " (reference images attached by the operator, oldest first).")
    return msg


# ================================================================================================ references
# Operator-provided material for a goal: images (model drawings, literature figures, earlier STM/AFM), structure
# files (.xyz/.mol/.sdf/.pdb/.cif), PDFs and text. Stored in agent/goals/<goal>/refs/ with an index; the local
# model sees summaries (and the newest images), the briefing lists everything for the large model.
IMG_EXT = (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".webp")
STRUCT_EXT = (".xyz", ".mol", ".sdf", ".mol2", ".pdb", ".cif", ".cdx", ".cdxml")
TEXT_EXT = (".txt", ".md", ".csv", ".json", ".dat")


def _formula(elems):
    """Hill-order sum formula of a list of element symbols.

    Args:
        elems (Iterable[str]): element symbols, one per atom.

    Returns:
        str: formula, C and H first, then the rest alphabetically (e.g. 'C24H12N2')."""
    from collections import Counter
    c = Counter(elems)
    order = ["C", "H"] + sorted(k for k in c if k not in ("C", "H"))
    return "".join(f"{e}{c[e] if c[e] > 1 else ''}" for e in order if e in c)


def _struct_summary(p):
    """Short summary of a structure file.

    Atoms, formula and extent of a structure file (no chemistry toolkit needed). Parses .xyz, .mol/.sdf,
    .pdb and .mol2; also counts simple carbon cycles (bond < 1.7 A, sizes 3..8) for up to 3000 C atoms.

    Args:
        p (str): file path.

    Returns:
        str: e.g. '42 atoms, C30H12, extent 18.1 x 9.4 x 0.0 A (planar); simple C cycles: 7x 6-membered',
        or a note ('could not parse (...)', 'no atoms found', '<ext> file (stored; no parser ...)')."""
    import numpy as np
    ext = os.path.splitext(p)[1].lower()
    el, xyz = [], []
    try:
        lines = open(p, errors="replace").read().splitlines()
        if ext == ".xyz":
            n = int(lines[0].split()[0])
            for l in lines[2:2 + n]:
                f = l.split()
                el.append(f[0]); xyz.append([float(f[1]), float(f[2]), float(f[3])])
        elif ext in (".mol", ".sdf"):
            n = int(lines[3][:3])
            for l in lines[4:4 + n]:
                f = l.split()
                xyz.append([float(f[0]), float(f[1]), float(f[2])]); el.append(f[3])
        elif ext == ".pdb":
            for l in lines:
                if l.startswith(("ATOM", "HETATM")):
                    xyz.append([float(l[30:38]), float(l[38:46]), float(l[46:54])])
                    el.append((l[76:78].strip() or l[12:16].strip()[0]).capitalize())
        elif ext == ".mol2":
            on = False
            for l in lines:
                if l.startswith("@<TRIPOS>"):
                    on = l.strip() == "@<TRIPOS>ATOM"
                    continue
                if on and l.strip():
                    f = l.split()
                    xyz.append([float(f[2]), float(f[3]), float(f[4])]); el.append(f[5].split(".")[0])
        else:
            return f"{ext} file (stored; no parser -- export .xyz or .mol for geometry)"
    except Exception as e:
        return f"could not parse ({e})"
    if not xyz:
        return "no atoms found"
    a = np.array(xyz)
    span = a.max(axis=0) - a.min(axis=0)
    flat = "planar" if span.min() < 0.5 else f"thickness {span.min():.1f} A"
    s = f"{len(el)} atoms, {_formula(el)}, extent {span[0]:.1f} x {span[1]:.1f} x {span[2]:.1f} A ({flat})"
    # ring statistics: simple cycles of bonded carbons (bond < 1.7 A), sizes 3..8
    C = a[[i for i, e in enumerate(el) if e == "C"]]
    if 3 <= len(C) <= 3000:
        d = np.linalg.norm(C[:, None] - C[None], axis=2)
        nb = [set(np.nonzero((d[i] > 0.9) & (d[i] < 1.7))[0]) for i in range(len(C))]
        rings = set()

        def walk(path):
            """Depth-first search for simple carbon cycles starting at path[0].

            Closed cycles (length >= 3) are added to the enclosing 'rings' set as frozensets of atom indices; only
            atoms with an index larger than the start atom are visited (each cycle once per start).

            Args:
                path (list[int]): carbon atom indices of the current path (start atom first).

            Returns:
                None."""
            if len(path) > 8:
                return
            for n in nb[path[-1]]:
                if n == path[0] and len(path) >= 3:
                    rings.add(frozenset(path))
                elif n > path[0] and n not in path:
                    walk(path + [n])
        for i in range(len(C)):
            walk([i])
        hist = {}
        for r in rings:
            hist[len(r)] = hist.get(len(r), 0) + 1
        if hist:
            s += "; simple C cycles: " + ", ".join(f"{n}x {k}-membered" for k, n in sorted(hist.items()))
    return s


def ref_summary(p):
    """Short summary of a reference file by type.

    Args:
        p (str): file path.

    Returns:
        str: 'image W x H px' for images, the structure summary for structure files, the first ~1200 chars
        of text for PDFs (pdftotext, first 3 pages) and text files, else '<ext> file (stored)'."""
    ext = os.path.splitext(p)[1].lower()
    if ext in IMG_EXT:
        try:
            from PIL import Image
            w, h = Image.open(p).size
            return f"image {w} x {h} px"
        except Exception:
            return "image"
    if ext in STRUCT_EXT:
        return _struct_summary(p)
    if ext == ".pdf":
        try:
            import subprocess
            t = subprocess.run(["pdftotext", "-l", "3", p, "-"], capture_output=True, text=True, timeout=30).stdout
            return "PDF, first pages: " + " ".join(t.split())[:1200]
        except Exception as e:
            return f"PDF (no text: {e})"
    if ext in TEXT_EXT:
        return "text: " + open(p, errors="replace").read()[:1200]
    return f"{ext} file (stored)"


def refs(name):
    """Index of the goal's reference material.

    Args:
        name (str): goal name.

    Returns:
        list[dict]: refs/index.json entries: 'file' (path relative to the goal folder), 'name', 'note',
        'summary', 'added' (ISO time), 'kind' ('image' | 'structure' | 'pdf' | 'text/other'); [] if none."""
    p = goal_path(name, "refs", "index.json")
    return json.load(open(p)) if os.path.exists(p) else []


def add_ref(name, src, note=""):
    """Copy a reference file into the goal's refs/ folder, index it and note it in the discussion.

    Args:
        name (str): goal name.
        src (str): source file path.
        note (str, optional): operator note. Defaults to "".

    Returns:
        dict: the new index entry (see refs)."""
    import shutil
    d = goal_path(name, "refs")
    os.makedirs(d, exist_ok=True)
    base = os.path.basename(src).replace(" ", "_")
    dst = os.path.join(d, dt.datetime.now().strftime("%Y%m%d-%H%M%S_") + base)
    shutil.copy2(src, dst)
    rec = {"file": os.path.relpath(dst, goal_path(name)), "name": base, "note": (note or "").strip(),
           "summary": ref_summary(dst), "added": dt.datetime.now().isoformat(timespec="seconds"),
           "kind": "image" if base.lower().endswith(IMG_EXT) else
                   "structure" if base.lower().endswith(STRUCT_EXT) else
                   "pdf" if base.lower().endswith(".pdf") else "text/other"}
    idx = refs(name) + [rec]
    json.dump(idx, open(goal_path(name, "refs", "index.json"), "w"), indent=1)
    discussion_add(name, "operator", f"(attached {rec['kind']}) `{rec['file']}`" + (f" -- {rec['note']}" if rec["note"] else "")
                   + f"\n\n> {rec['summary'][:400]}")
    return rec


# ================================================================================================ plan drafting
PLAN_FORMAT = """\
plan.md = a YAML front matter block between '---' lines, then free Markdown notes. The code runs the YAML part:

---
version: <int>
author: <who wrote it>
observer: <optional measurement module: ribbon_pairs | none>
scorer: <optional evidence scorer: pair_contact | <name> for agent/goals/<goal>/scorer_<name>.py | none>
verdicts: [<words the operator records after looking at data, e.g. feature_seen, not_seen, unclear, baseline_ok>]
verdicts_positive: [<verdicts that support the goal hypothesis>]
verdicts_negative: [<verdicts that reject a candidate>]
interrupts:            # checked before every step, in order; the interrupted step resumes afterwards
  - id: I1_...
    title: ...
    when: {co_tip: true}                              # or {tip_degraded: {dF_worse_than_Hz: -4.5, dF_drop_Hz: 1.0}}
                                                      # or {tip_changed: {jump_Hz: 1.0}}
    do: hrafm | tip_tune | tip_check | ask_operator | zoom | survey | get_co_tip
    pick: best_relevant_for_afm                       # optional target choice
    note: "..."
steps:                 # run in order; a step passes when ALL its tests pass
  - id: S1_...
    title: ...
    do: survey | zoom | ask_operator | get_co_tip | hrafm | tip_tune
    pick: <optional: best_unzoomed_touching | best_supported | single_reference>
    params: {range_A: 800, pixel_A: 1.5, margin_frac: 0.25, min_range_A: 120}
    question: "<for ask_operator; {candidate} is replaced>"
    pass: {<test>: <value>, ...}
    fail_next: <step id>        # optional
    max_tries: <int>            # optional
    note: "..."
---

Tests the code measures: map_frames_min (number of scan frames), map_area_min_A2, explored_fraction_min (0..1 of
the reachable area at survey quality), frontier_cells_min, single_reference_px_max_A, touching_open_min,
touching_candidates_min / edge_to_edge_pairs_min (needs observer ribbon_pairs), best_pixel_max_A,
spacing_spread_max_A, seam_depth_max_A, seam_period_ratio [lo, hi], verdict_any [verdicts], co_tip true,
verdict_count_min {verdict: n}, baseline_afm_done.
ANY OTHER test name, or operator_check: "<what to confirm>", becomes an operator checkpoint: the operator marks the
step done in the GUI. Use that for everything the code cannot measure -- do not invent measurements.
Actions: survey (the navigation picks the next frame: frontier of the explored area, near earlier finds, short
travel, away from hazards and dips; after a zoom it returns to survey scale; asks for a coarse move when the
reachable area is used up), zoom (frame on the target with margin; a context frame first if the target was always
cut by a frame edge), ask_operator (question), get_co_tip,
hrafm (AFM prep plan on the target), tip_tune (tip_tune_metal scenario), tip_check (250 A frame on clean terrace >= 300 A
from all candidates, no dip: re-measure the tip after it changed).
Keep steps small and checkable. Safety rules of the agent (instructions.md) always apply.
"""


KNOWLEDGE_DIR = os.path.join(HERE, "agent", "knowledge")


def _key_points(body):
    """The '## Key points' section of a knowledge file (whole body if there is none).

    Args:
        body (str): Markdown text of a knowledge file (without front matter).

    Returns:
        str: the section text (up to the next '## ' heading), stripped."""
    if "## Key points" not in body:
        return body.strip()
    part = body.split("## Key points", 1)[1]
    return part.split("\n## ", 1)[0].strip()


def co_pick_params(name):
    """CO pick settings for a goal.

    CO pick settings for this goal: the ```co_pick block of procedures/co_tip.md -- the general one,
    overridden by the one in the goal's '## Substrate:' section. Returns (params, source text).

    Args:
        name (str | None): goal name (its 'substrate' selects the section); None/'' = general settings only.

    Returns:
        tuple: (params (dict, spm_scan_policy.CO_PICK_DEFAULTS updated by the parsed blocks), source (str,
        e.g. 'code defaults + co_tip.md (general) + co_tip.md (Au(111))'))."""
    import spm_scan_policy as SP
    p = os.path.join(KNOWLEDGE_DIR, "procedures", "co_tip.md")
    body = open(p, encoding="utf-8").read() if os.path.exists(p) else ""
    meta = load_goal(name)[0] if name else {}
    sub = meta.get("substrate")
    sec = _substrate_section(body, sub) if sub else ""
    general = body.split("\n## Substrate:")[0]
    P, src = dict(SP.CO_PICK_DEFAULTS), ["code defaults"]
    g = SP.parse_co_pick(general)
    if g:
        P.update(g)
        src.append("co_tip.md (general)")
    t = SP.parse_co_pick(sec)
    if t:
        P.update(t)
        src.append(f"co_tip.md ({sub})")
    return P, " + ".join(src)


def co_pick_rules(name):
    """CO pick escalation rules for a goal.

    Escalation rules: the ```co_pick_if_no_pickup block of the goal's substrate section, else the general one.

    Args:
        name (str | None): goal name (its 'substrate' selects the section).

    Returns:
        tuple: (rules (list, spm_scan_policy.parse_co_rules), bad (list, unparsable rule lines), source (str))."""
    import spm_scan_policy as SP
    p = os.path.join(KNOWLEDGE_DIR, "procedures", "co_tip.md")
    body = open(p, encoding="utf-8").read() if os.path.exists(p) else ""
    sub = (load_goal(name)[0] if name else {}).get("substrate")
    sec = _substrate_section(body, sub) if sub else ""
    rules, bad = SP.parse_co_rules(sec)
    src = f"co_tip.md ({sub})"
    if not rules and not bad:
        rules, bad = SP.parse_co_rules(body.split("\n## Substrate:")[0])
        src = "co_tip.md (general)"
    return rules, bad, src


def co_pick_count(name, reset=False):
    """CO pick scan counter of the goal.

    CO pick scans since the last 'CO tip on' / reset.

    Args:
        name (str): goal name.
        reset (bool, optional): clear the CO-hunt record (n 0, t0 now) and save. Defaults to False.

    Returns:
        dict: st['co_pick']: 'n' (int, scans), 't0' (epoch s), optional 't_last', 'fired', 'gap', 'area',
        'visited'. Without reset a new record is not saved."""
    st = load_state(name)
    cp = st.setdefault("co_pick", {"n": 0, "t0": time.time()})
    if reset:
        cp.clear()
        cp.update(n=0, t0=time.time())
        save_state(name, st)
    return cp


def co_pick_mark(name, key, gap=None):
    """Record that a CO-pick escalation rule fired.

    A rule fired (key 'i@n'); gap = persistent override {'bias_mV':..} / {'current_pA':..}.

    Args:
        name (str): goal name.
        key (str): rule key 'i@n' (rule index @ scan count), appended to st['co_pick']['fired'].
        gap (dict | None, optional): gap override, e.g. {'bias_mV': mV} or {'current_pA': pA}, merged into
            st['co_pick']['gap']. Defaults to None.

    Returns:
        None."""
    st = load_state(name)
    cp = st.setdefault("co_pick", {"n": 0, "t0": time.time()})
    cp.setdefault("fired", []).append(key)
    if gap:
        cp.setdefault("gap", {}).update(gap)
    save_state(name, st)


def co_pick_scan_started(name):
    """Count one started CO pick scan.

    Args:
        name (str): goal name.

    Returns:
        int: CO pick scans in this hunt, including this one."""
    st = load_state(name)
    cp = st.setdefault("co_pick", {"n": 0, "t0": time.time()})
    cp["n"] = int(cp.get("n") or 0) + 1
    cp["t_last"] = time.time()
    save_state(name, st)
    return cp["n"]


CO_AREA_TILES = ((1, 0), (0, -1), (-1, 0), (0, 1), (1, -1), (-1, -1), (-1, 1), (1, 1))


def co_pick_area(name, folder, range_A, repeats):
    """Where the next CO pickup scan goes.

    Where the next CO pickup scan goes (operator's workflow, 2026-12-19): scan the SAME area several times
    (`repeats`) -- a CO pickup is a chance event per pass -- then move to an adjacent NEW tile of the same
    size to cover new ground (more less-coordinated CO). Tiles keep >= DIP_RULES min_from_candidates_A from
    the candidates and never overlap a tile already used in this CO hunt. The first area is clean ground from
    the newest scan.
    Returns {xy, pass, of, new_area, why, lookahead[]} or {error}.

    Args:
        name (str): goal name.
        folder (str): session data folder (for choose_dip_site when no adjacent tile fits).
        range_A (float): scan frame size (A); a different size than the current area's starts a new area.
        repeats (int): passes per area (>= 1).

    Returns:
        dict: 'xy' ([x, y] world A, frame centre), 'pass' (int), 'of' (int, repeats), 'new_area' (bool),
        'area_no' (int), 'why' (str), 'lookahead' (list[str]); or {'error': str}. A new area is saved in
        st['co_pick'] ('area', 'visited')."""
    st = load_state(name)
    cp = st.setdefault("co_pick", {"n": 0, "t0": time.time()})
    A = cp.get("area")
    repeats = max(1, int(repeats))
    if A and int(A.get("n") or 0) < repeats and abs(float(A.get("range_A") or 0) - range_A) < 1:
        k = int(A.get("n") or 0) + 1
        return {"xy": A["xy"], "pass": k, "of": repeats, "new_area": False, "area_no": len(cp.get("visited") or []),
                "why": f"same area again (pass {k}/{repeats}): a pickup is a chance per pass",
                "lookahead": _co_lookahead(cp, repeats, k)}
    visited = cp.get("visited") or []
    xy, why = None, ""
    if A:
        try:
            cands = [c["xy"] for c in assess(name)["candidates"] if c.get("this_site", True)]
        except Exception:
            cands = []
        cx, cy = A["xy"]
        dmin_c = DIP_RULES["min_from_candidates_A"]
        for dx, dy in CO_AREA_TILES:
            p = [cx + dx * range_A, cy + dy * range_A]
            if any(math.hypot(p[0] - v[0], p[1] - v[1]) < 0.8 * range_A for v in visited):
                continue
            if any(math.hypot(p[0] - c[0], p[1] - c[1]) < dmin_c for c in cands):
                continue
            xy, why = [round(p[0], 1), round(p[1], 1)], (f"new ground: the adjacent {range_A:.0f} A tile "
                                                         f"({dx:+d},{dy:+d}) of the last area")
            break
    if xy is None:
        site = choose_dip_site(name, folder, depth_A=1.0)          # clean ground, >= 300 A from the candidates
        if site.get("error"):
            return {"error": site["error"]}
        xy, why = site["site_xy_A"], f"clean ground in {site['scan']} " \
                                     f"({site['spacing']['dist_candidate_A']:.0f} A from the nearest candidate)"
    cp["area"] = {"xy": xy, "n": 0, "range_A": range_A, "t0": time.time()}
    cp["visited"] = visited + [xy]
    save_state(name, st)
    return {"xy": xy, "pass": 1, "of": repeats, "new_area": True, "area_no": len(cp["visited"]), "why": why,
            "lookahead": _co_lookahead(cp, repeats, 1)}


def _co_lookahead(cp, repeats, k):
    """The next few CO-hunt moves as plain text.

    The next few CO-hunt moves as plain text (shown with the plan; the rules may still change them).

    Args:
        cp (dict): CO-hunt record st['co_pick'] (not used).
        repeats (int): passes per area.
        k (int): current pass number.

    Returns:
        list[str]: up to 4 lines."""
    out = [f"pass {j}/{repeats} on this area" for j in range(k + 1, repeats + 1)]
    out.append("then: a new adjacent tile (or a tip touch-up first if a rule is due)")
    return out[:4]


def co_pick_area_pass(name):
    """Count one pass on the current CO pickup area.

    A CO pickup scan on the current area started.

    Args:
        name (str): goal name.

    Returns:
        None."""
    st = load_state(name)
    A = (st.get("co_pick") or {}).get("area")
    if A is not None:
        A["n"] = int(A.get("n") or 0) + 1
        save_state(name, st)


def co_pick_new_area(name):
    """Force a new CO pickup area for the next scan.

    Force a new area for the next pickup scan (after a tip action the frame moved anyway, or by steering):
    the current area's pass count is set beyond any repeats.

    Args:
        name (str): goal name.

    Returns:
        None."""
    st = load_state(name)
    A = (st.get("co_pick") or {}).get("area")
    if A is not None:
        A["n"] = 10 ** 6
        save_state(name, st)


AFM_TEST_RULES = {"max_height_spread": 0.15, "min_from_candidates_A": 150.0, "min_from_dips_A": 60.0,
                  "min_from_step_A": 40.0, "min_gap_A": 30.0, "length_A": (15.0, 150.0), "hazard_margin_A": 50.0}


def choose_afm_test_molecule(name, folder):
    """Pick a molecule for a constant-height AFM CO check.

    CO check by AFM (operator, 2026-12-11): a short constant-height test over a good-looking molecule on
    clean, flat, homogeneous ground decides whether the tip is CO when the STM halo is only marginal. Pick
    from the newest scans of this coarse site: chain / molecule cluster, fully imaged, evenly high (no bright
    specks = not spotty), isolated, on terrace (not at a step), away from hazards, dip sites and >= 150 A
    from the goal's candidates (a test must not risk an object of interest). Best gnr_candidates score first.
    Returns the feature + 'scan', or {'error': ...}. Limits: AFM_TEST_RULES; up to the 4 newest scans are
    searched ('feature_map' via the recognition registry). Reads files only.

    Args:
        name (str): goal name.
        folder (str): session data folder.

    Returns:
        dict: the spm_agent.gnr_candidates feature ('xy' world A, 'length_A', 'height_spread', 'gap_A',
        'near_step_A', ...) plus 'scan' (str); or {'error': str}."""
    import spm_agent as AG
    import spm_navigation as N
    R = AFM_TEST_RULES
    sc, gvps = O.session_index(folder, since_t=time.time() - 48 * 3600)
    t0 = N.site_start(load_state(name))
    sc = [x for x in sc if x["mtime"] >= t0]
    if not sc:
        return {"error": "no scan at this coarse site yet"}
    dips = [d["xy"] for d in O.dip_sites(gvps)]
    cands = [c["xy"] for c in assess(name)["candidates"] if c.get("this_site", True)]
    why = {}
    for s in list(reversed(sc))[:4]:                    # newest first
        try:
            fm = REC.run("feature_map", s["key"], s["chans"], dip_xy=dips)
        except Exception as e:                          # e.g. a file still being written
            why["unreadable " + s["name"][-12:]] = str(e)[:60]
            continue
        ok = []
        for f in AG.gnr_candidates(fm, n=99, goal=""):
            xy = f["xy"]
            tests = (("spotty", float(f.get("height_spread") or 1.0) <= R["max_height_spread"]),
                     ("size", R["length_A"][0] <= f["length_A"] <= R["length_A"][1]),
                     ("crowded", f.get("gap_A", 0) >= R["min_gap_A"]),
                     ("step", f.get("near_step_A") is None or f["near_step_A"] >= R["min_from_step_A"]),
                     ("hazard", not AG._box_hits_hazard(xy, max(f["length_A"], 30.0), fm.get("hazards") or [],
                                                        margin_A=R["hazard_margin_A"])),
                     ("candidate", min([math.hypot(xy[0] - c[0], xy[1] - c[1]) for c in cands] or [1e9])
                      >= R["min_from_candidates_A"]),
                     ("dip", min([math.hypot(xy[0] - d[0], xy[1] - d[1]) for d in dips] or [1e9])
                      >= R["min_from_dips_A"]))
            bad = [k for k, good in tests if not good]
            for k in bad:
                why[k] = why.get(k, 0) + 1
            if not bad:
                ok.append(f)
        if ok:
            return dict(ok[0], scan=s["name"] if "name" in s else os.path.basename(s["key"]))
    return {"error": "no homogeneous, isolated test molecule on flat ground in the newest scans"
                     + (f" (rejected: {why})" if why else " (no molecules found)")}


def _substrate_key(s):
    """Normalised substrate name for matching ('Au(111)' -> 'au111').

    Args:
        s (str | None): substrate name.

    Returns:
        str: lower-case alphanumeric characters only."""
    return "".join(ch for ch in str(s or "").lower() if ch.isalnum())          # 'Au(111)' -> 'au111'


def _substrate_section(body, substrate):
    """The '## Substrate: <name>' section matching the goal's substrate (empty if none).

    Args:
        body (str): Markdown text of a knowledge/procedure file.
        substrate (str | None): the goal's substrate (e.g. 'Au(111)').

    Returns:
        str: the section from its '## ' heading on (up to the next '## '), or ''."""
    want = _substrate_key(substrate)
    for part in body.split("\n## ")[1:]:
        head = part.split("\n", 1)[0]
        if head.lower().startswith("substrate:") and want and _substrate_key(head.split(":", 1)[1]) == want:
            return "## " + part.strip()
    return ""


def knowledge_text(mode="compact", samples=None, rules=True, substrate=None):
    """Shared background knowledge as one text.

    Shared know-how for every model: instructions.md + memory.md (always, in full) + agent/knowledge/*.md.
    mode 'compact' (small local context): only the Key points of files marked compact: true, titles of the
    rest. mode 'full' (large model, briefing): every file in full. samples: knowledge/samples/<name> listed by
    the goal. In compact mode the substrate section of a compact file and the own notes are added too. For one question
    use spm_library.select() or consult(): they give the sections that belong to it.

    Args:
        mode (str, optional): 'compact' or 'full'. Defaults to "compact".
        samples (Iterable[str] | None, optional): sample file names (with or without 'samples/' / '.md').
            Defaults to None.
        rules (bool, optional): include instructions.md and memory.md. Defaults to True.
        substrate (str | None, optional): goal substrate (e.g. 'Au(111)'). Defaults to None.

    Returns:
        str: Markdown text."""
    agent = os.path.join(HERE, "agent")
    L = []
    for f, title in (("instructions.md", "Operator rules (instructions.md, binding)"),
                     ("memory.md", "Learned facts (memory.md, operator-approved)")):
        if not rules:
            break
        p = os.path.join(agent, f)
        if os.path.exists(p):
            L += [f"### {title}", open(p).read().split("\n", 1)[-1].strip(), ""]
    files = sorted(glob.glob(os.path.join(KNOWLEDGE_DIR, "*.md"))) + \
        sorted(glob.glob(os.path.join(KNOWLEDGE_DIR, "procedures", "*.md")))
    files = [p for p in files if os.path.basename(p) not in ("README.md", "proposed.md")]
    for sname in samples or []:
        p = os.path.join(KNOWLEDGE_DIR, "samples", sname.replace("samples/", "").removesuffix(".md") + ".md")
        if os.path.exists(p):
            files.append(p)
    skipped = []
    for p in files:
        ytxt, body = split_front_matter(open(p).read())
        meta = (yaml.safe_load(ytxt) or {}) if ytxt else {}
        title = meta.get("title") or os.path.basename(p)
        rel = os.path.relpath(p, KNOWLEDGE_DIR)
        if mode == "full":
            L += [f"### {title} (knowledge/{rel})", body.strip(), ""]
        elif meta.get("compact"):
            sec = _substrate_section(body, substrate) if "## Substrate:" in body else ""
            L += [f"### {title} (knowledge/{rel}, key points)", _key_points(body)] + ([sec] if sec else []) + [""]
        else:
            skipped.append(f"{title} (knowledge/{rel})")
    if skipped:
        L.append("Not included here (ask the operator or the large model if relevant): " + "; ".join(skipped))
    N = [LIB.note_line(n) for n in LIB.read_notes() if n["status"] != "wrong"] if mode == "compact" else []
    if N:
        L += ["### Own notes of the agent (advice only, never above a rule or limit)", *N[-20:]]
    return "\n".join(L).strip()


def knowledge_propose(text, source, facts=None):
    """Put the 'KNOWLEDGE: ...' lines of a model answer into the agent's own notes.

    They count as 'new' until the operator confirms or rejects them (spm_library.set_note).

    Args:
        text (str | None): model answer.
        source (str): who proposed it (written with each note).
        facts (str | None, optional): prompt of the answer; notes with other numbers are refused. Defaults to None.

    Returns:
        list[int]: numbers of the notes written or counted again."""
    lines = [ln.split("KNOWLEDGE:", 1)[1].strip() for ln in (text or "").splitlines() if "KNOWLEDGE:" in ln]
    got = [LIB.add_note(x, LIB.guess_topics(x)[0], source, facts) for x in lines]
    return [n for n, how in got if n and how != "known"]


def goal_context(name, max_disc=12000, all_discussions=True, knowledge="compact", kn=None):
    """Everything a model needs about a goal, as text.

    Everything a model needs about a goal, as text. knowledge='compact' = the local model (small context):
    goal, plan, candidates and notebook are cut shorter so the discussion keeps room.

    Args:
        name (str): goal name.
        max_disc (int, optional): last characters of the discussion(s) included. Defaults to 12000.
        all_discussions (bool, optional): all discussions instead of the current one. Defaults to True.
        knowledge (str | None, optional): 'compact', 'full', or falsy for no background knowledge.
            Defaults to "compact".
        kn (str | None, optional): ready knowledge text used instead. Defaults to None.

    Returns:
        str: Markdown text (knowledge, goal, plan, current step, executor, measurements, candidates,
        references, notebook, discussions)."""
    small = knowledge == "compact"
    _, body = load_goal(name)
    goal_txt = open(goal_path(name, "goal.md")).read()
    plan = open(goal_path(name, "plan.md")).read() if os.path.exists(goal_path(name, "plan.md")) else "(no plan yet)"
    A = assess(name)
    res = playbook_state(name, A, advance=False) if os.path.exists(goal_path(name, "plan.md")) else None
    st = load_state(name)
    cands = [{k: c.get(k) for k in ("id", "xy", "status", "score", "dist_A", "n_scans", "best_pixel_A")} |
             {"evidence": [f"{e['w']:+.1f} {e['what']}" for e in c["evidence"]][:4], "flags": c["flags"][:2]}
             for c in A["candidates"][:(4 if small else 6)]]
    nb = goal_path(name, "notebook.md")
    meta, _ = load_goal(name)
    if kn is None:
        kn = knowledge_text(knowledge, samples=meta.get("knowledge"), substrate=meta.get("substrate")) if knowledge else ""
    return "\n".join([
        "## Background knowledge (shared by all agents; rules in instructions.md are binding)", kn or "none", "",
        "## Goal (goal.md, written by the operator)", goal_txt.strip()[:(4000 if small else 6000)],
        "", "## Current plan (plan.md)", plan[:(4000 if small else 6000)],
        "", "## Current plan step", playbook_md(res) if res else "none",
        "", "## Executor (what the GUI has planned / done; the ONLY source for 'what is happening')",
        json.dumps(st.get("executor"), indent=1) if st.get("executor") else "no executor plan yet",
        "tip state (operator / agent): " + json.dumps(st.get("tip_operator")),
        "", "## Measurements", f"scans processed: {len(st.get('processed') or {})}, map frames: "
                               f"{len(st.get('frames') or {})}, tip (newest scan): {json.dumps(st.get('tip'))}",
        "candidates (best first):", json.dumps(cands, indent=1)[:(1800 if small else 3500)],
        "", "## Reference material (operator attachments)",
        "\n".join(f"- {r['file']} [{r['kind']}]: {r.get('note') or ''} -- {r['summary'][:500]}" for r in refs(name)) or "none",
        "", "## Notebook (latest)", open(nb).read()[-(800 if small else 2500):] if os.path.exists(nb) else "none",
        "", "## Discussions so far", discussion_text(name, max_disc, all_discussions=all_discussions),
    ])


LOCAL_CHARS_PER_TOKEN = 3.0      # conservative for gemma3 on this mixed Markdown/JSON text


def local_prompt_budget(num_ctx, reserve_tokens=2500):
    """Prompt size that fits the local model.

    Max prompt characters that fit the local model's context, leaving room for template, images and answer.

    Args:
        num_ctx (int): context window (tokens).
        reserve_tokens (int, optional): tokens kept free. Defaults to 2500.

    Returns:
        int: characters (LOCAL_CHARS_PER_TOKEN per token)."""
    return int((num_ctx - reserve_tokens) * LOCAL_CHARS_PER_TOKEN)


def _local_llm(prompt, images=(), gpu=True, fmt=None, timeout=900, num_ctx=16384):
    """One chat call to the local Ollama model (non-streaming).

    Model and host from local_microscope_copilot_config.json ('agent_model', 'ollama_host').

    Args:
        prompt (str): the user message.
        images (Iterable[str], optional): image paths attached base64-encoded. Defaults to ().
        gpu (bool, optional): False = CPU only (num_gpu 0). Defaults to True.
        fmt (str | dict | None, optional): Ollama 'format' (e.g. 'json'). Defaults to None (free text).
        timeout (float, optional): HTTP timeout (s). Defaults to 900.
        num_ctx (int, optional): context window (tokens). Defaults to 16384.

    Returns:
        tuple: (answer (str), info (str, '<model>, <n> s')).

    Raises:
        RuntimeError: on an HTTP error from Ollama (message with the status code and detail)."""
    import urllib.request
    import urllib.error
    cfg = json.load(open(os.path.join(HERE, "local_microscope_copilot_config.json")))
    model = cfg.get("agent_model") or "gemma3:12b"
    opts = {"temperature": 0.3, "num_ctx": num_ctx, "num_thread": 6}
    if not gpu:
        opts["num_gpu"] = 0
    body = {"model": model, "stream": False, "options": opts, "keep_alive": 0,
            "messages": [_with_images({"role": "user", "content": prompt}, list(images))]}
    if fmt:
        body["format"] = fmt
    req = urllib.request.Request((cfg.get("ollama_host") or "http://127.0.0.1:11434").rstrip("/") + "/api/chat",
                                 data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            ans = (json.loads(r.read().decode()).get("message") or {}).get("content", "").strip()
    except urllib.error.HTTPError as e:                  # say WHY (e.g. input longer than the context window)
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")[:300]
        except Exception:
            pass
        raise RuntimeError(f"HTTP {e.code} from Ollama: {detail or e.reason}") from None
    return ans, f"{model}, {time.time() - t0:.0f} s"


def large_model_config():
    """Configuration and key of the online large model.

    Online large model (Anthropic API or a compatible endpoint). Off unless configured AND the key is in the
    environment (never in a file). Sending goal data there publishes it outside the lab -- the operator
    decides.

    Returns:
        tuple: (config (dict | None, config 'large_model' section; None if off), key (str | None))."""
    lm, key, _ = large_model_status()
    return lm, key


CONFIG_FILE = os.path.join(HERE, "local_microscope_copilot_config.json")
EXTERNAL_LOG = os.path.join(HERE, "logs", "external_calls.jsonl")
EXTERNAL_PICTURES = os.path.join(HERE, "logs", "external_pictures")


def confidential(on=None):
    """Read or switch the confidential mode: while it is on, no text and no picture goes to an external model.

    The switch is the line '"confidential": true/false' in the config file, so it survives a restart. An unreadable
    config counts as on.

    Args:
        on (bool | None, optional): new state. Defaults to None (only read).

    Returns:
        bool: state after the call.

    Raises:
        RuntimeError: if the line could not be changed."""
    import re
    if on is not None:
        with open(CONFIG_FILE) as f:
            old = f.read()
        txt, n = re.subn(r'("confidential"\s*:\s*)(true|false)', lambda m: m[1] + ("true" if on else "false"), old)
        if n == 0:
            txt, n = old.replace("{", '{\n  "confidential": ' + ("true" if on else "false") + ",", 1), 1
        if n != 1 or json.loads(txt).get("confidential") is not bool(on):
            raise RuntimeError("could not change 'confidential' in the config file; nothing changed")
        if txt != old:
            with open(CONFIG_FILE + ".tmp", "w") as f:
                f.write(txt)
            os.replace(CONFIG_FILE + ".tmp", CONFIG_FILE)
    try:
        with open(CONFIG_FILE) as f:
            return bool(json.load(f).get("confidential"))
    except (OSError, ValueError):
        return True


def external_log(what, prompt, images=()):
    """Write down what is about to be sent to the external model, with copies of the pictures.

    Called before every external call; if it cannot write, the call does not happen.

    Args:
        what (str): purpose (e.g. 'job 20270101_120000: no_rings', 'discussion').
        prompt (str): text that is sent.
        images (Iterable[str], optional): pictures that are sent. Defaults to ().

    Returns:
        None.

    Raises:
        OSError: if the log or a copy cannot be written."""
    import shutil
    now = dt.datetime.now()
    pics = []
    os.makedirs(EXTERNAL_PICTURES, exist_ok=True)
    for i, p in enumerate(p for p in images if p and os.path.exists(p)):
        q = os.path.join(EXTERNAL_PICTURES, f"{now.strftime('%Y%m%d_%H%M%S_%f')}_{i + 1}{os.path.splitext(p)[1]}")
        shutil.copy(p, q)
        pics.append({"file": os.path.basename(q), "from": p})
    with open(EXTERNAL_LOG, "a") as f:
        f.write(json.dumps({"t": now.isoformat(timespec="seconds"), "what": what, "chars": len(prompt), "pictures": pics,
                            "prompt": prompt}) + "\n")


def external_summary(n=5):
    """What was sent to the external model, for the GUI.

    Args:
        n (int, optional): newest calls listed. Defaults to 5.

    Returns:
        str: Markdown: mode, counts of today and in total, the newest calls."""
    L = []
    if os.path.exists(EXTERNAL_LOG):
        with open(EXTERNAL_LOG) as f:
            for ln in f:
                try:
                    L.append(json.loads(ln))
                except ValueError:
                    continue
    day = [x for x in L if x["t"][:10] == dt.date.today().isoformat()]
    c = [f"{len(X)} question(s), {sum(len(x['pictures']) for x in X)} picture(s)" for X in (day, L)]
    return "\n".join([f"**Confidential mode is {'ON: nothing leaves the lab' if confidential() else 'off'}.** Sent to the external "
                      f"model today: {c[0]}; in total: {c[1]}.", "",
                      *(f"- {x['t'].replace('T', ' ')} {x['what']}: {x['chars']} characters, {len(x['pictures'])} picture(s)"
                        for x in L[:-n - 1:-1])])


SECRETS_FILE = os.path.expanduser("~/.config/microscope-copilot/secrets.env")


def large_model_status():
    """Large-model configuration, key and readiness.

    (config or None, key, reason). The key comes from the environment variable named in the config, or from
    the private file ~/.config/microscope-copilot/secrets.env (KEY=value lines; only used if it is readable by
    the owner alone, chmod 600). Never from the repository. With backend 'claude-code' no key is needed (the
    Claude Code CLI must be found).

    Returns:
        tuple: (config (dict | None), key (str | None), reason (str, 'ok' or why it is off))."""
    with open(CONFIG_FILE) as f:
        cfg = json.load(f)
    lm = cfg.get("large_model") or {}
    if cfg.get("confidential"):
        return None, None, "confidential mode is on: nothing is sent outside the lab"
    if lm.get("backend") == "claude-code":
        if not lm.get("enabled"):
            return None, None, "large_model.enabled is false in local_microscope_copilot_config.json"
        b = claude_cli(lm)
        return (lm, None, "ok") if b else (None, None, "Claude Code CLI not found (set large_model.claude_cli)")
    var = lm.get("api_key_env") or "ANTHROPIC_API_KEY"
    key = os.environ.get(var)
    sf = os.path.expanduser(lm.get("secrets_file") or SECRETS_FILE)
    if not key and os.path.exists(sf):
        if os.stat(sf).st_mode & 0o077:
            return None, None, f"{sf} is readable by others -- run: chmod 600 {sf}"
        for ln in open(sf):
            k, _, v = ln.strip().partition("=")
            if k.strip().removeprefix("export ").strip() == var:
                key = v.strip().strip("'\"")
    if not lm.get("enabled"):
        return None, key, "large_model.enabled is false in local_microscope_copilot_config.json"
    if not key:
        return None, None, f"no API key: set {var} in the environment or in {sf} (chmod 600)"
    return lm, key, "ok"


def claude_cli(lm=None):
    """Path of the Claude Code binary.

    The Claude Code binary: large_model.claude_cli, 'claude' on PATH, or the newest one bundled with the VS
    Code extension. It runs under the operator's own Claude Code login (claude.ai account) -- no API key.

    Args:
        lm (dict | None, optional): large_model config ('claude_cli'). Defaults to None.

    Returns:
        str | None: executable path, or None if not found."""
    import shutil
    p = os.path.expanduser((lm or {}).get("claude_cli") or "")
    if p and os.access(p, os.X_OK):
        return p
    p = shutil.which("claude")
    if p:
        return p
    c = glob.glob(os.path.expanduser("~/.vscode/extensions/anthropic.claude-code-*/resources/native-binary/claude"))
    return max(c, key=os.path.getmtime) if c else None


def _claude_code_llm(lm, prompt, images=(), timeout=900, isolated=None, what="question"):
    """One headless Claude Code turn.

    One headless Claude Code turn (claude -p): read-only (Read tool only, for the attached images), no session
    saved, working directory = the folder of the first image or the agent folder.

    Args:
        lm (dict): large_model config ('claude_cli', 'model_cli', default 'opus').
        prompt (str): the prompt (image paths are appended).
        images (Iterable[str], optional): image paths the model may read. Defaults to ().
        timeout (float, optional): subprocess timeout (s). Defaults to 900.
        isolated (str | None, optional): empty folder to run in, without project files, memory, settings, MCP servers
            or (without images) tools; for the automatic questions of a job. Defaults to None.
        what (str, optional): purpose, for external_log(). Defaults to "question".

    Returns:
        tuple: (answer (str), info (str, 'Claude Code <model>, <n> s')).

    Raises:
        RuntimeError: if the output is not JSON or the result is an error."""
    import subprocess
    if confidential():
        raise RuntimeError("confidential mode is on: nothing is sent outside the lab")
    imgs = [os.path.abspath(p) for p in images if p and os.path.exists(p)]
    external_log(what, prompt, imgs)
    if imgs:
        prompt += "\n\n## Attached images (look at them with the Read tool before answering)\n" + \
                  "\n".join(f"- {p}" for p in imgs)
    cwd = os.path.dirname(imgs[0]) if imgs else os.path.join(HERE, "agent")
    cmd = [claude_cli(lm), "-p", "--output-format", "json", "--model", lm.get("model_cli") or "opus",
           "--tools", "Read", "--allowedTools", "Read", "--no-session-persistence"]
    for d in {os.path.dirname(p) for p in imgs}:
        cmd += ["--add-dir", d]
    if isolated:
        cwd = isolated
        cmd += ["--safe-mode", "--strict-mcp-config", "--disable-slash-commands"]
        if not imgs:
            cmd[cmd.index("--tools") + 1] = ""
    env = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY",)}    # use the login, not a key
    t0 = time.time()
    r = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=timeout, cwd=cwd, env=env)
    try:
        js = json.loads(r.stdout)
    except Exception:
        raise RuntimeError(f"claude -p failed (exit {r.returncode}): {(r.stderr or r.stdout)[-300:]}")
    if js.get("is_error"):
        raise RuntimeError(f"claude -p: {str(js.get('result'))[:300]}")
    return (js.get("result") or "").strip(), f"Claude Code {lm.get('model_cli') or 'opus'}, {time.time() - t0:.0f} s"


def test_large_model():
    """Connection test of the large model.

    Connection test with a fixed one-line prompt -- sends no goal or lab data.

    Returns:
        tuple: (ok (bool), message (str))."""
    lm, key, why = large_model_status()
    if not lm:
        return False, why
    try:
        txt, info = _large_llm("Connection test. Reply with the single word OK.", max_tokens=10, what="connection test")
        return True, f"{info}: {txt[:40]}"
    except Exception as e:
        return False, f"{lm.get('base_url')} / {lm.get('model')}: {e}"


def _large_llm(prompt, images=(), max_tokens=4000, what="question"):
    """One call to the large model (Anthropic Messages API or Claude Code CLI).

    Args:
        prompt (str): the prompt.
        images (Iterable[str], optional): image paths, sent base64-encoded (or named for Claude Code).
            Defaults to ().
        max_tokens (int, optional): answer length limit (API only). Defaults to 4000.
        what (str, optional): purpose, for external_log(). Defaults to "question".

    Returns:
        tuple: (answer (str), info (str, '<model>, <n> s')).

    Raises:
        RuntimeError: if no large model is configured (or from the Claude Code call)."""
    import urllib.request
    lm, key = large_model_config()
    if not lm:
        raise RuntimeError("no online large model: " + large_model_status()[2])
    if lm.get("backend") == "claude-code":
        return _claude_code_llm(lm, prompt, images, what=what)
    external_log(what, prompt, images)
    content = []
    for p in images:
        ext = os.path.splitext(p)[1].lower().lstrip(".").replace("jpg", "jpeg")
        content.append({"type": "image", "source": {"type": "base64", "media_type": f"image/{ext}",
                                                    "data": base64.b64encode(open(p, "rb").read()).decode()}})
    content.append({"type": "text", "text": prompt})
    hdr = {"Content-Type": "application/json", "anthropic-version": "2023-06-01",
           lm.get("key_header", "x-api-key"): key}
    req = urllib.request.Request(lm.get("base_url", "https://api.anthropic.com").rstrip("/") + "/v1/messages",
                                 data=json.dumps({"model": lm.get("model", "claude-opus-5-5"), "max_tokens": max_tokens,
                                                  "messages": [{"role": "user", "content": content}]}).encode(),
                                 headers=hdr)
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=600) as r:
        resp = json.loads(r.read().decode())
    txt = "".join(b.get("text", "") for b in resp.get("content", []) if b.get("type") == "text").strip()
    return txt, f"{lm.get('model')}, {time.time() - t0:.0f} s"


CHAT_ROLE = ("You are the SPM agent's planning partner in a discussion with the operator (LT-STM/qPlus-AFM, GXSM4 + "
             "RPSPMC). The aim of the discussion is to understand the goal and forge a plan (plan.md) of small, "
             "checkable steps. Be concrete and short, ask what you need to know, say when you do not know. Use only "
             "the data below; never invent measurements or positions. You cannot act: you do not run scans, move or tune the "
             "tip, arm, pause or wait for anything -- only the executor does that, step by step, after the operator "
             "confirms in the GUI. Never claim or imply that you are doing or will do something yourself; say what "
             "the next plan step is and what the operator can confirm. No JSON in the discussion. If the operator tells you a lasting, general SPM fact "
             "(not specific to this discussion), end your answer with a line 'KNOWLEDGE: <the fact>'; it goes into "
             "your own notes, and the operator confirms or rejects it there.")


def chat(name, message, who="local", gpu=True, disc=None):
    """One discussion turn.

    The local model first chooses what it reads from the library (spm_library.consult), then answers. One discussion turn: the operator's message, then the answer of the local or the large model. Both go
    into the discussion; KNOWLEDGE lines of the answer are collected for review. For the local model the
    discussion part is shortened to fit the context; an HTTP 400 is retried once with a short prompt and no
    images. Model errors become the answer text.

    Args:
        name (str): goal name.
        message (str): operator message (empty = only ask for an answer).
        who (str, optional): 'local' or 'large'. Defaults to "local".
        gpu (bool, optional): local model on the GPU. Defaults to True.
        disc (str | None, optional): discussion file name. Defaults to None (current discussion).

    Returns:
        str: the model's answer (or an error note)."""
    if (message or "").strip():
        discussion_add(name, "operator", message, disc)
    kn, looked = None, ""

    def _prompt(max_disc):
        """Build the chat prompt with a given discussion length.

        Args:
            max_disc (int): last characters of the current discussion included.

        Returns:
            str: CHAT_ROLE + goal context + the answer instruction."""
        return "\n".join([CHAT_ROLE, "", goal_context(name, max_disc=max_disc, all_discussions=False,
                                                       knowledge="full" if who == "large" else "compact", kn=kn), "",
                           "Answer the operator's last message (Markdown, at most ~250 words for the local model)."])
    if who != "large":
        kn = ""
        meta = load_goal(name)[0]
        room = local_prompt_budget(16384) - len(_prompt(4000)) - len(LIB.select((), 0))
        q = message if (message or "").strip() else discussion_text(name, 800, disc)
        q = f"{q}\n(Last lines of the discussion: {discussion_text(name, 700, disc)})"
        kw = {"samples": meta.get("knowledge"), "substrate": meta.get("substrate")}
        kn, looked = LIB.consult(lambda p: _ollama(p, cpu_only=not gpu), q, LIB.guess_topics(message), max(3000, min(18000, room)),
                                 goal=name, **kw)
        LIB.log_read("discussion", looked)
    prompt = _prompt(12000)
    if who != "large":                      # the local model has a small context: shorten the discussion part
        budget = local_prompt_budget(16384)
        for md in (8000, 5000, 3000, 1500, 600):
            if len(prompt) <= budget:
                break
            prompt = _prompt(md)
    imgs = _chat_images(name)
    try:
        if who == "large":
            ans, info = _large_llm(prompt, imgs, what="discussion (asked by the operator)")
            label = f"large model ({info})"
        else:
            try:
                ans, info = _local_llm(prompt, imgs, gpu=gpu)
            except RuntimeError as e:
                if "HTTP 400" not in str(e):
                    raise
                ans, info = _local_llm(_prompt(600), (), gpu=gpu)     # once more: short discussion, no images
                info += ", shortened prompt"
            label = f"local agent ({info})"
    except Exception as e:
        ans, label = f"({who} model not available: {e})", f"{who} model"
    discussion_add(name, label, ans, disc)
    n = knowledge_propose(ans, label, prompt)
    if looked or n:
        discussion_add(name, "system", "; ".join([f"({looked})"] * bool(looked) + [
            "own note " + ", ".join(f"n{i}" for i in n) + " written (`note ok n..` / `note wrong n..`)"] * bool(n)), disc)
    return ans


def draft_plan(name, who="local", gpu=True):
    """Draft a complete plan.md with the local or the large model.

    A complete plan.md drafted from goal + all discussions + references + measurements. NOT saved: it goes
    into the plan box for the operator to edit and save. The draft is checked (check_plan_text) and a note
    is written to the discussion.

    Args:
        name (str): goal name.
        who (str, optional): 'local' or 'large'. Defaults to "local".
        gpu (bool, optional): local model on the GPU. Defaults to True.

    Returns:
        tuple: (plan text (str | None, None if the model failed), message (str, check result or error))."""
    cur = open(goal_path(name, "plan.md")).read() if os.path.exists(goal_path(name, "plan.md")) else ""
    prompt = "\n".join([
        "You write the plan (plan.md) for an SPM agent working toward the operator's goal. The local agent follows",
        "it step by step; code evaluates the tests. Write small steps with checkable tests, interrupts for recurring",
        "situations (tip degraded, CO tip), and notes that explain the reasoning. Follow the operator's way of working",
        "from the discussions. Output ONLY the complete plan.md content.", "", "## Plan format", PLAN_FORMAT, "",
        goal_context(name, max_disc=20000, knowledge="full" if who == "large" else "compact"), "",
        "## Revise this plan" if cur else "## There is no plan yet: write the first one", cur[:8000]])
    try:
        if who == "large":
            txt, info = _large_llm(prompt, _chat_images(name), max_tokens=6000, what="plan draft (asked by the operator)")
        else:
            txt, info = _local_llm(prompt, _chat_images(name), gpu=gpu, num_ctx=24576)
    except Exception as e:
        return None, f"{who} model not available: {e}"
    txt = txt.strip()
    if txt.startswith("```"):
        txt = txt.split("\n", 1)[1].rsplit("```", 1)[0].strip()
    ok, msg = check_plan_text(txt, name)
    discussion_add(name, f"{who} model ({info})", f"(drafted a plan -- {'ok: ' if ok else 'NOT runnable: '}{msg}; it is in "
                                                  f"the plan box, not saved)")
    return txt, msg


ACTIONS = ("survey", "zoom", "ask_operator", "get_co_tip", "hrafm", "tip_tune", "tip_check")
PICKS = ("best_unzoomed_touching", "best_supported", "single_reference", "best_relevant_for_afm")
WHENS = ("co_tip", "tip_degraded", "tip_changed")


def split_front_matter(txt):
    """Split a '---' YAML block off the top of a text.

    (yaml_text, rest) of a '---' block at the top; the closing '---' may also end the file.

    Args:
        txt (str): file text.

    Returns:
        tuple: (yaml_text (str | None), rest (str)); (None, txt) without a front matter block."""
    if not txt.startswith("---\n"):
        return None, txt
    if "\n---\n" in txt[4:]:
        end = txt.index("\n---\n", 4)
        return txt[4:end], txt[end + 5:]
    if txt.rstrip().endswith("\n---"):
        return txt.rstrip()[4:-4], ""
    return None, txt


def check_plan_text(txt, name=None):
    """Check whether the code can run a plan.

    Can the code run this plan? Unknown test names become operator checkpoints (reported, allowed).
    Errors: no YAML, unknown actions/picks/conditions, observer/scorer that does not exist, bad step links.

    Args:
        txt (str | None): plan.md text.
        name (str | None, optional): goal name (to accept a goal-local scorer_<name>.py). Defaults to None.

    Returns:
        tuple: (ok (bool), message (str: summary with operator checkpoints, or up to 8 errors))."""
    ytxt, _ = split_front_matter(txt or "")
    if ytxt is None:
        return False, "no YAML front matter ('---' block at the top) -- the code cannot run it"
    try:
        y = yaml.safe_load(ytxt) or {}
    except Exception as e:
        return False, f"YAML error: {e}"
    steps = y.get("steps") or []
    if not steps:
        return False, "no steps"
    errs = []
    ids = [x.get("id") for x in steps]
    if None in ids or len(set(ids)) != len(ids):
        errs.append("every step needs a unique id")
    for x in steps + (y.get("interrupts") or []):
        if x.get("do") not in ACTIONS:
            errs.append(f"{x.get('id')}: do '{x.get('do')}' is not one action of {ACTIONS}")
        if x.get("pick") and x["pick"] not in PICKS:
            errs.append(f"{x.get('id')}: pick '{x['pick']}' unknown")
        if x.get("fail_next") and x["fail_next"] not in ids:
            errs.append(f"{x.get('id')}: fail_next '{x['fail_next']}' is not a step")
    for x in y.get("interrupts") or []:
        for k in (x.get("when") or {}):
            if k not in WHENS:
                errs.append(f"{x.get('id')}: when '{k}' unknown (use {WHENS})")
    for k, reg in (("observer", OBSERVERS), ("scorer", SCORERS)):
        if y.get(k) and y[k] not in ("none",) and y[k] not in reg and not \
                (k == "scorer" and name and os.path.exists(goal_path(name, f"scorer_{y[k]}.py"))):
            errs.append(f"{k} '{y[k]}' does not exist ({list(reg)}, a goal-local scorer_<name>.py, or none)")
    if errs:
        return False, "; ".join(errs[:8])
    manual = sorted({k for x in steps + (y.get("interrupts") or []) for k in (x.get("pass") or {}) if k not in KNOWN_TESTS})
    return True, f"{len(steps)} steps, {len(y.get('interrupts') or [])} interrupts" + \
        (f"; operator checkpoints: {', '.join(manual)}" if manual else "")


def save_plan(name, txt):
    """Check and save plan.md (the old one goes to history/), restart the playbook from the top.

    Args:
        name (str): goal name.
        txt (str): plan.md text.

    Returns:
        tuple: (ok (bool), message (str, from check_plan_text)); nothing is saved if not ok."""
    ok, msg = check_plan_text(txt, name)
    if not ok:
        return False, msg
    p = goal_path(name, "plan.md")
    if os.path.exists(p):
        import shutil
        shutil.copy2(p, goal_path(name, "history", "plan." + dt.datetime.now().strftime("%Y%m%d-%H%M%S") + ".md"))
    open(p, "w").write(txt)
    st = load_state(name)
    st.pop("playbook", None)                 # step position restarts from the top (passed steps pass again)
    save_state(name, st)
    ledger_add(name, {"kind": "plan_saved", "summary": msg})
    return True, msg


def briefing(name, folder=None):
    """Write a briefing file for a large model.

    One file with everything a large model needs (for Claude Code / Opus when no online model is
    configured). With a folder, pictures of the top 3 candidates are written too (candidate_<id>.png).

    Args:
        name (str): goal name.
        folder (str | None, optional): session data folder for the candidate pictures. Defaults to None.

    Returns:
        str: path of agent/goals/<name>/briefing.md."""
    figs = []
    if folder:
        A = assess(name)
        for c in A["candidates"][:3]:
            p = goal_path(name, f"candidate_{c['id']}.png")
            try:
                candidate_figure(name, folder, c["id"], p)
                figs.append(p)
            except Exception:
                pass
    L = [f"# Briefing for the large model: goal {name} ({dt.datetime.now().strftime('%Y-%m-%d %H:%M')})", "",
         "Task: read this and the files it names, then (a) answer in the current discussion and/or (b) write a",
         f"revised plan into agent/goals/{name}/plan.md following the plan format. Write your reasoning into the",
         "discussion (who = 'large model (...)').", "",
         f"Folder: agent/goals/{name}/ -- goal.md, plan.md, discussions/, refs/ (+ index.json), notebook.md, ledger.jsonl",
         "", "## Plan format", PLAN_FORMAT, "", "## Candidate pictures"] + [f"- `{p}`" for p in figs] + [
         "", goal_context(name, max_disc=40000, knowledge="full"),
         "", "## Own notes of the agent (new = not confirmed by the operator)",
         "\n".join(LIB.note_line(n) for n in LIB.read_notes() if n["status"] != "wrong") or "none"]
    p = goal_path(name, "briefing.md")
    open(p, "w").write("\n".join(L))
    return p


if __name__ == "__main__":
    if sys.argv[1:2] == ["--test-large"]:
        print(*test_large_model())
