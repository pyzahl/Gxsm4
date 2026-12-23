"""copilot_agent/skills/scan.py -- Scan skills: stop/start, frame offset and geometry, sanity, leveling, clean check.

Moved out of microscope_gradio_agent.py (2026-12-21 restructure)."""
import glob
import json
import math
import os
import time
import warnings
from ..common import _goal_ok
from ..constants import HERE


def terrace_slope(strip, px, slope0=0.0, tol_A=0.3, iters=3):
    """Fast-axis slope fitted to the dominant terrace only (molecules, islands and other terraces ignored).

    Per line, the residual after removing the current slope estimate is histogrammed (0.1 A bins); the most
    populated level is that line's terrace, and only points within +-tol_A of it are used. The slope is the pooled
    least-squares slope of those points with one offset per line (so lines may differ in height). Repeated `iters`
    times, starting from `slope0`. Features 1-2 A high and steps (>= 2.4 A on Au) never enter the fit, however wide
    they are, and the full line length is used as the baseline (precise for a 0.001 A/A limit).

    Args:
        strip (np.ndarray, shape (n_lines, nx), float): topography lines in A (NaN = invalid).
        px (float): pixel size along the fast axis in A.
        slope0 (float, optional): starting slope estimate in A/A. Defaults to 0.0.
        tol_A (float, optional): half width of the terrace band in A. Defaults to 0.3.
        iters (int, optional): number of mask / fit iterations. Defaults to 3.

    Returns:
        tuple: (slope, mask) -- slope (float | None): fitted slope in A/A, None if fewer than 200 terrace points
            or their x span is below a quarter line; mask (np.ndarray, shape (n_lines, nx), bool): terrace points
            used in the last iteration.
    """
    import numpy as np
    strip = np.asarray(strip, float)
    nx = strip.shape[1]
    xa = np.arange(nx) * px
    sl, mask = float(slope0), np.zeros(strip.shape, bool)
    for _ in range(max(1, int(iters))):
        X, Z = [], []
        mask = np.zeros(strip.shape, bool)
        for i, line in enumerate(strip):
            r = line - sl * xa
            ok = np.isfinite(r)
            if ok.sum() < 10:
                continue
            rr = r[ok]
            h, e = np.histogram(rr, bins=np.arange(rr.min(), rr.max() + 0.2, 0.1))
            lvl = e[np.argmax(h)] + 0.05
            m = ok & (np.abs(np.where(ok, r, np.inf) - lvl) < tol_A)
            if m.sum() < 10:
                continue
            mask[i] = m
            X.append(xa[m] - xa[m].mean())
            Z.append(line[m] - line[m].mean())
        if not X:
            return None, mask
        X, Z = np.concatenate(X), np.concatenate(Z)
        if X.size < 200 or np.ptp(X) < 0.25 * nx * px:
            return None, mask
        sl = float(np.sum(X * Z) / np.sum(X * X))
    return sl, mask


class ScanSkillMixin:
    """Scan skills: stop/start, frame offset and geometry, sanity, leveling, clean check."""

    # ---- steps ----
    def _ag_step_stop(self):
        """Stop the running scan (GXSM action "stopscan").

        Instrument: changes the scan state (stops it); no effect when no scan runs.

        Returns:
            dict: {"status": str} of the runner record.
        """
        rec = self.runner.call_gxsm("stopscan", name="agent_stopscan")
        return {"status": rec.status}

    def _ag_step_offset(self, center, rng):
        """Move the scan frame centre (OffsetX/OffsetY) to a world point, inside the reachable XY area.

        Instrument: changes the scan frame offset (the tip follows the frame); switches AFM -> STM first when the move
        is larger than AFM_MOVE_OK_A or the range changes by > 5 % (STM guard, not in dry-run mode).

        Args:
            center (Sequence[float]): new frame centre (world x, y) in A.
            rng (float): frame range in A that has to fit into the reachable area (and is compared with the current
                range for the guard).

        Returns:
            dict: {"OffsetX": A, "OffsetY": A, "status": [str, str]} plus the guard's {"afm_to_stm": str} when it
            switched; {"error": str} when the frame would leave the reachable area; or the guard's {"stop": str}.
        """
        fit = self.nav.scan_frame_fits_reachable_area(center[0], center[1], rng)
        if not fit.get("fits", True):
            return {"error": "frame would leave the reachable XY area: " + fit.get("reason", "")}
        guard = None
        if not self.runner.dry_run:
            ox, oy, r0, _ = self._ag_cur_frame()
            guard = self._ag_stm_guard(f"frame move to ({center[0]:.0f}, {center[1]:.0f}) A",
                                       move_A=math.hypot(center[0] - ox, center[1] - oy),
                                       range_change=r0 > 0 and abs(rng - r0) > 0.05 * r0)
            if guard and guard.get("stop"):
                return guard
        x = self.runner.set_parameter("OffsetX", float(center[0]))
        y = self.runner.set_parameter("OffsetY", float(center[1]))
        return dict(guard or {}, OffsetX=center[0], OffsetY=center[1], status=[x.status, y.status])

    def _ag_step_geometry(self, rng, pts, speed_A_s=None):
        """Set the scan range and points within the Level-1 safety limits, optionally the scan speed.

        Instrument: changes the scan geometry (range, points) and the scan speed (dsp-fbs-scan-speed-scan); switches
        AFM -> STM first when the range changes by > 5 % (STM guard, not in dry-run mode).

        Args:
            rng (float): scan range in A (square frame).
            pts (int): scan points per line (and lines).
            speed_A_s (float | None, optional): scan speed in A/s; None or 0 keeps the current speed. Defaults to None.

        Returns:
            dict: {"range_A": float, "points": int, "status": str} (+ the speed _ag_set result and the guard's
            "afm_to_stm"); {"error": str} when range or points are outside the Level-1 limits; or the guard's
            {"stop": str}.
        """
        lim = self.safety_limits()
        if not (lim["level1_scan_range_A"][0] <= rng <= lim["level1_scan_range_A"][1]):
            return {"error": f"range {rng} A outside Level-1 limits {lim['level1_scan_range_A']}"}
        if not (lim["level1_scan_points"][0] <= pts <= lim["level1_scan_points"][1]):
            return {"error": f"points {pts} outside Level-1 limits {lim['level1_scan_points']}"}
        guard = None
        if not self.runner.dry_run:
            r0 = self._ag_cur_frame()[2]
            if r0 > 0 and abs(rng - r0) > 0.05 * r0:
                guard = self._ag_stm_guard(f"range change {r0:.0f} -> {rng:.0f} A", range_change=True)
                if guard and guard.get("stop"):
                    return guard
        rec = self.runner.setup_scan_geometry(range_A=rng, points=pts)
        out = dict(guard or {}, range_A=rng, points=pts, status=rec.status)
        if speed_A_s:
            out.update(self._ag_set("dsp-fbs-scan-speed-scan", round(float(speed_A_s), 1)))
        return out

    SCAN_SANITY = (("MainAutoSave", "TRUE", "Auto Save"),     # else the scan is not saved
                   ("SCAN-REPEAT", "FALSE", "Repeat"))        # else the scan never ends and the plan never continues

    def _ag_scan_sanity(self, keep_sls=False):
        """Operator rule (2026-12-08): before an agent scan, Auto Save must be ON, Repeat OFF and SLS off.

        A human may have (un)ticked them. Corrected and verified via the GXSM remote actions [UN|GET]CHECK-... and the
        SLS entries SPMC-sls-xs/xn/ys/yn (all 0 = SLS off).

        Instrument: changes GXSM scan options (Auto Save / Repeat check boxes, SLS window entries); no motion.

        Args:
            keep_sls (bool, optional): keep the current SLS window (the agent's own constant-height window in the AFM
                stages) instead of clearing it. Defaults to False.

        Returns:
            dict: per check label ("Auto Save", "Repeat") the state or "old -> new"; "SLS" (str): "off", "kept {...}" or
            "{old} -> {new}"; "stop" (str) when a setting could not be corrected. {"dry_run": True} in dry-run mode.
        """
        if self.runner.dry_run:
            return {"dry_run": True}
        gx, out = self.runner.connect(), {}
        for key, want, label in self.SCAN_SANITY:
            have = str(gx.action("GETCHECK-" + key)).strip().upper()
            if have != want:
                gx.action(("CHECK-" if want == "TRUE" else "UNCHECK-") + key)
                time.sleep(0.3)
                now = str(gx.action("GETCHECK-" + key)).strip().upper()
                out[label] = f"{have} -> {now}"
                if now != want:
                    out["stop"] = f"{label} could not be set to {want} (still {now}) -- check GXSM before scanning"
            else:
                out[label] = have
        # SLS (sub line scan) off: all four SLS values 0 has the same effect as unticking SLS (operator, 2026-12-08)
        sls = {k: float(gx.get("SPMC-sls-" + k) or 0) for k in ("xs", "xn", "ys", "yn")}
        if keep_sls:                 # the agent's own constant-height SLS window (AFM stages): keep it
            out["SLS"] = f"kept {sls}"
        elif any(sls.values()):
            for k in sls:
                gx.set("SPMC-sls-" + k, 0)
                time.sleep(0.1)
            now = {k: float(gx.get("SPMC-sls-" + k) or 0) for k in sls}
            out["SLS"] = f"{sls} -> {now}"
            if any(now.values()):
                out["stop"] = f"SLS window could not be cleared (still {now}) -- check GXSM before scanning"
        else:
            out["SLS"] = "off"
        return out

    LEVEL_MAX_SLOPE = 0.0002     # A/A along fast X (0.18 A over 900 A; ~1 pm over a 60 A AFM frame). Was 0.001
                                 # with the old pixel-difference estimate (+-5e-4 noise); terrace fit: +-2e-5

    LEVEL_MIN_FLAT_FRAC = 0.6    # below this the surface is not 'mostly flat' -> the operator levels by hand
    LEVEL_BASELINE_A = 30.0      # slope from height differences over this distance (A) along the fast axis
    LEVEL_PROBE_MIN = 0.0005     # A/A: smallest sign-probe change (0.45 A over 900 A, ~10x the terrace-fit noise)
    LEVEL_PROBE_MIN_RESPONSE = 0.00015   # A/A: slope change below this tells nothing about the sign
    LEVEL_SIGN_FILE = "leveling_sign.json"   # in logs/: learned sign per slope parameter and rotation

    def _ag_robust_fast_x_slope(self, line_count=64):
        """Fast-X slope of the recent lines, robust against steps and molecules.

        Main estimate: terrace_slope(), a line fit to the dominant terrace of each line only (molecules, islands
        and other terraces masked out). Start value and fallback: median of the height differences over
        LEVEL_BASELINE_A along X, differences far outside the terrace distribution (steps, molecule edges; > 4 MAD)
        excluded. Also stores the data for the Scan Leveling tab plot in self._ag_level_last.

        Instrument: reads only (scan data of channel 0 via PySHM get_slice, scan settings).

        Args:
            line_count (int, optional): number of the most recent scan lines to use. Defaults to 64.

        Returns:
            tuple: (slope, flat, fit, rotation, settings) -- slope (float): terrace-fit slope in A/A; flat (float): median
            per-line fraction (0..1) within +-0.5 A of the dominant terrace level; fit (float | None): plain line-fit
            slope of the mean profile in A/A; rotation (float): scan rotation in deg; settings (dict): scan settings.

        Raises:
            ValueError: when fewer than 50 finite height differences are available.
        """
        import numpy as np
        from microscope_coordinates import ScanGeometry
        gx = self.runner.connect()
        dims = gx.get_dimensions(self.runner.role_channel("topo"))
        ny, y = int(dims[1]), int(float(gx.y_current()))
        y0 = max(0, min(ny - 1, y) - int(line_count) + 1)
        yn = max(1, min(int(line_count), y - y0 + 1))
        strip = np.asarray(self.runner.get_slice_array(gx, None, 0, 0, y0, yn), float)
        S = self.runner._scan_settings(None)
        px = ScanGeometry.from_settings(S).step_x_A
        # height differences over a fixed ~LEVEL_BASELINE_A baseline, not pixel to pixel: lag-1 differences are
        # skewed by the feedback response along the fast axis (~+0.001 A/A bias on level Au, 2026-12-21 check on
        # scans 1090-1101: lag 1 +0.0005..+0.0017, lag 16 / 48 agree to ~1e-4) and too noisy for a 0.001 limit
        nx = strip.shape[1]
        lag = int(max(1, min(round(self.LEVEL_BASELINE_A / px), nx // 4)))
        d = ((strip[:, lag:] - strip[:, :-lag]) / (lag * px)).ravel()
        d = d[np.isfinite(d)]
        if d.size < 50:
            raise ValueError("not enough scan data for a slope")
        m = float(np.median(d))
        mad = float(np.median(np.abs(d - m))) * 1.4826 + 1e-9
        keep = np.abs(d - m) < 4 * mad
        sl_diff = sl = float(np.median(d[keep]))
        # main estimate: line fit to the dominant terrace only (molecules / islands / other terraces masked out);
        # 2026-12-21 on scans 1088-1101: scatter +-2e-5 A/A (64 lines), steps no longer pull it (plain fit +0.003)
        ts, tmask = terrace_slope(strip, px, sl_diff)
        method = "terrace fit" if ts is not None else f"median of {lag * px:.0f} A differences (terrace fit failed)"
        if ts is not None:
            sl = ts
        with warnings.catch_warnings():            # columns without terrace points: NaN, no warning
            warnings.simplefilter("ignore", RuntimeWarning)
            prof_t = None
            if tmask.any():                       # for the plot: each line's terrace shifted onto z = sl * x
                xa_ = np.arange(strip.shape[1]) * px
                al = np.full(strip.shape, np.nan)
                for i, tm in enumerate(tmask):
                    if tm.any():
                        al[i, tm] = strip[i, tm] - strip[i, tm].mean() + sl * xa_[tm].mean()
                prof_t = np.nanmean(al, axis=0)
        # 'mostly flat': per line, the fraction within +-0.5 A of the line's dominant terrace level (slope removed);
        # molecules (1.5-2 A) and a second terrace behind a step count as not flat. Calibrated on 2026-12-08 maps:
        # flat 86 %, one big step 69 %, step + ribbons 44-49 %, dense ribbon zoom 35 % (slope there bogus).
        xa = np.arange(strip.shape[1]) * px
        fr = []
        for line in strip:
            r = (line - sl * xa)
            r = r[np.isfinite(r)]
            if r.size < 10:
                continue
            h, e = np.histogram(r, bins=np.arange(r.min(), r.max() + 0.1, 0.1))
            fr.append(float(np.mean(np.abs(r - (e[np.argmax(h)] + 0.05)) < 0.5)))
        flat = float(np.median(fr)) if fr else 0.0
        prof = np.nanmean(strip, axis=0)
        ok = np.isfinite(prof)
        fit = float(np.polyfit(xa[ok], prof[ok], 1)[0]) if ok.sum() > 3 else None
        self._ag_level_last = {"xa": xa, "prof": prof, "slope": sl, "fit": fit, "flat": flat, "y0": y0, "yn": yn,
                               "d": d, "lag_px": lag, "baseline_A": round(lag * px, 1), "slope_diff": sl_diff,
                               "method": method, "prof_terrace": prof_t, "terrace_frac": float(tmask.mean()), "keep_lo": m - 4 * mad, "keep_hi": m + 4 * mad}   # for the Scan Leveling tab plot
        return sl, flat, fit, float(S.get("Rotation", 0.0)), S

    @staticmethod
    def _ag_level_axis(rot):
        """Which leveling slope the fast scan axis measures, and the sign factor relative to rotation 0.

        0 -> slope-x (+1), 180 -> slope-x (-1), +90 -> slope-y (-1: fast axis along world -Y, operator 2026-12-10),
        -90/270 -> slope-y (+1). None for other rotations (tolerance +-5 deg).

        Args:
            rot (float): scan rotation in deg.

        Returns:
            tuple: (key, factor) -- key (str | None): "dsp-adv-scan-slope-x", "dsp-adv-scan-slope-y" or None;
            factor (float): +1.0 / -1.0, 0.0 when key is None.
        """
        r = float(rot) % 360.0
        for c, key, fac in ((0, "dsp-adv-scan-slope-x", 1.0), (360, "dsp-adv-scan-slope-x", 1.0),
                            (180, "dsp-adv-scan-slope-x", -1.0), (90, "dsp-adv-scan-slope-y", -1.0),
                            (270, "dsp-adv-scan-slope-y", 1.0)):
            if abs(r - c) <= 5:
                return key, fac
        return None, 0.0

    def _ag_step_level_check(self, goal=None, wait_lines=64, max_wait_s=360, sign=None, gain=None, dmax=None,
                             verify_delay_s=None, verify_lines=None, max_slope=None):
        """Check that the running scan is level along the fast axis and correct it (operator rule 2026-12-08).

        After a hyperjump / initial start (piezo creep!) and before constant-height AFM, check that the scan is level
        along the fast X axis and correct it. Pre-requisite: a mostly flat surface. Robust slope (steps and molecules
        excluded); if the surface is not mostly flat the operator levels by hand (inspecting the scan lines). Correction
        like the Scan Leveling tab: dsp-adv-scan-slope-x (or -y, by rotation) += sign*gain*slope, |delta| <=
        max_abs_delta, verify after the delay; worse -> the previous value is restored. On success the goal state gets
        "leveled_t" and a "level_check" ledger entry.

        Instrument: reads scan data; may change the scan slope leveling (dsp-adv-scan-slope-x / -y). Waits up to
        max_wait_s for scan lines plus verify_delay_s.

        Args:
            goal (str | None, optional): goal name for the state / ledger record. Defaults to None.
            wait_lines (int, optional): fresh lines of the running scan needed (and used) for the slope. Defaults to 64.
            max_wait_s (float, optional): maximum wait for those lines in s. Defaults to 360.
            sign (float | None, optional): correction sign for rotation 0; None = config scan_leveling.correction_sign
                (-1.0). Defaults to None.
            gain (float | None, optional): correction gain; None = config scan_leveling.correction_gain (1.0).
                Defaults to None.
            dmax (float | None, optional): maximum |slope change| per correction in A/A; None = config
                scan_leveling.max_abs_delta (0.005). Defaults to None.
            verify_delay_s (float | None, optional): wait before the verification in s; None = config
                scan_leveling.verify_delay_s (20). Defaults to None.
            verify_lines (int | None, optional): lines used for the verification slope; None = config
                scan_leveling.verify_line_count (16). Defaults to None.
            max_slope (float | None, optional): tolerated |slope| in A/A; None = LEVEL_MAX_SLOPE. Defaults to None.

        Returns:
            dict: "slope_A_per_A" (float), "flat_fraction" (float, 0..1), "plain_fit_slope" (float | None); then
            "level": "ok", or the correction keys "corrected", "parameter", "previous", "applied",
            "slope_after_A_per_A", "sign_used"; "stop" (str) when not level-able (rotation, not flat, correction worse
            or still tilted, no scan lines). {"dry_run": True} in dry-run mode.

        Raises:
            ValueError: from _ag_robust_fast_x_slope when too little scan data is available.
        """
        if self.runner.dry_run:
            return {"dry_run": True}
        gx = self.runner.connect()
        t0 = time.time()
        while time.time() - t0 < max_wait_s:                 # needs >= wait_lines fresh lines of the running scan
            try:
                y = int(float(gx.y_current()))
            except Exception:
                y = -1
            if y >= wait_lines:
                break
            time.sleep(3.0)
        else:
            return {"stop": f"level check: only {y} lines after {max_wait_s} s -- is a scan running?"}
        sl, flat, fit, rot, S = self._ag_robust_fast_x_slope(wait_lines)
        max_slope = self.LEVEL_MAX_SLOPE if max_slope is None else float(max_slope)
        out = {"slope_A_per_A": round(sl, 5), "flat_fraction": round(flat, 2),
               "plain_fit_slope": None if fit is None else round(fit, 5)}
        ax_key, ax_fac = self._ag_level_axis(rot)
        if ax_key is None:
            out["stop"] = f"scan rotation {rot:.0f} deg: level by hand (fast axis is not X or Y)"
            return out
        if flat < self.LEVEL_MIN_FLAT_FRAC:
            out["stop"] = (f"surface not mostly flat here ({flat:.0%} flat terrace in the recent lines: steps / molecules) "
                           "-- please level by hand (Scan Leveling tab, inspecting the scan lines)")
            return out
        if abs(sl) <= max_slope:
            out["level"] = "ok"
        else:
            key = ax_key
            prev = float(S.get(key) or 0.0)
            cd = self.controller_default
            sign = float(cd("scan_leveling.correction_sign", -1.0) if sign is None else sign)
            gain = float(cd("scan_leveling.correction_gain", 1.0) if gain is None else gain)
            dmax = float(cd("scan_leveling.max_abs_delta", 0.005) if dmax is None else dmax)
            vdel = float(cd("scan_leveling.verify_delay_s", 20.0) if verify_delay_s is None else verify_delay_s)
            vlin = int(cd("scan_leveling.verify_line_count", 16) if verify_lines is None else verify_lines)
            setter = (lambda v: self.runner.set_scan_slope_leveling(slope_x=v)) if key.endswith("x") else \
                (lambda v: self.runner.set_scan_slope_leveling(slope_y=v))
            # effective sign (slope param change per measured slope, incl. the rotation factor): learned per axis +
            # rotation from earlier corrections (logs/leveling_sign.json); without a note the configured rotation-0
            # sign x rotation factor is only a guess and is tested by a small probe change first
            skey = f"{key}@{int(round(rot)) % 360}"
            learned = self._lev_signs().get(skey)
            s_eff = float(learned["sign"]) if learned else ax_fac * sign
            notes, cur, sl_now = [], prev, sl
            if not learned:
                pm = min(dmax, max(self.LEVEL_PROBE_MIN, 0.4 * abs(sl)))
                dp = math.copysign(pm, s_eff * sl)
                sl_p, nl = self._lev_apply_measure(gx, setter, cur + dp, vdel, vlin)
                k = (sl_p - sl) / dp
                out["probe"] = {"delta": round(dp, 6), "slope_after": round(sl_p, 5), "new_lines": nl,
                                "response": round(k, 3)}
                if abs(sl_p - sl) < max(self.LEVEL_PROBE_MIN_RESPONSE, 0.3 * pm):
                    setter(prev)
                    out["stop"] = (f"sign probe inconclusive (slope {sl:+.5f} -> {sl_p:+.5f} A/A for a {dp:+.5f} "
                                   "change) -- previous value restored; level by hand or retry on a flatter area")
                    notes.append(out["stop"])
                else:
                    s_new = -1.0 if k > 0 else 1.0
                    if s_new != s_eff:
                        notes.append(f"{skey}: probe showed the configured sign goes the WRONG way "
                                     f"(sign {s_eff:+.0f} -> {s_new:+.0f}, response {k:+.2f})")
                    s_eff, cur, sl_now = s_new, cur + dp, sl_p
                    self._lev_learn(skey, s_eff, k, notes)
            if not out.get("stop"):
                kk = abs(learned["k"]) if learned and learned.get("k") and 0.5 <= abs(learned["k"]) <= 2.0 else 1.0
                for attempt in (1, 2):
                    delta = max(-dmax, min(dmax, s_eff * gain * sl_now / kk))
                    base_sl = sl_now
                    sl2, nl = self._lev_apply_measure(gx, setter, cur + delta, vdel, vlin)
                    k = (sl2 - base_sl) / delta if delta else 0.0
                    out.update(corrected=True, parameter=key, previous=prev, applied=round(cur + delta, 6),
                               slope_after_A_per_A=round(sl2, 5), verify_new_lines=nl, sign_used=s_eff,
                               sign_source="learned" if learned else "probe")
                    if abs(sl2) < abs(base_sl):
                        if abs(sl2 - base_sl) >= self.LEVEL_PROBE_MIN_RESPONSE:
                            self._lev_learn(skey, s_eff, k, notes)
                        cur = cur + delta
                        break
                    setter(cur)                       # worse: back to the value before this step
                    notes.append(f"{skey}: correction went the WRONG way with sign {s_eff:+.0f} "
                                 f"(slope {base_sl:+.5f} -> {sl2:+.5f} A/A) -- value restored"
                                 + ("; retrying with the flipped sign" if attempt == 1 else ""))
                    s_eff = -s_eff
                    self._lev_learn(skey, s_eff, None, notes, flipped=True)
                    if attempt == 2:
                        setter(prev)
                        out["applied"] = prev
                        out["stop"] = ("leveling went the wrong way with both signs -- previous value restored; "
                                       "please level by hand (Scan Leveling tab)")
                if not out.get("stop") and abs(out.get("slope_after_A_per_A", 0)) > 2 * max_slope:
                    out["stop"] = (f"still tilted after the correction ({out['slope_after_A_per_A']:.4f} A/A) -- "
                                   "run it again or check the Scan Leveling tab")
            if notes:
                out["notes"] = notes
                w_ = getattr(self, "_ag_scanwatch", None)
                for n_ in notes:
                    if "WRONG" in n_ and w_ is not None:
                        try:
                            w_._emit("LEVEL-SIGN", n_, "warn")
                        except Exception:
                            pass
        try:                                     # every level check, whoever runs it (agent / tab, goal or not)
            rec = {"t": time.strftime("%Y-%m-%d %H:%M:%S"), "goal": goal, "rotation_deg": rot, "lines": wait_lines,
                   "offset_A": [S.get("OffsetX"), S.get("OffsetY")], "operation": getattr(
                       self, "microscope_operation_owner", None) and self.microscope_operation_owner.get("name"), **out}
            os.makedirs(os.path.join(HERE, "logs"), exist_ok=True)
            with open(os.path.join(HERE, "logs", "leveling.jsonl"), "a") as f:
                f.write(json.dumps(rec, default=str) + "\n")
        except Exception:
            pass
        if _goal_ok(goal) and out.get("notes"):
            import spm_goals as G
            G.ledger_add(goal, {"kind": "level_sign_note", "notes": out["notes"]})
        if _goal_ok(goal) and not out.get("stop"):
            import spm_goals as G
            st = G.load_state(goal)
            st["leveled_t"] = time.time()
            G.save_state(goal, st)
            G.ledger_add(goal, {"kind": "level_check", **out})
        return out

    def _lev_signs(self):
        """Learned leveling signs (logs/leveling_sign.json).

        Returns:
            dict[str, dict]: "<slope parameter>@<rotation deg>" -> {"sign": +-1.0, "k": float | None (measured
                slope change per parameter change), "n": int (confirmations), "flips": int, "t": str, "notes":
                list[str] (last few)}; {} when there is no file yet.
        """
        try:
            return json.load(open(os.path.join(HERE, "logs", self.LEVEL_SIGN_FILE)))
        except Exception:
            return {}

    def _lev_learn(self, skey, sign, k, notes, flipped=False):
        """Record the sign that worked (or the flipped one after a wrong-way step) for one axis and rotation.

        Args:
            skey (str): "<slope parameter>@<rotation deg>".
            sign (float): effective sign (+-1) to use next time.
            k (float | None): measured slope change per parameter change, None if not measured.
            notes (list[str]): notes of this level check (the last 5 are kept with the entry).
            flipped (bool, optional): the sign was flipped after a wrong-way step. Defaults to False.

        Returns:
            None.
        """
        d = self._lev_signs()
        e = d.get(skey) or {"n": 0, "flips": 0, "notes": []}
        e.update(sign=float(sign), t=time.strftime("%Y-%m-%d %H:%M:%S"))
        if k is not None:
            e["k"] = round(float(k), 3)
            e["n"] = int(e.get("n", 0)) + 1
        if flipped:
            e["flips"] = int(e.get("flips", 0)) + 1
        e["notes"] = (list(e.get("notes") or []) + [f"{e['t']} {n}" for n in notes])[-5:]
        d[skey] = e
        try:
            os.makedirs(os.path.join(HERE, "logs"), exist_ok=True)
            with open(os.path.join(HERE, "logs", self.LEVEL_SIGN_FILE), "w") as f:
                json.dump(d, f, indent=1)
        except Exception:
            pass

    def _lev_apply_measure(self, gx, setter, value, vdel, vlin):
        """Set a slope value, then measure the fast-axis slope on lines scanned after the change only.

        Instrument: changes the scan slope leveling; reads scan data.

        Args:
            gx (Any): connected gxsm4 process object (y_current()).
            setter (Callable[[float], Any]): writes the slope parameter.
            value (float): new slope parameter value in A/A.
            vdel (float): minimum wait after the change in s.
            vlin (int): new lines to wait for and measure on (at most max(120 s, 4 x vdel) wait).

        Returns:
            tuple: (slope, new_lines) -- slope (float): measured slope in A/A; new_lines (int): lines scanned since
                the change (a new frame restarting at line 0 counts from there).
        """
        try:
            y_set = int(float(gx.y_current()))
        except Exception:
            y_set = -1
        setter(value)
        time.sleep(vdel)
        t1, y2 = time.time(), y_set
        while time.time() - t1 < max(120.0, 4 * vdel):
            try:
                y2 = int(float(gx.y_current()))
            except Exception:
                break
            if (y2 >= y_set + vlin) or (y_set >= 0 and y2 < y_set and y2 >= vlin):
                break
            time.sleep(2.0)
        sl2 = self._ag_robust_fast_x_slope(vlin)[0]
        return sl2, (y2 - y_set) if y2 >= y_set else y2

    def _ag_step_level_rotated(self, goal=None, rotation=None, lines=32, settle_lines=2):
        """Level the other scan axis on the fly: rotate the running scan, level its fast axis, rotate back.

        Sets Rotation to `rotation` while the scan runs (gxsm applies it from the next lines), waits for
        settle_lines + lines fresh lines, runs the normal level check (_ag_step_level_check, learned sign for that
        rotation) on them, then always restores the previous rotation (also after a failure).

        Instrument: changes the scan rotation (temporarily) and possibly the slope leveling; reads scan data.

        Args:
            goal (str | None, optional): goal for the ledger. Defaults to None.
            rotation (float | None, optional): rotation in deg during the check; None = current - 90. Defaults to
                None.
            lines (int, optional): fresh lines at the new rotation for the slope. Defaults to 32.
            settle_lines (int, optional): lines skipped after the rotation change. Defaults to 2.

        Returns:
            dict: the level-check result plus "rotated" {"from": deg, "to": deg, "restored": bool}; {"stop": str}
                when no scan runs, in constant-height AFM, or the rotation could not be set; {"dry_run": True}.
        """
        if self.runner.dry_run:
            return {"dry_run": True}
        if (self._ag_afm_state() or {}).get("afm"):
            return {"stop": "level on the other axis: constant-height AFM -- switch to STM first"}
        if not self.scan_is_busy_report().get("busy"):
            return {"stop": "level on the other axis needs a running scan (it rotates on the fly)"}
        gx = self.runner.connect()
        r0 = float(self.runner._scan_settings(None).get("Rotation", 0.0) or 0.0)
        r1 = (r0 - 90.0) if rotation is None else float(rotation)
        if r1 > 180.0:
            r1 -= 360.0
        if r1 <= -360.0:
            r1 += 360.0
        y0 = int(float(gx.y_current()))
        rec = self.set_rotation(r1, arm=True)
        if isinstance(rec, dict) and (rec.get("error") or rec.get("blocked") or rec.get("cancelled")):
            return {"stop": f"rotation {r1:+.0f} deg not set: {str(rec)[:160]}"}
        out = {}
        try:
            need, t0 = settle_lines + lines, time.time()
            while time.time() - t0 < max(180.0, 6.0 * need):       # fresh lines at the new rotation
                y = int(float(gx.y_current()))
                if y >= y0 + need or (y < y0 and y >= need):
                    break
                time.sleep(2.0)
            else:
                out = {"stop": f"only {y - y0} new lines at {r1:+.0f} deg -- is the scan still running?"}
            if not out:
                out = self._ag_step_level_check(goal, wait_lines=lines, max_wait_s=30)
        finally:
            back = self.set_rotation(r0, arm=True)
            ok = not (isinstance(back, dict) and (back.get("error") or back.get("blocked") or back.get("cancelled")))
            out["rotated"] = {"from": r0, "to": r1, "restored": ok}
            if not ok:
                out["stop"] = f"ROTATION NOT RESTORED to {r0:+.0f} deg ({str(back)[:120]}) -- set it by hand"
        return out

    def _ag_needs_level(self, goal):
        """Level check due: a new site (hyperjump / start) and no level check since.

        Instrument: none (goal state only).

        Args:
            goal (str | None): goal name.

        Returns:
            bool: True if the goal's "leveled_t" is older than the current site start; False without a goal.
        """
        if not _goal_ok(goal):
            return False
        import spm_goals as G
        import spm_navigation as N
        st = G.load_state(goal)
        return float(st.get("leveled_t") or 0) < N.site_start(st)

    def _ag_step_start(self, keep_sls=False):
        """Start a scan after the scan sanity checks, and verify that it keeps running.

        A start shortly after a stop can end at once (GXSM saves the old buffer as a new scan); then the scan is started
        once more, and a second immediate end stops the plan.

        Instrument: switches AFM -> STM first for a full-frame scan (forced STM guard, unless keep_sls), corrects the
        scan options (_ag_scan_sanity) and starts the scan (GXSM "startscan"); sets self._ag_started_t.

        Args:
            keep_sls (bool, optional): constant-height start inside the agent's SLS window: no STM guard and the SLS
                window is kept. Defaults to False.

        Returns:
            dict: {"status": str, "checks": dict} (+ "restart" (str) after a successful second start); "stop" (str)
            when the scan ended at once twice; or the sanity / guard result holding "stop".
        """
        guard = None
        if not keep_sls and not self.runner.dry_run:     # a full-frame (STM) scan: never in constant height
            guard = self._ag_stm_guard("STM scan start (full frame)", force=True)
            if guard and guard.get("stop"):
                return guard
        chk = self._ag_scan_sanity(keep_sls=keep_sls)
        if guard:
            chk = dict(chk, **guard)
        if chk.get("stop"):
            return chk
        rec = self.runner.call_gxsm("startscan", name="agent_startscan")
        self._ag_started_t = time.time()       # live watch: a line-index drop after this is OUR new scan, not a repeat
        out = {"status": rec.status, "checks": chk}
        if self.runner.dry_run:
            return out
        # 2026-12-16: a start shortly after a stop can end at once (gxsm saved the old buffer as a new scan
        # 1 s later, e.g. Chevron880) and the plan then waited for hours. Verify the scan is still running.
        for attempt in (1, 2):
            time.sleep(4.0)
            if not self._ag_scan_ended_at_once():
                if attempt == 2:
                    out["restart"] = "first start ended at once; restarted OK"
                return out
            if attempt == 1:
                time.sleep(3.0)
                rec = self.runner.call_gxsm("startscan", name="agent_startscan_retry")
                out["status"] = rec.status
        out["stop"] = ("scan ended right after Start twice (EndOfScan within seconds, old buffer saved) "
                       "-- check GXSM / RPSPMC stream before continuing")
        return out

    @staticmethod
    def _ag_scan_ended_at_once(max_s=15.0):
        """True if the last '*StartScan' in the gxsm event log is followed by '*EndOfScan' within max_s seconds.

        Instrument: none (reads the tail of the newest ~/Ev_*.log file).

        Args:
            max_s (float, optional): maximum StartScan -> EndOfScan time in s that counts as "ended at once".
                Defaults to 15.0.

        Returns:
            bool: True for an immediate end; False otherwise or when the log is not readable.
        """
        try:
            p = sorted(glob.glob(os.path.expanduser("~/Ev_*.log")), key=os.path.getmtime)[-1]
            with open(p, "rb") as f:
                f.seek(max(0, os.path.getsize(p) - 40000))
                tail = f.read().decode("utf-8", "replace").splitlines()
            i = max((k for k, ln in enumerate(tail) if "*StartScan" in ln), default=None)
            if i is None:
                return False
            t0 = time.mktime(time.strptime(tail[i][:24], "%a %b %d %H:%M:%S %Y"))
            for ln in tail[i + 1:]:
                if "*EndOfScan" in ln:
                    t1 = time.mktime(time.strptime(ln[:24], "%a %b %d %H:%M:%S %Y"))
                    return t1 - t0 <= max_s
            return False
        except Exception:
            return False

    def _ag_step_check_clean(self):
        """Check the lines scanned so far for line noise and jumps (clean scan before AFM).

        Instrument: reads only (scan image of channel 0 up to the current line, inside the active SLS window).

        Returns:
            dict: _ag_quality result {"lines": int, "line_noise_A": float, "line_jumps": int, "clean": bool}, with
            "stop" (str) when not clean; {"stop": str} when fewer than 20 lines are scanned; {"dry_run": True} in
            dry-run mode.
        """
        if self.runner.dry_run:
            return {"dry_run": True}
        sls = self.active_sls_window() if hasattr(self, "active_sls_window") else None
        img, meta = self.runner.fetch_scan_image_to_line(channel=None, store_last=False, sls_window=sls)
        import numpy as np
        a = np.asarray(img, float)
        if a.shape[0] < 20:
            return {"stop": f"only {a.shape[0]} lines scanned yet -- execute this check again a bit later"}
        res = self._ag_quality(a)
        if not res["clean"]:
            res["stop"] = "scan not clean -- check tip / conditions before AFM"
        return res

    # ---- constant-height AFM in SLS windows (operator workflow, 2026-12-12) ----
    # The operator keeps the STM frame (context), raises the pixel count to ~0.125 A/px and scans constant height only
    # in SLS sub-windows set from a rectangle: (1) small window over the molecule core to adjust Z (a full frame per Z
    # step would take forever), (2) a test of the whole object + border at 20 A/s, (3) the final image of that window
    # at 15 A/s. The agent computes the same windows from the target position and size.
    @staticmethod
    def _ag_sls_pixels(S, center, w_A, h_A):
        """SLS window {xs, xn, ys, yn} (pixels of the current frame) for a w x h A box centred on the world point.

        The window is clamped to the frame (at least 2 x 2 pixels, one pixel off the edges).

        Args:
            S (dict): scan settings (runner._scan_settings).
            center (Sequence[float]): box centre (world x, y) in A.
            w_A (float): box width in A.
            h_A (float): box height in A.

        Returns:
            tuple: (window, geometry) -- window (dict): {"xs", "xn", "ys", "yn"} int pixel start / count in x and y;
            geometry (microscope_coordinates.ScanGeometry): the frame geometry used.
        """
        from microscope_coordinates import ScanGeometry
        geo = ScanGeometry.from_settings(S)
        loc = geo.world_to_local(center[0], center[1])
        tl = geo.local_to_pixel(loc.x_A - w_A / 2.0, loc.y_A + h_A / 2.0)
        nx, ny = int(geo.points_x), int(geo.points_y)
        xs = max(1, min(nx - 3, int(round(tl.px))))
        ys = max(1, min(ny - 3, int(round(tl.py))))
        xn = max(2, min(nx - 1 - xs, int(round(w_A / geo.step_x_A)) + 1))
        yn = max(2, min(ny - 1 - ys, int(round(h_A / geo.step_y_A)) + 1))
        return {"xs": xs, "xn": xn, "ys": ys, "yn": yn}, geo
