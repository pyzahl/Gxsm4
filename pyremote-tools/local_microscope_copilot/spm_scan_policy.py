#!/usr/bin/env python3
"""Scan geometry and speed policy for agent scans (operator rules, 2026-12-08).

STM (feedback on):  range up to 4000 A (long), pixel >= 0.7 A (finer is hardly useful in STM -- that needs AFM),
                    coarser pixels for big maps; speed by the rule of thumb 1..3 lines/s for this instrument, at most
                    700 A/s for large scans.
AFM (constant height): pixel 0.15 A quick view, 0.12..0.10 A for nice images; speed 20 A/s quick start, 15 A/s or
                    less for nice images.
Points follow from range / pixel. Every agent scan goes through scan_setup(); plans may ask, the policy clamps.
"""
STM_RANGE_MAX_A = 4000.0
STM_PIXEL_MIN_A = 0.7          # FINE_STM_PX: the finest useful STM pixel; 'fine zoom' tests use <= FINE_STM_PX + 0.05
FINE_STM_PX = 0.7
STM_SPEED_MAX_A_S = 700.0
STM_LINES_PER_S = 2.0          # within the 1..3 lines/s rule of thumb
STM_LINES_PER_S_RANGE = (1.0, 3.0)
AFM_PIXEL = {"quick": 0.15, "nice": 0.12, "best": 0.10}
AFM_SPEED = {"quick": 20.0, "nice": 15.0, "best": 12.0}
POINTS_MAX = 4096


def fine_enough(pixel_A):
    """a 'fine STM zoom' in the sense of the plan tests"""
    return pixel_A is not None and float(pixel_A) <= FINE_STM_PX + 0.05


def scan_setup(range_A, pixel_A=None, mode="stm", quality="quick", lines_per_s=None):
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
        lps = float(lines_per_s or STM_LINES_PER_S)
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
    for args in ((900, 2.25), (250, None), (150, None), (4000, 8), (160, 0.5), (60, None, "afm", "quick"),
                 (60, None, "afm", "nice")):
        print(args, scan_setup(*args))
