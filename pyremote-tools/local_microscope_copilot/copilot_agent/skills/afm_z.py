"""copilot_agent/skills/afm_z.py -- Live AFM Z control: hold (drift compensation) and auto-Z by image quality.

Moved out of microscope_gradio_agent.py (2026-12-21 restructure)."""
import json
import math
import time

from .. import constants as K  # K.AFM_CURRENT_LEVEL_PA is changed at runtime: one shared value
from ..constants import (
    AFM_LEVEL_MAX_BIAS_V, AFM_LIFT_A, APPROACH_MAX_PM, AUTOZ_LEVEL_MAX_NA, AUTOZ_LEVEL_STEP_NA,
    AUTOZ_LIMIT_FRAC, AUTOZ_MAX_DOWN_A, AUTOZ_MIN_STEP_A, AUTOZ_STEP_A, HOLD_DF_THR_HZ, HOLD_EVERY_ROWS, HOLD_MAX_PM,
    HOLD_MAX_STEPS, HOLD_REF_ROWS, HOLD_STEP_PM,
)


class AfmZSkillMixin:
    """Live AFM Z control: hold (drift compensation) and auto-Z by image quality."""

    @staticmethod
    def _ag_is_const_height(z):
        """Constant height from the Z data itself.

        Residual per line after a linear fit is 0.005-0.03 A in CH-AFM, 0.5 A in STM (same rule as
        spm_observers.scan_tip_state). Lines where the current level lifted Z stay a minority -> median (threshold 0.05
        A, up to ~40 lines sampled).

        Args:
            z (numpy.ndarray): Topo-Z image (CH0) in A, float, shape (lines, points).

        Returns:
            bool: True for constant height; False for STM data or fewer than 3 lines / 20 points.
        """
        import numpy as np
        if z.shape[0] < 3 or z.shape[1] < 20:
            return False
        xs, res = np.arange(z.shape[1]), []
        for row in z[::max(1, z.shape[0] // 40)]:
            pf = np.polyfit(xs, row, 1)
            res.append(float(np.std(row - np.polyval(pf, xs))))
        return float(np.median(res)) < 0.05

    @staticmethod
    def _ag_z_steps(z, thr_A=0.08, k=3):
        """Rows where the Topo-Z row baseline steps by > thr_A (a Z ref change); constant height only.

        The row baseline is the 5 % level per row; a step compares the k-row medians before and after.

        Args:
            z (numpy.ndarray | None): Topo-Z image (CH0) in A, float, shape (lines, points).
            thr_A (float, optional): minimum baseline step in A. Defaults to 0.08.
            k (int, optional): rows on each side for the medians. Defaults to 3.

        Returns:
            list[int]: row indices (first row at the new height); empty for None or fewer than 2 * k + 1 rows.
        """
        import numpy as np
        if z is None or z.shape[0] < 2 * k + 1:
            return []
        b = np.percentile(z, 5, axis=1)
        out, i = [], k
        while i <= len(b) - k:
            if abs(float(np.median(b[i:i + k]) - np.median(b[i - k:i]))) > thr_A:
                j = max(range(max(1, i - k + 1), min(len(b), i + k)), key=lambda t: abs(float(b[t] - b[t - 1])))
                out.append(j)
                i = j + k
            else:
                i += 1
        return out

    @staticmethod
    def _ag_row_lift(z):
        """Z above each LINE's own set height (5 % level per row): limiter lifts.

        Independent of Z ref changes between lines (hold / auto Z steps move the whole-image baseline).

        Args:
            z (numpy.ndarray | Sequence): Topo-Z image (CH0) in A, shape (lines, points).

        Returns:
            numpy.ndarray: float array, same shape as z, Z above the row's 5 % level in A.
        """
        import numpy as np
        z = np.asarray(z, float)
        return z - np.percentile(z, 5, axis=1, keepdims=True)

    # ---- AFM hold: fine Z drift compensation during long constant-height scans (operator 2026-12-14) ----
    def agent_afm_hold(self, on, arm):
        """AFM hold: switch the fine Z drift compensation during long constant-height scans on or off.

        Gradio handler (operator 2026-12-14). On: refused unless control level 2, armed, not dry-run, in AFM mode and
        auto Z by image off; sets self._ag_hold (reference = background dF of the next HOLD_REF_ROWS lines). The
        corrections themselves are done by _ag_afm_hold_tick from the live AFM watch.

        Instrument: reads the mode and the Z reference here (no change); the later ticks change the Z reference.

        Args:
            on (bool): switch hold on (True) or off (False).
            arm (bool): state of the 'Arm agent actions' checkbox.

        Returns:
            tuple: (message, plan_md) -- message (str): status or refusal (JSON of the blocked dict); plan_md (str):
            plan markdown (_ag_plan_md).
        """
        if not on:
            hd = getattr(self, "_ag_hold", None) or {}
            if hd.get("on"):
                hd["on"] = False
                self._ag_ledger({"kind": "afm_hold", "event": "off (operator)", "total_pm": hd.get("total_pm")})
            return "AFM hold: off.", self._ag_plan_md()
        blocked = self.require_control_level(2, "AFM hold") or self.require_arm(arm, "AFM hold")
        if blocked:
            return json.dumps(blocked), self._ag_plan_md()
        if self.runner.dry_run:
            return "dry run: no AFM hold", self._ag_plan_md()
        if not (self._ag_afm_state() or {}).get("afm"):
            return "**AFM hold:** not in constant-height AFM mode -- refused.", self._ag_plan_md()
        if (getattr(self, "_ag_autoz", None) or {}).get("on"):
            return "**AFM hold:** Auto Z by image is on -- one Z controller at a time; switch Auto Z off first.", \
                self._ag_plan_md()
        z = float(self._ag_get("dsp-adv-dsp-zpos-ref"))
        st = getattr(self, "_ag_live", None) or {}
        self._ag_hold = {"on": True, "z0": z, "z": z, "total_pm": 0.0, "ref_Hz": None, "on_row": int(st.get("y", 0) or 0),
                         "last_row": int(st.get("y", 0) or 0), "log": []}
        self._ag_ledger({"kind": "afm_hold", "event": "on", "z_ref_A": z})
        return (f"**AFM hold ON** at Z ref {z:.3f} A: reference = background dF of the next {HOLD_REF_ROWS} lines, then "
                f"every {HOLD_EVERY_ROWS} lines {HOLD_STEP_PM:.0f} pm steps (max {HOLD_MAX_STEPS} per check, "
                f"+-{HOLD_MAX_PM:.0f} pm in total).", self._ag_plan_md())

    def _ag_afm_hold_tick(self, bg, z, y0, h, i_pA=None):
        """One AFM hold check on the newest live lines: correct Z ref for drift / creep, or stop the hold.

        Sets the reference background dF first; then every HOLD_EVERY_ROWS lines compares the recent background dF with
        it and steps Z ref by HOLD_STEP_PM (max HOLD_MAX_STEPS per check): limiter lifts or current peaks > 80 % of the
        level -> Z up; dF more negative (closer) -> Z up, less negative (farther) -> Z down. Stops the hold when the
        total correction would exceed HOLD_MAX_PM. Logs to the ledger and the plan log.

        Instrument: changes the Z reference (dsp-adv-dsp-zpos-ref) under the operation lock.

        Args:
            bg (numpy.ndarray): background dF per row in Hz (features excluded), shape (h,).
            z (numpy.ndarray): Topo-Z rows (CH0) in A, shape (h, points).
            y0 (int): scan line index of the first row of bg / z.
            h (int): number of rows.
            i_pA (numpy.ndarray | None, optional): current image (CH1) in pA, shape (h, points). Defaults to None.

        Returns:
            None.
        """
        import numpy as np
        hd = self._ag_hold
        rows = y0 + h
        if rows < hd["last_row"] - 2:                 # a new scan started: keep the reference, count from its start
            hd["last_row"] = y0
        if hd["ref_Hz"] is None:
            k0 = max(0, hd["on_row"] - y0) if rows >= hd["on_row"] else 0
            ref = bg[k0:]
            if len(ref) >= HOLD_REF_ROWS:
                hd["ref_Hz"] = round(float(np.median(ref[:HOLD_REF_ROWS])), 4)
                hd["last_row"] = rows
                self._ag_ledger({"kind": "afm_hold", "event": "reference", "ref_Hz": hd["ref_Hz"], "row": rows})
            return
        if rows - hd["last_row"] < HOLD_EVERY_ROWS:
            return
        k = max(0, hd["last_row"] - y0)
        recent_bg = bg[k:]
        hd["last_row"] = rows
        if len(recent_bg) < 3:
            return
        dF = float(np.median(recent_bg)) - hd["ref_Hz"]
        lift = float((self._ag_row_lift(np.asarray(z, float)[k:]) > AFM_LIFT_A).mean())
        # the Current channel (CH1, calibrated scan data -- not the low-reading monitor): peaks close to the level
        # warn before the limiter starts lifting and distorting (operator 2026-12-14)
        ipk = None
        if i_pA is not None and np.asarray(i_pA).shape[0] > k:
            ipk = float(np.percentile(np.asarray(i_pA, float)[k:], 99))
        n = 0
        why = ""
        if lift > AUTOZ_LIMIT_FRAC:
            n, why = +1, f"limiter lifts Z on {lift:.0%} of the last lines"
        elif ipk is not None and ipk > 0.8 * K.AFM_CURRENT_LEVEL_PA:
            n, why = +1, f"current peaks {ipk:.0f} pA > 80 % of the {K.AFM_CURRENT_LEVEL_PA:.0f} pA level"
        elif abs(dF) > HOLD_DF_THR_HZ:
            n = int(min(HOLD_MAX_STEPS, max(1, round(abs(dF) / HOLD_DF_THR_HZ))))
            n = n if dF < 0 else -n                # dF more negative = closer -> Z up (+); farther -> Z down (-)
            why = f"background dF {dF:+.3f} Hz vs the reference ({'creep, closer' if dF < 0 else 'drift, farther'})"
        if n == 0:
            return
        dz_pm = n * HOLD_STEP_PM
        if abs(hd["total_pm"] + dz_pm) > HOLD_MAX_PM:
            hd["on"] = False
            self._ag_ledger({"kind": "afm_hold", "event": "stop (limit)", "total_pm": hd["total_pm"], "why": why})
            w_ = getattr(self, "_ag_scanwatch", None)
            if w_ is not None:
                w_._emit("AFM-HOLD", f"AFM hold stopped: total correction would exceed {HOLD_MAX_PM:.0f} pm ({why}) -- "
                                     "check drift / tip", "warn")
            return
        zn = round(hd["z"] + dz_pm / 100.0, 4)
        res = self.run_microscope_operation("agent: AFM hold", lambda: self._ag_set("dsp-adv-dsp-zpos-ref", zn))
        if not self._ag_res_ok(res):           # busy lock / error / dry-run: nothing was set, record nothing
            return
        hd["z"], hd["total_pm"] = zn, round(hd["total_pm"] + dz_pm, 1)
        msg = f"{time.strftime('%H:%M:%S')} row {rows}: {why} -> Z ref {dz_pm:+.0f} pm = {zn:.3f} A (total {hd['total_pm']:+.0f} pm)"
        hd["log"].append(msg)
        self._ag_ledger({"kind": "afm_hold", "event": "step", "row": rows, "dz_pm": dz_pm, "z_ref_A": zn,
                         "dF_dev_Hz": round(dF, 4), "lift": round(lift, 3), "i_p99_pA": ipk, "total_pm": hd["total_pm"]})
        pl = getattr(self, "_agent_plan", None)
        if pl:
            pl["log"].append(msg)

    # ---- Auto Z by image (2022 pico-pilot rule, operator 2026-12-14) ----
    def agent_autoz(self, on, arm):
        """Auto Z by image (2022 pico-pilot rule, operator 2026-12-14): switch it on or off.

        Gradio handler. On: refused unless control level 2, armed, not dry-run, in AFM mode and AFM hold off; reads the
        real current level, sets the Z floor (Z - AUTOZ_MAX_DOWN_A, not below the Shift-F4 start - APPROACH_MAX_PM) and
        self._ag_autoz. The Z steps are done by _ag_autoz_step on each dF image judgement.

        Instrument: reads Z reference and current level here (no change); the later steps change Z ref / current level.

        Args:
            on (bool): switch auto Z on (True) or off (False).
            arm (bool): state of the 'Arm agent actions' checkbox.

        Returns:
            tuple: (message, plan_md) -- message (str): status or refusal (JSON of the blocked dict); plan_md (str):
            plan markdown (_ag_plan_md).
        """
        if not on:
            az = getattr(self, "_ag_autoz", None) or {}
            if az.get("on"):
                az["on"] = False
                self._ag_ledger({"kind": "autoz", "event": "off (operator)", "log": az.get("log", [])[-6:]})
            return "Auto Z by image: off.", self._ag_plan_md()
        blocked = self.require_control_level(2, "auto Z by image") or self.require_arm(arm, "auto Z by image")
        if blocked:
            return json.dumps(blocked), self._ag_plan_md()
        if self.runner.dry_run:
            return "dry run: no auto Z", self._ag_plan_md()
        s = self._ag_afm_state() or {}
        if not s.get("afm"):
            return "**Auto Z by image:** not in constant-height AFM mode -- refused.", self._ag_plan_md()
        if (getattr(self, "_ag_hold", None) or {}).get("on"):
            return "**Auto Z by image:** AFM hold is on -- one Z controller at a time; switch AFM hold off first.", \
                self._ag_plan_md()
        z = float(self._ag_get("dsp-adv-dsp-zpos-ref"))
        try:                                         # the real level (a GUI restart forgets earlier level steps)
            lv = float(self._ag_get("dsp-fbs-mx0-current-level"))
            if 0.0 < lv <= 1.0:
                K.AFM_CURRENT_LEVEL_PA = lv * 1000.0
        except Exception:
            pass
        pl = getattr(self, "_agent_plan", None) or {}
        floor = z - AUTOZ_MAX_DOWN_A
        if pl.get("z_start") is not None:
            floor = max(floor, float(pl["z_start"]) - APPROACH_MAX_PM / 100.0)
        if pl.get("z_dfmin") is not None:                         # the image judge never goes deeper than the ring test may
            floor = max(floor, float(pl["z_dfmin"]) - self._ag_rules()["max_below_min_A"])
        st = getattr(self, "_ag_live", None) or {}
        self._ag_autoz = {"on": True, "z0": z, "z": z, "floor": round(floor, 3), "step": AUTOZ_STEP_A, "dir": 0,
                          "z_row": int(st.get("y", 0) or 0), "on_row": int(st.get("y", 0) or 0), "agent_rows": [],
                          "log": []}
        self._ag_ledger({"kind": "autoz", "event": "on", "z_ref_A": z, "floor_A": round(floor, 3)})
        return (f"**Auto Z by image ON** at Z ref {z:.2f} A, current level {K.AFM_CURRENT_LEVEL_PA / 1000:.2f} nA "
                f"(floor {floor:.2f} A): judges the dF lines since each Z "
                f"change (~{int(math.ceil(64 * (45.0 / 330.0) / 0.125)) + 2} lines at 0.125 A/px), far -> "
                f"{AUTOZ_STEP_A * 100:.0f} pm down, close -> back up half a step, good -> done. The scan must be "
                "running (Z-adjust window).", self._ag_plan_md())

    def _ag_autoz_step(self, verdict, row, mol, limit_frac=0.0):
        """One auto-Z decision on a dF image verdict: Z step, current level step, or done.

        good -> done; far -> Z down by the step; close -> Z up; the step halves on each reversal and ends below
        AUTOZ_MIN_STEP_A or at the floor. "far" (or "limited") with the current limiter hit on >= AUTOZ_LIMIT_FRAC of
        the pixels raises the current level by AUTOZ_LEVEL_STEP_NA (up to AUTOZ_LEVEL_MAX_NA, only at ~1 mV) instead.

        Instrument: changes the Z reference or the current level (dsp-fbs-mx0-current-level) under the operation lock.

        Args:
            verdict (str): image verdict of the "afm_image_quality" recognizer: "far", "close", "good", "limited" or
                "none".
            row (int): last judged scan row (the next judgement uses rows from row + 1).
            mol (dict): molecule fractions of the verdict ("far", "close", "good", float 0..1).
            limit_frac (float, optional): fraction (0..1) of pixels where the current limiter lifted Z. Defaults to 0.0.

        Returns:
            None.
        """
        az = self._ag_autoz
        w_ = getattr(self, "_ag_scanwatch", None)

        def done(why):
            """End auto Z: log, ledger entry and scan-watch event.

            Args:
                why (str): reason for ending.

            Returns:
                None.
            """
            az["on"] = False
            az["log"].append(f"{time.strftime('%H:%M:%S')} done: {why}")
            self._ag_ledger({"kind": "autoz", "event": "done", "why": why, "z_ref_A": az["z"], "log": az["log"][-8:]})
            if w_ is not None:
                w_._emit("AUTO-Z", f"auto Z by image done: {why} -- Z ref {az['z']:.2f} A", "info")
        if verdict == "good":
            return done(f"GOOD (good {mol['good']:.0%})")
        if verdict == "limited":
            verdict, limit_frac = "far", max(limit_frac, AUTOZ_LIMIT_FRAC)   # limiter decides: more current first
        if verdict not in ("far", "close"):
            return
        if verdict == "far" and limit_frac >= AUTOZ_LIMIT_FRAC:
            # poor contrast AND the current limit is hit: more current allowed (up to 0.3 nA), Z stays
            lvl = K.AFM_CURRENT_LEVEL_PA / 1000.0
            if lvl >= AUTOZ_LEVEL_MAX_NA - 1e-6:
                return done(f"far while the current limit ({lvl:.2f} nA, max {AUTOZ_LEVEL_MAX_NA} nA) is hit on "
                            f"{limit_frac:.0%} of the pixels -- operator decision (tip / Z)")
            new = round(min(AUTOZ_LEVEL_MAX_NA, lvl + AUTOZ_LEVEL_STEP_NA), 3)

            def _lv():
                """Raise the current level, only at |bias| <= AFM_LEVEL_MAX_BIAS_V.

                Instrument: changes the current level (dsp-fbs-mx0-current-level) to the new value in nA.

                Returns:
                    dict: the _ag_set result, or {"stop": str} when the bias is not ~1 mV (or not readable).
                """
                b = self._ag_get("dsp-fbs-bias")
                if b is None or abs(b) > AFM_LEVEL_MAX_BIAS_V:
                    return {"stop": f"bias {b} V: raised level only at ~1 mV"}
                return self._ag_set("dsp-fbs-mx0-current-level", new)
            res = self.run_microscope_operation("agent: auto Z current level", _lv)
            if not self._ag_res_ok(res):
                return done(f"current level not raised: {json.dumps(res, default=str)[:80]}")
            K.AFM_CURRENT_LEVEL_PA = new * 1000.0
            az.update(z_row=row + 1)
            msg = (f"{time.strftime('%H:%M:%S')} far + limit hit on {limit_frac:.0%} -> current level {lvl:.2f} -> "
                   f"{new:.2f} nA (Z stays) from row {row + 1}")
            az["log"].append(msg)
            self._ag_ledger({"kind": "autoz", "event": "level", "level_nA": new, "limit_frac": round(limit_frac, 3),
                             "row": row + 1})
            pl = getattr(self, "_agent_plan", None)
            if pl:
                pl["log"].append(msg)
            if w_ is not None:
                w_._emit("AUTO-Z", f"auto Z: poor contrast and the current limit hit ({limit_frac:.0%} of pixels) -> "
                                   f"current level {new:.2f} nA, Z stays", "info")
            return
        d = -1 if verdict == "far" else +1
        if az["dir"] and d != az["dir"]:
            az["step"] = az["step"] / 2.0
        if az["step"] < AUTOZ_MIN_STEP_A - 1e-9:
            return done(f"step below {AUTOZ_MIN_STEP_A * 100:.0f} pm after a reversal ({verdict})")
        zn = round(az["z"] + d * az["step"], 3)
        if zn < az["floor"]:
            return done(f"floor {az['floor']:.2f} A reached and still {verdict}")
        res = self.run_microscope_operation("agent: auto Z by image",
                                            lambda: self._ag_set("dsp-adv-dsp-zpos-ref", zn))
        if not self._ag_res_ok(res):
            return done(f"Z set failed: {json.dumps(res, default=str)[:80]}")
        az.update(z=zn, dir=d, z_row=row + 1)
        az.setdefault("agent_rows", []).append(row + 1)
        msg = f"{time.strftime('%H:%M:%S')} {verdict} -> Z ref {zn:.2f} A ({d * az['step'] * 100:+.0f} pm) from row {row + 1}"
        az["log"].append(msg)
        self._ag_ledger({"kind": "autoz", "event": "step", "verdict": verdict, "z_ref_A": zn, "row": row + 1})
        pl = getattr(self, "_agent_plan", None)
        if pl:
            pl["log"].append(msg)
        if w_ is not None:
            w_._emit("AUTO-Z", f"auto Z: {verdict} -> Z ref {zn:.2f} A ({d * az['step'] * 100:+.0f} pm); next "
                               "judgement on the lines from now on", "info")
