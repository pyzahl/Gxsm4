#!/usr/bin/env python3
"""Take the GXSM4 manual screenshots automatically (run before each release).

Talks to a running gxsm4 over the PySHM bridge (pyremote-tools/local_microscope_copilot/gxsm4process.py) and
uses the read-only gxsm.screenshot_window() / gxsm.list_windows() calls (gxsm4 from 2026-12-22 on). Capturing
only renders a window's widgets into a PNG: it changes no instrument or GUI state, so shots WITHOUT setup steps
may run on a live instrument gxsm4 (real data makes the best examples).

Shots whose setup contains acting steps (action / set / load) change gxsm4 state. They run only when the
connected gxsm4 uses the SPM simulator HwI (Hardware/Card = SPM-SIM:SPM), or with --force on a system without an
instrument; otherwise they are skipped and reported.

Usage:
    take_screenshots.py [--list screenshots.json] [--only NAME ...] [--force]
    take_screenshots.py --windows        # print the visible window titles (to write new shot entries)
    take_screenshots.py --all-visible    # capture every visible window into figures/live/ (read-only)
    take_screenshots.py --all-visible --missing   # only the windows that have no image yet
    take_screenshots.py --window '^RP-SPM Control' --name rp-spm-control-gvp   # one window, own name (per tab)
Writes docs/manual/figures/<dir>/<name>.png, figures/screenshots_manifest.json (sha256 per image) and
figures/contact_sheet.html; prints which images are new or changed since the last run.
Calls are paced (--pause, default 1 s between captures), never a burst.
"""
import argparse
import hashlib
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
MAN = os.path.normpath(os.path.join(HERE, ".."))
REPO = os.path.normpath(os.path.join(MAN, "..", ".."))
sys.path.insert(0, os.path.join(REPO, "pyremote-tools", "local_microscope_copilot"))


def sha(path):
    """sha256 of a file (hex), None if missing."""
    try:
        return hashlib.sha256(open(path, "rb").read()).hexdigest()
    except OSError:
        return None


def is_simulator(gx):
    """True if the connected gxsm4 runs the SPM simulator HwI (its data sources: I-Tunnel, dFreq)."""
    info = gx.chinfo(-1) if hasattr(gx, "chinfo") else None
    names = {d.get("source") for d in info or [] if isinstance(d, dict)}
    return "I-Tunnel" in names or "dFreq" in names


def run_setup(gx, steps):
    """Execute the setup steps of one shot (see screenshots.json 'comment')."""
    for st in steps or []:
        if "action" in st:
            gx.action(st["action"])
        elif "set" in st:
            gx.set(st["set"][0], str(st["set"][1]))
        elif "load" in st:
            gx.load(int(st["load"][0]), os.path.join(MAN, "demo-data", st["load"][1]))
        elif "sleep" in st:
            time.sleep(float(st["sleep"]))


ACTING_STEPS = ("action", "set", "load")


def acts(shot):
    """True if the shot's setup changes gxsm4 state (anything but sleep)."""
    return any(k in st for st in shot.get("setup") or [] for k in ACTING_STEPS)


def slug(title):
    """File name for a window title."""
    return re.sub(r"[^A-Za-z0-9]+", "-", title).strip("-").lower() or "window"


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--list", default=os.path.join(MAN, "screenshots.json"))
    ap.add_argument("--only", nargs="*", help="take only these shot names")
    ap.add_argument("--force", action="store_true",
                    help="run acting setup steps even if the gxsm4 does not look like the simulator (no instrument!)")
    ap.add_argument("--windows", action="store_true", help="only print the visible window titles")
    ap.add_argument("--all-visible", action="store_true", help="capture every visible window into figures/live/")
    ap.add_argument("--window", help="capture one window (title regex) ...")
    ap.add_argument("--name", help="... as figures/live/NAME.png (e.g. one image per notebook tab)")
    ap.add_argument("--missing", action="store_true", help="with --all-visible: only windows without an image yet")
    ap.add_argument("--pause", type=float, default=1.0, help="seconds between captures (default 1)")
    a = ap.parse_args()
    cfg = json.load(open(a.list))
    d = cfg.get("defaults", {})
    import gxsm4process
    gx = gxsm4process.gxsm_process()
    titles = gx.list_windows()
    if titles is None:
        sys.exit("this gxsm4 has no gxsm.list_windows / screenshot_window (needs gxsm4 from 2026-12-22 on)")
    if a.windows:
        print("\n".join(titles))
        return
    print("visible windows:", titles)

    if a.window:
        shots = [{"name": a.name or slug(a.window), "dir": "live", "window": a.window, "setup": []}]
    elif a.all_visible:
        shots = [{"name": slug(t), "dir": "live", "window": "^" + re.escape(t) + "$", "setup": []} for t in titles]
        if a.missing:
            shots = [s for s in shots if not os.path.exists(os.path.join(MAN, "figures", "live", s["name"] + ".png"))]
            print("missing:", [s["name"] for s in shots])
    else:
        shots = [s for s in cfg["shots"] if not a.only or s["name"] in a.only]
    sim = None
    if any(acts(s) for s in shots):
        time.sleep(a.pause)
        sim = a.force or is_simulator(gx)

    man_path = os.path.join(MAN, "figures", "screenshots_manifest.json")
    old = json.load(open(man_path)) if os.path.exists(man_path) else {}
    new, report = {}, []
    for shot in shots:
        sub = shot.get("dir", d.get("dir", "auto"))
        key = f"{sub}/{shot['name']}"
        if acts(shot) and not sim:
            report.append(f"SKIPPED {key}: setup acts on gxsm4, runs only on the simulator (or --force without instrument)")
            continue
        out = os.path.join(MAN, "figures", sub, shot["name"] + ".png")
        os.makedirs(os.path.dirname(out), exist_ok=True)
        run_setup(gx, shot.get("setup"))
        time.sleep(max(a.pause, float(shot.get("settle_s", d.get("settle_s", 1.0)))))
        r = gx.screenshot_window(shot["window"], out, float(shot.get("scale", d.get("scale", 1.0))))
        if r != 0:
            report.append(f"FAILED  {key}: screenshot_window returned {r}")
            continue
        new[key] = sha(out)
        report.append(("NEW     " if key not in old else "CHANGED " if old[key] != new[key] else "same    ") + key)
    merged = dict(old, **new)
    json.dump(merged, open(man_path, "w"), indent=1, sort_keys=True)
    with open(os.path.join(MAN, "figures", "contact_sheet.html"), "w") as f:
        f.write("<html><body style='font-family:sans-serif'><h2>GXSM4 manual screenshots</h2>\n")
        for k in sorted(merged):
            f.write(f"<figure style='display:inline-block;margin:8px'><img src='{k}.png' style='max-width:420px;"
                    f"border:1px solid #ccc'><figcaption>{k}</figcaption></figure>\n")
        f.write("</body></html>\n")
    print("\n".join(report))


if __name__ == "__main__":
    main()
