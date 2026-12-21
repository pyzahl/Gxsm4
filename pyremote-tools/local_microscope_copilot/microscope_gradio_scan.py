"""Scan plotting, refresh, and analysis mixin for the GXSM4 Gradio GUI."""

import html
import os
import re
import subprocess
import json
import time
import traceback

import matplotlib.pyplot as plt
import numpy as np

from microscope_coordinates import ScanGeometry


class ScanGuiMixin:
    """Read-only scan image plotting, live refresh, and analysis helpers."""

    def active_sls_window(self, nx=None):
        """Sub Line Scan window {xs, xn, ys, yn} (pixels) if the CURRENT scan runs in SLS mode, else None.
        SLS values come from the scan-control settings (dconf, read-only); SLS mode is confirmed from the latest scan
        vector program in the gxsm event log: SET vector + line length == Xn + line repeats == Yn (and Xn < nx).

        Args:
            nx (int | None, optional): full image width in pixels; if given, SLS is only reported when
                the SLS line length xn < nx. Defaults to None.

        Returns:
            dict | None: {"xs", "xn", "ys", "yn"} (int, pixels: x start, x count, y start, y count) when the
            current scan is an SLS scan, else None (also on any read error).
        """
        import glob as _glob
        try:
            def rd(k):
                # live value via the PyRemote remote entry id SPMC-sls-xs/xn/ys/yn (read-only get);
                # fall back to the persisted dconf value (only written when edited / on exit)
                """Read one SLS scan-control value (live PyRemote get, else dconf).

                Args:
                    k (str): dconf key, e.g. "spmc-sls-xs" (mapped to remote id "SPMC-sls-xs").

                Returns:
                    int: the rounded value in pixels.

                Raises:
                    ValueError: if the dconf value is empty or not numeric.
                """
                try:
                    if not getattr(self.runner, "dry_run", True):
                        return int(round(float(self.runner.connect().get("SPMC-" + k[5:]))))   # k "spmc-sls-xs" -> "SPMC-sls-xs"
                except Exception:
                    pass
                out = subprocess.run(["dconf", "read", "/org/gnome/gxsm4/pcs/plugin-libspm-scancontrol/" + k],
                                     capture_output=True, text=True, timeout=5).stdout.strip()
                return int(round(float(out)))
            w = {"xs": rd("spmc-sls-xs"), "xn": rd("spmc-sls-xn"), "ys": rd("spmc-sls-ys"), "yn": rd("spmc-sls-yn")}
            logs = sorted(_glob.glob(os.path.expanduser("~/Ev_*.log")), key=os.path.getmtime)
            if not logs:
                return None
            txt = subprocess.run("tac '{}' | grep -a -m 8 'ProbeVector\\[pc0[0-4]\\]'".format(logs[-1]), shell=True,
                                 capture_output=True, text=True, timeout=10, errors="replace").stdout.splitlines()[::-1]
            prog = {}
            for l in txt:
                m = re.search(r"ProbeVector\[pc0(\d)\](\S*)\s*:\s*\(n:\s*(\d+),.*?rep:\s*(\d+)", l)
                if m:
                    prog[int(m.group(1))] = (m.group(2), int(m.group(3)), int(m.group(4)))
            set_ok = prog.get(0, ("",))[0] == "SET"
            n_line = prog.get(1, (None, -1))[1]
            reps = prog.get(3, (None, -1, -1))[2]
            if set_ok and n_line == w["xn"] and reps == w["yn"] and (nx is None or w["xn"] < nx):
                return w
        except Exception:
            return None
        return None

    def scan_extent_A(self, image, meta, channel):
        """Return imshow extent in local scan Angstroms, preserving aspect.

        For an SLS-cropped image (meta["sls_window"]) the extent of the window inside the full frame is returned.

        Args:
            image (np.ndarray, shape (ny, nx), float): fetched scan image (possibly partial lines or SLS crop).
            meta (dict): fetch metadata; uses "settings", "dimensions" ([nx, ny] of the full frame),
                "fetched_y_count", "sls_window" and "y_start".
            channel (int): GXSM channel index, used to read scan settings if meta has none.

        Returns:
            tuple: (x_left, x_right, y_bottom, y_top) as floats in local scan A (+Y up).
        """
        sls = (meta or {}).get("sls_window")
        if sls:                                   # cropped SLS image: extent of the window inside the full frame
            dims = (meta or {}).get("dimensions") or [image.shape[1], image.shape[0]]
            nxf, nyf = int(dims[0]), int(dims[1])
            full = self.scan_extent_A(np.zeros((nyf, nxf)), dict(meta, sls_window=None, fetched_y_count=nyf), channel)
            xl, xr, yb, yt = full
            px, py = (xr - xl) / nxf, (yt - yb) / nyf
            x0 = xl + int(sls["xs"]) * px
            y0 = yt - int((meta or {}).get("y_start", sls["ys"])) * py
            return (x0, x0 + image.shape[1] * px, y0 - image.shape[0] * py, y0)
        ny, nx = image.shape
        try:
            settings = (
                (meta or {}).get("settings")
                or getattr(self.runner, "data", {}).get("last_scan_settings")
                or self.runner._scan_settings(int(channel))
            )
            geometry = ScanGeometry.from_settings(settings, image_shape=image.shape)
        except Exception:
            dims = meta.get("dimensions", [nx, ny])
            geometry = ScanGeometry.from_settings(
                {
                    "RangeX": float(dims[0] or nx),
                    "RangeY": float(dims[1] or ny),
                    "PointsX": int(dims[0] or nx),
                    "PointsY": int(dims[1] or ny),
                },
                image_shape=image.shape,
            )
        fetched_y = float(meta.get("fetched_y_count", ny) or ny)
        return geometry.scan_extent_for_fetched_lines(fetched_y)

    def scan_settings_from_meta_or_cache(self, meta, channel):
        """Return scan geometry, preferring current instrument readback.

        Order: meta["settings"], current GXSM scan settings, cached runner.data["last_scan_settings"],
        finally a 1 A/pixel geometry from the image dimensions.

        Args:
            meta (dict | None): fetch metadata ("settings", "dimensions", "shape").
            channel (int): GXSM channel index.

        Returns:
            dict: GXSM scan settings ("RangeX", "RangeY", "PointsX", "PointsY", "OffsetX", "OffsetY", "ScanX",
            "ScanY" in A/points, "Rotation" deg) plus "dimensions" ([nx, ny]) and "settings_source" (str).
        """
        meta = dict(meta or {})
        settings = meta.get("settings")
        source = "fetch_meta"
        if not settings:
            try:
                settings = self.runner._scan_settings(int(channel))
                source = "gxsm_current_scan_settings"
            except Exception:
                settings = None
        if not settings:
            settings = getattr(self.runner, "data", {}).get("last_scan_settings")
            source = "cached_last_scan_settings"
        if not settings:
            dims = meta.get("dimensions") or meta.get("shape") or [1, 1]
            nx = int(dims[0]) if len(dims) > 0 else 1
            ny = int(dims[1]) if len(dims) > 1 else nx
            settings = {
                "RangeX": float(nx),
                "RangeY": float(ny),
                "PointsX": float(nx),
                "PointsY": float(ny),
                "Rotation": 0.0,
                "ScanX": 0.0,
                "ScanY": 0.0,
                "OffsetX": 0.0,
                "OffsetY": 0.0,
                "dimensions": [nx, ny],
                "settings_source": "fallback_from_dimensions",
                "settings_note": (
                    "Analyze Scan used dimension-derived local geometry because "
                    "current GXSM scan settings were not available."
                ),
            }
            source = "fallback_from_dimensions"
        settings = dict(settings)
        settings.setdefault("dimensions", list(meta.get("dimensions", [1, 1])))
        settings.setdefault("settings_source", source)
        return settings

    def pixel_size_from_settings(self, settings, image=None):
        """Return the X pixel size of a scan.

        Args:
            settings (dict | None): GXSM scan settings ("RangeX", "PointsX", ...).
            image (np.ndarray | None, optional): image of shape (ny, nx) used when PointsX is missing.
                Defaults to None.

        Returns:
            float: pixel pitch along X in A per pixel.
        """
        points_x = None
        if settings:
            points_x = settings.get("PointsX")
        if points_x is None and image is not None:
            points_x = image.shape[1]
        geometry = ScanGeometry.from_settings(
            dict(settings or {"PointsX": points_x, "RangeX": points_x}),
            image_shape=image.shape if image is not None else None,
        )
        return geometry.step_x_A

    def downsample_for_fast_analysis(self, image, max_dim=384):
        """Return a strided image small enough for prompt GUI analysis.

        Args:
            image (array-like, shape (ny, nx)): scan image.
            max_dim (int, optional): target maximum size along the larger axis in pixels. Defaults to 384.

        Returns:
            tuple: (small, stride) -- small (np.ndarray, float, shape (ceil(ny/stride), ceil(nx/stride))):
            strided image (input unchanged if not 2D); stride (int): the stride applied (>= 1).
        """
        arr = np.asarray(image, dtype=float)
        if arr.ndim != 2:
            return arr, 1
        largest = max(arr.shape)
        stride = max(1, int(np.ceil(float(largest) / float(max_dim))))
        return arr[::stride, ::stride], stride

    def pixel_to_local_A(self, px, py, image, extent):
        """Convert a pixel index to local scan coordinates using an imshow extent (pixel centers).

        Args:
            px (float): pixel column.
            py (float): pixel row (0 = top line).
            image (np.ndarray, shape (ny, nx)): image the extent belongs to.
            extent (tuple): (x_left, x_right, y_bottom, y_top) in A.

        Returns:
            tuple: (x_A, y_A) floats, local scan position in A.
        """
        ny, nx = image.shape
        x_left, x_right, y_bottom, y_top = extent
        x_A = x_left + (float(px) + 0.5) * (x_right - x_left) / max(nx, 1)
        y_A = y_top + (float(py) + 0.5) * (y_bottom - y_top) / max(ny, 1)
        return x_A, y_A

    def plot_scan_image_A(
        self,
        image,
        meta,
        channel,
        title,
        colorbar_label,
        quality=None,
        landscape=None,
    ):
        """Plot a scan image in local Angstrom coordinates, optionally with analysis overlays.

        Args:
            image (np.ndarray, shape (ny, nx), float): scan image.
            meta (dict): fetch metadata (see scan_extent_A()).
            channel (int): GXSM channel index.
            title (str): axes title.
            colorbar_label (str): colorbar label.
            quality (dict | None, optional): tip quality report for annotate_analysis_plot(). Defaults to None.
            landscape (dict | None, optional): landscape/hazard analysis for annotate_analysis_plot(). Defaults to None.

        Returns:
            tuple: (fig, extent) -- fig (matplotlib.figure.Figure); extent (tuple of 4 floats, A).
        """
        fig, ax = plt.subplots(figsize=(6, 5), constrained_layout=True)
        extent = self.scan_extent_A(image, meta, channel)
        im = ax.imshow(
            image,
            origin="upper",
            extent=extent,
            cmap="viridis",
            aspect="equal",
        )
        ax.set_title(title)
        ax.set_xlabel("Scan X (A)")
        ax.set_ylabel("Scan Y (A), positive up; line 0 at top")
        fig.colorbar(im, ax=ax, label=colorbar_label)
        if quality or landscape:
            self.annotate_analysis_plot(ax, image, extent, quality, landscape)
        return fig, extent

    def annotate_analysis_plot(self, ax, image, extent, quality=None, landscape=None):
        """Overlay hazards, line artifacts, flat candidates, current tip and a summary box on scan axes.

        Args:
            ax (matplotlib.axes.Axes): axes showing the image with the given extent.
            image (np.ndarray, shape (ny, nx)): the plotted image.
            extent (tuple): (x_left, x_right, y_bottom, y_top) in A.
            quality (dict | None, optional): tip quality report; uses "verdict", "confidence",
                "flattened_stats"["roughness_std"] (A) and "autocorrelation_secondary_peaks". Defaults to None.
            landscape (dict | None, optional): analysis with "hazards"/"major_bumps" (dicts with "px", "py",
                "feature_class", "count_for_offset_stop"), "abnormal_contrast_lines" ("y0_px", "y1_px"),
                "candidates"/"flat_candidates", "best_candidate", "selected_candidate_index" (1-based) and
                "current_tip_position" ("scan_x_A", "scan_y_A"). Defaults to None.

        Returns:
            None.
        """
        quality = quality or {}
        landscape = landscape or {}

        hazards = (
            landscape.get("hazards")
            or landscape.get("major_bumps")
            or []
        )
        for hazard in hazards[:12]:
            if "px" not in hazard or "py" not in hazard:
                continue
            x_A, y_A = self.pixel_to_local_A(hazard["px"], hazard["py"], image, extent)
            feature_class = hazard.get("feature_class", "")
            if feature_class == "molecule_candidate":
                ax.plot(x_A, y_A, "o", color="#78a6c8", ms=4, mec="k", mew=0.3)
            elif hazard.get("count_for_offset_stop"):
                ax.plot(x_A, y_A, "rx", ms=8, mew=1.8)
            else:
                ax.plot(x_A, y_A, "x", color="#ff9f1c", ms=7, mew=1.4)

        abnormal_lines = landscape.get("abnormal_contrast_lines") or []
        for line in abnormal_lines[:8]:
            y0 = line.get("y0_px")
            y1 = line.get("y1_px", y0)
            if y0 is None:
                continue
            _x0, y_top = self.pixel_to_local_A(0, y0, image, extent)
            _x1, y_bottom = self.pixel_to_local_A(0, y1, image, extent)
            ax.axhspan(
                min(y_top, y_bottom),
                max(y_top, y_bottom),
                color="#d81b60",
                alpha=0.16,
                lw=0,
            )

        candidates = (
            landscape.get("candidates")
            or landscape.get("flat_candidates")
            or []
        )
        for idx, candidate in enumerate(candidates[:6], start=1):
            px = candidate.get("px")
            py = candidate.get("py")
            if px is None or py is None:
                continue
            x_A, y_A = self.pixel_to_local_A(px, py, image, extent)
            ax.plot(x_A, y_A, "wo", ms=7, mec="k", mew=1.0)
            ax.text(
                x_A,
                y_A,
                str(idx),
                color="black",
                ha="center",
                va="center",
                fontsize=7,
            )

        best = landscape.get("best_candidate") or {}
        if best.get("px") is not None and best.get("py") is not None:
            x_A, y_A = self.pixel_to_local_A(best["px"], best["py"], image, extent)
            ax.plot(x_A, y_A, "c*", ms=12, mec="k", mew=0.8, label="best flat")

        peaks = [
            peak for peak in quality.get("autocorrelation_secondary_peaks", [])
            if peak.get("used_for_tip_verdict")
        ]
        summary_lines = [
            "Tip: {} ({})".format(
                quality.get("verdict", "n/a"),
                quality.get("confidence", "n/a"),
            ),
        ]
        rough = quality.get("flattened_stats", {}).get("roughness_std")
        if rough is not None:
            summary_lines.append("rough std: {:.4g} A".format(float(rough)))
        if peaks:
            peak = peaks[0]
            summary_lines.append(
                "peak: corr={:.3g}, d~{:.1f} A, angle={:.0f} deg".format(
                    float(peak.get("corr", 0.0)),
                    float(peak.get("dist_A_approx", 0.0)),
                    float(peak.get("angle_deg", 0.0)),
                )
            )
        if hazards:
            large = len([h for h in hazards if h.get("count_for_offset_stop")])
            molecules = len([h for h in hazards if h.get("feature_class") == "molecule_candidate"])
            summary_lines.append("large hazards: {}, molecules: {}".format(large, molecules))
        if abnormal_lines:
            summary_lines.append("transient line artifacts: {}".format(len(abnormal_lines)))
        if candidates:
            summary_lines.append("flat candidates: {}".format(len(candidates)))

        selected_idx = landscape.get("selected_candidate_index")
        if selected_idx is not None and candidates:
            try:
                selected_zero = int(selected_idx) - 1
                if 0 <= selected_zero < len(candidates):
                    selected = candidates[selected_zero]
                    if selected.get("px") is not None and selected.get("py") is not None:
                        x_A, y_A = self.pixel_to_local_A(
                            selected["px"],
                            selected["py"],
                            image,
                            extent,
                        )
                        ax.plot(
                            x_A,
                            y_A,
                            marker="o",
                            ms=14,
                            mfc="none",
                            mec="#ffdd00",
                            mew=2.2,
                            label="selected flat",
                        )
            except Exception:
                pass

        current_tip = landscape.get("current_tip_position") or {}
        try:
            tip_x = current_tip.get("scan_x_A")
            tip_y = current_tip.get("scan_y_A")
            if tip_x is None:
                tip_x = current_tip.get("dsp-GVP-XS-MONITOR")
            if tip_y is None:
                tip_y = current_tip.get("dsp-GVP-YS-MONITOR")
            if tip_x is not None and tip_y is not None:
                tip_x = float(tip_x)
                tip_y = float(tip_y)
                ax.plot(
                    tip_x,
                    tip_y,
                    marker="+",
                    color="#ff3333",
                    ms=16,
                    mew=2.5,
                    label="current tip",
                )
                ax.plot(
                    tip_x,
                    tip_y,
                    marker="o",
                    mfc="none",
                    mec="#ff3333",
                    ms=10,
                    mew=1.5,
                )
                ax.text(
                    tip_x,
                    tip_y,
                    " tip",
                    color="#ff3333",
                    fontsize=8,
                    ha="left",
                    va="bottom",
                    bbox={"facecolor": "white", "alpha": 0.65, "pad": 1.5},
                )
                summary_lines.append("tip X/Y: {:.4g}, {:.4g} A".format(tip_x, tip_y))
        except Exception:
            pass

        ax.text(
            0.01,
            0.99,
            "\n".join(summary_lines),
            transform=ax.transAxes,
            va="top",
            ha="left",
            fontsize=8,
            color="white",
            bbox={"facecolor": "black", "alpha": 0.62, "pad": 4},
        )
        if hazards or candidates or best:
            ax.legend(loc="lower right", fontsize=7)

    def plot_scan_analysis_with_dfreq(
        self,
        topo_image,
        topo_meta,
        dfreq_image,
        dfreq_meta,
        quality=None,
        landscape=None,
        live_dfreq=None,
    ):
        """Plot topography (Ch 0) with analysis overlays next to the dFreq image (Ch 2).

        Args:
            topo_image (np.ndarray, shape (ny, nx), float): topography Z in A.
            topo_meta (dict): fetch metadata of the topography.
            dfreq_image (np.ndarray | None, shape (ny, nx), float): dFreq image in Hz, or None.
            dfreq_meta (dict | None): fetch metadata of the dFreq image (falls back to topo_meta).
            quality (dict | None, optional): tip quality report (also "topo_feature_sharpness" with "category"
                and "characteristic_edge_width_A_approx"). Defaults to None.
            landscape (dict | None, optional): landscape analysis for the overlays. Defaults to None.
            live_dfreq (dict | None, optional): live dFreq record with "stats"["mean_Hz"]. Defaults to None.

        Returns:
            tuple: (fig, topo_extent) -- fig (matplotlib.figure.Figure); topo_extent (tuple of 4 floats, A).
        """
        fig, axes = plt.subplots(1, 2, figsize=(12, 5), constrained_layout=True)
        topo_extent = self.scan_extent_A(topo_image, topo_meta, 0)
        topo_im = axes[0].imshow(
            topo_image,
            origin="upper",
            extent=topo_extent,
            cmap="viridis",
            aspect="equal",
        )
        axes[0].set_title("Topo Z (Ch 0)")
        axes[0].set_xlabel("Scan X (A)")
        axes[0].set_ylabel("Scan Y (A), positive up")
        fig.colorbar(topo_im, ax=axes[0], label="Z (A)")
        self.annotate_analysis_plot(
            axes[0],
            topo_image,
            topo_extent,
            quality=quality,
            landscape=landscape,
        )

        if dfreq_image is not None:
            dfreq_extent = self.scan_extent_A(dfreq_image, dfreq_meta or topo_meta, 2)
            df_arr = np.asarray(dfreq_image, dtype=float)
            finite = df_arr[np.isfinite(df_arr)]
            if finite.size:
                lo, hi = np.nanpercentile(finite, [2, 98])
                if lo == hi:
                    lo, hi = float(np.nanmin(finite)), float(np.nanmax(finite))
            else:
                lo, hi = None, None
            df_im = axes[1].imshow(
                df_arr,
                origin="upper",
                extent=dfreq_extent,
                cmap="coolwarm",
                aspect="equal",
                vmin=lo,
                vmax=hi,
            )
            axes[1].set_title("Scan dFreq (Ch 2)")
            axes[1].set_xlabel("Scan X (A)")
            axes[1].set_ylabel("Scan Y (A), positive up")
            fig.colorbar(df_im, ax=axes[1], label="dFreq (Hz)")
        else:
            axes[1].text(
                0.5,
                0.5,
                "Channel 2 dFreq image unavailable",
                ha="center",
                va="center",
                wrap=True,
            )
            axes[1].set_axis_off()

        summary = []
        sharp = (quality or {}).get("topo_feature_sharpness") or {}
        if sharp.get("category"):
            summary.append("sharpness: {}".format(sharp.get("category")))
        width = sharp.get("characteristic_edge_width_A_approx")
        if width is not None:
            summary.append("edge width~{:.3g} A".format(float(width)))
        live_stats = (live_dfreq or {}).get("stats") or {}
        mean_df = live_stats.get("mean_Hz")
        if mean_df is not None:
            summary.append("live avg dF={:.4g} Hz".format(float(mean_df)))
        if summary:
            axes[0].text(
                0.01,
                0.01,
                "\n".join(summary),
                transform=axes[0].transAxes,
                va="bottom",
                ha="left",
                fontsize=8,
                color="white",
                bbox={"facecolor": "black", "alpha": 0.62, "pad": 4},
            )
        return fig, topo_extent

    def fetch_scan_plot(self, channel, chunk_lines):
        """Gradio handler: fetch the scan image up to the current line and plot it.

        Args:
            channel (int | float): GXSM channel index.
            chunk_lines (int | float): lines per get_slice chunk.

        Returns:
            tuple: (fig, report) -- fig (matplotlib.figure.Figure); report (dict) as in
            fetch_scan_plot_with_profile().
        """
        fig, _profile_fig, report = self.fetch_scan_plot_with_profile(
            channel,
            chunk_lines,
        )
        return fig, report

    def _fetch_scan_plot_with_profile_locked(self, channel, chunk_lines):
        """Fetch, plot and record the scan view state (no error handling).

        Uses the SLS window if the current scan runs in SLS mode.

        Args:
            channel (int | float): GXSM channel index.
            chunk_lines (int | float): lines per get_slice chunk.

        Returns:
            tuple: (fig, profile_fig, report) -- fig (matplotlib.figure.Figure): image plot; profile_fig
            (matplotlib.figure.Figure): last-line profile; report (dict): "meta", "extent_A" (list, A),
            "shape" (list), "min", "max", "mean", "std" (float, signal units).

        Raises:
            Exception: any fetch or plotting error.
        """
        sls = self.active_sls_window()
        image, meta = self.runner.fetch_scan_image_to_line(
            channel=int(channel),
            chunk_lines=int(chunk_lines),
            sls_window=sls,
        )
        fig, extent = self.plot_scan_image_A(
            image,
            meta,
            channel,
            ("Channel {} SLS window x {}..{}, y {}..{}".format(channel, sls["xs"], sls["xs"] + sls["xn"], sls["ys"],
                                                                 sls["ys"] + sls["yn"]) if sls else
             "Channel {} scan data, line 0 at top".format(channel)),
            "signal",
        )
        report = {
            "meta": self.jsonable(meta),
            "extent_A": list(extent),
            "shape": list(image.shape),
            "min": float(image.min()),
            "max": float(image.max()),
            "mean": float(image.mean()),
            "std": float(image.std()),
        }
        profile_fig = self.plot_last_scan_line_profile(image, meta, extent)
        self.scan_view_state[int(channel)] = {
            "y_current": int(meta.get("y_current", -1)),
            "fetched_y_count": int(meta.get("fetched_y_count", image.shape[0])),
            "timestamp": time.time(),
        }
        return fig, profile_fig, report

    def fetch_scan_plot_with_profile(self, channel, chunk_lines):
        """Gradio handler: fetch and plot the scan image plus the last scan line profile.

        Args:
            channel (int | float): GXSM channel index.
            chunk_lines (int | float): lines per get_slice chunk.

        Returns:
            tuple: (fig, profile_fig, report) as in _fetch_scan_plot_with_profile_locked(); on error two
            message figures and {"error": str, "traceback": str}.
        """
        try:
            return self._fetch_scan_plot_with_profile_locked(channel, chunk_lines)
        except Exception as exc:
            fig, ax = plt.subplots(figsize=(6, 4), constrained_layout=True)
            ax.text(0.5, 0.5, str(exc), ha="center", va="center", wrap=True)
            ax.set_axis_off()
            profile_fig, profile_ax = plt.subplots(figsize=(6, 2.5), constrained_layout=True)
            profile_ax.text(0.5, 0.5, str(exc), ha="center", va="center", wrap=True)
            profile_ax.set_axis_off()
            return fig, profile_fig, {"error": str(exc), "traceback": traceback.format_exc()}

    def plot_last_scan_line_profile(self, image, meta, extent):
        """Plot the last fetched scan line versus local X.

        Args:
            image (array-like, shape (ny, nx)): fetched scan image.
            meta (dict): fetch metadata ("y_current").
            extent (tuple): (x_left, x_right, y_bottom, y_top) in A.

        Returns:
            matplotlib.figure.Figure: the profile figure (message figure if no line is available).
        """
        fig, ax = plt.subplots(figsize=(7, 2.7), constrained_layout=True)
        arr = np.asarray(image, dtype=float)
        if arr.ndim != 2 or arr.shape[0] < 1:
            ax.text(0.5, 0.5, "No scan line available", ha="center", va="center")
            ax.set_axis_off()
            return fig
        line = arr[-1, :]
        nx = line.shape[0]
        x_left, x_right, _y_bottom, _y_top = extent
        x_A = np.linspace(float(x_left), float(x_right), nx, endpoint=False)
        if nx > 0:
            x_A = x_A + 0.5 * (float(x_right) - float(x_left)) / float(nx)
        ax.plot(x_A, line, lw=1.2, color="#1f5fbf")
        ax.set_title(
            "Last fetched scan line: y_current={}, line index={}".format(
                meta.get("y_current", "n/a"),
                max(0, arr.shape[0] - 1),
            )
        )
        ax.set_xlabel("Scan X (A)")
        ax.set_ylabel("Signal")
        ax.grid(True, alpha=0.25)
        return fig

    def current_scan_line_index(self, channel):
        """Return the current scan line index from GXSM.

        Args:
            channel (int): GXSM channel index (unused).

        Returns:
            int: current line y_current, or -1 in dry run.
        """
        if self.runner.dry_run:
            return -1
        return int(float(self.runner.connect().y_current()))

    def auto_refresh_scan_plot(self, enabled, channel, chunk_lines):
        """Timer handler: refresh the scan plot when a new scan line is available.

        Skipped while the tip planner loop is active or when no new line has arrived.

        Args:
            enabled (bool): auto-refresh checkbox state.
            channel (int | float): GXSM channel index.
            chunk_lines (int | float): lines per get_slice chunk.

        Returns:
            tuple: (fig, profile_fig, report, status_html) -- fig/profile_fig (matplotlib.figure.Figure |
            gr.update()): new plots or no-op updates; report (dict | gr.update()): fetch report; status_html
            (str): status pill HTML.
        """
        try:
            import gradio as gr
        except Exception:
            gr = None
        update = gr.update() if gr else None
        status_idle = self.scan_auto_refresh_status_html("idle", "Auto refresh is off.")
        if not enabled:
            return update, update, update, status_idle
        if getattr(self, "tip_planner_state", {}).get("loop_active"):
            status = self.scan_auto_refresh_status_html(
                "busy",
                "Planner active; keeping current scan image.",
            )
            return update, update, update, status
        try:
            channel = int(channel)
            y_current = self.current_scan_line_index(channel)
            previous = self.scan_view_state.get(channel, {}).get("y_current")
            if previous is not None and int(previous) == int(y_current):
                status = self.scan_auto_refresh_status_html(
                    "ok",
                    "No new scan line yet; image retained.",
                )
                return update, update, update, status
        except Exception as exc:
            status = self.scan_auto_refresh_status_html(
                "busy",
                "Line check skipped: {}.".format(exc),
            )
            return update, update, update, status
        try:
            fig, profile_fig, report = self._fetch_scan_plot_with_profile_locked(channel, chunk_lines)
            status = self.scan_auto_refresh_status_html(
                "ok",
                "Updated through line {}.".format(report.get("meta", {}).get("y_current", "n/a")),
            )
            return fig, profile_fig, report, status
        except Exception as exc:
            status = self.scan_auto_refresh_status_html(
                "busy",
                "Image update skipped: {}.".format(exc),
            )
            return update, update, update, status

    def scan_auto_refresh_status_html(self, state, text):
        """Render the auto-refresh status pill.

        Args:
            state (str): "ok" (green), "busy" (red) or "idle" (grey; also for unknown values).
            text (str): status text (HTML-escaped).

        Returns:
            str: HTML snippet.
        """
        colors = {
            "ok": ("#1b7f3a", "#e9f6ee"),
            "busy": ("#c62828", "#fff0f0"),
            "idle": ("#777", "#f5f5f5"),
        }
        color, bg = colors.get(state, colors["idle"])
        return (
            "<div style='display:inline-flex;align-items:center;gap:7px;"
            "padding:5px 8px;border:1px solid #ddd;border-radius:5px;"
            "background:{bg};font-size:12px;color:#333'>"
            "<span style='display:inline-block;width:10px;height:10px;"
            "border-radius:50%;background:{color}'></span>"
            "<span>{text}</span></div>"
        ).format(bg=bg, color=color, text=html.escape(str(text)))

    def analyze_current_scan(self, channel, chunk_lines, output_prefix):
        """Gradio handler: fast analysis of the current scan (tip quality, hazards, flat patch).

        Fetches the topography once, computes tip quality on a downsampled image, detects major bumps
        (world-mapped), finds a clean flat patch, stores results in tip_planner_state, plots and writes a
        JSON report to output_dir.

        Args:
            channel (int | float): GXSM channel index.
            chunk_lines (int | float): lines per get_slice chunk.
            output_prefix (str): file name prefix for "<prefix>_gui_report.json".

        Returns:
            tuple: (fig, report, report_path) -- fig (matplotlib.figure.Figure): topo/dFreq analysis plot;
            report (dict): "timestamp", "fetch_meta", "scan_recorded_dFrequency_ch2", "live_average_dFrequency",
            "current_tip_position", "extent_A", "pixel_size_A" (A), "tip_quality", "analysis_runtime_s" (s),
            "metal_tip_note", "landscape" (hazards, flat candidates, ...); report_path (str): written file path.
            On error: (message figure, {"error", "traceback"}, "").
        """
        try:
            image, meta = self.runner.fetch_scan_image_to_line(
                channel=int(channel),
                chunk_lines=int(chunk_lines),
            )
            settings = self.scan_settings_from_meta_or_cache(meta, channel)
            meta = dict(meta or {})
            meta["settings"] = settings
            dfreq_image = None
            dfreq_meta = {
                "available": False,
                "status": "skipped_fast_analysis_path",
                "channel": 2,
                "reason": (
                    "Analyze Scan currently performs one topo get_slice only. "
                    "Use Scan View or a dedicated dFreq fetch for heavier "
                    "multi-channel reads."
                ),
            }
            pixel = self.pixel_size_from_settings(settings, image=image)
            analysis_started = time.time()
            quality_image, quality_stride = self.downsample_for_fast_analysis(
                image,
                max_dim=384,
            )
            quality = self.runner.assess_tip_quality(
                quality_image,
                pixel_size_A=pixel * float(quality_stride),
                output_prefix=None,
            )
            quality["fast_analysis_note"] = (
                "Tip quality was computed on a stride-{} downsampled image "
                "to keep the GUI responsive.".format(quality_stride)
            )
            live_dfreq = {
                "status": "skipped_fast_analysis_path",
                "reason": (
                    "Analyze Current Scan avoids extra live rtquery samples. "
                    "Use the live monitor or Full Refresh for current dFreq."
                ),
            }
            scan_dfreq_stats = None
            if dfreq_image is not None:
                scan_dfreq_stats = self.runner._array_stats(dfreq_image)
                live_dfreq["recorded_ch2_stats"] = self.jsonable(scan_dfreq_stats)
            hazards = self.runner.detect_major_bumps(
                image,
                max_bumps=12,
                sigma_threshold=7.0,
                min_sep_px=max(12, int(round(30.0 / max(pixel, 1e-9)))),
                pixel_size_A=pixel,
            )
            for hazard in hazards:
                try:
                    hazard.update(
                        self.nav.pixel_to_world_coordinates(
                            hazard["px"],
                            hazard["py"],
                            settings=settings,
                            channel=int(channel),
                        )
                    )
                except Exception:
                    hazard.setdefault("world_mapping_error", True)
            line_artifact_suppression = self.runner.data.get(
                "last_major_bump_line_artifact_suppression",
                {},
            )
            clean_patch = self.runner.find_clean_patch(
                image,
                patch_x=max(16, min(48, int(round(70.0 / max(pixel, 1e-9))))),
                step_px=max(4, int(round(25.0 / max(pixel, 1e-9)))),
                avoid_bumps=False,
            )
            candidates = []
            if clean_patch:
                local_x, local_y = self.pixel_to_local_A(
                    clean_patch["px"],
                    clean_patch["py"],
                    image,
                    self.scan_extent_A(image, {"settings": settings, **dict(meta or {})}, channel),
                )
                candidate = dict(clean_patch)
                candidate.update(
                    {
                        "scan_x_A": float(local_x),
                        "scan_y_A": float(local_y),
                        "note": "fast local flat patch candidate; not world-mapped",
                    }
                )
                candidates.append(candidate)
            landscape = {
                "analysis": "fast_scan_analysis",
                "settings": settings,
                "fetch_meta": meta,
                "pixel_size_A": pixel,
                "hazards": hazards,
                "line_artifact_suppression": line_artifact_suppression,
                "abnormal_contrast_lines": line_artifact_suppression.get("suppressed_lines", []),
                "flat_candidates": candidates,
                "candidates": candidates,
                "best_candidate": candidates[0] if candidates else None,
                "skipped": [
                    "full landscape world-map analysis",
                    "stepped-region segmentation",
                    "abnormal-line classifier",
                    "Channel 2 dFreq get_slice",
                ],
                "runtime_s_before_plot": time.time() - analysis_started,
            }
            current_tip_position = {
                "available": False,
                "status": "not_refreshed",
                "reason": (
                    "Use Read / Mark Current Tip to refresh GVP monitor position; "
                    "the analysis button avoids extra gxsm.get calls."
                ),
            }
            landscape["current_tip_position"] = current_tip_position
            if hasattr(self, "tip_planner_state"):
                self.tip_planner_state["last_analysis"] = landscape
                self.tip_planner_state["last_image"] = image
                self.tip_planner_state["last_meta"] = meta
                self.tip_planner_state["last_channel"] = int(channel)
                self.tip_planner_state["current_tip_position"] = current_tip_position
                self.tip_planner_state["selected_candidate_index"] = 1
            fig, extent = self.plot_scan_analysis_with_dfreq(
                image,
                meta,
                dfreq_image,
                dfreq_meta,
                quality=quality,
                landscape=landscape,
                live_dfreq=live_dfreq,
            )
            report = {
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "fetch_meta": self.jsonable(meta),
                "scan_recorded_dFrequency_ch2": {
                    "meta": self.jsonable(dfreq_meta),
                    "stats": self.jsonable(scan_dfreq_stats),
                    "channel_info": self.runner.scan_channel_info(2),
                },
                "live_average_dFrequency": self.jsonable(live_dfreq),
                "current_tip_position": self.jsonable(current_tip_position),
                "extent_A": list(extent),
                "pixel_size_A": pixel,
                "tip_quality": quality,
                "analysis_runtime_s": time.time() - analysis_started,
                "metal_tip_note": (
                    "Current topo sharpness criteria are for a metal tip. "
                    "CO/O or other functionalized-tip contrast should use a "
                    "separate later classifier."
                ),
                "landscape": landscape,
            }
            report_path = self.output_dir / (output_prefix + "_gui_report.json")
            report_path.write_text(json.dumps(self.jsonable(report), indent=2))
            return fig, self.jsonable(report), str(report_path)
        except Exception as exc:
            fig, ax = plt.subplots(figsize=(6, 4), constrained_layout=True)
            ax.text(0.5, 0.5, str(exc), ha="center", va="center", wrap=True)
            ax.set_axis_off()
            return fig, {"error": str(exc), "traceback": traceback.format_exc()}, ""

    def blank_scan_figure(self, message):
        """Return a figure that only shows a message.

        Args:
            message (str): text to show.

        Returns:
            matplotlib.figure.Figure: the figure.
        """
        fig, ax = plt.subplots(figsize=(6, 4), constrained_layout=True)
        ax.text(0.5, 0.5, str(message), ha="center", va="center", wrap=True)
        ax.set_axis_off()
        return fig
