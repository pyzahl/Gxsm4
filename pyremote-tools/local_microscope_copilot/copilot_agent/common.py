"""copilot_agent/common.py -- Shared helpers of the agent package: session folder lookup, agent knowledge files ...

Moved out of microscope_gradio_agent.py (2026-12-21 restructure)."""
import glob
import os
import re
import subprocess

import spm_agent as A

from .constants import (
    VRAM_DEV,
)


def latest_session_folder():
    """Data folder of the most recent *Save in the gxsm event logs (the running session).

    Scans all ~/Ev_*.log files (newest by mtime wins), greps their "*Save : <path>/<file> :" lines and takes the
    directory of the last one.

    Returns:
        str: absolute folder of the latest saved scan, or "" if no event log holds a *Save line.
    """
    best = (0, None)
    for f in glob.glob(os.path.expanduser("~/Ev_*.log")):
        try:
            mt = os.path.getmtime(f)
            if mt < best[0]:
                continue
            out = subprocess.run(["grep", "-a", r"\*Save :", f], capture_output=True, text=True, timeout=30,
                                 errors="replace").stdout.strip().splitlines()
            if out:
                m = re.search(r"\*Save : (\S+)/[^/ ]+ :", out[-1])
                if m and mt > best[0]:
                    best = (mt, m.group(1))
        except Exception:
            continue
    return best[1] or ""


def agent_files():
    """List the editable agent text files, relative to the agent directory (spm_agent.AGENT_DIR).

    Returns:
        list[str]: "instructions.md", "memory.md", then "knowledge/*.md", "knowledge/samples/*.md" and
        "scenarios/*.md" (each group sorted), as paths relative to AGENT_DIR.
    """
    fs = ["instructions.md", "memory.md"]
    kd = os.path.join(A.AGENT_DIR, "knowledge")
    fs += ["knowledge/" + os.path.relpath(p, kd) for p in sorted(glob.glob(os.path.join(kd, "*.md")) +
                                                                  glob.glob(os.path.join(kd, "samples", "*.md")))]
    fs += ["scenarios/" + os.path.basename(p) for p in sorted(glob.glob(os.path.join(A.AGENT_DIR, "scenarios", "*.md")))]
    return fs


def scenarios():
    """List the names of the agent scenarios (agent/scenarios/*.md without the .md suffix).

    Returns:
        list[str]: sorted scenario names, e.g. "tip_tune_metal".
    """
    return [os.path.basename(p)[:-3] for p in sorted(glob.glob(os.path.join(A.AGENT_DIR, "scenarios", "*.md")))]


def vram_used_mb():
    """Read the GPU VRAM currently in use from sysfs (VRAM_DEV/mem_info_vram_used, AMD amdgpu).

    Returns:
        int | None: used VRAM in MiB, or None if the sysfs file is missing or unreadable.
    """
    try:
        return int(open(os.path.join(VRAM_DEV, "mem_info_vram_used")).read()) // 1048576
    except Exception:
        return None


def _goal_ok(goal):
    """Tell whether a goal selection names a real goal.

    Args:
        goal (str | None): goal name from the goal dropdown; "(none)" or empty means no goal.

    Returns:
        bool: True if goal is non-empty and not "(none)".
    """
    return bool(goal) and goal != "(none)"
