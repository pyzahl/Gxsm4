"""copilot_agent/live_view.py -- Perception of the running scan: live picture with marked features and watcher marks ...

Moved out of microscope_gradio_agent.py (2026-12-21 restructure)."""
import math
import os
import time


import recognition as REC

from . import constants as K  # K.AFM_CURRENT_LEVEL_PA is changed at runtime: one shared value
from .constants import (
    AFM_LIFT_A, AFM_Q_EVERY_ROWS, KIND_STYLE, LIVE_FETCH_MIN_S_AFM,
)
from .common import _goal_ok


class AgentLiveViewMixin:
    """Perception of the running scan: live picture with marked features and watcher marks, live STM/AFM analysis,
    AFM image quality, coverage map. Reads data only; decisions are made in loop.py."""

    def _ag_live_state(self):
        """The live-scan perception state (created on first use as self._ag_live).

        Returns:
            dict: mutable state shared by the watch loop and the live analysis: "y" (int, last row seen), "t_fetch"
            (float, epoch s), "settings" (dict | None, cached scan settings of CH0), "scanning" (bool), "finished_t"
            (float | None), "fig" (matplotlib Figure | None, live picture), "fmap" (dict | None, feature map),
            "quality" (dict | None, see _ag_quality), "hazards" (set of (int, int) 20 A grid keys already reported),
            "msg" (str); later also "afm", "afm_q", "rows", "ny", "live_ids", "user_stopped", ...
        """
        if not hasattr(self, "_ag_live"):
            self._ag_live = {"y": -1, "t_fetch": 0.0, "settings": None, "scanning": False, "finished_t": None,
                             "fig": None, "fmap": None, "quality": None, "hazards": set(), "msg": ""}
        return self._ag_live

    def _ag_watch_obj(self, folder):
        """The scan watcher (spm_scan_watch.ScanWatch), created on first use with self._ag_on_event as event callback.

        Args:
            folder (str | None): session data folder; replaces the watcher's folder if given.

        Returns:
            spm_scan_watch.ScanWatch: the shared watcher (self._ag_scanwatch).
        """
        import spm_scan_watch as W
        w = getattr(self, "_ag_scanwatch", None)
        if w is None:
            w = W.ScanWatch(folder=folder, on_event=self._ag_on_event)
            self._ag_scanwatch = w
        w.folder = folder or w.folder
        return w

    # ---- live analysis ----
    @staticmethod
    def _ag_quality(a):
        """Line noise and line-jump statistics of a (partial) STM topography image.

        Each row is median-levelled; noise = median over rows of the std of the x-differences, jumps = row-to-row
        median steps > 0.5 A.

        Args:
            a (array_like, shape (rows, nx), float): topography in A.

        Returns:
            dict | None: {"lines" (int), "line_noise_A" (float, A), "line_jumps" (int), "clean" (bool: noise
            < 0.15 A and <= 1 jump)}; None if a is not 2D or has fewer than 5 rows.
        """
        import numpy as np
        a = np.asarray(a, float)
        if a.ndim != 2 or a.shape[0] < 5:
            return None
        a = a - np.median(a, axis=1, keepdims=True)
        dl = np.abs(np.diff(np.median(a, axis=1)))
        noise = float(np.median(np.std(np.diff(a, axis=1), axis=1)))
        jumps = int((dl > 0.5).sum())
        return {"lines": int(a.shape[0]), "line_noise_A": round(noise, 3), "line_jumps": jumps,
                "clean": noise < 0.15 and jumps <= 1}

    def _ag_live_analyse(self, st):
        """Fetch the scanned part of CH0 (SLS-aware) and analyse it: constant-height AFM -> _ag_live_afm; STM ->
        feature map (recognition task "feature_map", from 16 rows on), line quality, LIVE-HAZARD events for new tall
        objects (> 3.5 A) and NOISY-SCAN events, and the live picture.

        Results go into st (fmap, quality, rows, ny, afm, fig); scan settings are cached in st["settings"] and
        re-read once if the frame no longer fits.

        Args:
            st (dict): live state from _ag_live_state() (updated in place).

        Returns:
            None.
        """
        import numpy as np
        sls = self.active_sls_window() if hasattr(self, "active_sls_window") else None
        img, meta = self.runner.fetch_scan_image_to_line(channel=None, store_last=False, sls_window=sls)
        img = np.asarray(img, float)
        if img.ndim != 2 or img.shape[0] < 3:
            return
        if not st["settings"]:
            st["settings"] = self.runner._scan_settings(None)
        S = st["settings"]
        nx, ny = int(S.get("PointsX") or img.shape[1]), int(S.get("PointsY") or img.shape[0])
        h, w = img.shape[0] - 1, img.shape[1]                    # last fetched line may be partial
        y0 = int(meta.get("y_start", sls["ys"])) if sls else 0
        x0 = int(sls["xs"]) if sls else 0
        if y0 + h > ny or x0 + w > nx:                          # cached settings stale (frame changed)? re-read once
            st["settings"] = S = self.runner._scan_settings(None)
            nx, ny = int(S.get("PointsX") or img.shape[1]), int(S.get("PointsY") or img.shape[0])
        h, w = max(0, min(h, ny - y0)), max(0, min(w, nx - x0))  # never write past the frame (last line / SLS edge)
        if h < 3 or w < 3:
            return
        img = img[:h + 1, :w]
        if self._ag_is_const_height(img[:h]):
            return self._ag_live_afm(st, img[:h], meta, sls, y0, x0, h, w)
        st["afm"] = None
        full = np.zeros((ny, nx))
        full[y0:y0 + h, x0:x0 + w] = img[:h]
        scan = {"_topo": full, "nx": nx, "ny": ny, "rangex": float(S.get("RangeX")), "rangey": float(S.get("RangeY")),
                "dx": float(S.get("RangeX")) / nx, "dy": float(S.get("RangeY")) / ny,
                "offsetx": float(S.get("OffsetX") or 0), "offsety": float(S.get("OffsetY") or 0),
                "alpha": float(S.get("Rotation") or 0), "name": "live scan"}
        fmap = REC.run("feature_map", None, None, scan=scan, window=(y0, y0 + h, x0, x0 + w)) if h >= 16 else {}
        st["fmap"], st["quality"] = fmap, self._ag_quality(img[:h])
        st["rows"], st["ny"] = y0 + h, ny
        # new tall objects appearing in the fresh lines -> event (the first ones of a scan are just learned)
        w_ = getattr(self, "_ag_scanwatch", None)
        for hz in (fmap or {}).get("hazards") or []:
            k = (round(hz["xy"][0] / 20), round(hz["xy"][1] / 20))
            if k not in st["hazards"]:
                st["hazards"].add(k)
                if w_ is not None:
                    w_._last_kind.pop("LIVE-HAZARD", None)
                    w_._emit("LIVE-HAZARD", f"tall object (> 3.5 A, h {hz.get('height_A')} A) at ({hz['xy'][0]:.0f}, "
                                            f"{hz['xy'][1]:.0f}) A world -- keep the tip away", "warn", xy=hz["xy"])
        q = st["quality"] or {}
        if w_ is not None and q and not q.get("clean") and q.get("lines", 0) >= 20:
            w_._emit("NOISY-SCAN", f"line noise {q['line_noise_A']} A, {q['line_jumps']} line jumps -- unstable tip or "
                                   f"external noise?", "warn")
        st["fig"] = self._ag_live_figure(img[:h], meta, fmap, st)

    def _ag_live_afm(self, st, z, meta, sls, y0, x0, h, w):
        """Constant-height AFM watch: Z (CH0) is the set height unless the current level is exceeded (then Z lifts
        to protect the tip), so watch Z lifts, the Current (CH1) against the current level, and dFrequency (CH2):
        background drift (tip closer / farther), row steps (CO pickup / loss), noise and contrast.

        Runs at most every LIVE_FETCH_MIN_S_AFM s. Stores the measurements in st["afm"], triggers the image quality
        judgement (_ag_afm_quality_maybe) and the AFM hold tick, emits I-LIMIT / I-NEAR-LIMIT / dF-DRIFT / Z-HIGH /
        dF-ROW-STEP watch events and draws the AFM live picture into st["fig"].

        Args:
            st (dict): live state from _ag_live_state() (updated in place; "afm" gets rows, lift_max_A, lift_pct,
                z_set_A, z_below_start_A, i_median_pA / i_p99_pA / i_max_pA, dF_bg_first_Hz / dF_bg_last_Hz,
                dF_noise_Hz, dF_contrast_Hz [p1, p99], dF_row_step_Hz / dF_row_step_row).
            z (np.ndarray, shape (h, w), float): Topo-Z rows of CH0 in A.
            meta (dict): fetch metadata of CH0 (fetch_scan_image_to_line).
            sls (dict | None): Sub Line Scan window {"xs", "xn", "ys", "yn"} in pixels, or None.
            y0 (int): frame row of the first fetched row.
            x0 (int): frame column of the first fetched column (unused here).
            h (int): number of complete rows.
            w (int): number of columns.

        Returns:
            None.
        """
        import numpy as np
        w_ = getattr(self, "_ag_scanwatch", None)
        if w_ is not None:
            w_.afm_mode = True                       # stricter current rule in the monitor checks
        if time.time() - st.get("t_afm", 0) < LIVE_FETCH_MIN_S_AFM and st.get("afm"):
            return
        st["t_afm"] = time.time()
        chans = {}
        for key, ch in (("i", self.runner.role_channel("current", False)), ("d", self.runner.role_channel("df", False))):
            if ch is None:                           # no current / dF channel in this channel setup
                chans[key] = None
                continue
            try:
                a, _ = self.runner.fetch_scan_image_to_line(channel=ch, store_last=False, sls_window=sls)
                a = np.asarray(a, float)[:h, :w]
                chans[key] = a if a.shape == z.shape else None
            except Exception as e:
                chans[key] = None
                st["afm_err"] = str(e)[:80]
        i_pA = None if chans["i"] is None else chans["i"] * 1000.0
        d = chans["d"]
        # Z lift above the set height (the set height = the lowest common Z level of the frame)
        zl = self._ag_row_lift(z)                    # set height = each line's low Z level (Z ref may step)
        lifted = zl > AFM_LIFT_A
        A = {"rows": [y0, y0 + h], "lift_max_A": round(float(zl.max()), 3),
             "lift_pct": round(100.0 * float(lifted.mean()), 2), "z_set_A": round(float(np.percentile(z, 5)), 2)}
        z0 = (getattr(self, "_agent_plan", None) or {}).get("z_start")
        if z0 is not None:
            # actual constant height vs the sf4 start (STM Z over the molecule): typically > 1 A below it once the
            # current reaches 50-100 pA; less -> hardly any contrast / inverted contrast (operator, 2026-12-12)
            A["z_below_start_A"] = round(float(z0) - A["z_set_A"], 2)
        if i_pA is not None:
            A.update(i_median_pA=round(float(np.median(i_pA)), 1), i_p99_pA=round(float(np.percentile(i_pA, 99)), 1),
                     i_max_pA=round(float(i_pA.max()), 1))
        if d is not None:
            dl = d - np.median(d, axis=1, keepdims=True)
            bg = np.array([np.median(r[np.abs(dl[k]) < 0.3]) if (np.abs(dl[k]) < 0.3).sum() > 20 else np.median(r)
                           for k, r in enumerate(d)])         # background dF per row (features excluded)
            A.update(dF_bg_first_Hz=round(float(np.median(bg[:5])), 3), dF_bg_last_Hz=round(float(np.median(bg[-5:])), 3),
                     dF_noise_Hz=round(float(np.median(np.std(np.diff(dl, axis=1), axis=1)) / np.sqrt(2)), 4),
                     dF_contrast_Hz=[round(float(np.percentile(dl, 1)), 2), round(float(np.percentile(dl, 99)), 2)])
            k = 3                                            # row step: 3-row medians before / after
            steps = [(j, float(np.median(bg[j:j + k]) - np.median(bg[j - k:j]))) for j in range(k, len(bg) - k + 1)]
            big = max(steps, key=lambda t: abs(t[1]), default=(None, 0.0))
            A["dF_row_step_Hz"], A["dF_row_step_row"] = round(big[1], 2), (None if big[0] is None else y0 + big[0])
        st["afm"] = A
        st["quality"] = None
        if d is not None:
            self._ag_afm_quality_maybe(st, d, y0 + h, y0, z)
            if (getattr(self, "_ag_hold", None) or {}).get("on"):
                self._ag_afm_hold_tick(bg, z, y0, h, i_pA)
        # events (the watch repeats a kind at most once per minute)
        if w_ is not None:
            if A["lift_pct"] > 0:
                w_._emit("I-LIMIT", f"constant height: current level reached -- Z lifted up to {A['lift_max_A']} A over "
                                    f"{A['lift_pct']}% of the pixels (rows {y0}-{y0 + h})"
                                    + (f", current max {A.get('i_max_pA')} pA" if i_pA is not None else "")
                                    + ". Tip at the limit there: retract the Z height by 0.1-0.2 A if it spreads.",
                         "severe" if A["lift_max_A"] > 2.0 else "warn", lift_A=A["lift_max_A"])
            elif i_pA is not None and A["i_max_pA"] > 0.7 * K.AFM_CURRENT_LEVEL_PA:
                w_._emit("I-NEAR-LIMIT", f"constant height: current up to {A['i_max_pA']} pA (p99 {A['i_p99_pA']} pA) of "
                                         f"the {K.AFM_CURRENT_LEVEL_PA:.0f} pA level -- close to the safety lift", "warn")
            if d is not None:
                drift = A["dF_bg_last_Hz"] - A["dF_bg_first_Hz"]
                if abs(drift) > 0.15:
                    w_._emit("dF-DRIFT", f"AFM background dF {A['dF_bg_first_Hz']} -> {A['dF_bg_last_Hz']} Hz over rows "
                                         f"{y0}-{y0 + h}: tip drifting {'closer (Z creep)' if drift < 0 else 'away'}"
                                         + (" -- current will rise over molecules" if drift < 0 else ""), "warn",
                             dF_drift_Hz=round(drift, 3))
                if A.get("z_below_start_A") is not None and A["z_below_start_A"] < 0.7 and \
                        A.get("dF_contrast_Hz") and (A["dF_contrast_Hz"][1] - A["dF_contrast_Hz"][0]) < 1.0:
                    w_._emit("Z-HIGH", f"constant height only {A['z_below_start_A']:.2f} A below the sf4 start and weak "
                                       "dF contrast: usually > 1 A down before the current reaches 50-100 pA and the "
                                       "bonds show -- 'Z closer'", "info")
                if abs(A["dF_row_step_Hz"]) > 0.4:
                    w_._emit("dF-ROW-STEP", f"AFM background dF step {A['dF_row_step_Hz']:+.2f} Hz at row "
                                            f"{A['dF_row_step_row']}: tip change (CO lost / picked up?)", "warn")
        st["fig"] = self._ag_live_afm_figure(z, i_pA, d, meta, st)

    def _ag_afm_quality_maybe(self, st, d, rows, y0=0, z=None):
        """Far / close / good judgement of the live dF image (afm_quality, the pico-pilot labels) every
        AFM_Q_EVERY_ROWS new rows, in a background thread (CPU, a few s). Shown + logged; with 'Auto Z by image' on it
        judges only the rows since the last Z change (as soon as there are enough for one patch) and steps Z.

        Only for AFM pixel sizes 0.03-0.3 A. A Z change by the operator (a Z step not made by Auto Z) switches Auto Z
        off. Results go into st["afm_q"] (rows, t, verdict, molecule, hint, err, seg, seg_rows, seg_z_A, busy).

        Args:
            st (dict): live state from _ag_live_state() (uses "settings", updates "afm_q").
            d (np.ndarray, shape (h, w), float): dFrequency rows (CH2) in Hz.
            rows (int): frame row reached (y0 + h).
            y0 (int, optional): frame row of d[0]. Defaults to 0.
            z (np.ndarray | None, optional): Topo-Z rows (CH0) in A, same shape as d, for Z-segment detection and
                limiter masking. Defaults to None.

        Returns:
            None.
        """
        import threading
        import numpy as np
        q = st.setdefault("afm_q", {})
        az = getattr(self, "_ag_autoz", None) or {}
        if q.get("busy"):
            return
        try:
            from microscope_coordinates import ScanGeometry
            px = float(ScanGeometry.from_settings(st.get("settings") or {}).step_x_A)
        except Exception:
            return
        if not (0.03 < px < 0.3):
            return                                   # not an AFM pixel: no judgement
        need = int(math.ceil(64 * (45.0 / 330.0) / px)) + 2          # rows for one 64 px patch at the training pixel
        # Z ref changes (operator or agent) show as steps of the row baseline in Topo-Z (constant height: Z = Z ref
        # wherever the limiter does not lift) -> judge only the newest segment (operator 2026-12-14: "I live adjust the
        # limit and Z until the contrast looks OK -- the model picks that up within the image")
        zarr = None if z is None else np.asarray(z, float)
        steps = self._ag_z_steps(zarr) if zarr is not None and zarr.shape[0] == d.shape[0] else []
        changes = [y0 + i for i in steps]
        seg0 = max([y0] + changes)
        if az.get("on"):
            if rows < int(az.get("z_row", 0)):
                az["z_row"] = az["on_row"] = y0      # a new scan started (row 0 again): count from its start
                az["agent_rows"] = []
            mine = az.setdefault("agent_rows", [])
            ext = [c for c in changes if c >= int(az.get("on_row", y0)) and not any(abs(c - m) <= 5 for m in mine)]
            if ext:
                az["on"] = False
                az.setdefault("log", []).append(f"{time.strftime('%H:%M:%S')} off: Z changed by the operator at row "
                                                f"{ext[-1]}")
                self._ag_ledger({"kind": "autoz", "event": "off (operator Z change)", "row": ext[-1]})
                w_ = getattr(self, "_ag_scanwatch", None)
                if w_ is not None:
                    w_._emit("AUTO-Z", f"Z changed by the operator at row {ext[-1]}: auto Z by image OFF (operator "
                                       "has control; judgements continue per Z segment)", "info")
                az = {}
        if az.get("on"):
            r0 = max(0, max(int(az.get("z_row", y0)), seg0) - y0)
            if d.shape[0] - r0 < need:
                return
        else:
            r0 = max(0, seg0 - y0)
            if d.shape[0] - r0 < need:
                return
            if rows - q.get("rows", -10 ** 6) < AFM_Q_EVERY_ROWS and q.get("seg") == seg0:
                return
        dd = d[r0:].copy()
        zz = None if zarr is None else zarr[r0:]
        q["seg"], q["seg_rows"] = seg0, [y0 + r0, rows]
        try:
            q["seg_z_A"] = round(float(np.median(np.percentile(zz, 5, axis=1))), 3) if zz is not None else None
        except Exception:
            q["seg_z_A"] = None
        lim = 0.0
        if zz is not None and zz.size:
            # set height = low Z level (5 %), not the median: large lifted regions (whole molecules) would raise it
            lim = float((self._ag_row_lift(zz) > AFM_LIFT_A).mean())  # share of pixels where the limiter lifted Z
        q["busy"] = True

        def _run():
            """Background worker: run the recognition task "afm_image_quality" on the selected dF rows (limiter-lifted
            pixels excluded), store verdict and hint in the afm_q state, emit an AFM-QUALITY event, write a ledger entry
            and, with Auto Z on, make the Z step (_ag_autoz_step). Clears the busy flag at the end.

            Returns:
                None.
            """
            try:
                exm = None if zz is None or zz.shape != dd.shape else self._ag_row_lift(zz) > AFM_LIFT_A
                r = REC.run("afm_image_quality", dd, px, exclude=exm)     # limiter-lifted pixels: not judged
                if r.get("error"):
                    q.update(err=r["error"])
                    return
                m = r["molecule"]
                hint = {"far": "Z closer (2022 rule: 0.3 A per image, halve on a reversal)",
                        "close": "Z back up (half the last step)", "good": "keep Z",
                        "limited": "mostly not constant height (current limiter lifts Z): more current level or Z up",
                        "none": "no molecule area yet"}[r["verdict"]]
                q.update(rows=rows, t=time.time(), verdict=r["verdict"], molecule=m, hint=hint, err=None)
                w_ = getattr(self, "_ag_scanwatch", None)
                if w_ is not None:
                    w_._emit("AFM-QUALITY", f"dF image rows {q['seg_rows'][0]}-{q['seg_rows'][1]}"
                                            + (f" (Z segment {q['seg_z_A']} A)" if q.get('seg_z_A') is not None else "")
                                            + f": {r['verdict'].upper()} -- far "
                                            f"{m['far']:.0%}, close {m['close']:.0%}, good {m['good']:.0%} -> {hint} "
                                            "(shadow judgement, no action)", "info", verdict=r["verdict"])
                self._ag_ledger({"kind": "afm_quality", "rows": rows, "verdict": r["verdict"], "molecule": m,
                                 "px_A": round(px, 4), "rows_judged": int(dd.shape[0]), "seg_rows": q.get("seg_rows"),
                                 "seg_z_A": q.get("seg_z_A"), "limit_frac": round(lim, 3),
                                 "limited_frac": r["fractions"].get("limited"),
                                 "level_pA": K.AFM_CURRENT_LEVEL_PA})
                if (getattr(self, "_ag_autoz", None) or {}).get("on"):
                    self._ag_autoz_step(r["verdict"], rows, m, lim)
            except Exception as e:
                q.update(err=str(e)[:120])
            finally:
                q["busy"] = False
        threading.Thread(target=_run, name="afm-quality", daemon=True).start()

    def _ag_live_afm_figure(self, z, i_pA, d, meta, st):
        """Live picture of a constant-height AFM scan: line-flattened dF (CH2), current (CH1) and the Z lift above each
        line's set height (CH0), with the AFM measurements and the image quality in the title. Closes the previous
        figure in st["fig"].

        Args:
            z (np.ndarray, shape (h, w), float): Topo-Z rows in A.
            i_pA (np.ndarray | None, shape (h, w), float): current in pA, or None if not fetched.
            d (np.ndarray | None, shape (h, w), float): dFrequency in Hz, or None if not fetched.
            meta (dict): fetch metadata of CH0 (for the extent in local A).
            st (dict): live state (uses "fig", "afm", "afm_q").

        Returns:
            matplotlib.figure.Figure: the new figure (Agg backend).
        """
        import numpy as np
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        if st.get("fig") is not None:
            plt.close(st["fig"])
        try:
            ext = self.scan_extent_A(z, meta, 0)
        except Exception:
            ext = None
        panels = [(d - np.median(d, axis=1, keepdims=True), "dFrequency (CH2, line-flattened, Hz)", "gray")] \
            if d is not None else []
        if i_pA is not None:
            panels.append((i_pA, f"Current (CH1, pA) -- level {K.AFM_CURRENT_LEVEL_PA:.0f} pA", "viridis"))
        panels.append((self._ag_row_lift(z), "Z (CH0) above the line's set height (A): > 0.1 = current level hit",
                       "afmhot"))
        fig, axs = plt.subplots(len(panels), 1, figsize=(7.0, 2.3 * len(panels) + 0.6), constrained_layout=True)
        for ax, (a, t, cm) in zip(np.atleast_1d(axs), panels):
            if cm == "afmhot":                       # Z lift: 0 .. largest lift, so single lifted spots show
                lo, hi = 0.0, max(float(a.max()), 0.2)
            else:
                lo, hi = np.percentile(a, [1, 99.7])
                hi = max(hi, lo + 1e-3)
            im = ax.imshow(a, cmap=cm, vmin=lo, vmax=hi, extent=ext, origin="upper", interpolation="nearest")
            ax.set_title(t, fontsize=8)
            plt.colorbar(im, ax=ax, fraction=0.025)
        A = st.get("afm") or {}
        q = st.get("afm_q") or {}
        qs = (f"\nimage quality (rows to {q['rows']}): {q['verdict'].upper()} -- far {q['molecule']['far']:.0%} / "
              f"close {q['molecule']['close']:.0%} / good {q['molecule']['good']:.0%} -> {q['hint']}"
              if q.get("verdict") else (f"\nimage quality: {q['err']}" if q.get("err") else ""))
        fig.suptitle(f"AFM live {time.strftime('%H:%M:%S')}: rows {A.get('rows')} | Z lift max {A.get('lift_max_A')} A "
                     f"({A.get('lift_pct')}%) | I max {A.get('i_max_pA')} pA | dF bg {A.get('dF_bg_first_Hz')} -> "
                     f"{A.get('dF_bg_last_Hz')} Hz, noise {A.get('dF_noise_Hz')} Hz" + qs, fontsize=8)
        return fig

    @staticmethod
    def _ag_live_num(st, f):
        """Stable object numbers for one scan (#1, #2, ...): the same object keeps its number while lines come in;
        the operator refers to them in 'Steer the agent' ('#3 zoom', '#3 afm').

        An object within max(30 A, half its length) of a known one keeps that number (and updates its entry).

        Args:
            st (dict): live state; st["live_ids"] (list of {"n", "xy", "length_A", "kind"[, "cid"]}) is updated.
            f (dict): feature with "xy" (world A), "kind" and optional "length_A".

        Returns:
            int: the object number (1-based).
        """
        ids = st.setdefault("live_ids", [])
        r = max(30.0, 0.5 * float(f.get("length_A") or 0))
        hit = min(((math.hypot(o["xy"][0] - f["xy"][0], o["xy"][1] - f["xy"][1]), o) for o in ids),
                  key=lambda t: t[0], default=(1e9, None))
        if hit[1] is not None and hit[0] <= r:
            hit[1].update(xy=list(f["xy"]), length_A=f.get("length_A"), kind=f["kind"])
            return hit[1]["n"]
        ids.append({"n": len(ids) + 1, "xy": list(f["xy"]), "length_A": f.get("length_A"), "kind": f["kind"]})
        return len(ids)

    def _ag_live_cand(self, st, n, f):
        """The goal candidate (P-id) or operator target at a numbered live object, so '#2' in the picture and 'P93'
        in the plan / advisor text can be matched (operator, 2026-12-12); cached per state.json mtime.

        Matches the nearest candidate / target within max(40 A, half the object length) and stores it as "cid" in
        the matching st["live_ids"] entry.

        Args:
            st (dict): live state with "live_ids".
            n (int): live object number (from _ag_live_num).
            f (dict): feature with "xy" (world A) and optional "length_A".

        Returns:
            str | None: candidate / target id (e.g. "P93", "O2"), or None (no goal, nothing near, or error).
        """
        goal = getattr(self, "_ag_sgoal", None) or getattr(self, "_ag_cur_goal", None)
        if not _goal_ok(goal):
            return None
        try:
            import spm_goals as G
            p = G.goal_path(goal, "state.json")
            mt = os.path.getmtime(p)
            cache = getattr(self, "_ag_cand_cache", None)
            if not cache or cache[0] != (goal, mt):
                gs = G.load_state(goal)
                pts = [(cid, c["xy"]) for cid, c in (gs.get("candidates") or {}).items()]
                pts += [(t["id"], t["xy"]) for t in gs.get("operator_targets") or [] if t.get("xy")]
                cache = self._ag_cand_cache = ((goal, mt), pts)
            r = max(40.0, 0.5 * float(f.get("length_A") or 0))
            d, cid = min(((math.hypot(xy[0] - f["xy"][0], xy[1] - f["xy"][1]), cid) for cid, xy in cache[1]),
                         default=(1e9, None))
            cid = cid if d <= r else None
        except Exception:
            cid = None
        for o in st.get("live_ids") or []:
            if o["n"] == n:
                o["cid"] = cid
        return cid

    def _ag_live_figure(self, img, meta, fmap, st):
        """Live picture of an STM scan: line-flattened topography with the recognised features (boxes / circles in
        KIND_STYLE colours, object numbers and candidate ids, "!" for hazards), the watcher's tip trend marks
        (BLUR / CO? rows), the dip target of a tip-tune plan and the zoom/AFM plan target. Closes the previous
        figure in st["fig"].

        Args:
            img (np.ndarray, shape (h, w), float): fetched topography rows in A.
            meta (dict): fetch metadata (for the extent in local A).
            fmap (dict | None): feature map ("frame" with "range_A" / "px", "features", "counts").
            st (dict): live state (uses "fig", "settings", "quality", "rows", "ny", "live_ids").

        Returns:
            matplotlib.figure.Figure: the new figure (Agg backend), axes in local ScanX/ScanY A.
        """
        import numpy as np
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        if st.get("fig") is not None:
            plt.close(st["fig"])
        a = img - np.median(img, axis=1, keepdims=True)
        lo, hi = np.percentile(a, [1, 99.5])
        try:
            ext = self.scan_extent_A(img, meta, 0)
        except Exception:
            ext = None
        fig, ax = plt.subplots(figsize=(6.4, 6.0), constrained_layout=True)
        ax.imshow(a, cmap="afmhot", vmin=lo, vmax=hi, extent=ext, origin="upper", interpolation="nearest")
        n = 0
        fr = (fmap or {}).get("frame") or {}
        (rx, ry), (pnx, pny) = fr.get("range_A") or (None, None), fr.get("px") or (None, None)
        for f in (fmap or {}).get("features") or []:
            col, lab = KIND_STYLE.get(f["kind"], ("#bbbbbb", f["kind"]))
            lx, ly = f["local_xy"]
            lw = 2.0 if f["kind"] == "hazard" else 1.4
            if rx and pnx and f.get("bbox_px"):          # tight box from the pixel bbox (full frame -> local A)
                r0, r1, c0, c1 = f["bbox_px"]
                dx, dy = float(rx) / pnx, float(ry) / pny
                x0, x1 = c0 * dx - rx / 2, (c1 + 1) * dx - rx / 2
                y1, y0 = ry / 2 - r0 * dy, ry / 2 - (r1 + 1) * dy
                ax.add_patch(plt.Rectangle((x0, y0), x1 - x0, y1 - y0, fill=False, ec=col, lw=lw))
                tx, ty = x1, y1
            else:
                r = max(f.get("width_A") or 10.0, 10.0) / 2
                ax.add_patch(plt.Circle((lx, ly), r, fill=False, color=col, lw=lw))
                tx, ty = lx + r, ly
            if f["kind"] in ("chain", "molecule_cluster", "island"):
                n = self._ag_live_num(st, f)
                cid = self._ag_live_cand(st, n, f)
                ax.text(tx, ty, f"#{n}" + (f" {cid}" if cid else ""), color=col, fontsize=9, weight="bold")
            elif f["kind"] == "hazard":
                ax.text(tx, ty, "!", color=col, fontsize=11, weight="bold")
        w_ = getattr(self, "_ag_scanwatch", None)          # in-scan tip trend marks (CO signature / blur onset)
        for m in ((w_.marks if w_ else None) or {}).get("items") or []:
            if m.get("row") is None or not (rx and pny):
                continue
            yl = float(ry) / 2 - float(m["row"]) * float(ry) / pny
            col = "#ff4040" if m["kind"] == "TIP-BLUR" else "#40c8ff"
            ax.axhline(yl, color=col, lw=1.3, ls="--")
            ax.text(-float(rx) / 2 + 4, yl + 4, "BLUR" if m["kind"] == "TIP-BLUR" else "CO?", color=col, fontsize=10,
                    weight="bold")
        pl = getattr(self, "_agent_plan", None)
        if pl and pl.get("kind") == "tip_tune" and pl["next"] < len(pl["steps"]) and st.get("settings"):
            try:
                from microscope_coordinates import ScanGeometry
                l_ = ScanGeometry.from_settings(st["settings"]).world_to_local(*pl["target"])
                ax.plot(l_.x_A, l_.y_A, "*", color="#ffdc00", ms=16, mec="k")
                ax.add_patch(plt.Circle((l_.x_A, l_.y_A), 50, fill=False, ec="#ffdc00", lw=1.2, ls="--"))
                ax.text(l_.x_A + 12, l_.y_A + 12, "DIP", color="#ffdc00", fontsize=10, weight="bold")
            except Exception:
                pass
        tgt = (getattr(self, "_ag_last_action", None) or {})
        if pl and pl.get("kind") in ("zoom", "afm", "survey") and tgt.get("candidate") and st.get("settings"):
            try:                                     # the plan's target candidate, so 'P93' in the text has a place
                from microscope_coordinates import ScanGeometry
                l_ = ScanGeometry.from_settings(st["settings"]).world_to_local(*pl["target"])
                ax.plot(l_.x_A, l_.y_A, "+", color="#30ff60", ms=18, mew=2)
                ax.text(l_.x_A + 6, l_.y_A - 14, f"{tgt['candidate']} (plan target)", color="#30ff60", fontsize=9,
                        weight="bold")
            except Exception:
                pass
        q = st.get("quality") or {}
        cnt = (fmap or {}).get("counts") or {}
        ax.set_title(f"live {time.strftime('%H:%M:%S')}: rows {st.get('rows')}/{st.get('ny')} | "
                     + ", ".join(f"{k} {v}" for k, v in cnt.items())
                     + (f"\nnoise {q.get('line_noise_A')} A, jumps {q.get('line_jumps')}"
                        f" -> {'clean' if q.get('clean') else 'NOT clean'}" if q else ""), fontsize=9)
        ax.set_xlabel("local ScanX (A)")
        ax.set_ylabel("local ScanY (A)")
        return fig

    def _ag_map_refresh_async(self, goal, folder):
        """Background: ingest the new scans into the goal state (frames, features) and redraw the coverage map
        -> agent/goals/<goal>/nav_map.png (files only, no PySHM, no microscope access).

        Does nothing while a previous refresh thread is still running. Sets self._ag_map_png on success,
        self._ag_map_err on failure.

        Args:
            goal (str): goal name.
            folder (str): session data folder with the scan files.

        Returns:
            None.
        """
        import threading
        if getattr(self, "_ag_map_thread", None) is not None and self._ag_map_thread.is_alive():
            return

        def run():
            """Thread body: spm_goals.update(goal, folder), draw goal_nav_figure(goal) and write it atomically to
            nav_map.png.

            Returns:
                None.
            """
            import matplotlib.pyplot as plt
            import spm_goals as G
            try:
                G.update(goal, folder)
                fig = self.goal_nav_figure(goal)
                if fig is not None:
                    out = G.goal_path(goal, "nav_map.png")
                    fig.savefig(out + ".tmp.png", dpi=90)
                    os.replace(out + ".tmp.png", out)
                    plt.close(fig)
                    self._ag_map_png = out
            except Exception as e:
                self._ag_map_err = str(e)[:160]
        self._ag_map_thread = threading.Thread(target=run, name="coverage-map", daemon=True)
        self._ag_map_thread.start()

    def agent_map_image(self):
        """GUI timer: the coverage map file when it changed since the last call.

        Returns:
            str | gradio.skip: path of nav_map.png if it is new or changed (mtime), else gr.skip() (no update).
        """
        import gradio as gr
        p = getattr(self, "_ag_map_png", None)
        if not p or not os.path.exists(p):
            return gr.skip()
        m = os.path.getmtime(p)
        if m == getattr(self, "_ag_map_shown", None):
            return gr.skip()
        self._ag_map_shown = m
        return p
