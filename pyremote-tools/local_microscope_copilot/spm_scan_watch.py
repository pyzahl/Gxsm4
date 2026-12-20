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
Severity: "severe" (current spike in constant height, Z limit, frozen PLL in AFM) or "warn".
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

SHM = "/dev/shm/gxsm4rpspmc_monitors"
REF_SETPOINT_RAW = 0.003331        # 10 pA
Z_RANGE_V = 5.0                     # Z DAC range +-5 V before the HV amplifier


def z_piezo_A_per_V():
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
    with open(SHM, "rb") as f:
        v = struct.unpack("<101d", f.read(808))
    gz = v[93] if v[93] > 0 else 1.0
    a_per_v = (zav or 1.0) * gz
    return {"t": time.time(), "z_V": v[7], "z_A": v[7] * a_per_v, "zmax_A": v[8] * a_per_v, "zmin_A": v[9] * a_per_v,
            "bias_V": v[10], "i_pA": v[19] * 1000.0, "dF": v[43], "zmode": int(round(v[50])),
            "set_pA": v[51] / REF_SETPOINT_RAW * 10.0, "t_fpga": v[0]}


def recent_motion_in_log(window_s=8.0):
    """True if the gxsm event log shows a scan start / vector program / tip move within window_s: Z changes then
    come from moving to a new place, not from a hazard. Reads only the log tail."""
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


class ScanWatch:
    def __init__(self, folder=None, on_event=None, z_jump_A=4.0, current_abs_pA=90.0, dF_step_Hz=2.0,
                 period_s=0.5, autosave_check_s=20.0, repeat_s=60.0):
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
        self.afm_mode = False               # set by the executor while in constant-height AFM (stricter current rule)
        self.status = "stopped"

    # ---- control ----
    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="agent-scan-watch", daemon=True)
        self._thread.start()
        self.status = "watching"

    def stop(self):
        self._stop.set()
        self.status = "stopped"

    @property
    def running(self):
        return bool(self._thread and self._thread.is_alive() and not self._stop.is_set())

    # ---- events ----
    def _emit(self, kind, msg, severity="warn", **data):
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
            ts = O.scan_tip_state(s["key"], s["chans"])
        except Exception as e:
            self._emit("ERR", f"tip state of {s['name']}: {str(e)[:80]}")
            return
        if ts.get("dF_step_Hz") is not None and abs(ts["dF_step_Hz"]) >= 1.0:
            self._emit("TIP-CHANGE", f"{s['name']}: dF step {ts['dF_step_Hz']:+.2f} Hz at row {ts.get('dF_step_row')} "
                                     f"(base dF now {ts.get('base_dF_last_Hz')} Hz)", "warn", scan=s["name"])
        if ts.get("unstable"):
            self._emit("UNSTABLE", f"{s['name']}: unstable tip flags {ts.get('bad_tip_flags')}", "warn", scan=s["name"])
        try:
            fm = O.feature_map(s["key"], s["chans"])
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

    def _run(self):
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
        L = [f"**Scan watch: {'watching' if self.running else 'stopped'}**"
             + (" (AFM mode: strict current rule)" if self.afm_mode else "")]
        if self.hist:
            s = self.hist[-1]
            L.append(f"live: Z {s['z_A']:.1f} A, I {s['i_pA']:.1f} pA (set {s['set_pA']:.0f}), dF {s['dF']:.2f} Hz, "
                     f"bias {s['bias_V']*1000:.0f} mV")
        ev = [e for e in self.events if e["kind"] != "ERR"][-n:]
        errs = [e for e in self.events if e["kind"] == "ERR"][-2:]
        if ev:
            L += [""] + [f"- {e['time']} {'**SEVERE** ' if e['severity'] == 'severe' else ''}{e['kind']}: {e['msg']}"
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
