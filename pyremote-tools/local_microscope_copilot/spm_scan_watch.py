#!/usr/bin/env python3
"""Scan watch for the SPM agent: watches a running scan for hazards and tip changes.

Two passive sources, no requests to gxsm4:
  1. live: the RPSPMC monitor block /dev/shm/gxsm4rpspmc_monitors (plain read-only file read, 2 Hz)
       slot 7/8/9  Z (V, value/max/min over the last stream block), slot 93 Z HV gain, dconf z-piezo-av (A/V)
       slot 10 bias (V), slot 19 current (nA), slot 43 dF (Hz), slot 51 setpoint raw (0.003331 = 10 pA)
  2. autosaves: on each new autosave of the running scan (topo file mtime) the freshly scanned rows are analysed with
     spm_observers.scan_tip_state (dF steps, trend) and feature_map (new hazards taller than 3.5 A).

Events: CURRENT (spike), Z-JUMP (> z_jump_A within 1 s), Z-LIMIT (Z piezo near its range end), dF-STEP (persisting
tip change, e.g. CO pickup/loss), dF-FROZEN (PLL unlocked?), TIP-CHANGE / NEW-HAZARD (from the autosave).
Severity: "severe" (current spike in constant height, Z limit, frozen PLL in AFM), "warn", "tip" (TIP-BLUR: tip
degrading) or "info" (CO-SIGNATURE?, AFM quality); sev_tag() gives the display label.
The watcher only reports. A protective callback (stop scan / retract) is called for severe events only if the GUI
set one -- the decision to allow that is the operator's (GUI option).

CLI test:  python3 spm_scan_watch.py [folder]   (prints events, Ctrl-C ends)
"""
import os
import struct
import subprocess
import threading
import time
from collections import deque

import recognition as REC

SHM = "/dev/shm/gxsm4rpspmc_monitors"
REF_SETPOINT_RAW = 0.003331        # 10 pA
Z_RANGE_V = 5.0                     # Z DAC range +-5 V before the HV amplifier


def z_piezo_A_per_V():
    """Z piezo sensitivity from the gxsm4 dconf settings (/org/gnome/gxsm4/inst/z-piezo-av).

    Reads the key directly, else searches a dump of /org/gnome/gxsm4/. Runs the dconf CLI (5 s timeout each).

    Returns:
        float | None: Z piezo sensitivity in A/V (before the HV gain); None if not found or not readable.
    """
    try:
        out = subprocess.run(["dconf", "read", "/org/gnome/gxsm4/inst/z-piezo-av"], capture_output=True, text=True,
                             timeout=5).stdout.strip()
        if out:
            return float(out)
        out = subprocess.run(["dconf", "dump", "/org/gnome/gxsm4/"], capture_output=True, text=True, timeout=5).stdout
        return float(out.split("z-piezo-av=")[1].split()[0])
    except Exception:
        return None


def read_monitors(zav):
    """One passive read of the RPSPMC monitor block (plain read-only file read of /dev/shm, no request to gxsm4).

    Args:
        zav (float | None): Z piezo sensitivity in A/V from z_piezo_A_per_V(); None counts as 1.0 (Z in V).

    Returns:
        dict: "t" (float, epoch s), "z_V" (V, slot 7), "z_A" (A), "zmax_A", "zmin_A" (A, max / min over the last
        stream block), "bias_V" (V), "i_pA" (pA; the monitor reads low), "dF" (Hz), "zmode" (int, Z servo mode),
        "set_pA" (pA, setpoint from the raw value, 0.003331 = 10 pA), "t_fpga" (float, FPGA time slot 0).
        Z in A = Z in V * zav * HV gain (slot 93, 1.0 if not set).

    Raises:
        OSError: the shared-memory file is missing or unreadable.
        struct.error: fewer than 808 bytes could be read.
    """
    with open(SHM, "rb") as f:
        v = struct.unpack("<101d", f.read(808))
    gz = v[93] if v[93] > 0 else 1.0
    a_per_v = (zav or 1.0) * gz
    return {"t": time.time(), "z_V": v[7], "z_A": v[7] * a_per_v, "zmax_A": v[8] * a_per_v, "zmin_A": v[9] * a_per_v,
            "bias_V": v[10], "i_pA": v[19] * 1000.0, "dF": v[43], "zmode": int(round(v[50])),
            "set_pA": v[51] / REF_SETPOINT_RAW * 10.0, "t_fpga": v[0]}


def recent_motion_in_log(window_s=8.0):
    """True if the gxsm event log shows a scan start / vector program / tip move within window_s.

    Z changes then come from moving to a new place, not from a hazard. Reads only the log tail (last 6000 bytes of
    the newest ~/Ev_*.log).

    Args:
        window_s (float, optional): look-back window in s. Defaults to 8.0.

    Returns:
        bool: True if a StartScan / ProbeVector / StopScan / Move line is time-stamped within window_s.
    """
    import glob as _g
    logs = sorted(_g.glob(os.path.expanduser("~/Ev_*.log")), key=os.path.getmtime)
    if not logs:
        return False
    p = logs[-1]
    if time.time() - os.path.getmtime(p) > window_s + 2:
        return False
    with open(p, "rb") as f:
        f.seek(max(0, os.path.getsize(p) - 6000))
        tail = f.read().decode("utf-8", "replace").splitlines()
    now = time.time()
    for ln in reversed(tail):
        if not any(k in ln for k in ("StartScan", "ProbeVector", "StopScan", "Move", "move")):
            continue
        try:
            t = time.mktime(time.strptime(ln[:24], "%a %b %d %H:%M:%S %Y"))
        except Exception:
            continue
        if now - t <= window_s:
            return True
    return False


SEV_TAGS = {"severe": "**SEVERE** ", "tip": "**TIP** ", "info": "_info_ "}


def sev_tag(ev):
    """Markdown label of an event's severity for event lists ("warn" has none).

    Args:
        ev (dict): watch event with a "severity" key ("severe" | "warn" | "tip" | "info").

    Returns:
        str: label incl. a trailing space, or "" for "warn" / unknown severities.
    """
    return SEV_TAGS.get(ev.get("severity"), "")


class ScanWatch:
    """Passive scan watcher: crash, Z jump, current and dF events from the monitors and autosaves (parameters: __init__)."""

    def __init__(self, folder=None, on_event=None, z_jump_A=4.0, current_abs_pA=90.0, dF_step_Hz=2.0,
                 period_s=0.5, autosave_check_s=20.0, repeat_s=60.0):
        """Create the watcher (not started; call start()).

        Args:
            folder (str | None, optional): session data folder with the autosaved .nc scans; None disables the autosave
                checks. Defaults to None.
            on_event (Callable[[dict], Any] | None, optional): callback for each emitted event (GUI log / protective
                action); see _emit() for the event dict. Defaults to None.
            z_jump_A (float, optional): Z change within ~1 s (or half the block span) that counts as Z-JUMP, in A.
                Defaults to 4.0.
            current_abs_pA (float, optional): absolute current above which a CURRENT spike is reported, in pA.
                Defaults to 90.0.
            dF_step_Hz (float, optional): persisting live dF change that counts as dF-STEP, in Hz. Defaults to 2.0.
            period_s (float, optional): monitor read period in s. Defaults to 0.5.
            autosave_check_s (float, optional): interval of the autosave checks in s. Defaults to 20.0.
            repeat_s (float, optional): minimum time between two events of the same kind in s. Defaults to 60.0.
        """
        self.folder = folder
        self.on_event = on_event            # callback(event dict) -- GUI log / protective action
        self.z_jump_A, self.current_abs_pA, self.dF_step_Hz = z_jump_A, current_abs_pA, dF_step_Hz
        self.period_s, self.autosave_check_s, self.repeat_s = period_s, autosave_check_s, repeat_s
        self.zav = z_piezo_A_per_V()
        self.events = deque(maxlen=200)
        self.hist = deque(maxlen=40)
        self._last_kind = {}
        self._stop = threading.Event()
        self._thread = None
        self._seen_autosave = {}            # topo file -> mtime analysed
        self._known_hazards = set()
        self.marks = {"scan": None, "items": []}  # CO signatures / blur onsets of the current scan (row marks)
        self._mark_keys = set()
        self.afm_mode = False               # set by the executor while in constant-height AFM (stricter current rule)
        self.status = "stopped"

    # ---- control ----
    def start(self):
        """Start the watch thread (no-op if it is already running).

        Returns:
            None.
        """
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="agent-scan-watch", daemon=True)
        self._thread.start()
        self.status = "watching"

    def stop(self):
        """Ask the watch thread to stop (returns at once; the thread ends within one period).

        Returns:
            None.
        """
        self._stop.set()
        self.status = "stopped"

    @property
    def running(self):
        """Whether the watch thread is alive and not asked to stop.

        Returns:
            bool: True while watching.
        """
        return bool(self._thread and self._thread.is_alive() and not self._stop.is_set())

    # ---- events ----
    def _emit(self, kind, msg, severity="warn", **data):
        """Record an event and pass it to the on_event callback (rate-limited per kind by repeat_s).

        A failing callback is recorded as an "ERR" event.

        Args:
            kind (str): event kind, e.g. "CURRENT", "Z-LIMIT", "Z-JUMP", "dF-STEP", "dF-FROZEN", "TIP-CHANGE",
                "UNSTABLE", "NEW-HAZARD", "TIP-BLUR", "CO-SIGNATURE?", "ERR".
            msg (str): human-readable message.
            severity (str, optional): "severe", "warn", "tip" or "info". Defaults to "warn".
            **data: extra event fields (e.g. i_pA, dz_A, dF_from, dF_to, scan, row, key, hazards).

        Returns:
            None. The event dict ("t" epoch s, "time" "HH:MM:SS", "kind", "severity", "msg", **data) is appended to
            self.events.
        """
        now = time.time()
        if now - self._last_kind.get(kind, 0) < self.repeat_s:
            return
        self._last_kind[kind] = now
        ev = {"t": now, "time": time.strftime("%H:%M:%S"), "kind": kind, "severity": severity, "msg": msg, **data}
        self.events.append(ev)
        if self.on_event:
            try:
                self.on_event(ev)
            except Exception as e:
                self.events.append({"t": now, "time": time.strftime("%H:%M:%S"), "kind": "ERR", "severity": "warn",
                                    "msg": f"event callback failed: {e}"})

    # ---- live checks ----
    def _check_live(self, s):
        """Live hazard rules on one monitor sample (uses the sample history self.hist).

        CURRENT: current above current_abs_pA, or above 8x setpoint and 50 pA (severe in AFM mode). Z-LIMIT: Z beyond
        90 % of the DAC range (severe). Z-JUMP: Z change over 2 samples > z_jump_A or block span > 2 z_jump_A, unless
        the event log shows recent motion. dF-STEP: median of the last 6 samples differs from the earlier 14 by more
        than dF_step_Hz. dF-FROZEN: dF unchanged over 20 samples while the FPGA time advances (severe in AFM mode).

        Args:
            s (dict): monitor sample from read_monitors() (already appended to self.hist).

        Returns:
            None.
        """
        H = self.hist
        sp = max(s["set_pA"], 1.0)
        if s["i_pA"] > self.current_abs_pA or (s["i_pA"] > 8 * sp and s["i_pA"] > 50):
            self._emit("CURRENT", f"current spike {s['i_pA']:.0f} pA (setpoint {sp:.0f} pA, bias "
                                  f"{s['bias_V']*1000:.0f} mV)", "severe" if self.afm_mode else "warn", i_pA=s["i_pA"])
        if abs(s["z_V"]) > 0.9 * Z_RANGE_V:
            self._emit("Z-LIMIT", f"Z piezo at {s['z_V']:.2f} V of +-{Z_RANGE_V:.0f} V -- near its range end", "severe")
        if len(H) >= 3:
            dz = H[-1]["z_A"] - H[-3]["z_A"]
            span = s["zmax_A"] - s["zmin_A"]
            if (abs(dz) > self.z_jump_A or span > 2 * self.z_jump_A) and not recent_motion_in_log():
                self._emit("Z-JUMP", f"Z {H[-3]['z_A']:.1f} -> {H[-1]['z_A']:.1f} A ({dz:+.1f} A in 1 s, block span "
                                     f"{span:.1f} A): hazard or tip change? (also: fly-back / tip move)", "warn", dz_A=dz)
        if len(H) >= 20:
            dfs = [x["dF"] for x in H]
            a = sorted(dfs[-20:-6])[len(dfs[-20:-6]) // 2]
            b = sorted(dfs[-6:])[3]
            if abs(b - a) > self.dF_step_Hz:
                self._emit("dF-STEP", f"dF {a:.2f} -> {b:.2f} Hz, persisting 3 s: tip change (CO pickup/loss?)",
                           "warn", dF_from=a, dF_to=b)
            if len({round(x, 6) for x in dfs[-20:]}) == 1 and H[-1]["t_fpga"] != H[-20]["t_fpga"]:
                self._emit("dF-FROZEN", f"dF constant {b:.3f} Hz for 10 s: PLL unlocked?",
                           "severe" if self.afm_mode else "warn")

    # ---- autosave checks ----
    def _check_autosave(self):
        """Analyse the newest autosave of the running scan once it is complete and quiet.

        Skips if no folder, no scan in the last 6 h, the newest channel file is unchanged since the last check, older
        than 600 s, or younger than 5 s (gxsm4 may still be writing). Runs the recognition tasks "tip_state" (TIP-CHANGE
        for a dF step >= 1 Hz, UNSTABLE), the tip trend (_check_tip_trend) and "feature_map" (NEW-HAZARD for hazards not
        seen before; the first scan only fills the known set). Errors are emitted as "ERR" events.

        Returns:
            None.
        """
        import spm_observers as O
        if not self.folder or not os.path.isdir(self.folder):
            return
        sc, _ = O.session_index(self.folder, since_t=time.time() - 6 * 3600)
        if not sc:
            return
        s = sc[-1]
        topo = max(s["chans"].values(), key=os.path.getmtime)
        mt = os.path.getmtime(topo)
        if self._seen_autosave.get(s["key"]) == mt or time.time() - mt > 600:
            return
        # gxsm4 updates the channels one after another (dF, Current, ZSmTopo, ~1 s): read only once ALL are written
        # and quiet, never in the middle of an update (a reader there blocked gxsm's write, 12-12 and 12-19)
        if time.time() - mt < 5.0:
            return
        self._seen_autosave[s["key"]] = mt
        try:
            ts = REC.run("tip_state", s["key"], s["chans"])
        except Exception as e:
            self._emit("ERR", f"tip state of {s['name']}: {str(e)[:80]}")
            return
        if ts.get("dF_step_Hz") is not None and abs(ts["dF_step_Hz"]) >= 1.0:
            self._emit("TIP-CHANGE", f"{s['name']}: dF step {ts['dF_step_Hz']:+.2f} Hz at row {ts.get('dF_step_row')} "
                                     f"(base dF now {ts.get('base_dF_last_Hz')} Hz)", "warn", scan=s["name"])
        if ts.get("unstable"):
            self._emit("UNSTABLE", f"{s['name']}: unstable tip flags {ts.get('bad_tip_flags')}", "warn", scan=s["name"])
        self._check_tip_trend(s, ts)
        try:
            fm = REC.run("feature_map", s["key"], s["chans"])
            new = []
            for h in fm.get("hazards") or []:
                k = (round(h["xy"][0] / 20), round(h["xy"][1] / 20))
                if k not in self._known_hazards:
                    self._known_hazards.add(k)
                    new.append(h)
            if new and len(self._known_hazards) > len(new):        # first scan seen: only learn, don't alarm
                self._emit("NEW-HAZARD", f"{s['name']}: {len(new)} new tall object(s) > 3.5 A at "
                           + ", ".join(f"({h['xy'][0]:.0f}, {h['xy'][1]:.0f}) A h {h.get('height_A')}" for h in new[:3]),
                           "warn", hazards=[h["xy"] for h in new])
        except Exception as e:
            self._emit("ERR", f"feature map of {s['name']}: {str(e)[:80]}")

    # ---- tip trend within the running scan (operator, 2026-12-19) ----
    BLUR_DF_HZ = -1.0          # persistent dF drop within the scan that counts as degrading
    CO_DF_HZ = 0.5             # persistent dF rise (less attractive) -- CO pickup / apex change candidate

    def _mark(self, s, kind, row, why, **data):
        """Row mark on the current scan (shown in the live picture) + event; each (scan, kind, ~row) once.

        Rows are grouped in blocks of 20 for the once-only rule. The marks are reset when the scan changes.

        Args:
            s (dict): scan entry from spm_observers.session_index(): "key" (str), "name" (str), "chans" (dict).
            kind (str): "TIP-BLUR" (severity "tip") or "CO-SIGNATURE?" (severity "info").
            row (int | None): scan row where the change starts; None if unknown.
            why (str): reason text.
            **data: extra event fields (e.g. dF_step_Hz).

        Returns:
            bool: True if a new mark was added (and the event emitted), False if already marked.
        """
        if self.marks["scan"] != s["name"]:
            self.marks = {"scan": s["name"], "items": []}
        k = (s["name"], kind, int(row // 20) if row is not None else -1)
        if k in self._mark_keys:
            return False
        self._mark_keys.add(k)
        self.marks["items"].append({"kind": kind, "row": row, "why": why, "t": time.time()})
        sev = "tip" if kind == "TIP-BLUR" else "info"
        self._emit(kind, f"{s['name']}: {why}" + (f" (from row {row})" if row is not None else ""), sev,
                   scan=s["name"], row=row, key=s["key"], **data)
        return True

    def _check_tip_trend(self, s, ts):
        """Slowly degrading tip (obstacles) -> TIP-BLUR; sudden persistent improvement -> CO-SIGNATURE?.

        Inputs: the scan's dF step/trend on flat terrace (works on clean ground) and the feature-portrait sharpness per
        window (recognition task "sharpness_trend", needs molecules in the frame). STM scans only (CH-AFM is skipped).

        Args:
            s (dict): scan entry from spm_observers.session_index(): "key" (str), "name" (str), "chans" (dict).
            ts (dict): tip state of the scan (recognition task "tip_state"): uses "mode", "dF_step_Hz" (Hz),
                "dF_step_row" (int), "base_dF_last_Hz" (Hz).

        Returns:
            None.
        """
        if ts.get("mode") == "CH-AFM":
            return
        step, row = ts.get("dF_step_Hz"), ts.get("dF_step_row")
        if step is not None and step <= self.BLUR_DF_HZ:
            self._mark(s, "TIP-BLUR", row, f"dF dropped {step:+.2f} Hz within the scan (base dF now "
                                           f"{ts.get('base_dF_last_Hz')} Hz)", dF_step_Hz=step)
        elif step is not None and step >= self.CO_DF_HZ:
            self._mark(s, "CO-SIGNATURE?", row, f"dF rose {step:+.2f} Hz within the scan -- CO pickup or apex "
                                                "change: look for the halo on the CO spots", dF_step_Hz=step)
        try:
            sh = REC.run("sharpness_trend", s["key"], s["chans"])
        except Exception as e:
            self._emit("ERR", f"sharpness of {s['name']}: {str(e)[:80]}")
            return
        if sh.get("blur"):
            self._mark(s, "TIP-BLUR", sh["blur"]["row"], sh["blur"]["why"])
        if sh.get("sharpen"):
            self._mark(s, "CO-SIGNATURE?", sh["sharpen"]["row"], sh["sharpen"]["why"] + " -- CO pickup? look for "
                       "the halo")

    def _run(self):
        """Watch loop: read the monitors every period_s, run the autosave checks every autosave_check_s.

        Exceptions are emitted as "ERR" events; the loop ends when stop() is called.

        Returns:
            None.
        """
        t_auto = 0.0
        while not self._stop.is_set():
            try:
                s = read_monitors(self.zav)
                self.hist.append(s)
                self._check_live(s)
            except Exception as e:
                self._emit("ERR", f"monitor read: {str(e)[:80]}")
            if time.time() - t_auto > self.autosave_check_s:
                t_auto = time.time()
                try:
                    self._check_autosave()
                except Exception as e:
                    self._emit("ERR", f"autosave check: {str(e)[:80]}")
            self._stop.wait(self.period_s)
        self.status = "stopped"

    def summary_md(self, n=12):
        """Markdown summary of the watch for the GUI panel.

        Args:
            n (int, optional): maximum number of (non-error) events listed, newest first. Defaults to 12.

        Returns:
            str: status line, the latest live values (Z A, I pA, setpoint pA, dF Hz, bias mV), the events and up to
            two recent errors.
        """
        L = [f"**Scan watch: {'watching' if self.running else 'stopped'}**"
             + (" (AFM mode: strict current rule)" if self.afm_mode else "")]
        if self.hist:
            s = self.hist[-1]
            L.append(f"live: Z {s['z_A']:.1f} A, I {s['i_pA']:.1f} pA (set {s['set_pA']:.0f}), dF {s['dF']:.2f} Hz, "
                     f"bias {s['bias_V']*1000:.0f} mV")
        ev = [e for e in self.events if e["kind"] != "ERR"][-n:]
        errs = [e for e in self.events if e["kind"] == "ERR"][-2:]
        if ev:
            L += [""] + [f"- {e['time']} {sev_tag(e)}{e['kind']}: {e['msg']}"
                         + (f" -> {e['action']}" if e.get("action") else "") for e in reversed(ev)]
        else:
            L.append("no events")
        if errs:
            L += [f"- _{e['time']} {e['msg']}_" for e in errs]
        return "\n".join(L)


if __name__ == "__main__":
    import sys
    w = ScanWatch(folder=sys.argv[1] if len(sys.argv) > 1 else None,
                  on_event=lambda e: print(e["time"], e["severity"], e["kind"], e["msg"], flush=True))
    w.start()
    try:
        while True:
            time.sleep(5)
    except KeyboardInterrupt:
        w.stop()
