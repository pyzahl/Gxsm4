"""copilot_agent/skills/afm.py -- AFM skills: STM<->AFM mode changes with safety guards, windows, pixels, Z reference ...

Moved out of microscope_gradio_agent.py (2026-12-21 restructure)."""
import json
import time

from .. import constants as K  # K.AFM_CURRENT_LEVEL_PA is changed at runtime: one shared value
from ..constants import (
    AFM_DETECT_BIAS_V, AFM_MOVE_OK_A, AFM_PIXEL_A, AFM_SPEED_DEFAULT_A_S, APPROACH_MAX_PM,
    APPROACH_PEAK_N, APPROACH_PEAK_PA, APPROACH_STEP_PM, I_MON_GAIN_DEFAULT, I_MON_GAIN_RANGE,
)

from .adaptive import df_minimum, minimum_passed


class AfmSkillMixin:
    """AFM skills: STM<->AFM mode changes with safety guards, windows, pixels, Z reference, current-gain calibration,
    Z approach."""

    def _ag_stm_safe_raw(self):
        """The safe retract itself (as Shift-F3 / sf3.py): back to STM feedback.

        Stop scan, Z ref = Z + 2 A, fast-return 1, 10 pA, 100 mV, current-level 0, 350 A/s. Call inside a microscope
        operation (no lock taken here). Also ends AFM hold and auto Z, clears the scan watch's AFM mode and the agent's
        SLS window record.

        Instrument: stops the scan, changes Z reference, gap (bias, current setpoint), current level and scan speed.

        Returns:
            dict: merged _ag_set results (refs -> values, "status": str of the last write), plus "stopscan" (str) when
            the stop failed.
        """
        if (getattr(self, "_ag_autoz", None) or {}).get("on"):
            self._ag_autoz["on"] = False                             # back to STM: auto Z ends
        if (getattr(self, "_ag_hold", None) or {}).get("on"):
            self._ag_hold["on"] = False
        self._ag_job_off()
        out = {}
        try:
            self.runner.call_gxsm("stopscan", name="agent_abort_stopscan")
        except Exception as e:
            out["stopscan"] = str(e)
        z = self._ag_get("dsp-adv-dsp-zpos-mon")
        if z is not None:
            out.update(self._ag_set("dsp-adv-dsp-zpos-ref", round(z + 2.0, 2)))
        for ref, v in (("dsp-adv-scan-fast-return", 1), ("dsp-fbs-mx0-current-set", 0.01), ("dsp-fbs-bias", 0.1),
                       ("dsp-fbs-mx0-current-level", 0.0), ("dsp-fbs-scan-speed-scan", 350)):
            out.update(self._ag_set(ref, v))
        if getattr(self, "_ag_scanwatch", None) is not None:
            self._ag_scanwatch.afm_mode = False
        self._ag_afm_sls = None              # the next STM start clears the SLS window again (scan sanity)
        return out

    def _ag_afm_state(self):
        """Instrument mode from the live settings: AFM (constant height) = current level > 0 or |bias| < 20 mV.

        Instrument: reads only (dsp-fbs-mx0-current-level, dsp-fbs-bias).

        Returns:
            dict | None: {"afm": bool, "level_nA": float, "bias_mV": float}; {"error": str} if not readable; None in
            dry-run mode.
        """
        if self.runner.dry_run:
            return None
        try:
            lvl = float(self._ag_get("dsp-fbs-mx0-current-level") or 0.0)
            b = float(self._ag_get("dsp-fbs-bias"))
        except Exception as e:
            return {"error": str(e)[:120]}
        return {"afm": lvl > 1e-6 or abs(b) < AFM_DETECT_BIAS_V, "level_nA": round(lvl, 4), "bias_mV": round(b * 1e3, 2)}

    def _ag_stm_guard(self, what, move_A=None, range_change=False, force=False):
        """Make sure the instrument is in STM before a larger move / range change / STM start / dip / coarse move.

        Safety (operator, 2026-12-14): before a larger frame / range / tip move, an STM scan start, a dip or a coarse
        move the instrument must be in STM. In AFM mode -> safe retract to STM first (logged to the ledger and the plan
        log), then the step goes on. Inside an AFM plan ("afm", "afm_here") small moves (<= AFM_MOVE_OK_A, same range)
        stay in AFM.

        Instrument: reads the mode; in AFM mode runs the safe retract (_ag_stm_safe_raw: stops scan, Z ref +2 A, STM
        gap).

        Args:
            what (str): description of the planned action (for logs and messages).
            move_A (float | None, optional): planned lateral move in A; None = no move. Defaults to None.
            range_change (bool, optional): the scan range changes (always needs STM). Defaults to False.
            force (bool, optional): always switch to STM, also for small moves inside an AFM plan. Defaults to False.

        Returns:
            dict | None: None (STM already, or a small move inside an AFM plan: go on); {"afm_to_stm": str} (switched,
            go on); or {"stop": str} (mode not readable or still AFM after the switch: do not do the step).
        """
        s = self._ag_afm_state()
        if s is None or (not s.get("error") and not s["afm"]):
            return None
        if s.get("error"):
            return {"stop": f"STM/AFM mode not readable ({s['error']}) -- not doing: {what}"}
        pl = getattr(self, "_agent_plan", None) or {}
        if not force and not range_change and (move_A is None or move_A <= AFM_MOVE_OK_A) \
                and pl.get("kind") in ("afm", "afm_here"):
            return None
        res = self._ag_stm_safe_raw()
        time.sleep(2.0)                                     # feedback settles at 100 mV / 10 pA
        s2 = self._ag_afm_state() or {}
        rec = {"kind": "afm_to_stm", "why": what, "move_A": move_A, "before": s, "after": s2, "set": res}
        self._ag_ledger(rec)
        if pl.get("log") is not None:
            pl["log"].append(f"{time.strftime('%H:%M:%S')} AFM -> STM before: {what} (was {s['bias_mV']} mV, "
                             f"level {s['level_nA']} nA)")
        if s2.get("error") or s2.get("afm"):
            return {"stop": f"switched to STM before '{what}', but the mode still reads {s2} -- check GXSM"}
        return {"afm_to_stm": f"{what}: was AFM ({s['bias_mV']} mV, level {s['level_nA']} nA) -> STM 100 mV / 10 pA"}

    def _ag_step_afm_keep(self):
        """Keep the operator's AFM mode for the 'AFM here' plan and record its Z reference and SLS window.

        Instrument: reads only (mode, Z reference, active SLS window); marks the scan watch as AFM mode and stores the Z
        reference as the plan's "z_start".

        Returns:
            dict: the _ag_afm_state dict plus "z_ref_A" (float | None, A) and "sls" (dict | None: xs, xn, ys, yn
            pixels); or {"stop": str} when the instrument is not in AFM mode any more.
        """
        s = self._ag_afm_state() or {}
        if s.get("error") or not s.get("afm"):
            return {"stop": f"not in AFM mode any more ({s})"}
        z = self._ag_get("dsp-adv-dsp-zpos-ref")
        if getattr(self, "_ag_scanwatch", None) is not None:
            self._ag_scanwatch.afm_mode = True
        if self._agent_plan is not None:
            self._agent_plan["z_start"] = z
        win = self.active_sls_window() if hasattr(self, "active_sls_window") else None
        self._ag_afm_sls = dict(win, stage="operator") if win else None
        return dict(s, z_ref_A=z, sls=win)

    def _ag_step_afm_rescan(self, speed_A_s):
        """Restart the constant-height scan in the current SLS window at a new speed.

        Instrument: stops the scan, sets the scan speed and starts the scan again (SLS window kept, no STM guard).

        Args:
            speed_A_s (float): scan speed in A/s.

        Returns:
            dict: the speed _ag_set result merged with the _ag_step_start result ("status", "checks", possibly "stop").
        """
        self.runner.call_gxsm("stopscan", name="agent_stop_before_rescan")
        time.sleep(1.0)
        out = self._ag_set("dsp-fbs-scan-speed-scan", float(speed_A_s))
        out.update(self._ag_step_start(keep_sls=True))
        return out

    def agent_abort_to_stm(self, arm):
        """Safe retract, as Shift-F3 / sf3.py: Z ref = Z + 2 A, fast-return 1, 10 pA, 100 mV, current-level 0, 350 A/s.

        Gradio handler. Runs _ag_stm_safe_raw under the operation lock (waits for it) and ends the current plan (all its
        steps count as done).

        Instrument: stops the scan, Z reference up by 2 A, STM gap, current level 0, scan speed 350 A/s.

        Args:
            arm (bool): state of the 'Arm agent actions' checkbox.

        Returns:
            tuple: (message, plan_md) -- message (str): result or "CANCELLED: ..." when not armed; plan_md (str): plan
            markdown (_ag_plan_md).
        """
        cancelled = self.require_arm(arm, "abort to STM")
        if cancelled:
            return "CANCELLED: tick 'Arm agent actions'.", self._ag_plan_md()
        res = self.run_microscope_operation("agent: abort to STM", self._ag_stm_safe_raw, blocking=True)
        pl = getattr(self, "_agent_plan", None)
        if pl:
            pl["log"].append(f"{time.strftime('%H:%M:%S')} ABORT -> STM: {json.dumps(res, default=str)[:200]}")
            pl["next"] = len(pl["steps"])
        return f"Aborted, back to STM mode: {json.dumps(res, default=str)[:300]}", self._ag_plan_md()

    @staticmethod
    def _ag_afm_minutes(w_A, h_A, speed_A_s, px_A=AFM_PIXEL_A):
        """Constant-height time per window: lines x line time.

        Factor 1.43 = forward + 3x faster return + line overhead, calibrated on scan 733 (867 lines x 114 A at 15 A/s
        took ~157 min).

        Args:
            w_A (float): window width in A.
            h_A (float): window height in A.
            speed_A_s (float): scan speed in A/s.
            px_A (float, optional): pixel size in A (lines = h_A / px_A). Defaults to AFM_PIXEL_A.

        Returns:
            float: estimated scan time in minutes.
        """
        return (h_A / px_A) * (w_A / speed_A_s) * 1.43 / 60.0

    def _ag_step_afm_pixels(self):
        """Same frame, AFM pixel size: points = range / 0.125 A. GXSM keeps the STM image (resampled) as context.

        Instrument: changes the scan geometry (points; range unchanged) through _ag_step_geometry.

        Returns:
            dict: the _ag_step_geometry result plus "pixel_A" (float, A); {"stop": str} when no scan range is readable;
            {"dry_run": True} in dry-run mode.
        """
        if self.runner.dry_run:
            return {"dry_run": True}
        S = self.runner._scan_settings(None)
        rng = float(S.get("RangeX") or 0)
        if not rng:
            return {"stop": "no scan range readable"}
        pts = int(round(rng / AFM_PIXEL_A))
        r = self._ag_step_geometry(rng, pts)
        r["pixel_A"] = round(rng / pts, 4)
        return r

    def _ag_step_afm_window(self, center, w_A, h_A, speed_A_s, stage):
        """Stop, set the SLS window (w x h A on the target) and the speed, start constant height in that window only.

        Instrument: stops the scan, sets the SLS window entries SPMC-sls-xs/xn/ys/yn and the scan speed, starts the scan
        inside the window (constant height, Z unchanged); records the window in self._ag_afm_sls.

        Args:
            center (Sequence[float]): window centre (world x, y) in A.
            w_A (float): window width in A.
            h_A (float): window height in A.
            speed_A_s (float): scan speed in A/s.
            stage (str): stage label, e.g. "z_adjust", "test", "final" or "here <id>".

        Returns:
            dict: {"stage": str, "sls": dict, "window_A": [w, h], "est_min": float (min)} merged with the _ag_set and
            _ag_step_start results; {"stop": str} when the pixel is coarser than 0.2 A; {"dry_run": True} in dry-run
            mode.
        """
        if self.runner.dry_run:
            return {"dry_run": True}
        self.runner.call_gxsm("stopscan", name="agent_stop_before_sls")
        time.sleep(1.0)
        win, geo = self._ag_sls_pixels(self.runner._scan_settings(None), center, w_A, h_A)
        if geo.step_x_A > 0.2:
            return {"stop": f"pixel {geo.step_x_A:.2f} A is too coarse for constant-height AFM -- run the AFM pixel step"}
        out = {"stage": stage, "sls": win, "window_A": [round(w_A, 1), round(h_A, 1)],
               "est_min": round(self._ag_afm_minutes(w_A, h_A, speed_A_s), 1)}
        for k in ("xs", "xn", "ys", "yn"):
            out.update(self._ag_set("SPMC-sls-" + k, win[k]))
            time.sleep(0.1)
        out.update(self._ag_set("dsp-fbs-scan-speed-scan", float(speed_A_s)))
        self._ag_afm_sls = dict(win, stage=stage)
        out.update(self._ag_step_start(keep_sls=True))
        return out

    def _ag_stm_z_reference(self, center, r_mol_A=3.0, band_A=20.0):
        """STM Topo-Z (CH0, A) of the current scan image at the target.

        z_mol = median within r_mol_A of the target, z_sub = 10th percentile of a +-band_A row band (substrate).

        Instrument: reads only (scan data of channel 0 via PySHM get_slice, scan settings).

        Args:
            center (Sequence[float] | None): target (world x, y) in A.
            r_mol_A (float, optional): radius around the target for the molecule level in A. Defaults to 3.0.
            band_A (float, optional): half height of the row band for the substrate level in A. Defaults to 20.0.

        Returns:
            dict | None: {"z_mol_A": float, "z_sub_A": float, "px": [x, y]} (A, pixel of the target); None in dry-run
            mode, without a target, with too few valid pixels or when not readable.
        """
        if not center or self.runner.dry_run:
            return None
        try:
            import numpy as np
            from microscope_coordinates import ScanGeometry
            gx = self.runner.connect()
            geo = ScanGeometry.from_settings(self.runner._scan_settings(None))
            loc = geo.world_to_local(center[0], center[1])
            pp = geo.local_to_pixel(loc.x_A, loc.y_A)
            ny, nx = int(geo.points_y), int(geo.points_x)
            b = int(band_A / geo.step_y_A)
            y0 = max(0, int(pp.py) - b)
            yn = max(1, min(ny, int(pp.py) + b) - y0)
            a = np.asarray(self.runner.get_slice_array(gx, None, 0, 0, y0, yn), float)
            yy, xx = np.mgrid[y0:y0 + a.shape[0], 0:a.shape[1]]
            near = np.hypot((xx - pp.px) * geo.step_x_A, (yy - pp.py) * geo.step_y_A) <= r_mol_A
            ok = np.isfinite(a) & (a != 0)
            if (near & ok).sum() < 4 or ok.sum() < 100:
                return None
            return {"z_mol_A": round(float(np.median(a[near & ok])), 2),
                    "z_sub_A": round(float(np.percentile(a[ok], 10)), 2), "px": [int(pp.px), int(pp.py)]}
        except Exception:
            return None

    def _ag_current_samples(self, n=40, dt_s=0.02):
        """Raw current monitor samples (pA, NOT scaled) -- passive shared-memory reads, no request to gxsm4.

        Instrument: reads only (the monitor SHM block, value d[19] in nA; the monitor reads low, see the gain
        calibration).

        Args:
            n (int, optional): number of samples. Defaults to 40.
            dt_s (float, optional): time between samples in s. Defaults to 0.02.

        Returns:
            list[float]: current samples in pA (failed reads are skipped, so it may be shorter than n).
        """
        import struct
        import spm_observers as O
        v = []
        for _ in range(n):
            try:
                with open(O.SHM_MONITORS, "rb") as f:
                    d = struct.unpack("<101d", f.read(808))
                v.append(d[19] * 1000.0)
            except Exception:
                pass
            time.sleep(dt_s)
        return v

    def _ag_df_now(self, n=20, dt_s=0.02):
        """Median dF from the monitor block (passive shared-memory reads).

        Args:
            n (int, optional): samples. Defaults to 20.
            dt_s (float, optional): time between samples in s. Defaults to 0.02.

        Returns:
            float | None: dF in Hz, None when not readable.
        """
        import statistics
        import struct
        import spm_observers as O
        v = []
        for _ in range(n):
            try:
                with open(O.SHM_MONITORS, "rb") as f:
                    v.append(struct.unpack("<101d", f.read(808))[43])
            except Exception:
                pass
            time.sleep(dt_s)
        return statistics.median(v) if v else None

    def _ag_calibrate_current_gain(self):
        """Calibrate the current monitor gain in STM with feedback on.

        Real current = setpoint -> gain = setpoint / monitor median (accepted within I_MON_GAIN_RANGE; default if
        unsure).

        Instrument: reads only (current setpoint, ~1.2 s of monitor samples).

        Returns:
            dict: {"gain": float, "set_pA": float, "mon_median_pA": float} and "note" (str) when the default gain
            I_MON_GAIN_DEFAULT is used.
        """
        import numpy as np
        try:
            set_pA = float(self._ag_get("dsp-fbs-mx0-current-set")) * 1000.0
            v = self._ag_current_samples(60, 0.02)
            med = float(np.median(v)) if v else 0.0
            if set_pA > 0 and med > 0.5:
                g = set_pA / med
                if I_MON_GAIN_RANGE[0] <= g <= I_MON_GAIN_RANGE[1]:
                    return {"gain": round(g, 2), "set_pA": round(set_pA, 1), "mon_median_pA": round(med, 2)}
            return {"gain": I_MON_GAIN_DEFAULT, "set_pA": round(set_pA, 1), "mon_median_pA": round(med, 2),
                    "note": "calibration unsure -> default gain"}
        except Exception as e:
            return {"gain": I_MON_GAIN_DEFAULT, "note": f"calibration failed ({str(e)[:60]}) -> default gain"}

    def _ag_step_afm_mode(self):
        """Switch to constant-height AFM as Shift-F4 / sf4.py (agent copy), with the tip on the molecule.

        Calibrates the current monitor gain (still STM), averages Z over 11 readings (~1 s), checks it against the STM
        Topo-Z of the target (the tip must be over the molecule, not the substrate), then sets Z ref = averaged Z,
        fast-return 3, current level and bias of the guard table (afm_level_nA, afm_bias_mV) and the default AFM speed. Stores "z_start" and "i_gain" in the
        plan.

        Instrument: changes Z reference, fast return, current level, bias and scan speed (STM -> constant-height AFM).

        Returns:
            dict: merged _ag_set results plus "z_ref_A" (float, A), "current_gain" (dict, see
            _ag_calibrate_current_gain) and "z_check" (dict) when the STM reference was readable; {"stop": str,
            "z_check": dict} when the tip is near the substrate level; {"dry_run": True} in dry-run mode.
        """
        if self.runner.dry_run:
            return {"dry_run": True}
        cal = self._ag_calibrate_current_gain()          # still STM with feedback: before anything is changed
        zs = []
        for _ in range(11):                       # sf4.py measure_z(): average of 11 readings over ~1 s
            zs.append(self._ag_get("dsp-adv-dsp-zpos-mon"))
            time.sleep(0.1)
        z = float(sum(zs) / len(zs))
        rules = self._ag_rules()
        if max(zs) - min(zs) > rules["max_z_noise_A"]:            # 2027-01-01: noisy Z -> wrong start height, risk for the CO
            return {"stop": f"Z is not quiet: {max(zs) - min(zs):.2f} A between readings (gate "
                            f"{rules['max_z_noise_A']:.2f} A) -- wait (`quiet`), then again"}
        # sf4 must run with the tip ON the molecule (still STM 100 mV / 10 pA): the averaged Z must match the STM
        # Topo-Z over the molecule, not the substrate (operator, 2026-12-12). Checked against the scan image.
        ref = self._ag_stm_z_reference((getattr(self, "_agent_plan", None) or {}).get("target"))
        chk = {}
        if ref:
            zm, zs_ = ref["z_mol_A"], ref["z_sub_A"]
            hgt = zm - zs_
            chk = dict(ref, z_now_A=round(z, 2), z_now_minus_mol_A=round(z - zm, 2))
            if hgt > 0.8 and z < zs_ + 0.35 * hgt:
                return {"stop": f"tip is not over the molecule: Z {z:.2f} A is near the substrate level ({zs_:.2f} A), "
                                f"the molecule is at {zm:.2f} A in the STM image -- move the tip onto it first",
                        "z_check": chk}
        out = self._ag_set("dsp-adv-dsp-zpos-ref", round(z, 2))
        if chk:
            out["z_check"] = chk
        # 15 A/s is normally fine (20 fast, 8 very slow for noise; operator 2026-12-11)
        # start with the 0.1 nA current level as sf4.py; raised to 0.25 nA only when needed (follow-up button;
        # operator 2026-12-12: "I usually start with 0.1 and increase as required")
        for ref, v in (("dsp-adv-scan-fast-return", 3), ("dsp-fbs-mx0-current-level", min(0.1, rules["afm_level_nA"])),
                       ("dsp-fbs-bias", rules["afm_bias_mV"] / 1000.0),       # above 0.1 nA only after the bias is low
                       ("dsp-fbs-mx0-current-level", rules["afm_level_nA"]),
                       ("dsp-fbs-scan-speed-scan", AFM_SPEED_DEFAULT_A_S)):
            out.update(self._ag_set(ref, v))
        K.AFM_CURRENT_LEVEL_PA = rules["afm_level_nA"] * 1000.0
        self._agent_plan.update(z_dfmin=None, ring_h=None)        # a new start height: old references are void
        out["z_ref_A"] = round(z, 2)
        if getattr(self, "_ag_scanwatch", None) is not None:
            self._ag_scanwatch.afm_mode = True
        self._agent_plan["z_start"] = z
        self._agent_plan["i_gain"] = cal["gain"]
        out["current_gain"] = cal
        return out

    def _ag_step_z_approach(self):
        """Lower the Z reference stepwise in constant height through the dF minimum, then back to it.

        The dF minimum (attractive -> repulsive) is the height reference for the ring test and the image; its Z is kept
        in the plan as "z_dfmin". Current peaks stay as the safety stop:

        Lower the Z ref in APPROACH_STEP_PM steps until >= APPROACH_PEAK_N peak current readings (scaled by the plan's
        "i_gain") exceed APPROACH_PEAK_PA, or the current stops rising (current-level limiter holds Z) -> back to the
        step before that plateau. Never below the Shift-F4 start - APPROACH_MAX_PM, also when run again.

        Instrument: moves the tip in Z (changes dsp-adv-dsp-zpos-ref in pm steps, 0.3 s apart); reads the current
        monitor.

        Returns:
            dict: {"reached": str, "dz_pm": float, "z_ref_A": float, "trace_dz_med_npeaks": list} on success (trace rows
            [dz in A, median current in pA, number of peaks]); {"stop": str, ...} at the floor, at a limiter plateau (Z
            ref set back) or when dF is frozen; {"dry_run": True} in dry-run mode.
        """
        import numpy as np
        if self.runner.dry_run:
            return {"dry_run": True}
        pl = getattr(self, "_agent_plan", None) or {}
        gain = float(pl.get("i_gain") or I_MON_GAIN_DEFAULT)
        z0 = float(self._ag_get("dsp-adv-dsp-zpos-ref"))
        z_start = pl.get("z_start")
        floor = (float(z_start) if z_start is not None else z0) - APPROACH_MAX_PM / 100.0
        if z0 <= floor + 0.05:
            return {"stop": f"Z ref {z0:.2f} A is already at the approach floor ({floor:.2f} A = Shift-F4 start - "
                            f"{APPROACH_MAX_PM:.0f} pm): no further Z down. Check the image / current first.",
                    "z_ref_A": round(z0, 2)}
        z, trace, meds, curve = z0, [], [], []
        zs0 = float(z_start) if z_start is not None else z0
        while True:
            v = [x * gain for x in self._ag_current_samples(40, 0.02)]
            med = float(np.median(v)) if v else None
            npk = sum(1 for x in v if x > APPROACH_PEAK_PA)
            trace.append([round(z - z0, 2), round(med, 1) if med is not None else None, npk])
            meds.append(med)
            df = self._ag_df_now()
            if df is not None:
                curve.append((round(z - zs0, 3), df))
                trace[-1].append(round(df, 2))
            if npk < APPROACH_PEAK_N and minimum_passed(curve):
                zm, fm = df_minimum(curve)
                res = self._ag_set("dsp-adv-dsp-zpos-ref", round(zs0 + zm, 3))
                if not self._ag_res_ok(res):
                    return {"stop": f"step back to the dF minimum failed: {res}", "trace_dz_med_npeaks": trace}
                pl["z_dfmin"] = zs0 + zm
                return {"reached": f"dF minimum {fm:.2f} Hz at {zm:+.2f} A, tip set back to it",
                        "dz_pm": round((zs0 + zm - z0) * 100, 1), "z_ref_A": round(zs0 + zm, 2),
                        "trace_dz_med_npeaks": trace}
            if npk >= APPROACH_PEAK_N:
                return {"reached": f"{npk} peak readings > {APPROACH_PEAK_PA:.0f} pA (gain {gain:.2f})",
                        "dz_pm": round((z - z0) * 100, 1), "z_ref_A": round(z, 2), "trace_dz_med_npeaks": trace}
            # limiter plateau: last 4 medians high and flat while Z went down -> the tip is held, Z ref runs away
            if len(meds) >= 4 and all(m is not None for m in meds[-4:]) and min(meds[-4:]) > 0.5 * APPROACH_PEAK_PA \
                    and max(meds[-4:]) - min(meds[-4:]) < 0.1 * max(meds[-4:]):
                zb = round(z + 3 * APPROACH_STEP_PM / 100.0, 3)       # back to where the plateau began
                self._ag_set("dsp-adv-dsp-zpos-ref", zb)
                return {"stop": f"current flat at ~{meds[-1]:.0f} pA over 4 steps: current-level limiter holds Z -> "
                                f"Z ref back to {zb:.2f} A (plateau start)", "dz_pm": round((zb - z0) * 100, 1),
                        "z_ref_A": zb, "trace_dz_med_npeaks": trace}
            if self._ag_live_state_frozen():
                return {"stop": "dF frozen (PLL?) during approach", "trace_dz_med_npeaks": trace}
            zn = z - APPROACH_STEP_PM / 100.0
            if zn < floor:
                return {"stop": f"approach floor {floor:.2f} A reached (Shift-F4 start - {APPROACH_MAX_PM:.0f} pm) "
                                f"without {APPROACH_PEAK_N} peaks > {APPROACH_PEAK_PA:.0f} pA",
                        "dz_pm": round((z - z0) * 100, 1), "z_ref_A": round(z, 2), "trace_dz_med_npeaks": trace}
            z = zn
            self._ag_set("dsp-adv-dsp-zpos-ref", round(z, 3))
            time.sleep(0.8)                           # the slow dF filter needs the time
