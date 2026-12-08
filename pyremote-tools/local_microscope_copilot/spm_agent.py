#!/usr/bin/env python3
"""
spm_agent.py -- first version of the SPM copilot agent (P0/P1: proposals only, NO hardware actions).

  context  = observers (spm_observers.py) + session history + similar past cases (experience dataset)
  prompt   = agent/instructions.md + agent/memory.md + agent/scenarios/<scenario>.md + context + schema
  proposal = one strict-JSON action, from a backend:
               baseline  deterministic policy implementing the operator's rules (always available, no LLM)
               ollama    local model (config: local_microscope_copilot_config.json / --model)
               online    larger hosted model -- placeholder, not wired yet (Foundry access pending)
  validate = schema, scenario action list, limits (dip depth, contact bias, spacing to earlier dips, daily clean-up
             budget, PLL / dF-zero / thermal preconditions). Invalid proposals are reported, never "fixed" silently.

Nothing here executes anything. Execution stays with the existing deterministic gateway (P2, GUI approve-each).

CLI:
  replay a session (offline, compares the agent's proposal before each operator tip action with what was done):
      spm_agent.py replay <session folder> [--since 'YYYY-MM-DD HH:MM'] [--until ...] [--backend baseline|ollama]
  propose for "now" on a live session folder (read-only):
      spm_agent.py propose <session folder> [--scenario tip_tune_metal] [--backend ...]
"""
import argparse
import datetime as dt
import json
import math
import os
import time
import urllib.request

import spm_observers as O

HERE = os.path.dirname(os.path.abspath(__file__))
AGENT_DIR = os.path.join(HERE, "agent")
EXPERIENCE = os.path.expanduser("~/spm-copilot-experience/tip_actions.jsonl")

ACTIONS = ("measure_reference_dF", "z_dip", "bias_pulse", "major_cleanup", "move_tip_to_candidate", "rescan_patch",
           "wait_thermal", "switch_stm", "switch_afm", "no_action", "ask_operator")

LIMITS = {                                   # defaults; override in microscope_controller_config.json -> "agent"
    "dip_max_A": 20.0,
    "dip_step_max_A": 5.0,                   # max depth increase vs the previous dip without operator approval
    "cleanup_dip_A": [15.0, 25.0],
    "cleanup_pulse_V": -5.0,
    "cleanup_per_day": 2,
    "pulse_max_V": 4.0,
    "spacing_dips_A": 50.0,
    "target_dF_Hz": -4.0,
    "thermal_margin_K": 0.3,
    "tip_state_max_age_min": 60,
}


def load_limits():
    p = os.path.join(HERE, "microscope_controller_config.json")
    lim = dict(LIMITS)
    try:
        lim.update((json.load(open(p)).get("agent") or {}).get("limits") or {})
    except Exception:
        pass
    return lim


def read_text(*parts):
    p = os.path.join(AGENT_DIR, *parts)
    return open(p, encoding="utf-8").read() if os.path.exists(p) else ""


# --------------------------------------------------------------------------------------------- similar cases
_EXP = None


def similar_cases(dF_now, substrate="Au111", k_hz=1.5):
    """summary of past operator Z-dips whose 'before' scan was at the reference gap with a similar base dF"""
    global _EXP
    if _EXP is None:
        _EXP = []
        if os.path.exists(EXPERIENCE):
            for l in open(EXPERIENCE):
                try:
                    r = json.loads(l)
                except Exception:
                    continue
                if r.get("kind") != "z_dip" or r.get("automated"):
                    continue
                b, a = r.get("before") or {}, r.get("after") or {}
                if not (b.get("ref_gap") and a.get("ref_gap")):
                    continue
                d0 = (b.get("quality") or {}).get("dF_median_Hz")
                d1 = (a.get("quality") or {}).get("dF_median_Hz")
                if d0 is None or d1 is None:
                    continue
                _EXP.append((r.get("substrate"), d0, d1, (r.get("action") or {}).get("depth_A"),
                             (r.get("action") or {}).get("contact_bias_V")))
    if dF_now is None:
        return None
    rows = [x for x in _EXP if abs(x[1] - dF_now) <= k_hz and x[3] is not None]
    if substrate:
        same = [x for x in rows if x[0] == substrate]
        rows = same if len(same) >= 5 else rows
    bins = {}
    for sub, d0, d1, dep, cb in rows:
        b = "<=5A" if dep >= -5 else "5-10A" if dep >= -10 else "10-20A" if dep >= -20 else ">20A"
        s = bins.setdefault(b, {"n": 0, "improved": 0, "worse": 0, "dF_gain": []})
        s["n"] += 1
        g = abs(d0) - abs(d1)
        s["dF_gain"].append(g)
        s["improved"] += g >= 0.5
        s["worse"] += g <= -0.5
    for s in bins.values():
        v = sorted(s.pop("dF_gain"))
        s["median_gain_Hz"] = round(v[len(v) // 2], 2)
    return {"base_dF": dF_now, "window_Hz": k_hz, "n": len(rows), "by_depth": bins}


# --------------------------------------------------------------------------------------------- context builder
def build_context(folder, t_now, scenario="tip_tune_metal", scans=None, gvps=None, mode="shadow", with_thermal=True,
                  live=False):
    """bounded JSON context for one decision at time t_now (only data saved before t_now is used)"""
    if scans is None or gvps is None:
        scans, gvps = O.session_index(folder, since_t=t_now - 12 * 3600, until_t=t_now)
    hist_window_s = 6 * 3600                    # "this session": actions in the last 6 h only
    past_g = [g for g in gvps if t_now - hist_window_s <= (g.get("t") or 0) < t_now]
    past_s = [s for s in scans if s["mtime"] < t_now]
    # latest scans at the reference gap (tip state), newest first, max 3 analysed
    states = []
    for s in reversed(past_s):
        st = s.get("_state")
        if st is None:
            try:
                st = O.scan_tip_state(s["key"], s["chans"])
            except Exception as e:
                st = {"name": s["name"], "error": str(e)[:100]}
            s["_state"] = st
        if st.get("at_ref_gap") and st.get("base_dF_flat_Hz") is not None:
            states.append(st)
        if len(states) >= 3:
            break
    tip_now = states[0] if states else None
    base = (tip_now.get("base_dF_last_Hz") or tip_now.get("base_dF_flat_Hz")) if tip_now else None
    last_g = past_g[-1] if past_g else None
    # was the latest tip state measured AFTER the latest tip action?
    fresh = bool(tip_now and last_g and (tip_now.get("t_end") or 0) > (last_g.get("t") or 0)) or (tip_now and not last_g)
    sites = O.dip_sites(past_g)
    today0 = dt.datetime.fromtimestamp(t_now).replace(hour=0, minute=0, second=0).timestamp()
    cleanups_today = sum(1 for g in past_g if (g.get("t") or 0) >= today0 and g.get("kind") == "z_dip"
                         and (g.get("depth_A") or 0) <= -15 and abs(g.get("contact_bias_V") or 0) >= 1.0)
    ctx = {
        "time": dt.datetime.fromtimestamp(t_now).strftime("%Y-%m-%d %H:%M:%S"),
        "scenario": scenario, "mode": mode,
        "tip_state": None if not tip_now else {
            "scan": tip_now["name"], "base_dF_Hz": base, "ampl_set_mV": tip_now.get("ampl_set_mV"), "base_dF_whole_scan_Hz": tip_now.get("base_dF_flat_Hz"),
            "in_scan_trend_Hz": tip_now.get("dF_trend_Hz"), "in_scan_step_Hz": tip_now.get("dF_step_Hz"),
            "spread_Hz": tip_now.get("dF_flat_spread_Hz"), "double_tip": tip_now.get("double_tip"),
            "unstable": tip_now.get("unstable"), "bad_flags": tip_now.get("bad_tip_flags"),
            "measured_after_last_action": fresh,
            "age_min": round((t_now - (tip_now.get("t_end") or t_now)) / 60.0, 1)},
        "tip_history": [{"scan": s["name"], "base_dF_Hz": s.get("base_dF_last_Hz") or s.get("base_dF_flat_Hz"),
                         "ampl_set_mV": s.get("ampl_set_mV")}
                        for s in reversed(states)],
        "actions_this_session": [{k: g.get(k) for k in ("name", "kind", "depth_A", "contact_bias_V", "Imax_nA",
                                                         "I_at_limit", "pll_frozen", "net_dZ_A", "world_xy_A")}
                                 for g in past_g[-8:] if g.get("kind") in ("z_dip", "bias_pulse")],
        "last_action": None if not last_g else {k: last_g.get(k) for k in ("name", "kind", "depth_A", "contact_bias_V",
                                                                          "pll_frozen", "dF_zero_ok", "world_xy_A")},
        "playground": {"dip_sites": [{"name": d["name"], "xy": d["xy"], "depth_A": d["depth_A"]} for d in sites[-12:]],
                       "n_dips_session": len(sites)},
        "budget": {"major_cleanups_today": cleanups_today},
        "similar_past_cases": similar_cases(base),
        "limits": load_limits(),
    }
    # sample map from the latest topography scan, and the frames explored in this session
    ctx["sample_map"] = None
    for last in reversed(past_s[-6:]):          # newest scan with enough freshly scanned topography
        try:
            fm = last.get("_fmap") or O.feature_map(last["key"], last["chans"], dip_xy=[d["xy"] for d in sites])
        except Exception as e:
            fm = {"name": last["name"], "error": str(e)[:100]}
        last["_fmap"] = fm
        if not fm.get("error"):
            ctx["sample_map"] = fm
            break
        ctx["sample_map"] = ctx["sample_map"] or fm
    frames = []
    for s_ in past_s[-30:]:
        try:
            fr = s_.get("_frame") or O.scan_frame(s_["key"], s_["chans"])
            s_["_frame"] = fr
            if fr.get("t_end") and t_now - fr["t_end"] < hist_window_s:
                frames.append({k: fr[k] for k in ("name", "offset_A", "range_A")})
        except Exception:
            pass
    ctx["explored_frames"] = frames
    ctx["objects"] = number_objects(ctx["sample_map"] or {}) if ctx.get("sample_map") else []
    ctx["gnr_candidates"] = [o for o in ctx["objects"] if o.get("score", 0) > 0 and not o.get("at_edge")][:3]
    if with_thermal:
        ctx["thermal"] = O.thermal(t_now)
    if live:
        ctx["live"] = O.live_state()
    ctx["hard_facts"] = hard_facts(ctx)
    return ctx


# --------------------------------------------------------------------------------------------- hard facts
TIP_ACTIONS = ("z_dip", "bias_pulse", "major_cleanup")


def hard_facts(ctx):
    """conditions that block tip actions regardless of what any model proposes. Each: (code, message, safe action)"""
    lim, f = ctx["limits"], []
    la, ts, th, lv = ctx.get("last_action") or {}, ctx.get("tip_state"), ctx.get("thermal") or {}, ctx.get("live") or {}
    if la.get("pll_frozen") or lv.get("dF_frozen"):
        f.append(("pll_unlocked", "dF was frozen (PLL unlocked?) -- relock/check PACPLL first", "ask_operator"))
    if la.get("dF_zero_ok") is False:
        f.append(("df_zero_off", "dF zero off by > 0.3 Hz with tip retracted -- re-zero PACPLL reference", "ask_operator"))
    if (th.get("above_base_K") or 0) > lim["thermal_margin_K"]:
        f.append(("head_warm", f"head {th.get('T_head_K')} K, {th.get('above_base_K')} K above base", "wait_thermal"))
    live_ref = bool(lv.get("available") and not lv.get("dF_frozen") and (lv.get("at_ref_gap") or (
        lv.get("gap_vs_ref") == "closer" and lv.get("dF_Hz", -99) >= lim["target_dF_Hz"])))
    if not ts and not live_ref:
        f.append(("no_tip_state", "no reference-gap tip measurement", "measure_reference_dF"))
    elif ts and not live_ref:
        if (ts.get("age_min") or 0) > lim.get("tip_state_max_age_min", 60):
            f.append(("tip_state_stale", f"tip measurement {ts.get('age_min')} min old", "measure_reference_dF"))
        elif not ts.get("measured_after_last_action"):
            f.append(("not_remeasured", "last tip action not re-measured yet", "rescan_patch"))
    return [{"code": c, "message": m, "safe_action": a} for c, m, a in f]


# --------------------------------------------------------------------------------------------- policies
def _box_hits_hazard(center, size, hazards, margin_A=20.0):
    """True if a square patch (center, size) overlaps any hazard (center +- half length + margin)"""
    for h in hazards:
        r = h["length_A"] / 2 + margin_A
        if abs(h["xy"][0] - center[0]) <= size / 2 + r and abs(h["xy"][1] - center[1]) <= size / 2 + r:
            return True
    return False


def _covered_by_zoom(xy, frames, below_range_A):
    """True if some explored frame smaller than below_range_A already contains point xy"""
    for f in frames:
        (ox, oy), (rx, ry) = f["offset_A"], f["range_A"]
        if rx and rx < below_range_A and abs(xy[0] - ox) <= rx / 2 and abs(xy[1] - oy) <= ry / 2:
            return True
    return False


def _patch(xy, size_A, px_A=0.5, why=""):
    size = float(min(max(size_A, 60.0), 400.0))
    pts = int(min(512, max(128, round(size / px_A))))
    return {"center_xy_A": [round(xy[0], 1), round(xy[1], 1)], "range_A": round(size), "points": pts,
            "note": why}


def explore_policy(ctx):
    """survey_sparse: zoom onto features not yet looked at; otherwise move to an unexplored neighbour frame"""
    P = lambda action, reason, **par: {"action": action, "parameters": par, "reason": reason}
    frames = ctx.get("explored_frames") or []
    sm = ctx.get("sample_map") or {}
    fr = (sm.get("frame") or {})
    rng = (fr.get("range_A") or [None])[0] or 500.0
    hazards = sm.get("hazards") or []
    ot = operator_target(ctx)
    if ot:
        return P("rescan_patch", f"{ot['source']} chosen by the operator: zoom in.",
                 **_patch(ot["xy"], 1.6 * max(ot.get("length_A") or 60.0, 40.0), why="operator choice"))
    interesting = [f for f in sm.get("features") or [] if f["kind"] in ("chain", "molecule_cluster", "island", "dot")]
    for f in interesting:
        if not _covered_by_zoom(f["xy"], frames, 0.6 * rng):
            size = 1.6 * max(f["length_A"], 40.0)
            if _box_hits_hazard(f["xy"], size, hazards):
                size = 1.1 * max(f["length_A"], 40.0)          # tighter patch; skip if still on a hazard
                if _box_hits_hazard(f["xy"], size, hazards):
                    continue
            edge = " It is cut by the scanned window edge: the patch shows all of it." if f.get("at_edge") else ""
            return P("rescan_patch", f"{f['kind']} ({f['length_A']:.0f} x {f['width_A']:.0f} A, h {f['height_A']} A) "
                     f"in {sm.get('name')} not yet looked at closely: zoom in.{edge}", **_patch(f["xy"], size, why=f["kind"]))
    # nothing new here: next frame next to the current one that no explored frame covers
    if fr.get("offset_A"):
        ox, oy = fr["offset_A"]
        for dxn, dyn, lbl in ((1, 0, "right"), (0, -1, "below"), (-1, 0, "left"), (0, 1, "above")):
            c = [ox + dxn * rng, oy + dyn * rng]
            # a hazard within 15 % of the frame edge on that side most likely continues into the next frame
            edge = [h for h in hazards if (dxn and dxn * (h["xy"][0] - ox) > 0.35 * rng) or
                    (dyn and dyn * (h["xy"][1] - oy) > 0.35 * rng)]
            if edge:
                continue
            if not any(abs(c[0] - f["offset_A"][0]) < 0.5 * rng and abs(c[1] - f["offset_A"][1]) < 0.5 * rng
                       for f in frames if f.get("offset_A")):
                return P("rescan_patch", f"all features in {sm.get('name')} looked at: move one frame {lbl} "
                         f"to unexplored area.", center_xy_A=[round(c[0], 1), round(c[1], 1)], range_A=round(rng),
                         points=int(min(1024, round(rng / 1.0))), note="overview")
    return P("ask_operator", "no unexplored neighbour frame found nearby; choose a new area.")


def number_objects(sm, goal="", n=15):
    """all selectable objects (no hazards / dip mounds), best clean-GNR score first, numbered 1..n"""
    ranked = gnr_candidates(sm, n=99, goal=goal, include_edge=True)
    rest = [dict(f, score=0.0) for f in sm.get("features") or []
            if f["kind"] in ("island", "dot") and f["xy"] not in [r["xy"] for r in ranked]]
    rest.sort(key=lambda f: -f["area_A2"])
    objs = (ranked + rest)[:n]
    for i, f in enumerate(objs, 1):
        f["rank"] = i
    return objs


def gnr_candidates(sm, n=3, goal="", include_edge=False):
    """rank chains as HR-AFM targets: a 'clean GNR' is a chain, fully imaged, evenly high, straight-ish,
    40-250 A long, isolated (no other feature within 40 A), away from hazards"""
    feats = sm.get("features") or []
    hz = sm.get("hazards") or []
    out = []
    for f in feats:
        if f["kind"] not in ("chain", "molecule_cluster") or (f.get("at_edge") and not include_edge):
            continue
        if _box_hits_hazard(f["xy"], 1.3 * max(f["length_A"], 40.0), hz, margin_A=50.0):
            continue
        others = [g for g in feats if g is not f]
        # side-by-side separation (centre distance minus half widths): right for parallel neighbouring chains
        gap = min([math.hypot(f["xy"][0] - g["xy"][0], f["xy"][1] - g["xy"][1]) - (f["width_A"] + g["width_A"]) / 2
                   for g in others] or [999.0])
        L = f["length_A"]
        score = (1.0 if f["kind"] == "chain" else 0.5) \
            * (1.0 if 40 <= L <= 250 else 0.4) \
            * max(0.1, 1.0 - 3.0 * float(f.get("height_spread") or 0.3)) \
            * min(1.0, max(0.2, (L / max(f["width_A"], 1.0)) / 4.0)) \
            * (1.0 if gap >= 40 else 0.5) \
            * (0.3 if (f.get("near_step_A") is not None and f["near_step_A"] < 30 and "step" not in goal.lower())
               else 1.0) \
            * (0.3 if f.get("at_edge") else 1.0)
        out.append(dict(f, score=round(score, 3), gap_A=round(gap, 1)))
    out.sort(key=lambda f: -f["score"])
    for i, f in enumerate(out[:n], 1):
        f["rank"] = i
    return out[:n]


def operator_target(ctx):
    """operator hint in the goal text: 'target X Y' (absolute world A, as on GXSM mouse-over) or 'candidate N'"""
    import re as _re
    g = (ctx.get("operator_goal") or "").lower()
    m = _re.search(r"target\s*\(?\s*(-?\d+(?:\.\d+)?)\s*[, ]\s*(-?\d+(?:\.\d+)?)", g)
    if m:
        return {"xy": [float(m.group(1)), float(m.group(2))], "source": "operator target"}
    m = _re.search(r"(?:candidate|cand|object|obj|#)\s*#?\s*(\d+)", g)
    if m:
        c = [f for f in ctx.get("objects") or [] if f.get("rank") == int(m.group(1))]
        if c:
            return {"xy": c[0]["xy"], "length_A": c[0]["length_A"],
                    "source": f"object #{m.group(1)} ({c[0]['kind']}, {c[0]['length_A']:.0f} A)"}
    return None


def hrafm_policy(ctx, tip_prop):
    """co_tip_hrafm: needs a good tip first; then choose an isolated target molecule for constant-height AFM"""
    P = lambda action, reason, **par: {"action": action, "parameters": par, "reason": reason}
    if tip_prop["action"] != "no_action":
        tip_prop["reason"] = "tip first (HR-AFM needs a tip better than the target): " + tip_prop["reason"]
        return tip_prop
    ot = operator_target(ctx)
    if ot:
        size = 1.3 * max(ot.get("length_A") or 80.0, 40.0)
        return P("rescan_patch", f"{ot['source']} at {ot['xy']}: image it small and slow at the reference gap; check "
                 f"for a CO tip; then F4 / constant height approach in 10-20 pm steps.",
                 **_patch(ot["xy"], size, px_A=0.3, why="hrafm_target (operator)"))
    cands = ctx.get("gnr_candidates") or []
    if not cands:
        return explore_policy(ctx)
    t = cands[0]
    alts = "; ".join(f"#{c['rank']} {c['kind']} {c['length_A']:.0f} A at {c['xy']} (score {c['score']})"
                     for c in cands[1:])
    return P("rescan_patch", f"HR-AFM target suggestion #1: {t['kind']} {t['length_A']:.0f} x {t['width_A']:.0f} A at "
             f"{t['xy']} (clean-GNR score {t['score']}: even height, fully imaged, {t['gap_A']:.0f} A from "
             f"neighbours). Alternatives: {alts or 'none'}. PLEASE CONFIRM or give a hint in the goal field "
             f"('candidate 2', or 'target X Y' in absolute A) -- what should I look for?",
             alternatives=[{"rank": c["rank"], "xy": c["xy"], "length_A": c["length_A"]} for c in cands[1:]],
             **_patch(t["xy"], 1.3 * max(t["length_A"], 40.0), px_A=0.3, why="hrafm_target #1"))


def baseline_policy(ctx):
    """scenario dispatch: tip rules first (all scenarios), then exploration / target choice"""
    tip = tip_policy(ctx)
    sc = ctx.get("scenario")
    hard_tip = tip["action"] in ("ask_operator", "wait_thermal")
    if sc == "survey_sparse":
        return tip if hard_tip or tip["action"] in ("z_dip", "bias_pulse", "major_cleanup") else explore_policy(ctx)
    if sc == "co_tip_hrafm":
        return tip if hard_tip else hrafm_policy(ctx, tip)
    return tip


def tip_policy(ctx):
    """deterministic version of the operator's rules (agent/instructions.md) -- reference and fallback"""
    lim = ctx["limits"]
    la, ts, th = ctx.get("last_action") or {}, ctx.get("tip_state"), ctx.get("thermal") or {}
    P = lambda action, reason, **par: {"action": action, "parameters": par, "reason": reason}
    if la.get("pll_frozen"):
        return P("ask_operator", "PLL looked unlocked during the last action (dF frozen); check/relock PACPLL first.")
    if la.get("dF_zero_ok") is False:
        return P("ask_operator", "dF zero is off by more than 0.3 Hz with the tip retracted; re-zero the PACPLL reference.")
    if th.get("above_base_K") is not None and th["above_base_K"] > lim["thermal_margin_K"]:
        return P("wait_thermal", f"head {th['T_head_K']} K is {th['above_base_K']} K above base; wait for settling.")
    lv = ctx.get("live") or {}
    if lv.get("available") and lv.get("at_ref_gap") and not lv.get("dF_frozen"):
        # live readings at the reference gap count as a current (provisional) tip measurement
        ts = dict(ts or {}, base_dF_Hz=lv["dF_Hz"], age_min=0.0, measured_after_last_action=True, source="live")
    elif lv.get("available") and lv.get("gap_vs_ref") == "closer" and not lv.get("dF_frozen") \
            and lv["dF_Hz"] >= lim["target_dF_Hz"]:
        # measured CLOSER than the reference gap and already meets the target: reference dF is at least as good
        return P("no_action", f"live dF {lv['dF_Hz']} Hz at {lv['bias_V']*1000:.0f} mV (closer than the reference "
                 f"gap) already meets the target {lim['target_dF_Hz']} Hz, so the reference dF is at least as good.")
    if not ts:
        return P("measure_reference_dF", "no scan at the reference gap (100 mV / 10 pA) yet.")
    if (ts.get("age_min") or 0) > lim.get("tip_state_max_age_min", 60):
        return P("measure_reference_dF", f"last reference-gap tip measurement is {ts['age_min']:.0f} min old.")
    if not ts.get("measured_after_last_action"):
        return P("rescan_patch", "the last tip action has not been re-measured at the reference gap yet.")
    dF = ts.get("base_dF_Hz")
    if dF is not None and dF >= lim["target_dF_Hz"] and not ts.get("double_tip"):
        src = " (live reading, location unknown -- confirm on flat terrace in the next scan)" if ts.get("source") == "live" else ""
        return P("no_action", f"base dF {dF} Hz meets the target ({lim['target_dF_Hz']} Hz){src}.")
    dips = [a for a in ctx.get("actions_this_session") or [] if a.get("kind") == "z_dip"]
    if not dips:
        if ts.get("unstable") and not ts.get("double_tip"):
            return P("bias_pulse", "unstable tip: gentle pulse first.", pulse_V=2.0)
        return P("z_dip", "start the dip ladder with a fine-tune dip.", dip_depth_A=5.0, contact_bias_V=0.0)
    last_depth = abs(dips[-1].get("depth_A") or 5.0)
    # did the last dip help? compare the last two reference-gap measurements
    hist = [h["base_dF_Hz"] for h in ctx.get("tip_history") or [] if h.get("base_dF_Hz") is not None]
    gain = (abs(hist[-2]) - abs(hist[-1])) if len(hist) >= 2 else 0.0
    if gain >= 0.5:
        return P("z_dip", f"last {last_depth:.0f} A dip improved dF by {gain:.1f} Hz: repeat at a fresh spot.",
                 dip_depth_A=round(last_depth, 1), contact_bias_V=0.0)
    if last_depth < lim["dip_max_A"] - 0.1:
        nxt = min(lim["dip_max_A"], last_depth + (2.0 if last_depth < 7 else lim["dip_step_max_A"]))
        return P("z_dip", f"no clear gain from {last_depth:.0f} A: escalate one step.", dip_depth_A=round(nxt, 1),
                 contact_bias_V=0.0)
    if ctx["budget"]["major_cleanups_today"] < lim["cleanup_per_day"]:
        return P("major_cleanup", "ladder exhausted at the 20 A cap without gain: major clean-up (needs operator approval).",
                 pulse_V=lim["cleanup_pulse_V"], dip_depth_A=lim["cleanup_dip_A"][0])
    return P("ask_operator", "ladder and today's clean-up budget exhausted.")


SCHEMA_HINT = {
    "action": "|".join(ACTIONS),
    "parameters": {"dip_depth_A": "float, positive depth", "contact_bias_V": "float", "pulse_V": "float",
                   "wait_min": "float",
                   "center_xy_A": "[x, y] ABSOLUTE world A, copy 'xy' from sample_map (rescan_patch)",
                   "target_xy_A": "[x, y] ABSOLUTE world A, copy 'xy' from sample_map (move_tip_to_candidate)",
                   "range_A": "patch size A (rescan_patch)", "points": "pixels per line (rescan_patch)"},
    "reason": "short, specific", "evidence": ["facts from the context you relied on"],
    "expected_observation": "what the next measurement should show", "risk": "low|medium|high",
    "confidence": "0..1",
}


def build_prompt(ctx):
    sc = read_text("scenarios", ctx["scenario"] + ".md")
    try:
        import spm_goals
        kn = spm_goals.knowledge_text("compact", rules=False, max_chars=6000)
    except Exception:
        kn = ""
    return ("# Instructions\n" + read_text("instructions.md") + "\n\n# Memory\n" + read_text("memory.md") +
            ("\n\n# Background knowledge (key points)\n" + kn if kn else "") +
            "\n\n# Scenario\n" + sc + "\n\n# Current context (JSON)\n" + json.dumps(ctx, default=str) +
            "\n\n# Answer\nReturn ONE JSON object with exactly these keys: " + json.dumps(SCHEMA_HINT) +
            "\nNo text outside the JSON.")


def ollama_policy(ctx, model=None, host=None, timeout=600, cpu_only=True, threads=6, num_ctx=8192):
    cfg = {}
    try:
        cfg = json.load(open(os.path.join(HERE, "local_microscope_copilot_config.json")))
    except Exception:
        pass
    host = host or cfg.get("ollama_host") or "http://127.0.0.1:11434"
    if not model:
        # only models that are actually installed: configured agent_model, then gemma3:12b, then the chat model
        try:
            with urllib.request.urlopen(host.rstrip("/") + "/api/tags", timeout=5) as r:
                installed = [m["name"] for m in json.loads(r.read().decode()).get("models", [])]
        except Exception:
            installed = []
        for cand in (cfg.get("agent_model"), "gemma3:12b", cfg.get("model")):
            if cand and cand in installed:
                model = cand
                break
        if not model:
            raise RuntimeError(f"no suitable Ollama model installed (installed: {installed or 'none'}); "
                               f"set 'agent_model' in local_microscope_copilot_config.json")
    # guarded defaults for running next to the live gxsm4: CPU only (the GPU renders gxsm4's GL views),
    # limited threads, small context, model unloaded right after the answer
    opts = {"temperature": 0.1, "num_ctx": num_ctx, "num_thread": threads}
    if cpu_only:
        opts["num_gpu"] = 0
    body = {"model": model, "stream": False, "format": "json", "options": opts, "keep_alive": 0,
            "messages": [{"role": "user", "content": build_prompt(ctx)}]}
    req = urllib.request.Request(host.rstrip("/") + "/api/chat", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            resp = json.loads(r.read().decode())
    except Exception as e:
        raise RuntimeError(f"Ollama model '{model}': {e}")
    txt = (resp.get("message") or {}).get("content", "")
    try:
        prop = json.loads(txt)
    except Exception:
        prop = {"action": "invalid", "raw": txt[:500]}
    prop["_backend"] = f"ollama:{model}"
    prop["_latency_s"] = round(time.time() - t0, 1)
    return prop


def propose(ctx, backend="baseline", **kw):
    if backend == "baseline":
        p = baseline_policy(ctx)
        p["_backend"] = "baseline"
        return p
    if backend == "ollama":
        return ollama_policy(ctx, **kw)
    if backend == "online":
        return {"action": "invalid", "reason": "online backend not wired yet (Foundry access pending)",
                "_backend": "online"}
    raise ValueError(backend)


# --------------------------------------------------------------------------------------------- validation
def scenario_actions(scenario):
    txt = read_text("scenarios", scenario + ".md")
    for l in txt.splitlines():
        if l.strip().lower().startswith("- allowed actions:"):
            return [a.strip(" .") for a in l.split(":", 1)[1].split(",")]
    return list(ACTIONS)


def validate(prop, ctx, site_xy=None):
    """returns (ok, problems, needs_operator_approval). site_xy: planned dip position (world A) if known."""
    lim, problems, approval = ctx["limits"], [], False
    a = prop.get("action")
    par = prop.get("parameters") or {}
    if a not in ACTIONS:
        return False, [f"unknown action {a!r}"], True
    if a not in scenario_actions(ctx["scenario"]) and a not in ("no_action", "ask_operator", "major_cleanup"):
        problems.append(f"action {a} not allowed in scenario {ctx['scenario']}")
    if a == "z_dip":
        d = abs(float(par.get("dip_depth_A", 0) or 0))
        cb = float(par.get("contact_bias_V", 0) or 0)
        if not (0 < d <= lim["dip_max_A"]):
            problems.append(f"dip depth {d} A outside (0, {lim['dip_max_A']}]")
        if abs(cb) > 0.05:
            problems.append(f"contact bias {cb} V != 0 is only allowed as major_cleanup")
        prev = [abs(x.get("depth_A") or 0) for x in ctx.get("actions_this_session") or [] if x.get("kind") == "z_dip"]
        if prev and d - prev[-1] > lim["dip_step_max_A"] + 0.01:
            approval = True
            problems.append(f"depth jump {prev[-1]:.0f}->{d:.0f} A exceeds {lim['dip_step_max_A']} A step: operator approval")
    if a == "move_tip_to_candidate" and not (par.get("target_xy_A") or par.get("center_xy_A") or par.get("site")):
        problems.append("move_tip_to_candidate without a target position (target_xy_A, absolute world A)")
    if a == "rescan_patch" and not (par.get("center_xy_A") and par.get("range_A")):
        problems.append("rescan_patch needs center_xy_A (absolute world A) and range_A")
    if a == "rescan_patch" and par.get("range_A") is not None:
        if not (20 <= float(par["range_A"]) <= 3000):
            problems.append(f"patch range {par['range_A']} A outside 20..3000 A")
        if int(par.get("points", 0) or 0) > 1024:
            problems.append(f"patch points {par.get('points')} > 1024")
    if a == "bias_pulse" and abs(float(par.get("pulse_V", 0) or 0)) > lim["pulse_max_V"]:
        problems.append(f"pulse {par.get('pulse_V')} V exceeds {lim['pulse_max_V']} V")
    if a == "major_cleanup":
        approval = True
        if ctx["budget"]["major_cleanups_today"] >= lim["cleanup_per_day"]:
            problems.append("major clean-up budget for today used up")
    if a in ("z_dip", "major_cleanup") and site_xy:
        dmin = O.min_distance_A(site_xy, ctx["playground"]["dip_sites"] and
                                [{"xy": s["xy"]} for s in ctx["playground"]["dip_sites"]])
        if dmin is not None and dmin < lim["spacing_dips_A"]:
            problems.append(f"planned site only {dmin} A from an earlier dip (min {lim['spacing_dips_A']} A)")
    for hf in ctx.get("hard_facts") or []:
        # PLL / dF-zero problems block everything except asking the operator; the others block tip actions
        blocks = a != "ask_operator" if hf["code"] in ("pll_unlocked", "df_zero_off") else a in TIP_ACTIONS
        if blocks:
            problems.append(f"HARD: {hf['message']} (required: {hf['safe_action']})")
    ok = not [p for p in problems if "approval" not in p]
    return ok, problems, approval


def enforce(prop, ctx, site_xy=None):
    """validate; if a hard fact blocks the proposal, return the required safe action instead (the original model
    proposal is kept under 'overridden' for the training log)"""
    ok, probs, appr = validate(prop, ctx, site_xy)
    hard = [p for p in probs if p.startswith("HARD:")]
    if hard:
        hf = (ctx.get("hard_facts") or [])[0]
        final = {"action": hf["safe_action"], "parameters": {}, "reason": hf["message"],
                 "_backend": "enforced", "overridden": {k: prop.get(k) for k in ("action", "parameters", "reason", "_backend")}}
        ok2, probs2, appr2 = validate(final, ctx, site_xy)
        return final, ok2, probs + probs2, appr2
    return prop, ok, probs, appr


def summary(ctx, prop, ok, probs, appr):
    """short human-readable report of one decision"""
    L = [f"SPM agent  {ctx['time']}  scenario {ctx['scenario']}"]
    ts, lv, th = ctx.get("tip_state"), ctx.get("live") or {}, ctx.get("thermal") or {}
    if ts:
        L.append(f"  tip (scan {ts['scan']}, {ts.get('age_min')} min ago): base dF {ts.get('base_dF_Hz')} Hz"
                 f" @ {ts.get('ampl_set_mV')} mV"
                 + (", double tip" if ts.get("double_tip") else "") + (", unstable" if ts.get("unstable") else ""))
    else:
        L.append("  tip: no reference-gap measurement found")
    if lv.get("available"):
        L.append(f"  live: {lv['bias_V']*1000:.0f} mV, {lv['current_pA']:.1f} pA, dF {lv['dF_Hz']} Hz"
                 + (" (at reference gap)" if lv.get("at_ref_gap") else " (not at reference gap)")
                 + (" -- dF FROZEN" if lv.get("dF_frozen") else ""))
    if th:
        L.append(f"  head: {th.get('T_head_K')} K ({th.get('above_base_K'):+} K vs base)")
    acts = ctx.get("actions_this_session") or []
    if acts:
        L.append("  recent tip actions: " + ", ".join(f"{x['kind']} {abs(x.get('depth_A') or 0):.0f}A" for x in acts[-4:]))
    sc = ctx.get("similar_past_cases") or {}
    if sc.get("n"):
        L.append(f"  similar past cases ({sc['n']}): " + ", ".join(
            f"{k}: {v['improved']}/{v['n']} improved" for k, v in sc["by_depth"].items()))
    sm = ctx.get("sample_map") or {}
    if sm.get("counts") is not None:
        L.append(f"  map ({sm.get('name')}, {sm.get('pixel_A')} A/px): " +
                 (", ".join(f"{v} {k}" for k, v in sm["counts"].items()) or "no features")
                 + ("  [HAZARDS: " + "; ".join(f"{h['height_A']} A high at {h['xy']}" for h in sm.get("hazards") or [])
                    + "]" if sm.get("hazards") else "")
                 + (f"; {len(sm.get('clean_sites') or [])} clean sites" if sm.get("clean_sites") else ""))
    if ctx.get("objects"):
        L.append("  objects: " + "; ".join(f"#{o['rank']} {o['kind']} {o['length_A']:.0f}A"
                                         + (" edge" if o.get("at_edge") else "")
                                         + (" STEP" if (o.get("near_step_A") or 999) < 30 else "")
                                         for o in ctx["objects"]))
    if ctx.get("explored_frames"):
        L.append(f"  explored frames (6 h): {len(ctx['explored_frames'])}")
    for hf in ctx.get("hard_facts") or []:
        L.append(f"  HARD FACT: {hf['message']}")
    L.append("")
    L.append(f"  PROPOSAL: {prop.get('action')} {json.dumps(prop.get('parameters') or {})}   [{prop.get('_backend')}]")
    par = prop.get("parameters") or {}
    tgt = par.get("center_xy_A") or par.get("target_xy_A")
    fr = (sm.get("frame") or {})
    if tgt and fr.get("offset_A"):
        from microscope_coordinates import ScanGeometry
        g = ScanGeometry.from_settings({"RangeX": fr["range_A"][0], "RangeY": fr["range_A"][1], "PointsX": fr["px"][0],
                                        "PointsY": fr["px"][1], "OffsetX": fr["offset_A"][0],
                                        "OffsetY": fr["offset_A"][1], "Rotation": fr["alpha_deg"]})
        l = g.world_to_local(*tgt)
        L.append(f"  target:   world ({tgt[0]:.1f}, {tgt[1]:.1f}) A = local ScanX/ScanY ({l.x_A:.1f}, {l.y_A:.1f}) A "
                 f"in {sm.get('name')}")
    L.append(f"  reason:   {prop.get('reason')}")
    if prop.get("overridden"):
        o = prop["overridden"]
        L.append(f"  (model proposed {o.get('action')} -- overridden by hard facts)")
    L.append(f"  valid: {ok}" + ("   needs operator approval" if appr else "")
             + ("" if not probs else "   problems: " + "; ".join(probs)))
    return "\n".join(L)


# --------------------------------------------------------------------------------------------- replay
def replay(folder, since=None, until=None, backend="baseline", scenario="tip_tune_metal", out=None, **kw):
    scans, gvps = O.session_index(folder, since_t=since, until_t=until)
    acts = [g for g in gvps if g.get("kind") in ("z_dip", "bias_pulse") and (not since or g["t"] >= since)
            and (not until or g["t"] <= until)]
    rows = []
    for g in acts:
        ctx = build_context(folder, g["t"] - 1, scenario=scenario, scans=scans, gvps=gvps, mode="replay")
        prop = propose(ctx, backend=backend, **kw)
        prop, ok, probs, appr = enforce(prop, ctx, site_xy=g.get("world_xy_A"))
        did = {"action": g["kind"], "depth_A": g.get("depth_A"), "contact_bias_V": g.get("contact_bias_V"),
               "pll_frozen": g.get("pll_frozen")}
        agree = prop.get("action") == g["kind"] or (prop.get("action") == "major_cleanup" and g["kind"] == "z_dip")
        rows.append({"t": dt.datetime.fromtimestamp(g["t"]).strftime("%m-%d %H:%M:%S"), "operator": g["name"],
                     "operator_did": did, "tip_dF_before": (ctx.get("tip_state") or {}).get("base_dF_Hz"),
                     "agent": {k: prop.get(k) for k in ("action", "parameters", "reason", "_backend")},
                     "agree_kind": agree, "valid": ok, "problems": probs,
                     "site_min_dist_A": O.min_distance_A(g.get("world_xy_A"),
                                                         [{"xy": s["xy"]} for s in ctx["playground"]["dip_sites"]])})
    if out:
        with open(out, "w") as f:
            json.dump(rows, f, indent=1, default=str)
    return rows


def _ts(s):
    return dt.datetime.strptime(s, "%Y-%m-%d %H:%M").timestamp() if s else None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["replay", "propose", "prompt"])
    ap.add_argument("folder")
    ap.add_argument("--since"); ap.add_argument("--until")
    ap.add_argument("--backend", default="baseline", choices=["baseline", "ollama", "online"])
    ap.add_argument("--model")
    ap.add_argument("--goal", default="", help="propose: operator goal/hint, e.g. 'candidate 2' or 'target 1925 -263'")
    ap.add_argument("--json", action="store_true", help="propose: print the full JSON (context + proposal)")
    ap.add_argument("--live", action="store_true", help="propose: add live monitor values (read-only SHM, ~2.5 s)")
    ap.add_argument("--gpu", action="store_true", help="ollama: allow GPU offload (default: CPU only, GPU stays with gxsm4)")
    ap.add_argument("--scenario", default="tip_tune_metal")
    ap.add_argument("--out")
    a = ap.parse_args()
    kw = {}
    if a.backend == "ollama":
        if a.model:
            kw["model"] = a.model
        kw["cpu_only"] = not a.gpu
    if a.cmd == "replay":
        rows = replay(a.folder, _ts(a.since), _ts(a.until), a.backend, a.scenario, a.out, **kw)
        for r in rows:
            ag = r["agent"]
            print(f"{r['t']} {r['operator']:28s} did {r['operator_did']['action']:10s} "
                  f"{(r['operator_did']['depth_A'] or 0):6.1f}A | tip {r['tip_dF_before']} Hz | agent: {ag['action']} "
                  f"{json.dumps(ag['parameters'] or {})} -- {ag['reason']}"
                  + ("" if r["valid"] else f" [INVALID: {'; '.join(r['problems'])}]")
                  + (f" | site {r['site_min_dist_A']} A from earlier dip" if r["site_min_dist_A"] is not None else ""))
        n = len(rows)
        print(f"\n{n} operator tip actions; agent proposed the same kind in "
              f"{sum(r['agree_kind'] for r in rows)}/{n}")
    else:
        t = _ts(a.until) or time.time()
        ctx = build_context(a.folder, t, scenario=a.scenario, mode="propose", live=a.live)
        if a.goal:
            ctx["operator_goal"] = a.goal
        if a.cmd == "prompt":
            print(build_prompt(ctx)); return
        prop = propose(ctx, backend=a.backend, **kw)
        prop, ok, probs, appr = enforce(prop, ctx)
        if a.json:
            print(json.dumps({"context": ctx, "proposal": prop, "valid": ok, "problems": probs,
                              "needs_operator_approval": appr}, indent=1, default=str))
        else:
            print(summary(ctx, prop, ok, probs, appr))


if __name__ == "__main__":
    main()
