#!/usr/bin/env python3
"""Exploration and navigation for the SPM agent: mapping the unexplored area.

Works on the frames a goal has seen (agent/goals/<goal>/state.json: frames with offset, range, pixel size),
plus hazards, dip sites and candidates. Deterministic; no instrument access.

  coverage grid   world plane cut into cells of half a survey frame. A cell is explored when a frame at survey
                  quality (pixel <= survey_px_max) covers its centre. Zooms do not explore (they look closely at
                  something already found) -- they are kept separately.
  reachable       a survey frame centred on the cell must fit inside the piezo offset range (+-2500 A,
                  LandscapeNavigationController.CURRENT_OFFSET_REACHABLE_A).
  frontier        unexplored, reachable cells next to explored ones (or anywhere reachable if nothing is
                  explored yet).
  next frame      the frontier cell with the best score:
                    + promise: ribbons / candidates found in the explored cells around it (features cluster)
                    - travel: distance from the current position (big offset jumps -> creep and drift)
                    - hazards inside the frame (tall clusters: tip risk), - dip sites (Au mounds; tip-tune area)
                    + a bit of exploration bonus for cells far from everything seen (to break out of a corner)
  zoom stack      a zoom is a child of the overview it came from; after the zoom the agent goes back to survey
                  scale around that overview -- never a 'next frame' at zoom size.
  context frame   a candidate cut by the frame edge gets a context frame (2x its length) before the fine zoom.
  exhausted       no reachable frontier cell left: the operator decides on a coarse move (never automatic).
"""
import math

REACH_A = 2500.0            # +-offset reachable with the scan piezo (microscope_actions.LandscapeNavigationController)


def site_start(st):
    """start time of the current site (coarse position). Set by the operator ('New site' / 'site starts with scan
    N'); the event log has no record of coarse moves. Without a mark: everything counts (and the GUI says so)."""
    s = st.get("sites") or []
    return s[-1]["start_t"] if s else 0.0


def _t_of(st, item):
    """time of a hazard/find: its own, else that of the scan it came from"""
    return item.get("t") or ((st.get("frames") or {}).get(item.get("scan")) or {}).get("t") or 0.0


def _frames(st, all_sites=False):
    t0 = 0.0 if all_sites else site_start(st)
    return [dict(f, name=n) for n, f in (st.get("frames") or {}).items()
            if f.get("offset_A") and f.get("range_A") and f["range_A"][0] and (f.get("t") or 0) >= t0 - 1]


def survey_params(plan_params=None):
    p = dict(plan_params or {})
    p.setdefault("range_A", 800.0)
    p.setdefault("pixel_A", 1.5)
    p.setdefault("survey_px_max", max(2.0, 1.4 * float(p["pixel_A"])))
    return p


def split_frames(st, sp):
    """survey-quality frames (explore) vs zooms (look closely); classified by range and pixel size"""
    fr = _frames(st)
    big = [f for f in fr if float(f["range_A"][0]) >= 0.45 * sp["range_A"]
           and (f.get("pixel_A") is None or f["pixel_A"] <= sp["survey_px_max"])]
    small = [f for f in fr if f not in big]
    return big, small


def _covers(f, x, y, shrink=0.0):
    ox, oy = f["offset_A"]
    rx, ry = float(f["range_A"][0]), float(f["range_A"][1] or f["range_A"][0])
    return abs(x - ox) <= rx / 2 * (1 - shrink) and abs(y - oy) <= ry / 2 * (1 - shrink)


def coverage(st, plan_params=None):
    """grid of cells (half a survey frame) over the reachable area: explored / frontier / unexplored"""
    sp = survey_params(plan_params)
    cell = sp["range_A"] / 2.0
    big, small = split_frames(st, sp)
    half = sp["range_A"] / 2.0
    n = int(math.floor((REACH_A - half) / cell))
    cells = {}
    for i in range(-n, n + 1):
        for j in range(-n, n + 1):
            x, y = i * cell, j * cell
            cells[(i, j)] = {"ij": (i, j), "xy": [x, y], "explored": any(_covers(f, x, y) for f in big),
                             "zoomed": any(_covers(f, x, y) for f in small)}
    for c in cells.values():
        i, j = c["ij"]
        nb = [cells.get((i + a, j + b)) for a in (-1, 0, 1) for b in (-1, 0, 1) if a or b]
        c["frontier"] = not c["explored"] and any(x and x["explored"] for x in nb)
    n_exp = sum(c["explored"] for c in cells.values())
    return {"cell_A": cell, "cells": cells, "survey": sp, "big": big, "small": small,
            "explored_fraction": round(n_exp / max(1, len(cells)), 3), "n_explored": n_exp,
            "n_frontier": sum(c["frontier"] for c in cells.values()), "n_cells": len(cells)}


def current_position(st):
    lf = st.get("last_frame") or {}
    return lf.get("offset_A") or [0.0, 0.0]


def parent_overview(st, sp):
    """the overview the current zoom came from: newest survey-scale frame (zoom stack, depth 1)"""
    big, _ = split_frames(st, sp)
    return max(big, key=lambda f: f.get("t") or 0) if big else None


def score_cells(st, cov, candidates=(), weights=None):
    w = {"promise": 0.6, "travel_per_1000A": 0.35, "hazard": 0.25, "hazard_cap": 0.75, "dip": 0.2, "explore": 0.15}
    w.update(weights or {})
    sp = cov["survey"]
    half = sp["range_A"] / 2.0
    pos = current_position(st)
    t0 = site_start(st)
    finds = [c["xy"] for c in candidates if (c.get("last_t") or 0) >= t0] + \
            [s["xy"] for s in st.get("singles") or [] if (s.get("t") or 0) >= t0]
    hz = [h for h in st.get("hazards") or [] if _t_of(st, h) >= t0]
    dips = [d for d in st.get("dips") or [] if (d.get("t") or 0) >= t0]
    pool = [c for c in cov["cells"].values() if c["frontier"]] or \
           ([c for c in cov["cells"].values() if not c["explored"]] if cov["n_explored"] == 0 else [])
    # damaged / buried objects of interest (tip transfer, debris): new frames keep a good distance (operator, 2026-12-08)
    damaged = [c["xy"] for c in (st.get("candidates") or {}).values() if c.get("damaged")]
    keep_out = float(w.get("damaged_keep_out_A", 300.0))       # frame edge >= 300 A from a damaged object

    def _clear(c):
        x, y = c["xy"]
        return not any(abs(dx_[0] - x) < half + keep_out and abs(dx_[1] - y) < half + keep_out for dx_ in damaged)
    pool = [c for c in pool if _clear(c)] or \
        [c for c in cov["cells"].values() if not c["explored"] and c.get("reachable", True) and _clear(c)]
    out = []
    for c in pool:
        x, y = c["xy"]
        d_travel = math.hypot(x - pos[0], y - pos[1])
        near = sum(1 for f in finds if math.hypot(f[0] - x, f[1] - y) < 1.5 * sp["range_A"])
        inside_hz = [h for h in hz if abs(h["xy"][0] - x) < half and abs(h["xy"][1] - y) < half]
        inside_dip = [d for d in dips if abs(d["xy"][0] - x) < half and abs(d["xy"][1] - y) < half]
        seen_d = min([math.hypot(f["offset_A"][0] - x, f["offset_A"][1] - y) for f in cov["big"]] or [0])
        parts = {"promise": w["promise"] * math.log1p(near),
                 "travel": -w["travel_per_1000A"] * d_travel / 1000.0,
                 "hazards": -min(w["hazard_cap"], w["hazard"] * len(inside_hz)),
                 "dips": -w["dip"] * len(inside_dip),
                 "explore": w["explore"] * min(seen_d, 2 * sp["range_A"]) / sp["range_A"]}
        out.append({"xy": [round(x, 1), round(y, 1)], "ij": c["ij"], "score": round(sum(parts.values()), 3),
                    "parts": {k: round(v, 3) for k, v in parts.items()}, "finds_near": near,
                    "hazards_in_frame": len(inside_hz), "travel_A": round(d_travel)})
    out.sort(key=lambda r: -r["score"])
    return out


def next_survey_frame(st, plan_params=None, candidates=()):
    """the next scouting frame (survey scale), or exhausted"""
    cov = coverage(st, plan_params)
    sp = cov["survey"]
    if cov["n_explored"] == 0:
        # fresh site (after a hyperjump / coarse move): the first map at offset 0,0 (operator, 2026-12-08)
        return {"exhausted": False, "center_xy_A": [0.0, 0.0], "range_A": sp["range_A"], "pixel_A": sp["pixel_A"],
                "why": "new site: first map at offset 0,0", "ranked": [], "coverage": cov}
    ranked = score_cells(st, cov, candidates)
    if not ranked:
        return {"exhausted": True, "coverage": cov,
                "why": f"no reachable unexplored frame left ({cov['n_explored']}/{cov['n_cells']} cells explored within "
                       f"+-{REACH_A:.0f} A): time for a 'hyperjump' -- a coarse move to pristine, never seen area "
                       f"(operator procedure, e.g. 2 coarse steps to the right); then mark 'New site'"}
    best = ranked[0]
    if best["score"] < float((plan_params or {}).get("messy_score_min", -0.6)):
        return {"exhausted": True, "coverage": cov, "ranked": ranked[:8],
                "why": f"the reachable area is getting messy: the best unexplored frame scores {best['score']} "
                       f"({', '.join(f'{k} {v:+.2f}' for k, v in best['parts'].items())}) -- consider a 'hyperjump' "
                       f"(coarse move to pristine area, operator procedure); then mark 'New site'"}
    par = parent_overview(st, sp)
    why = (f"frontier cell {best['ij']} at ({best['xy'][0]:.0f}, {best['xy'][1]:.0f}) A: "
           f"{best['finds_near']} ribbon(s)/pair(s) found nearby, travel {best['travel_A']} A, "
           f"{best['hazards_in_frame']} known hazard(s) in the frame; score {best['score']} "
           f"({', '.join(f'{k} {v:+.2f}' for k, v in best['parts'].items())})")
    if par:
        why += f". Back to survey scale from the zoom (parent overview {par['name']})."
    return {"exhausted": False, "center_xy_A": best["xy"], "range_A": sp["range_A"], "pixel_A": sp["pixel_A"],
            "why": why, "ranked": ranked[:8], "coverage": cov}


def zoom_frame(cand, cand_state, params):
    """zoom frame for a candidate; a context frame (2x length, coarser) first if it is cut by a frame edge"""
    p = dict(params or {})
    m = float(p.get("margin_frac", 0.25))
    L = float(cand.get("length_A") or 100.0)
    edge = any(o.get("at_edge") for o in (cand_state or {}).get("obs", []))
    full = any(not o.get("at_edge") for o in (cand_state or {}).get("obs", []))
    if edge and not full:
        rng = round(min(2000.0, max(2.0 * L, 200.0)))
        return {"range_A": rng, "pixel_A": max(1.0, float(p.get("pixel_A", 0.7))), "context": True,
                "why": f"{cand['id']} was always cut by the frame edge: context frame {rng} A first to see all of it"}
    rng = round(max(float(p.get("min_range_A", 120)), L * (1 + 2 * m)))
    return {"range_A": rng, "pixel_A": max(0.7, float(p.get("pixel_A", 0.7))), "context": False,
            "why": f"zoom on {cand['id']}: {L:.0f} A + {int(m * 100)} % margin each side"}


def fits_reach(center, rng):
    return abs(center[0]) + rng / 2 <= REACH_A and abs(center[1]) + rng / 2 <= REACH_A


def plot(st, plan_params=None, candidates=(), nxt=None, out_png=None):
    """exploration map: explored cells, survey frames, zooms, hazards, dips, candidates, frontier scores, next frame"""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Rectangle
    cov = nxt["coverage"] if nxt and nxt.get("coverage") else coverage(st, plan_params)
    c_A = cov["cell_A"]
    fig, ax = plt.subplots(figsize=(6.6, 6.4), constrained_layout=True)
    ax.add_patch(Rectangle((-REACH_A, -REACH_A), 2 * REACH_A, 2 * REACH_A, fill=False, ec="#999", ls="--", lw=1))
    for c in cov["cells"].values():
        x, y = c["xy"]
        if c["explored"]:
            ax.add_patch(Rectangle((x - c_A / 2, y - c_A / 2), c_A, c_A, fc="#cfe3ff", ec="none"))
        elif c["frontier"]:
            ax.add_patch(Rectangle((x - c_A / 2, y - c_A / 2), c_A, c_A, fc="#fff1c4", ec="none"))
    for f in cov["big"]:
        ox, oy = f["offset_A"]
        r = float(f["range_A"][0])
        ax.add_patch(Rectangle((ox - r / 2, oy - r / 2), r, r, fill=False, ec="#3a6fd8", lw=0.6))
    for f in cov["small"]:
        ox, oy = f["offset_A"]
        r = float(f["range_A"][0])
        ax.add_patch(Rectangle((ox - r / 2, oy - r / 2), r, r, fill=False, ec="#2a9d4b", lw=0.9))
    t0 = site_start(st)
    for h in st.get("hazards") or []:
        if _t_of(st, h) >= t0:
            ax.plot(*h["xy"], "x", color="#d62728", ms=5)
    for d in st.get("dips") or []:
        if (d.get("t") or 0) >= t0:
            ax.plot(*d["xy"], "v", color="#ff7f0e", ms=4)
    for c in candidates:
        if (c.get("last_t") or 0) < t0:
            continue
        if c.get("status") in ("touching pair (STM)", "promising (coarse data)", "STM-supported"):
            ax.plot(*c["xy"], "o", mfc="none", mec="#7b2cbf", ms=7)
    pos = current_position(st)
    ax.plot(*pos, "*", color="black", ms=10)
    if nxt and not nxt.get("exhausted"):
        for k, r in enumerate(nxt.get("ranked") or []):
            ax.text(r["xy"][0], r["xy"][1], f"{r['score']:+.1f}", fontsize=6, ha="center", va="center",
                    color="#7a5c00" if k else "black")
        x, y = nxt["center_xy_A"]
        R = nxt["range_A"]
        ax.add_patch(Rectangle((x - R / 2, y - R / 2), R, R, fill=False, ec="black", lw=2))
        ax.annotate("next", (x, y + R / 2), ha="center", va="bottom", fontsize=8, weight="bold")
    ax.set_xlim(-REACH_A * 1.02, REACH_A * 1.02)
    ax.set_ylim(-REACH_A * 1.02, REACH_A * 1.02)
    ax.set_aspect("equal")
    import time as _t
    site = (f"site since {_t.strftime('%m-%d %H:%M', _t.localtime(t0))}" if t0 else "NO site mark: all frames count")
    ax.set_title(f"{site} -- {cov['n_explored']}/{cov['n_cells']} cells explored "
                 f"({100 * cov['explored_fraction']:.0f} %), {cov['n_frontier']} frontier\n"
                 "blue = survey frames, green = zooms, purple o = touching pairs, x = hazards, v = dips, * = now",
                 fontsize=8)
    ax.set_xlabel("world X (A)")
    ax.set_ylabel("world Y (A)")
    if out_png:
        fig.savefig(out_png, dpi=90)
    return fig
