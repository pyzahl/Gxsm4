#!/usr/bin/env python3
"""Scan geometry and speed policy for agent scans (operator rules, 2026-12-08).

STM (feedback on):  range up to 4000 A (long), pixel >= 0.7 A (finer is hardly useful in STM -- that needs AFM),
                    coarser pixels for big maps; speed by purpose: quick check / overview 2..3 lines/s, good-quality
                    scan ~1 line/s (operator, 2026-12-08); at most 700 A/s.
AFM (constant height): pixel 0.15 A quick view, 0.12..0.10 A for nice images; speed 20 A/s fast, 15 A/s normally
                    fine, down to 8 A/s (very slow) in noisy conditions (operator, 2026-12-11).
Points follow from range / pixel. Every agent scan goes through scan_setup(); plans may ask, the policy clamps.
"""
STM_RANGE_MAX_A = 4000.0
STM_PIXEL_MIN_A = 0.7          # FINE_STM_PX: the finest useful STM pixel; 'fine zoom' tests use <= FINE_STM_PX + 0.05
FINE_STM_PX = 0.7
STM_SPEED_MAX_A_S = 700.0
STM_LINES_PER_S = {"quick": 2.5, "quality": 1.0}   # operator: quick check / overview 2..3 lines/s, good quality ~1
STM_LINES_PER_S_RANGE = (0.5, 3.0)
AFM_PIXEL = {"quick": 0.15, "nice": 0.12, "best": 0.10}
AFM_SPEED = {"quick": 20.0, "nice": 15.0, "best": 12.0, "noisy": 8.0}
POINTS_MAX = 4096


def fine_enough(pixel_A):
    """a 'fine STM zoom' in the sense of the plan tests

    Args:
        pixel_A (float | None): pixel size in A.

    Returns:
        bool: True if pixel_A <= FINE_STM_PX + 0.05 (0.75 A); False for None.
    """
    return pixel_A is not None and float(pixel_A) <= FINE_STM_PX + 0.05


def scan_setup(range_A, pixel_A=None, mode="stm", quality="quick", lines_per_s=None):
    """quality: 'quick' (check, overview, map, tip check) or 'quality' (zoom images to judge); AFM: quick/nice/best

    Compute the clamped scan geometry and speed for an agent scan. STM: range <= 4000 A, pixel >= 0.7 A
    (default range/400), speed = range * lines/s (clamped to 0.5..3 lines/s and <= 700 A/s). AFM: pixel
    0.08..0.2 A, speed from AFM_SPEED. Points are capped at POINTS_MAX and at least 32.

    Args:
        range_A (float): requested frame size in A.
        pixel_A (float | None, optional): requested pixel size in A; None for the policy default. Defaults to None.
        mode (str, optional): "stm" or "afm". Defaults to "stm".
        quality (str, optional): STM "quick" or "quality"; AFM "quick", "nice", "best" (or "noisy" speed).
            Defaults to "quick".
        lines_per_s (float | None, optional): STM line rate override in lines/s. Defaults to None.

    Returns:
        dict: "range_A" (float, A), "pixel_A" (float, A), "points" (int), "speed_A_s" (float, A/s),
        "line_time_s" (float, s, forward line), "total_min" (float, min, forward + return for all lines),
        "mode" (str), "notes" (list[str], clamping notes).
    """
    """-> {range_A, pixel_A, points, speed_A_s, line_time_s, total_min, notes}"""
    notes = []
    r = float(range_A)
    if mode == "afm":
        px = float(pixel_A) if pixel_A else AFM_PIXEL.get(quality, 0.15)
        px = min(max(px, 0.08), 0.2)
        v = AFM_SPEED.get(quality, 20.0)
    else:
        if r > STM_RANGE_MAX_A:
            notes.append(f"range {r:.0f} -> {STM_RANGE_MAX_A:.0f} A (max)")
            r = STM_RANGE_MAX_A
        px = float(pixel_A) if pixel_A else max(STM_PIXEL_MIN_A, r / 400.0)
        if px < STM_PIXEL_MIN_A:
            notes.append(f"pixel {px:.2f} -> {STM_PIXEL_MIN_A} A (finer is hardly useful in STM; that needs AFM)")
            px = STM_PIXEL_MIN_A
        lps = float(lines_per_s or STM_LINES_PER_S.get(quality, STM_LINES_PER_S["quick"]))
        lps = min(max(lps, STM_LINES_PER_S_RANGE[0]), STM_LINES_PER_S_RANGE[1])
        v = min(STM_SPEED_MAX_A_S, r * lps)
    pts = int(round(r / px))
    if pts > POINTS_MAX:
        px = r / POINTS_MAX
        pts = POINTS_MAX
        notes.append(f"points capped at {POINTS_MAX}")
    pts = max(32, pts)
    line_t = r / v                                  # forward line; the return line takes about as long
    return {"range_A": round(r, 1), "pixel_A": round(r / pts, 3), "points": pts, "speed_A_s": round(v, 1),
            "line_time_s": round(line_t, 2), "total_min": round(2 * line_t * pts / 60.0, 1), "mode": mode,
            "notes": notes}


if __name__ == "__main__":
    for args in ((900, 2.25), (250, None), (250, None, "stm", "quality"), (150, None), (4000, 8), (160, 0.5),
                 (60, None, "afm", "quick"),
                 (60, None, "afm", "nice")):
        print(args, scan_setup(*args))


# ---- CO pick (procedures/co_tip.md, ```co_pick block): hard limits, enforced in code (operator, 2026-12-09) ----
CO_PICK_LIMITS = {"bias_mV_abs": (20.0, 400.0), "current_pA": (0.5, 50.0), "speed_A_s": (10.0, 700.0)}
CO_PICK_DEFAULTS = {"bias_mV": 100.0, "current_pA": 10.0, "speed_A_s": 380.0, "range_A": 400.0, "pixel_A": 1.0,
                    "scans_before_asking": 6, "repeats_per_area": 3}


def parse_co_pick(md_text):
    """the ```co_pick block(s) of co_tip.md text -> dict (key: value per line, '#' comments)

    Args:
        md_text (str | None): Markdown text of procedures/co_tip.md.

    Returns:
        dict: key -> value (float if numeric, else str), e.g. "bias_mV", "current_pA", "speed_A_s",
        "range_A", "pixel_A", "scans_before_asking", "repeats_per_area".
    """
    out = {}
    blk = False
    for ln in (md_text or "").splitlines():
        t = ln.strip()
        if t.startswith("```"):
            blk = t[3:].strip().lower() == "co_pick" if not blk else False
            continue
        if blk and ":" in t and not t.startswith("#"):
            k, v = t.split(":", 1)
            v = v.split("#", 1)[0].strip()
            try:
                out[k.strip()] = float(v)
            except ValueError:
                out[k.strip()] = v
    return out


def check_co_pick(P):
    """hard limits -- returns a list of violations (empty = ok). Values are never clamped silently.

    Args:
        P (dict): CO pick parameters with "bias_mV" (mV), "current_pA" (pA), "speed_A_s" (A/s),
            "pixel_A" (A) and "range_A" (A).

    Returns:
        list[str]: human-readable limit violations; empty if all values are within CO_PICK_LIMITS.

    Raises:
        KeyError: if a required parameter is missing.
    """
    L, bad = CO_PICK_LIMITS, []
    b, c, v = abs(float(P["bias_mV"])), float(P["current_pA"]), float(P["speed_A_s"])
    if not L["bias_mV_abs"][0] <= b <= L["bias_mV_abs"][1]:
        bad.append(f"bias {P['bias_mV']} mV outside |{L['bias_mV_abs'][0]:.0f}..{L['bias_mV_abs'][1]:.0f}| mV")
    if not L["current_pA"][0] <= c <= L["current_pA"][1]:
        bad.append(f"current {c} pA outside {L['current_pA'][0]}..{L['current_pA'][1]:.0f} pA")
    if not L["speed_A_s"][0] <= v <= L["speed_A_s"][1]:
        bad.append(f"scan speed {v} A/s outside {L['speed_A_s'][0]:.0f}..{L['speed_A_s'][1]:.0f} A/s")
    if float(P["pixel_A"]) < STM_PIXEL_MIN_A:
        bad.append(f"pixel {P['pixel_A']} A below {STM_PIXEL_MIN_A} A")
    if float(P["range_A"]) > STM_RANGE_MAX_A or float(P["range_A"]) < 50:
        bad.append(f"range {P['range_A']} A outside 50..{STM_RANGE_MAX_A:.0f} A")
    return bad


# ---- CO pick escalation rules (```co_pick_if_no_pickup block of co_tip.md) ----
# one rule per line:  every|after <n> scans: <action>
#   tip_tune <depth> A [at <bias> mV]   Z-dip on clean ground (reconfigure the apex, also with a good dF)
#   bias <mV> mV | current <pA> pA       change the pickup gap for the following scans (hard limits apply)
#   ask_operator                         stop and ask
#   pulse <V> V                          bias pulse (GVP 'bias pulse', relative dU) on clean ground, |V| <= 4
#   afm_test [<x> Hz]                    short constant-height AFM test on a homogeneous molecule (decides whether
#                                        the tip is CO), only with base dF better than -x Hz (default 3.5)
CO_DIP_MAX_A = 20.0
CO_PULSE_MAX_V = 4.0           # hard limit (operator, 2026-12-09); also the controller's Level-1 GVP limit
CO_PULSE_AUTO_V = 2.0          # up to this |V| the pulse runs with 'Auto-approve dips', above: your click
CO_AFM_TEST_DF_HZ = 3.5        # afm_test default: base dF must be better than -3.5 Hz (operator: "sub 3..4 Hz")
CO_AFM_TEST_DF_RANGE = (0.5, 5.0)


def parse_co_rules(md_text):
    """Parse the ```co_pick_if_no_pickup escalation rules of co_tip.md.

    Rule syntax per line: "every|after <n> scans: <action>", actions tip_tune, bias, current, pulse, afm_test,
    ask_operator (see the comment block above).

    Args:
        md_text (str | None): Markdown text of procedures/co_tip.md.

    Returns:
        tuple: (rules, bad) -- rules (list[dict]): "when" ("every"/"after"), "n" (int >= 1), "text" (str),
        "action" (str) plus action fields "depth_A" (A) and "bias_mV" (mV) for tip_tune, "value" (mV or pA)
        for bias/current, "pulse_V" (V) for pulse, "df_max_Hz" (Hz) for afm_test; bad (list[str]):
        lines that were not understood.
    """
    import re
    rules, bad, blk = [], [], False
    for ln in (md_text or "").splitlines():
        t = ln.strip()
        if t.startswith("```"):
            blk = t[3:].strip().lower() == "co_pick_if_no_pickup" if not blk else False
            continue
        if not blk or not t or t.startswith("#"):
            continue
        t = t.split("#", 1)[0].strip().lower()
        m = re.match(r"^(every|after)\s+(\d+)\s+scans?\s*:\s*(.+)$", t)
        if not m:
            bad.append(f"not understood: '{t}'")
            continue
        when, n, act = m.group(1), int(m.group(2)), m.group(3).strip()
        r = {"when": when, "n": max(1, n), "text": t}
        a = re.match(r"^tip_tune\s+([\d.]+)\s*a(?:\s+at\s+(-?[\d.]+)\s*mv)?$", act)
        g = re.match(r"^(bias|current)\s+(-?[\d.]+)\s*(mv|pa)$", act)
        pu = re.match(r"^pulse\s+([-+]?[\d.]+)\s*v$", act)
        at = re.match(r"^afm_test(?:\s+([\d.]+)\s*hz)?$", act)
        if a:
            r.update(action="tip_tune", depth_A=float(a.group(1)), bias_mV=float(a.group(2) or 0.0))
        elif g:
            r.update(action=g.group(1), value=float(g.group(2)))
        elif pu:
            r.update(action="pulse", pulse_V=float(pu.group(1)))
        elif at:
            r.update(action="afm_test", df_max_Hz=float(at.group(1) or CO_AFM_TEST_DF_HZ))
        elif act in ("ask_operator", "ask"):
            r.update(action="ask_operator")
        else:
            bad.append(f"unknown action: '{act}'")
            continue
        rules.append(r)
    return rules, bad


def check_co_rule(r):
    """hard limits for a rule; [] = ok

    Args:
        r (dict): rule from parse_co_rules().

    Returns:
        list[str]: limit violations (dip depth, dip bias, pulse voltage, afm_test dF limit, bias, current);
        empty if ok.
    """
    L = CO_PICK_LIMITS
    if r["action"] == "tip_tune":
        out = []
        if not 0 < r["depth_A"] <= CO_DIP_MAX_A:
            out.append(f"dip depth {r['depth_A']} A outside 0..{CO_DIP_MAX_A:.0f} A")
        if abs(r["bias_mV"]) > L["bias_mV_abs"][1]:
            out.append(f"dip bias {r['bias_mV']} mV above |{L['bias_mV_abs'][1]:.0f}| mV")
        return out
    if r["action"] == "pulse" and not 0 < abs(r["pulse_V"]) <= CO_PULSE_MAX_V:
        return [f"pulse {r['pulse_V']} V outside 0..+-{CO_PULSE_MAX_V:.0f} V"]
    if r["action"] == "afm_test" and not CO_AFM_TEST_DF_RANGE[0] <= r["df_max_Hz"] <= CO_AFM_TEST_DF_RANGE[1]:
        return [f"afm_test dF limit {r['df_max_Hz']} Hz outside {CO_AFM_TEST_DF_RANGE[0]}..{CO_AFM_TEST_DF_RANGE[1]} Hz"]
    if r["action"] == "bias" and not L["bias_mV_abs"][0] <= abs(r["value"]) <= L["bias_mV_abs"][1]:
        return [f"bias {r['value']} mV outside |{L['bias_mV_abs'][0]:.0f}..{L['bias_mV_abs'][1]:.0f}| mV"]
    if r["action"] == "current" and not L["current_pA"][0] <= r["value"] <= L["current_pA"][1]:
        return [f"current {r['value']} pA outside {L['current_pA'][0]}..{L['current_pA'][1]:.0f} pA"]
    return []
