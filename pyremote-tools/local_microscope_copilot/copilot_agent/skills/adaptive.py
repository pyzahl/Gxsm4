"""copilot_agent/skills/adaptive.py -- AFM jobs that adapt to what is measured (from the hand-run session 2026-12-31).

Four sequence commands (sequence_commands.md), each a small state machine driven by the sequence tick:
  quiet     wait in STM until the parked Z noise is below the gate
  creep     repeat the STM frame until the Z creep between two frames is below the limit
  ringtest  short AFM windows from the dF minimum inward; picks the height by ring contrast
  afmimage  the long AFM image at that height
An over-current guard thread watches every AFM window. Rules (also for the knowledge files):
  * the height reference is the dF minimum of the Z approach, never the STM height or a current value;
  * never deeper below it than max_below_min_A, whatever an image judge says;
  * any failure -> back to STM, except when the operator has taken over (then nothing is sent).
The pure functions at the top have no instrument access and are tested on saved data (tests/test_adaptive.py)."""
import glob
import os
import re
import shutil
import tempfile
import threading
import time

from ..constants import HERE, I_MON_GAIN_DEFAULT

GUARD_READ_S = 0.05                # current reading interval of the guard
GUARD_N, GUARD_HITS = 12, 6        # lift when GUARD_HITS of the last GUARD_N readings are above the limit
GUARD_BLIND_S = 3.0                # no current reading for this long -> stop the scan
GUARD_BEAT_S = 20.0                # no sign of life of the guard for this long -> stop the scan
RING_WINDOW_A, RING_SPEED_A_S = 28.0, 10.0
RING_MIN_HZ, RING_GAIN = 0.15, 1.25     # contrast needed at 3 mV amplitude / slow dF filter (#2510-2517, 2431, 2480/81)
TOO_CLOSE_SHARE = 0.6              # share 'close' of the image judge: bad #2477/78 0.84, all good images <= 0.5
CREEP_ROUNDS, QUIET_ROUNDS, QUIET_OK = 6, 60, 3


# ------------------------------------------------------------------------------------------------ pure functions
def df_minimum(trace):
    """Deepest point of an approach curve.

    Args:
        trace (list[tuple[float, float]]): (rel, dF) per Z step; rel in A below the STM height (negative), dF in Hz.

    Returns:
        tuple[float, float]: (rel, dF) of the minimum.
    """
    return min(trace, key=lambda r: r[1])


def minimum_passed(trace, turn_Hz=0.12, past_A=0.2):
    """Whether the approach has gone through the dF minimum (attractive -> repulsive).

    Needs a depth of >= 0.8 A, a minimum clearly below the first value, and at least past_A beyond it with two of the
    last three values above it by turn_Hz: one noisy reading is not enough.

    Args:
        trace (list[tuple[float, float]]): (rel, dF) per Z step.
        turn_Hz (float, optional): rise above the minimum that counts. Defaults to 0.12.
        past_A (float, optional): distance behind the minimum. Defaults to 0.2.

    Returns:
        bool: True when the minimum is behind the tip.
    """
    if len(trace) < 4 or trace[-1][0] > -0.8:
        return False
    z, f = df_minimum(trace)
    return (f < trace[0][1] - 0.5 and trace[-1][0] <= z - past_A + 1e-6
            and sum(1 for r in trace[-3:] if r[0] < z and r[1] > f + turn_Hz) >= 2)


def ring_contrast(dF, px_A):
    """Ring contrast on the molecule: typical strength of 2-3 A structure, and its similarity from line to line.

    Args:
        dF (np.ndarray, shape (ny, nx)): dF image in Hz.
        px_A (float): pixel size in A.

    Returns:
        dict: {"mol_Hz": float, "coherence": float (-1..1), "area": float (share of molecule pixels)}.
    """
    import numpy as np
    from scipy.ndimage import gaussian_filter as gf
    d = np.asarray(dF, float)
    s = gf(d, 1.5 / px_A)
    m = s < np.percentile(s, 90) - 0.6
    b = gf(d, .45 / px_A) - gf(d, 1.1 / px_A)
    if m.sum() < 50:
        return {"mol_Hz": 0.0, "coherence": 0.0, "area": round(float(m.mean()), 3)}
    k = max(1, round(.4 / px_A))
    w = m[:-k] & m[k:]
    p, q = b[:-k][w], b[k:][w]
    coh = float((p * q).mean() / (np.sqrt((p ** 2).mean() * (q ** 2).mean()) + 1e-12)) if w.sum() > 50 else 0.0
    return {"mol_Hz": round(float(np.median(np.sqrt(gf(b ** 2, 1.5 / px_A))[m])), 4), "coherence": round(coh, 3),
            "area": round(float(m.mean()), 3)}


def ring_choice(results):
    """Height to use after a ring test.

    Args:
        results (list[dict]): per tested height: "h" (A from the dF minimum, negative = closer), "mol_Hz",
            "coherence", "lifts" (int), "close" (float | None, share 'close' of the image judge).

    Returns:
        tuple: (h, why) -- h (float | None): chosen height, None = no clear rings; why (str).
    """
    ok = [r for r in results if not r["lifts"] and (r.get("close") or 0.0) < TOO_CLOSE_SHARE]
    if not ok:
        return None, "no height without guard lifts or a 'too close' image"
    b = max(ok, key=lambda r: r["mol_Hz"])
    ref = results[0]["mol_Hz"] or 1e-6
    if b["mol_Hz"] < RING_MIN_HZ or b["mol_Hz"] < RING_GAIN * ref or b["coherence"] < 0.7:
        return None, (f"best contrast {b['mol_Hz'] * 1e3:.0f} mHz at {b['h']:+.2f} A, {b['mol_Hz'] / ref:.1f}x the "
                      "first height: no clear rings -> check the CO / tip")
    return b["h"], f"contrast {b['mol_Hz'] * 1e3:.0f} mHz, {b['mol_Hz'] / ref:.1f}x the first height"


def read_topo(path):
    """Topography and frame of a saved scan, from a private copy.

    gxsm4 must be able to overwrite its files at any time: never keep one open or locked (2026-12-31: an open file
    made GXSM write a 0-byte scan).

    Args:
        path (str): .nc file.

    Returns:
        dict: z (np.ndarray, A), ox, oy, r (A), t (start, epoch s).
    """
    import datetime as dt
    os.environ.setdefault("HDF5_USE_FILE_LOCKING", "FALSE")
    import netCDF4
    import numpy as np
    with tempfile.TemporaryDirectory() as tmp:
        with netCDF4.Dataset(shutil.copy(path, os.path.join(tmp, "x.nc"))) as d:
            def g(k):
                """First value of a variable.

                Args:
                    k (str): NetCDF variable name.

                Returns:
                    float: value.
                """
                return float(np.ravel(d[k][...])[0])
            z = np.array(d["FloatField" if "FloatField" in d.variables else "H"][0, 0], float) * g("dz")
            s = str(netCDF4.chartostring(d["dateofscan"][:])).strip()[:24]
            return {"z": z, "ox": g("offsetx"), "oy": g("offsety"), "r": g("rangex"), "path": path,
                    "t": dt.datetime.strptime(s, "%a %b %d %H:%M:%S %Y").timestamp()}


def creep_between(a, b, max_shift_px=25):
    """Z creep from two scans with the same range and pixels, at the same spot of the surface.

    Comparing the same spot removes the sample tilt: one frame alone cannot tell creep from tilt.

    Args:
        a (dict): earlier scan (read_topo).
        b (dict): later scan.
        max_shift_px (int, optional): largest lateral shift looked for. Defaults to 25.

    Returns:
        dict: {"pm_h": float (last fifth of the frame = newest), "mean_pm_h": float, "shift_A": [x, y],
            "match": float (0..1), "dt_min": float}; or {"error": str}.
    """
    import numpy as np
    from scipy.ndimage import gaussian_filter as gf
    if a["z"].shape != b["z"].shape or abs(a["r"] - b["r"]) > 0.01 * a["r"]:
        return {"error": "different range or pixels"}
    ny, nx = a["z"].shape
    px = a["r"] / nx
    sx, sy = round((b["ox"] - a["ox"]) / px), round(-(b["oy"] - a["oy"]) / px)
    if abs(sx) > 0.6 * nx or abs(sy) > 0.6 * ny:
        return {"error": "the two frames hardly overlap"}
    h = (b["t"] - a["t"]) / 3600.0
    if not 0.05 < h < 6:
        return {"error": f"time between the scans {h * 60:.0f} min"}

    def cut(z, dy, dx):
        """Part of a frame that the other frame covers too.

        Args:
            z (np.ndarray): frame.
            dy (int): shift in lines.
            dx (int): shift in pixels.

        Returns:
            np.ndarray: overlapping part (view).
        """
        return z[max(0, dy):ny + min(0, dy), max(0, dx):nx + min(0, dx)]
    p, q = cut(a["z"], sy, sx), cut(b["z"], -sy, -sx)

    def flat(u):
        """Lines levelled, clipped, zero mean, windowed (input of the correlation).

        Args:
            u (np.ndarray): heights (A).

        Returns:
            np.ndarray: same shape.
        """
        v = np.clip(gf(u - np.median(u, 1, keepdims=True), 1.2), -.3, 1.5)
        return (v - v.mean()) * np.outer(np.hanning(u.shape[0]), np.hanning(u.shape[1]))
    fp, fq = flat(p), flat(q)
    c = np.fft.fftshift(np.fft.ifft2(np.fft.fft2(fq) * np.conj(np.fft.fft2(fp))).real)
    cy, cx = np.array(c.shape) // 2
    R = min(max_shift_px, cy - 1, cx - 1)
    w = c[cy - R:cy + R + 1, cx - R:cx + R + 1]
    iy, ix = (int(v) - R for v in np.unravel_index(w.argmax(), w.shape))
    match = float(w.max() / (np.sqrt((fp ** 2).sum() * (fq ** 2).sum()) + 1e-12))
    if match < 0.5:
        return {"error": f"the two frames do not show the same surface (match {match:.2f})"}
    n, m = p.shape
    d = (q[max(0, iy):n - max(0, -iy), max(0, ix):m - max(0, -ix)]
         - p[max(0, -iy):n - max(0, iy), max(0, -ix):m - max(0, ix)])
    return {"pm_h": round(float(np.median(np.array_split(d, 5)[-1])) / h * 100, 1),
            "mean_pm_h": round(float(np.median(d)) / h * 100, 1), "shift_A": [round(ix * px, 1), round(-iy * px, 1)],
            "match": round(match, 2), "dt_min": round(h * 60, 1)}


# ------------------------------------------------------------------------------------------------ the skills
class AdaptiveSkillMixin:
    """quiet / creep / ringtest / afmimage: state machines in self._ag_job, one tick at a time."""

    @staticmethod
    def _ag_rules():
        """Limits of these jobs, from the guard table of sequence_commands.md.

        Returns:
            dict[str, float]: guard name -> value (clamped to the hard bounds).
        """
        from ..sequence import sequence_guards
        return sequence_guards()

    def _ag_z_noise(self, n=12, dt_s=0.1):
        """Parked Z noise in STM: span of n Z readings.

        Instrument: reads only.

        Args:
            n (int, optional): readings. Defaults to 12.
            dt_s (float, optional): pause between them in s. Defaults to 0.1.

        Returns:
            float: highest minus lowest Z in A.
        """
        v = []
        for _ in range(n):
            v.append(float(self._ag_get("dsp-adv-dsp-zpos-mon")))
            time.sleep(dt_s)
        return max(v) - min(v)

    def _ag_scan_ended(self, t_start):
        """State of the scan the agent started at t_start, from the GXSM event log.

        Args:
            t_start (float): epoch s just before the start.

        Returns:
            str | None: None = still running (or not yet logged), "end" or "interrupted".
        """
        from .. import handover as H
        ev = [e for e in H.read_scan_events() if e[0] >= t_start - 1.5]
        if not ev or ev[-1][1] == "start" or not any(k == "start" for _, k in ev):
            return None
        return ev[-1][1]

    # ---- over-current guard ----
    def _ag_guard_start(self, t_start, z_top):
        """Start the guard thread for one AFM window.

        Args:
            t_start (float): start of the window (epoch s).
            z_top (float): Z reference in A the guard never goes above.

        Returns:
            dict: guard state {"on", "lifts", "stopped" (str | None), "t_beat", "peak_pA"}.
        """
        r = self._ag_rules()
        g = {"on": True, "lifts": 0, "stopped": None, "t_beat": time.time(), "peak_pA": 0.0, "t_start": t_start,
             "limit_pA": r["afm_guard_pA"], "max_lifts": int(r["afm_guard_lifts"]), "z_top": z_top,
             "gain": float((getattr(self, "_agent_plan", None) or {}).get("i_gain") or I_MON_GAIN_DEFAULT)}
        self._ag_guard = g
        threading.Thread(target=self._ag_guard_loop, args=(g,), name="afm-guard", daemon=True).start()
        return g

    def _ag_guard_loop(self, g):
        """Guard thread: current above the limit -> Z up 0.1 A, after max_lifts stop the scan.

        Never acts after an operator takeover. A missing current reading or a lift that fails stops the scan: a guard
        that cannot act must not let the scan go on (2026-12-30: one died unnoticed for 46 min).

        Args:
            g (dict): guard state from _ag_guard_start.

        Returns:
            None.
        """
        buf, t_ok, t_chk = [], time.time(), 0.0
        while g["on"]:
            now = g["t_beat"] = time.time()
            if getattr(self, "_ag_takeover", None):
                break
            v = self._ag_current_samples(1, GUARD_READ_S)
            if v:
                t_ok = now
                x = v[0] * g["gain"]
                g["peak_pA"] = max(g["peak_pA"], x)
                buf = (buf + [x])[-GUARD_N:]
            elif now - t_ok > GUARD_BLIND_S:
                self._ag_guard_stop(g, "no current reading")
                break
            if len(buf) == GUARD_N and sum(1 for x in buf if x > g["limit_pA"]) >= GUARD_HITS:
                if g["lifts"] >= g["max_lifts"]:
                    self._ag_guard_stop(g, f"current above {g['limit_pA']:.0f} pA after {g['lifts']} lifts")
                    break
                if not self._ag_guard_lift(g):
                    self._ag_guard_stop(g, "a lift did not reach the instrument")
                    break
                buf = []
            if now - t_chk > 2.0:
                t_chk = now
                if self._ag_scan_ended(g["t_start"]):
                    break
        g["on"] = False

    def _ag_guard_lift(self, g):
        """One guard lift of 0.1 A (waits up to ~2 s for a busy operation lock).

        Instrument: Z reference up.

        Args:
            g (dict): guard state.

        Returns:
            bool: True when the new Z reference was set.
        """
        for _ in range(8):
            if getattr(self, "_ag_takeover", None) or not g["on"]:
                return True                                       # hands off: not a failure
            z = float(self._ag_get("dsp-adv-dsp-zpos-ref"))
            if z + 0.1 > g["z_top"]:
                return False
            res = self.run_microscope_operation(
                "agent: AFM guard lift", lambda: self._ag_set("dsp-adv-dsp-zpos-ref", round(z + 0.1, 3)))
            if self._ag_res_ok(res):
                g["lifts"] += 1
                self._ag_ledger({"kind": "afm_guard", "event": "lift", "n": g["lifts"], "z_ref_A": round(z + 0.1, 3),
                                 "peak_pA": round(g["peak_pA"])})
                return True
            time.sleep(0.25)
        return False

    def _ag_guard_stop(self, g, why):
        """Stop the scan from the guard.

        Instrument: stops the scan (the agent's own).

        Args:
            g (dict): guard state.
            why (str): reason.

        Returns:
            None.
        """
        if getattr(self, "_ag_takeover", None) or not g["on"]:
            return
        g["stopped"] = why
        self.runner.call_gxsm("stopscan", name="agent_guard_stop")
        self._ag_ledger({"kind": "afm_guard", "event": "stop scan", "why": why, "lifts": g["lifts"]})

    # ---- jobs ----
    def _ag_job_off(self):
        """Drop the running job and its guard; sends nothing to the instrument (pause, takeover, cancel).

        Returns:
            None.
        """
        for n in ("_ag_job", "_ag_guard"):
            d = getattr(self, n, None)
            if d:
                d["on"] = False

    def _ag_job_start(self, kind, arg="", keep_afm=False):
        """Start a job for the sequence.

        Args:
            kind (str): "quiet", "creep", "ring_test" or "afm_image".
            arg (str, optional): image size in A for "afm_image". Defaults to "".
            keep_afm (bool, optional): stay in AFM after success (the next command needs AFM). Defaults to False.

        Returns:
            str | None: reason why it cannot start, or None.
        """
        if self.runner.dry_run:
            return "dry run"
        s = self._ag_afm_state() or {}
        if s.get("error"):
            return f"STM/AFM mode not readable ({s['error']})"
        j = {"on": True, "kind": kind, "phase": "begin", "round": 0, "ok": 0, "results": [], "t": 0.0, "msg": "",
             "keep_afm": keep_afm}
        if kind in ("quiet", "creep"):
            if s.get("afm"):
                return "needs STM -- `stm` first"
        else:
            pl = getattr(self, "_agent_plan", None) or {}
            lvl = self.require_control_level(2, kind) if hasattr(self, "require_control_level") else None
            if lvl:
                return "needs control level 2"
            if not s.get("afm"):
                return "needs AFM mode -- `afm` first"
            if pl.get("z_dfmin") is None or not pl.get("target"):
                return ("no dF minimum / target known: run `zoom <target>; afm` first (the Z approach measures the "
                        "minimum)")
            if (getattr(self, "_ag_autoz", None) or {}).get("on") or (getattr(self, "_ag_hold", None) or {}).get("on"):
                return "auto Z or AFM hold is on: one Z controller at a time"
            r = self._ag_rules()
            if kind == "ring_test":
                n = int(round(r["max_below_min_A"] / r["height_step_A"] + 1e-6))
                j["heights"] = [round(-k * r["height_step_A"], 3) for k in range(n + 1)]
                j["size"] = RING_WINDOW_A
            else:
                if pl.get("ring_h") is None:
                    return "no height from a ring test: `ringtest` first"
                try:
                    j["size"] = min(80.0, max(20.0, float(re.sub(r"\s*(a|å)$", "", arg.lower()) or 50.0)))
                except ValueError:
                    return f"image size '{arg}' not understood (A, 20 .. 80)"
                j["heights"] = [pl["ring_h"]]
        self._ag_job = j
        self._ag_ledger({"kind": "afm_job", "event": "start", "job": kind, "heights": j.get("heights"),
                         "size_A": j.get("size")})
        return None

    def _ag_job_end(self, ok, msg):
        """Finish the job; leaves AFM unless it succeeded and the next command needs AFM.

        Instrument: back to STM (safe retract) where needed; nothing after an operator takeover.

        Args:
            ok (bool): success.
            msg (str): result.

        Returns:
            None.
        """
        j = self._ag_job
        if (getattr(self, "_ag_guard", None) or {}).get("on"):
            self._ag_guard["on"] = False
        if j["kind"] in ("ring_test", "afm_image") and not (ok and j["keep_afm"]) \
                and not getattr(self, "_ag_takeover", None):
            res = self.run_microscope_operation("agent: AFM job -> STM", self._ag_stm_safe_raw, blocking=True)
            msg += " Back in STM." if self._ag_res_ok(res) else f" BACK TO STM FAILED: {str(res)[:120]}"
        j.update(on=False, success=ok, msg=msg)
        self._ag_ledger({"kind": "afm_job", "event": "end", "job": j["kind"], "ok": ok, "why": msg,
                         "results": j["results"]})

    def _ag_job_tick(self):
        """Advance the job by one step (sequence tick, every ~4 s).

        Returns:
            None.
        """
        j = getattr(self, "_ag_job", None)
        if not j or not j["on"]:
            return
        if getattr(self, "_ag_takeover", None):
            self._ag_job_off()
            return
        try:
            {"quiet": self._ag_tick_quiet, "creep": self._ag_tick_creep}.get(j["kind"], self._ag_tick_afm)(j)
        except Exception as e:
            self._ag_job_end(False, f"{j['kind']} failed: {str(e)[:160]}.")

    def _ag_tick_quiet(self, j):
        """quiet: one noise value per minute until QUIET_OK in a row are below the gate.

        Args:
            j (dict): job state.

        Returns:
            None.
        """
        if time.time() - j["t"] < 60 and j["round"]:
            return
        lim, x = self._ag_rules()["max_z_noise_A"], self._ag_z_noise()
        j.update(t=time.time(), round=j["round"] + 1, ok=j["ok"] + 1 if x <= lim else 0)
        j["results"] = (j["results"] + [round(x, 2)])[-10:]
        j["msg"] = f"parked Z noise {x:.2f} A (gate {lim:.2f} A), {j['ok']}/{QUIET_OK} quiet in a row"
        if j["ok"] >= QUIET_OK:
            self._ag_job_end(True, j["msg"])
        elif j["round"] >= QUIET_ROUNDS:
            self._ag_job_end(False, f"still not quiet after {QUIET_ROUNDS} min: {j['msg']}")

    def _ag_last_topos(self, n=2):
        """The newest saved topography scans.

        Args:
            n (int, optional): how many. Defaults to 2.

        Returns:
            list[str]: paths, oldest first; files of 0 bytes are left out.
        """
        from ..common import latest_session_folder
        fs = [f for f in glob.glob(os.path.join(latest_session_folder() or "", "*Topo*.nc")) if os.path.getsize(f)]
        return sorted(fs, key=os.path.getmtime)[-n:]

    def _ag_tick_creep(self, j):
        """creep: compare the last two frames; above the limit repeat the frame, at most CREEP_ROUNDS times.

        Instrument: starts STM scans with the present frame.

        Args:
            j (dict): job state.

        Returns:
            None.
        """
        if j["phase"] == "scan":
            e = self._ag_scan_ended(j["t"])
            if e is None:
                return
            if e == "interrupted":
                return self._ag_job_end(False, "the creep scan was stopped.")
            if not j.get("t_end"):
                j["t_end"] = time.time()
            if time.time() - j["t_end"] < 20:                     # the file is being written
                return
            j.pop("t_end")
        f, lim = self._ag_last_topos(), self._ag_rules()["max_creep_pm_h"]
        r = creep_between(*(read_topo(p) for p in f)) if len(f) == 2 else {"error": "fewer than two saved scans"}
        j["results"].append(r)
        fresh = len(f) == 2 and time.time() - os.path.getmtime(f[1]) < 1800
        if "error" not in r and fresh and abs(r["pm_h"]) <= lim:
            return self._ag_job_end(True, f"Z creep {r['pm_h']:+.0f} pm/h (limit {lim:.0f})")
        j["msg"] = r.get("error") or f"Z creep {r['pm_h']:+.0f} pm/h, limit {lim:.0f}" + ("" if fresh else ", old scan")
        if j["round"] >= CREEP_ROUNDS:
            return self._ag_job_end(False, f"after {CREEP_ROUNDS} frames: {j['msg']}")
        t = time.time()
        res = self.run_microscope_operation("agent: creep frame", self._ag_step_start)
        if isinstance(res, dict) and res.get("blocked"):
            return
        if not self._ag_res_ok(res):
            return self._ag_job_end(False, f"scan start failed: {str(res)[:160]}")
        j.update(phase="scan", t=t, round=j["round"] + 1)

    def _ag_tick_afm(self, j):
        """ringtest / afmimage: set the height, scan the window under the guard, judge, next height.

        Instrument: Z reference in steps of <= 0.1 A, SLS window, scan start.

        Args:
            j (dict): job state.

        Returns:
            None.
        """
        pl, g = self._agent_plan, getattr(self, "_ag_guard", None) or {}
        h = j["heights"][min(j["round"], len(j["heights"]) - 1)]
        if j["phase"] == "begin":
            t = time.time()
            res = self.run_microscope_operation(f"agent: AFM window {h:+.2f} A", lambda: self._ag_afm_at(h, j))
            if isinstance(res, dict) and res.get("blocked"):
                return
            if not self._ag_res_ok(res):
                return self._ag_job_end(False, f"AFM window at {h:+.2f} A not started: {str(res)[:160]}.")
            self._ag_guard_start(t, float(pl["z_start"]))
            j.update(phase="scan", t=t, msg=f"AFM window at {h:+.2f} A from the dF minimum")
            return
        e = self._ag_scan_ended(j["t"])
        if e is None:
            if time.time() - g.get("t_beat", 0) > GUARD_BEAT_S:
                self.runner.call_gxsm("stopscan", name="agent_guard_dead")
                self._ag_job_end(False, "the current guard gave no sign of life: scan stopped.")
            return
        g["on"] = False
        if e == "interrupted" and not g.get("stopped"):
            return self._ag_job_end(False, "the AFM scan was stopped.")
        r = dict(self._ag_afm_result(j, h), h=h, lifts=g.get("lifts", 0), peak_pA=round(g.get("peak_pA", 0.0)),
                 stopped=g.get("stopped"))
        j["results"].append(r)
        self._ag_ledger({"kind": "afm_job", "event": "window", "job": j["kind"], "result": r})
        if j["kind"] == "afm_image":
            return self._ag_job_end(not r["stopped"], f"AFM image at {h:+.2f} A: contrast {r['mol_Hz'] * 1e3:.0f} mHz, "
                                    f"{r['lifts']} lifts" + (f", stopped ({r['stopped']})" if r["stopped"] else "")
                                    + f", picture {r.get('png')}.")
        j["round"] += 1
        if j["round"] < len(j["heights"]) and not r["lifts"] and not r["stopped"] \
                and (r.get("close") or 0.0) < TOO_CLOSE_SHARE:
            j["phase"] = "begin"
            return
        best, why = ring_choice(j["results"])
        pl["ring_h"] = best
        self._ag_job_end(best is not None, (f"RINGS: use {best:+.2f} A from the dF minimum ({why})." if best is not None
                                            else f"NO RINGS: {why}.") + f" Pictures in {os.path.dirname(r.get('png') or '')}.")

    def _ag_afm_at(self, h, j):
        """Go to height h (from the dF minimum) and start the window.

        Instrument: Z reference, SLS window, speed, scan start.

        Args:
            h (float): height in A relative to the dF minimum (negative = closer).
            j (dict): job state ("size").

        Returns:
            dict: result of the window start, or {"stop": str}.
        """
        pl, r = self._agent_plan, self._ag_rules()
        if h < -r["max_below_min_A"] - 1e-6:
            return {"stop": f"height {h:+.2f} A is below the limit -{r['max_below_min_A']:.2f} A"}
        goal = float(pl["z_dfmin"]) + h
        for _ in range(40):
            z = float(self._ag_get("dsp-adv-dsp-zpos-ref"))
            if abs(goal - z) < 0.004:
                break
            if goal > float(pl["z_start"]) or abs(goal - z) > 3.0:
                return {"stop": f"Z reference {z:.2f} A does not fit the approach (goal {goal:.2f} A)"}
            res = self._ag_set("dsp-adv-dsp-zpos-ref", round(z + max(-0.1, min(0.1, goal - z)), 3))
            if not self._ag_res_ok(res):
                return {"stop": f"Z step failed: {res}"}
            time.sleep(0.5)
        else:
            return {"stop": "height not reached"}
        return self._ag_step_afm_window(pl["target"], j["size"], j["size"], RING_SPEED_A_S, f"{j['kind']} {h:+.2f}")

    def _ag_afm_result(self, j, h):
        """Read the finished window, measure the ring contrast, ask the image judge, save data and picture.

        The judge only gives an opinion ("too close" stops the series); it called two of the best images 'far'
        (#2431, #2514), so it never makes the tip go closer.

        Instrument: reads only.

        Args:
            j (dict): job state.
            h (float): height in A from the dF minimum.

        Returns:
            dict: ring_contrast values, "close" (float | None), "verdict", "png" (str | None).
        """
        import numpy as np
        import recognition as REC
        from PIL import Image
        from microscope_coordinates import ScanGeometry
        sls = {k: v for k, v in (self._ag_afm_sls or {}).items() if k != "stage"}
        d, _ = self.runner.fetch_scan_image_to_line(channel=self.runner.role_channel("df", False), store_last=False,
                                                    sls_window=sls)
        d = np.asarray(d, float)
        d = d[np.ptp(d, axis=1) > 0]                              # lines not scanned
        px = float(ScanGeometry.from_settings(self.runner._scan_settings(None)).step_x_A)
        out = ring_contrast(d, px)
        q = REC.run("afm_image_quality", d, px)
        out.update(close=None if q.get("error") else round(float(q["molecule"]["close"]), 2), verdict=q.get("verdict"))
        p = os.path.join(HERE, "gui_outputs", "afm_jobs", time.strftime("%Y%m%d_%H%M%S") + f"_{j['kind']}_{h:+.2f}")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        np.savez_compressed(p + ".npz", dF=d.astype("f4"), px_A=px, h=h)
        lo, hi = np.percentile(d, [1, 99])
        im = Image.fromarray((np.clip((d - lo) / (hi - lo + 1e-9), 0, 1) * 255).astype("uint8"))
        im.resize((700, max(1, int(700 * d.shape[0] / d.shape[1]))), 3).save(p + ".png")
        return dict(out, png=p + ".png")
