#!/usr/bin/env python3
"""
spm_experience.py -- build an "experience" dataset for a microscope copilot agent from the spm_session_review outputs.

Reads only the small JSON outputs of spm_session_review.py (<User>/_spm-review/<session>/timeline.json), never
image data, so it is cheap and safe to run next to a live gxsm4 instance.

Outputs (default ~/spm-copilot-experience/, outside the per-user BNLBox2T shares):
  tip_actions.jsonl     one record per tip-shaping action (Z-dip / controlled crash, bias pulse, dF(z)):
                        context (user, session, substrate, T_head), state before (quality of the scan before),
                        action parameters (depth, contact bias, ramp, Imax, recipe), state after, delta,
                        the review's outcome assessment, and what the operator did next (follow-up actions)
  scan_sequences.jsonl  one record per session: ordered scans with frame, mode, key parameters/quality and the
                        relation to the previous scan (repeat / zoom_in / zoom_out / pan / mosaic / new)
  summary.md            statistics: tip-action outcomes by kind, depth, contact bias, substrate;
                        exploration patterns (mosaic runs, zoom-ins = "something interesting found")

NOTE: an ANALOGY only (operator, 2026-12-08) -- not the agent's vocabulary; GUI, plans and prompts use plain
terms. The game view of an SPM session (operator, 2026-12-03): explore the unknown (mapping), avoid traps (tip hazards),
find the "gold" (CO, target molecules), keep up "health" (tip tuning), take only calculated risks -- toward the
goal (molecular features). tip_actions = the health/risk moves, scan_sequences = the exploration moves.
"""
import argparse
import collections
import glob
import json
import math
import os
import re
import sys
import time

BNL_ROOT = os.environ.get("SPM_BNLBOX_ROOT", "/mnt/3cc2e62a-a3ab-488b-9244-b7be56aa4d53/BNLBox2T")
DEFAULT_OUT = os.path.expanduser("~/spm-copilot-experience")

STATE_KEYS = ("noise_x_A", "noise_interline_A", "rms_rough_A", "line_jumps", "dt_peak", "dt_peak2", "dt_dist_A",
              "psf_core_diam_A", "psf_aspect", "psf_tail_mass", "psf_tail_asym", "I_rel_median",
              "I_track_err_rel", "dF_median_Hz", "dF_p1_Hz", "dF_p99_Hz", "dF_row_jumps", "spike_frac")
SCAN_KEYS = ("bias_V", "setpoint_nA", "speed_A_s", "servo_mode", "cz_ref_A", "pac_ampl_set_mV")

SUBSTRATE_RE = re.compile(r"(Au|Ag|Cu|Pt|Ir|Ni|Pd|Rh|Ru)[-_ ]?\(?(111|110|100|001)\)?|HOPG|graphene|NaCl|MoS2|hBN|Si\(?111",
                          re.I)


def substrate_of(session):
    """Guess the substrate from a session folder name.

    Args:
        session (str | None): session name, e.g. "2026-12-01-Au111-CO".

    Returns:
        str: normalised substrate such as "Au111", or the matched text (e.g. "HOPG", "NaCl"); "?" if none.
    """
    m = SUBSTRATE_RE.search(session or "")
    if not m:
        return "?"
    s = m.group(0)
    if m.group(1):
        return m.group(1).capitalize() + m.group(2)
    return s


def fnum(x):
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


def pick(d, keys):
    """Return the subset of a dict with the given keys and non-None values.

    Args:
        d (dict | None): source dict.
        keys (Iterable[str]): keys to keep.

    Returns:
        dict: {key: d[key]} for keys present with a non-None value.
    """
    d = d or {}
    return {k: d[k] for k in keys if k in d and d[k] is not None}


REF_BIAS_V, REF_SETPOINT_NA = 0.1, 0.01     # operator's dF tip-quality reference gap: 100 mV / 10 pA


def at_ref_gap(s):
    """dF tip-quality values are only comparable at the reference STM gap (feedback on, 100 mV / 10 pA)

    Args:
        s (dict | None): scan record with "bias_V" (V), "setpoint_nA" (nA) and "mode".

    Returns:
        bool: True if |bias| is within 10 % of 0.1 V, the setpoint within 20 % of 0.01 nA and the mode
        is not "CH-AFM".
    """
    b, i = fnum((s or {}).get("bias_V")), fnum((s or {}).get("setpoint_nA"))
    return (b is not None and i is not None and abs(abs(b) - REF_BIAS_V) <= 0.1 * REF_BIAS_V
            and abs(i - REF_SETPOINT_NA) <= 0.2 * REF_SETPOINT_NA and (s or {}).get("mode") != "CH-AFM")


def scan_state(s):
    """compact tip/scan state of a scan record

    Args:
        s (dict | None): scan record from a review timeline.json.

    Returns:
        dict | None: "name", "t_start", "t_end" (epoch s), "mode", "complete_frac", "rows_done", "frame"
        (see frame_of()), the SCAN_KEYS parameters present (bias_V, setpoint_nA, speed_A_s, ...), "T_head_K"
        (float | None, mean head temperature K), "quality" (dict of STATE_KEYS metrics), "flags" (list) and
        "ref_gap" (bool); None for an empty record.
    """
    if not s:
        return None
    return {"name": s.get("name"), "t_start": s.get("t_start"), "t_end": s.get("t_end"),
            "mode": s.get("mode"), "complete_frac": s.get("complete_frac"), "rows_done": s.get("rows_done"),
            "frame": frame_of(s), **pick(s, SCAN_KEYS), "T_head_K": (s.get("T_head_K") or {}).get("mean")
            if isinstance(s.get("T_head_K"), dict) else s.get("T_head_K"),
            "quality": pick(s.get("quality"), STATE_KEYS), "flags": s.get("flags") or [],
            "ref_gap": at_ref_gap(s)}


def frame_of(s):
    """Extract the scan frame of a scan record.

    Args:
        s (dict): scan record with "offsetx", "offsety", "rangex", "rangey" (A), "nx", "ny", "alpha" (deg).

    Returns:
        dict: "x", "y" (float | None, frame center A), "w", "h" (float | None, frame size A),
        "nx", "ny" (pixel counts), "alpha" (float | None, rotation deg).
    """
    rx, ry = fnum(s.get("rangex")), fnum(s.get("rangey"))
    return {"x": fnum(s.get("offsetx")), "y": fnum(s.get("offsety")), "w": rx, "h": ry,
            "nx": s.get("nx"), "ny": s.get("ny"), "alpha": fnum(s.get("alpha"))}


def relation(prev, cur):
    """exploration move from frame prev to frame cur

    Classification by frame size ratio and center distance.

    Args:
        prev (dict | None): previous frame (see frame_of()); None for the first scan.
        cur (dict): current frame.

    Returns:
        str: "start", "repeat", "zoom_in", "zoom_out", "mosaic", "pan", "new", or "?" if data is missing.
    """
    if not prev:
        return "start"
    a, b = prev, cur
    if None in (a["w"], b["w"], a["x"], b["x"], a["y"], b["y"]) or not a["w"] or not b["w"]:
        return "?"
    size = b["w"] / a["w"]
    d = math.hypot(b["x"] - a["x"], b["y"] - a["y"])
    if abs(size - 1) < 0.05 and d < 0.05 * a["w"]:
        return "repeat"
    if size < 0.95 and d <= 0.5 * a["w"] + 0.5 * b["w"]:        # smaller frame inside/at the previous one
        return "zoom_in"
    if size > 1.05 and d <= 0.5 * b["w"]:
        return "zoom_out"
    if abs(size - 1) < 0.05 and 0.5 * a["w"] <= d <= 1.3 * a["w"]:
        return "mosaic"                                         # same size, shifted by about one frame
    if abs(size - 1) < 0.05 and d < 0.5 * a["w"]:
        return "pan"
    return "new"


def load_sessions(root, users=None):
    """Iterate over all reviewed sessions (timeline.json files) below the data root.

    Args:
        root (str): BNLBox root folder containing <user>/_spm-review/<session>/timeline.json.
        users (Iterable[str] | None, optional): only these user folders; None for all. Defaults to None.

    Yields:
        tuple: (user, session, timeline) -- user (str), session (str), timeline (dict, parsed JSON with
        "scans" and "interventions"). Unreadable files are skipped with a warning on stderr.
    """
    for tl in sorted(glob.glob(os.path.join(root, "*", "_spm-review", "*", "timeline.json"))):
        user = tl.split(os.sep)[-4]
        if users and user not in users:
            continue
        try:
            with open(tl) as f:
                j = json.load(f)
        except Exception as e:
            print(f"WARN {tl}: {e}", file=sys.stderr)
            continue
        yield user, tl.split(os.sep)[-2], j


def action_kind(v):
    """Classify a GVP record of an intervention as a tip-shaping action.

    Args:
        v (dict): GVP record with "kind" (str) and "z_action" (dict with "type").

    Returns:
        str | None: "z_dip", "bias_pulse", "dF_z", or None for non tip-shaping (STS, time spectra, ...).
    """
    zt = v.get("z_action") or {}
    k = v.get("kind") or ""
    if zt.get("type") == "crash" or "Z-dip" in k:
        return "z_dip"
    if "bias-pulse" in k:
        return "bias_pulse"
    if zt.get("type") == "dFz":
        return "dF_z"
    return None       # STS / time spectroscopy / other: not tip shaping


def main():
    """Command line entry point: write tip_actions.jsonl, scan_sequences.jsonl and summary.md.

    Options: --root, --out, --users, --followup-min (see the module docstring).

    Returns:
        None.
    """
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=BNL_ROOT)
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--users", nargs="*", help="only these user folders (default: all with _spm-review)")
    ap.add_argument("--followup-min", type=float, default=30.0, help="window for 'operator did next' (min)")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)

    n_sess = 0
    tip_f = open(os.path.join(a.out, "tip_actions.jsonl.tmp"), "w")
    seq_f = open(os.path.join(a.out, "scan_sequences.jsonl.tmp"), "w")
    stats = collections.defaultdict(collections.Counter)
    depth_bins = collections.defaultdict(collections.Counter)
    bias_bins = collections.defaultdict(collections.Counter)
    sub_bins = collections.defaultdict(collections.Counter)
    moves = collections.Counter()
    mosaic_runs = []
    zoom_after = collections.Counter()
    time_by_move = collections.Counter()
    users_seen = collections.Counter()
    ref_df = []        # (substrate, depth, contact bias, dF before, dF after) for Z-dips at the reference gap

    for user, sess, j in load_sessions(a.root, a.users):
        n_sess += 1
        users_seen[user] += 1
        sub = substrate_of(sess)
        scans = sorted(j.get("scans") or [], key=lambda s: s.get("t_start") or 0)
        by_name = {s.get("name"): s for s in scans}

        # ---- exploration: scan sequence ----
        seq, prev, run = [], None, 0
        for s in scans:
            fr = frame_of(s)
            rel = relation(prev, fr)
            moves[rel] += 1
            dur = max(0, (s.get("t_end") or 0) - (s.get("t_start") or 0))
            if dur > 2 * 86400:      # corrupt time stamps (seen: year 2976653) -> unknown duration
                dur = 0
            time_by_move[rel] += dur
            if rel == "mosaic":
                run += 1
            else:
                if run >= 2:
                    mosaic_runs.append(run + 1)
                if rel == "zoom_in" and run >= 2:
                    zoom_after["after_mosaic"] += 1
                run = 0
            if rel == "zoom_in":
                zoom_after["total"] += 1
            seq.append({"name": s.get("name"), "t": s.get("t_start"), "dur_s": dur, "move": rel, "frame": fr,
                        "mode": s.get("mode"), **pick(s, SCAN_KEYS), "complete_frac": s.get("complete_frac"),
                        "quality": pick(s.get("quality"), ("noise_x_A", "dt_peak", "psf_core_diam_A",
                                                           "dF_median_Hz", "rms_rough_A")),
                        "flags": s.get("flags") or [], "comment": (s.get("comment") or "")[:300]})
            prev = fr
        if run >= 2:
            mosaic_runs.append(run + 1)
        seq_f.write(json.dumps({"user": user, "session": sess, "substrate": sub, "n_scans": len(seq),
                                "scans": seq}) + "\n")

        # ---- tip actions ----
        acts = []
        for iv in j.get("interventions") or []:
            gv = [v for v in iv.get("gvps") or [] if action_kind(v)]
            if not gv:
                continue
            for v in gv:
                acts.append((v.get("t") or 0, iv, v, len(gv)))
        acts.sort(key=lambda x: x[0])
        for idx, (t, iv, v, nburst) in enumerate(acts):
            kind = action_kind(v)
            zt = v.get("z_action") or {}
            rec = v.get("recipe") or {}
            depth = fnum(zt.get("bottom_rel_A")) if zt else None
            cbias = fnum(rec.get("contact_bias_V")) if rec else None
            if cbias is None:
                cbias = fnum(v.get("U_min_V")) if kind == "z_dip" else fnum(v.get("U_max_V"))
            assess = v.get("assessment") or {}
            label = assess.get("label") or "unknown"
            later = [x for x in acts[idx + 1:] if x[0] - t <= a.followup_min * 60]
            nxt = acts[idx + 1][0] - t if idx + 1 < len(acts) else None
            r = {"user": user, "session": sess, "substrate": sub, "t": t, "name": v.get("name"), "kind": kind,
                 "T_head_K": v.get("T_head_K"),
                 "action": {"depth_A": depth, "ramp_s": fnum(zt.get("ramp_s")), "contact_bias_V": cbias,
                            "Imax_nA": fnum(v.get("Imax_nA")), "dZ_fb_A": fnum(v.get("dZ_fb_A")),
                            "burst_size": nburst, "label": v.get("kind"), "recipe": rec or None,
                            "site_px": [v.get("iXS"), v.get("iYS")]},
                 "before": scan_state(by_name.get(iv.get("prev"))),
                 "after": scan_state(by_name.get(iv.get("next"))),
                 "same_frame": iv.get("same_frame"), "delta": pick(iv.get("delta"), STATE_KEYS),
                 "assessment": assess or None, "label": label,
                 "automated": bool(v.get("in_series")),        # part of an automated GVP series/grid
                 "followup": {"n_tip_actions_next_%dmin" % int(a.followup_min): len(later),
                              "dt_next_action_s": nxt}}
            tip_f.write(json.dumps(r) + "\n")
            if v.get("in_series"):
                stats[kind + " (automated series)"][label] += 1
                continue                                      # statistics below: operator-driven actions only
            stats[kind][label] += 1
            bs, as_ = by_name.get(iv.get("prev")), by_name.get(iv.get("next"))
            if kind == "z_dip" and at_ref_gap(bs) and at_ref_gap(as_):
                d0 = fnum((bs.get("quality") or {}).get("dF_median_Hz"))
                d1 = fnum((as_.get("quality") or {}).get("dF_median_Hz"))
                if d0 is not None and d1 is not None and d0 != 0:
                    ref_df.append((sub, depth, cbias, d0, d1))
            if kind == "z_dip" and depth is not None:
                b = ("<=2A" if depth >= -2 else "2-5A" if depth >= -5 else "5-10A" if depth >= -10
                     else "10-20A" if depth >= -20 else ">20A")
                depth_bins[b][label] += 1
                cb = ("0V" if cbias is not None and abs(cbias) < 0.02 else "+" if (cbias or 0) > 0 else "-")
                bias_bins[cb][label] += 1
            sub_bins[sub][label] += 1

    tip_f.close(); seq_f.close()
    for n in ("tip_actions.jsonl", "scan_sequences.jsonl"):
        os.replace(os.path.join(a.out, n + ".tmp"), os.path.join(a.out, n))

    # ---- summary ----
    LAB = ("improved", "improved?", "unchanged", "mixed", "worse?", "worse", "unknown")

    def table(title, d, first="bin"):
        """Render a Markdown table of outcome label counts per bin.

        Args:
            title (str): table heading.
            d (dict): bin -> collections.Counter of outcome labels.
            first (str, optional): header of the first column. Defaults to "bin".

        Returns:
            list[str]: Markdown lines including a trailing empty line.
        """
        rows = [f"### {title}", "", f"| {first} | n | " + " | ".join(LAB) + " | improved share |",
                "|---|---|" + "---|" * len(LAB) + "---|"]
        for k in sorted(d, key=lambda k: -sum(d[k].values())):
            c = d[k]; n = sum(c.values())
            known = n - c["unknown"]
            imp = (c["improved"] + c["improved?"]) / known if known else float("nan")
            rows.append(f"| {k} | {n} | " + " | ".join(str(c[l]) for l in LAB) +
                        f" | {imp:.0%} |" if known else f"| {k} | {n} | " + " | ".join(str(c[l]) for l in LAB) + " | - |")
        return rows + [""]

    tot_t = sum(time_by_move.values()) or 1
    md = ["# SPM copilot experience summary", "",
          f"Generated {time.strftime('%Y-%m-%d %H:%M')} from {n_sess} reviewed sessions "
          f"({', '.join(f'{u} {n}' for u, n in users_seen.most_common())}).", "",
          "Labels are the review's automatic before/after assessment (operator corrections override when present).",
          "Depth / bias / substrate tables: operator-driven actions only (automated GVP series excluded).",
          "", "## Tip-shaping actions", ""]
    md += table("By kind", stats, "kind")
    md += table("Z-dips by depth", depth_bins, "depth")
    md += table("Z-dips by contact bias", bias_bins, "bias")
    md += table("All tip actions by substrate", sub_bins, "substrate")
    md += ["### Z-dips with dF before AND after at the reference gap (100 mV / 10 pA)", "",
           "dF closer to 0 = smaller / sharper apex (operator: ~-1 Hz exceptional, -1..-4 good, -8..-10 blunt).", "",
           "| depth | n | dF before (median) | dF after (median) | got closer to 0 | median change |", "|---|---|---|---|---|---|"]
    by_d = collections.defaultdict(list)
    for sub_, dep, cb, d0, d1 in ref_df:
        b = ("<=2A" if dep >= -2 else "2-5A" if dep >= -5 else "5-10A" if dep >= -10 else "10-20A" if dep >= -20
             else ">20A") if dep is not None else "?"
        by_d[b].append((d0, d1))
    med = lambda v: sorted(v)[len(v) // 2] if v else float("nan")
    for b, v in sorted(by_d.items(), key=lambda kv: -len(kv[1])):
        md.append(f"| {b} | {len(v)} | {med([x[0] for x in v]):.2f} | {med([x[1] for x in v]):.2f} | "
                  f"{sum(abs(x[1]) < abs(x[0]) for x in v) / len(v):.0%} | {med([abs(x[0]) - abs(x[1]) for x in v]):+.2f} Hz |")
    md += ["", "## Exploration moves (scan-to-scan)", "", "| move | scans | share of scan time |", "|---|---|---|"]
    for m, n in moves.most_common():
        md.append(f"| {m} | {n} | {time_by_move[m] / tot_t:.0%} |")
    md += ["", f"Mosaic runs (>= 3 frames in a row): {len(mosaic_runs)}, length median "
           f"{sorted(mosaic_runs)[len(mosaic_runs) // 2] if mosaic_runs else '-'}, max {max(mosaic_runs, default='-')}. "
           f"Zoom-ins: {zoom_after['total']} (directly after a mosaic run: {zoom_after['after_mosaic']}).", ""]
    open(os.path.join(a.out, "summary.md"), "w").write("\n".join(md))
    print(f"sessions {n_sess}; tip actions {sum(sum(c.values()) for c in stats.values())}; out {a.out}")


if __name__ == "__main__":
    main()
