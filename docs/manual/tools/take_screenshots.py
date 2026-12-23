#!/usr/bin/env python3
"""Take the GXSM4 manual screenshots automatically (run before each release).

Run on a SEPARATE system (or with the instrument gxsm4 stopped), with gxsm4 started on the SPM simulator hardware
interface (Preferences Hardware/Card = SPM-SIM:SPM). Talks to that gxsm4 over the PySHM bridge
(pyremote-tools/local_microscope_copilot/gxsm4process.py) and uses the read-only gxsm.screenshot_window() /
gxsm.list_windows() calls (gxsm4 from 2026-12-22 on).

Usage:
    take_screenshots.py [--list screenshots.json] [--only NAME ...] [--force]
Writes docs/manual/figures/<dir>/<name>.png, figures/screenshots_manifest.json (sha256 per image) and
figures/contact_sheet.html; prints which images are new or changed since the last run.
"""
import argparse
import hashlib
import json
import os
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


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--list", default=os.path.join(MAN, "screenshots.json"))
    ap.add_argument("--only", nargs="*", help="take only these shot names")
    ap.add_argument("--force", action="store_true", help="run even if the gxsm4 does not look like the simulator")
    a = ap.parse_args()
    cfg = json.load(open(a.list))
    d = cfg.get("defaults", {})
    import gxsm4process
    gx = gxsm4process.gxsm_process()
    if not a.force and not is_simulator(gx):
        sys.exit("refusing: the connected gxsm4 does not run the SPM simulator HwI (start a scan once, or use --force "
                 "on a system without an instrument)")
    print("visible windows:", gx.list_windows())
    man_path = os.path.join(MAN, "figures", "screenshots_manifest.json")
    old = json.load(open(man_path)) if os.path.exists(man_path) else {}
    new, report = {}, []
    for shot in cfg["shots"]:
        if a.only and shot["name"] not in a.only:
            continue
        sub = shot.get("dir", d.get("dir", "auto"))
        out = os.path.join(MAN, "figures", sub, shot["name"] + ".png")
        os.makedirs(os.path.dirname(out), exist_ok=True)
        run_setup(gx, shot.get("setup"))
        time.sleep(float(shot.get("settle_s", d.get("settle_s", 1.0))))
        r = gx.screenshot_window(shot["window"], out, float(shot.get("scale", d.get("scale", 1.0))))
        key = f"{sub}/{shot['name']}"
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
