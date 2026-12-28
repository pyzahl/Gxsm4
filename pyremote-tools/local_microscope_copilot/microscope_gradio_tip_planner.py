"""Tip-improvement planner and GUI workflow helpers."""

import html
import json
import time
import traceback

import matplotlib.pyplot as plt
import numpy as np

from microscope_coordinates import ScanGeometry


class TipPlannerGuiMixin:
    """GUI-facing orchestration for flat-site moves and iterative tip tuning."""

    TIP_LOOP_CONFIRMATION = "EXECUTE TIP LOOP"

    def init_tip_planner_state(self):
        """Create the empty in-memory tip planner state dict.

        Called once from the GUI backend constructor. Sets ``self.tip_planner_state``
        with keys last_analysis, last_image, last_meta, last_channel, history,
        last_move, current_tip_position, selected_candidate_index (1-based),
        current_action, pending_action, activity_history, activity_counter,
        stop_requested and loop_active.

        Returns:
            None.
        """
        self.tip_planner_state = {
            "last_analysis": None,
            "last_image": None,
            "last_meta": None,
            "last_channel": 0,
            "history": [],
            "last_move": None,
            "current_tip_position": None,
            "selected_candidate_index": 1,
            "current_action": None,
            "pending_action": None,
            "activity_history": [],
            "activity_counter": 0,
            "stop_requested": False,
            "loop_active": False,
        }

    def tip_planner_log_path(self):
        """Return the path of the planner event log.

        Returns:
            pathlib.Path: ``<output_dir>/tip_planner_progress.jsonl`` (one JSON event per line).
        """
        return self.output_dir / "tip_planner_progress.jsonl"

    def tip_planner_activity_log_path(self):
        """Return the path of the planner activity start/finish log.

        Returns:
            pathlib.Path: ``<output_dir>/tip_planner_activity.jsonl`` (one start/finish record per line).
        """
        return self.output_dir / "tip_planner_activity.jsonl"

    def tip_planner_activity_state_path(self):
        """Return the path of the persisted planner activity snapshot.

        Returns:
            pathlib.Path: ``<output_dir>/tip_planner_activity_state.json``.
        """
        return self.output_dir / "tip_planner_activity_state.json"

    def persist_tip_planner_activity_state(self):
        """Write the current activity snapshot to the activity state JSON file.

        Returns:
            dict: The snapshot written, as returned by ``tip_planner_activity_snapshot()``.
        """
        snap = self.tip_planner_activity_snapshot()
        self.tip_planner_activity_state_path().write_text(
            json.dumps(self.jsonable(snap), indent=2)
        )
        return snap

    def append_tip_planner_log(self, event):
        """Append one event to the planner history and the JSONL event log.

        Args:
            event (dict): Event record (e.g. keys event, status, verdict, hazard_count,
                molecule_candidate_count). Copied; a "timestamp" (ISO local time) is
                added if missing.

        Returns:
            dict: The stored event copy including its timestamp.
        """
        event = dict(event)
        event.setdefault("timestamp", time.strftime("%Y-%m-%dT%H:%M:%S"))
        self.tip_planner_state.setdefault("history", []).append(event)
        with self.tip_planner_log_path().open("a") as file:
            file.write(json.dumps(self.jsonable(event)) + "\n")
        return event

    def start_tip_planner_activity(self, action, details=None, pending_next=None):
        """Register a new in-progress planner activity and persist it.

        The record becomes ``current_action``, is appended to the activity history,
        logged as a "start" event and the state file is rewritten.

        Args:
            action (str): Human-readable action name shown in the activity table.
            details (dict | None, optional): Parameters of the action (JSON-able). Defaults to None.
            pending_next (str | None, optional): Text describing the next planned step. Defaults to None.

        Returns:
            dict: Activity record with keys id (int), action (str), status ("in_progress"),
            started_at (str), completed_at (None), elapsed_s (None), details (dict), result (None).
        """
        state = self.tip_planner_state
        state["activity_counter"] = int(state.get("activity_counter", 0)) + 1
        rec = {
            "id": state["activity_counter"],
            "action": str(action),
            "status": "in_progress",
            "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "completed_at": None,
            "elapsed_s": None,
            "details": self.jsonable(details or {}),
            "result": None,
        }
        state["current_action"] = rec
        state["pending_action"] = pending_next
        state.setdefault("activity_history", []).append(rec)
        with self.tip_planner_activity_log_path().open("a") as file:
            file.write(json.dumps(self.jsonable({"event": "start", "activity": rec})) + "\n")
        self.persist_tip_planner_activity_state()
        return rec

    def finish_tip_planner_activity(self, activity, status="completed", result=None, pending_next=None):
        """Mark a planner activity as finished, log and persist it.

        Args:
            activity (dict | None): Record from ``start_tip_planner_activity()``; modified in place.
                If None, only current/pending action state is cleared/updated.
            status (str, optional): Final status, e.g. "completed", "blocked", "cancelled",
                "error". Defaults to "completed".
            result (dict | None, optional): Result summary stored in the record. Defaults to None.
            pending_next (str | None, optional): Next pending step text. Defaults to None.

        Returns:
            dict | None: The updated activity record (status, completed_at, elapsed_s in s,
            result set), or None when ``activity`` was None.
        """
        state = self.tip_planner_state
        if not activity:
            state["current_action"] = None
            state["pending_action"] = pending_next
            return None
        completed = time.strftime("%Y-%m-%dT%H:%M:%S")
        activity["status"] = str(status)
        activity["completed_at"] = completed
        try:
            started = time.strptime(activity["started_at"], "%Y-%m-%dT%H:%M:%S")
            done = time.strptime(completed, "%Y-%m-%dT%H:%M:%S")
            activity["elapsed_s"] = max(0.0, time.mktime(done) - time.mktime(started))
        except Exception:
            activity["elapsed_s"] = None
        activity["result"] = self.jsonable(result or {})
        current = state.get("current_action")
        if current and current.get("id") == activity.get("id"):
            state["current_action"] = None
        state["pending_action"] = pending_next
        with self.tip_planner_activity_log_path().open("a") as file:
            file.write(json.dumps(self.jsonable({"event": "finish", "activity": activity})) + "\n")
        self.persist_tip_planner_activity_state()
        return activity

    def fail_tip_planner_activity(self, activity, exc, pending_next=None):
        """Finish a planner activity with status "error" and the current traceback.

        Args:
            activity (dict | None): Activity record to finish.
            exc (Exception): The exception that caused the failure.
            pending_next (str | None, optional): Next pending step text. Defaults to None.

        Returns:
            dict | None: Updated activity record with result keys error (str) and traceback (str).
        """
        return self.finish_tip_planner_activity(
            activity,
            status="error",
            result={
                "error": str(exc),
                "traceback": traceback.format_exc(),
            },
            pending_next=pending_next,
        )

    def tip_planner_activity_snapshot(self):
        """Build a JSON-able snapshot of the planner activity state.

        Returns:
            dict: Keys status ("in_progress" | "idle"), current_action (dict | None),
            pending_action (str | None), stop_requested (bool), loop_active (bool),
            recent_actions (list[dict], last 25), activity_log_path, activity_state_path,
            event_log_path (str).
        """
        current = self.tip_planner_state.get("current_action")
        history = self.tip_planner_state.get("activity_history", [])
        pending = self.tip_planner_state.get("pending_action")
        return {
            "status": "in_progress" if current else "idle",
            "current_action": current,
            "pending_action": pending,
            "stop_requested": bool(self.tip_planner_state.get("stop_requested")),
            "loop_active": bool(self.tip_planner_state.get("loop_active")),
            "recent_actions": history[-25:],
            "activity_log_path": str(self.tip_planner_activity_log_path()),
            "activity_state_path": str(self.tip_planner_activity_state_path()),
            "event_log_path": str(self.tip_planner_log_path()),
        }

    def tip_planner_activity_html(self):
        """Render the planner activity panel as HTML.

        Gradio handler for the activity timer tick. Shows the current and pending
        action, a stop-requested banner and a table of the last 12 activities.

        Returns:
            str: HTML fragment for the ``gr.HTML`` activity component.
        """
        snap = self.tip_planner_activity_snapshot()
        status = snap["status"]
        current = snap.get("current_action")
        pending = snap.get("pending_action")
        stop_note = (
            "<div style='margin-bottom:8px;color:#b00020;font-weight:700'>"
            "Stop requested; planner will exit at the next safe checkpoint."
            "</div>"
            if snap.get("stop_requested") else ""
        )

        def esc(value):
            """HTML-escape a value for the activity table.

            Args:
                value (object): Any value; None becomes an empty string.

            Returns:
                str: Escaped text.
            """
            return html.escape("" if value is None else str(value))

        if current:
            now_s = time.strftime("%Y-%m-%d %H:%M:%S")
            current_line = (
                "<b>Current:</b> #{id} {action} "
                "<span style='color:#555'>(started {started_at}; now {now})</span>"
            ).format(
                id=esc(current.get("id")),
                action=esc(current.get("action")),
                started_at=esc(current.get("started_at")),
                now=esc(now_s),
            )
        else:
            current_line = "<b>Current:</b> idle"
        pending_line = "<b>Next pending:</b> {}".format(esc(pending or "none"))

        def result_summary(item):
            """Summarize an activity result dict into one short line.

            Args:
                item (dict): Activity record with optional "result".

            Returns:
                str | object: "key=value; ..." for known keys (reason, status, verdict, error, ...)
                or the first four keys; a non-dict result is returned unchanged.
            """
            result = item.get("result") or {}
            if not isinstance(result, dict):
                return result
            parts = []
            for key in (
                "reason",
                "status",
                "recommended_next_action",
                "suggested_direction",
                "candidate_count",
                "hazard_count",
                "large_hazard_count",
                "verdict",
                "verified",
                "error",
            ):
                if key in result and result.get(key) not in (None, ""):
                    parts.append("{}={}".format(key, result.get(key)))
            if not parts and result:
                keys = list(result.keys())[:4]
                parts = ["{}={}".format(key, result.get(key)) for key in keys]
            return "; ".join(parts)

        rows = []
        for item in reversed(snap.get("recent_actions", [])[-12:]):
            status_color = {
                "completed": "#2f7d32",
                "error": "#b00020",
                "blocked": "#a15c00",
                "cancelled": "#666666",
                "in_progress": "#1f5fbf",
            }.get(str(item.get("status")), "#333333")
            elapsed = item.get("elapsed_s")
            elapsed_txt = "" if elapsed is None else "{:.1f}s".format(float(elapsed))
            rows.append(
                "<tr>"
                "<td>{id}</td><td>{action}</td>"
                "<td style='color:{color};font-weight:600'>{status}</td>"
                "<td>{started}</td><td>{completed}</td><td>{elapsed}</td><td>{reason}</td>"
                "</tr>".format(
                    id=esc(item.get("id")),
                    action=esc(item.get("action")),
                    color=status_color,
                    status=esc(item.get("status")),
                    started=esc(item.get("started_at")),
                    completed=esc(item.get("completed_at") or ""),
                    elapsed=esc(elapsed_txt),
                    reason=esc(result_summary(item)),
                )
            )
        if not rows:
            rows.append("<tr><td colspan='7'>No planner actions recorded yet.</td></tr>")

        return """
<div style="border:1px solid #d0d0d0;border-radius:6px;padding:10px;background:#fafafa">
  <div style="font-weight:700;margin-bottom:6px">Tip Tune Planner Activity</div>
  <div style="margin-bottom:4px">{current}</div>
  <div style="margin-bottom:8px">{pending}</div>
  {stop_note}
  <table style="width:100%;border-collapse:collapse;font-size:12px">
    <thead>
      <tr style="border-bottom:1px solid #ddd;text-align:left">
        <th>#</th><th>Action</th><th>Status</th><th>Started</th><th>Completed</th><th>Elapsed</th><th>Reason / result</th>
      </tr>
    </thead>
    <tbody>{rows}</tbody>
  </table>
  <div style="margin-top:8px;font-size:11px;color:#666">
    Status: {status}; logs: <code>{activity_log}</code>, <code>{activity_state}</code>, <code>{event_log}</code>
  </div>
</div>
""".format(
            current=current_line,
            pending=pending_line,
            stop_note=stop_note,
            rows="\n".join(rows),
            status=esc(status),
            activity_log=esc(snap.get("activity_log_path")),
            activity_state=esc(snap.get("activity_state_path")),
            event_log=esc(snap.get("event_log_path")),
        )

    def request_stop_tip_planner_loop(self):
        """Request the running planner loop to stop at its next safe checkpoint.

        Gradio handler for the Stop button. Only sets GUI state flags
        (stop_requested=True, loop_active=False) and logs an activity; it does not
        send stopscan or any other microscope command.

        Returns:
            tuple: (report, activity_html)
                - report (dict): status "stop_requested", reason, loop_active False.
                - activity_html (str): Refreshed activity panel HTML.
        """
        self.tip_planner_state["stop_requested"] = True
        self.tip_planner_state["loop_active"] = False
        activity = self.start_tip_planner_activity(
            "operator requested planner stop",
            details={"request": "stop tip tune planner loop"},
            pending_next="idle",
        )
        self.finish_tip_planner_activity(
            activity,
            status="completed",
            result={
                "reason": "operator requested stop",
                "note": (
                    "Planner loop state was cleared in the GUI. This button no "
                    "longer sends stopscan, to avoid contending with PySHM "
                    "scan-data fetches. Use Stop Scan or GVP emergency stop in "
                    "their dedicated tabs when needed."
                ),
            },
            pending_next="idle",
        )
        report = {
            "status": "stop_requested",
            "reason": "operator requested stop",
            "loop_active": False,
        }
        return self.jsonable(report), self.tip_planner_activity_html()

    def clear_tip_planner_history(self, reason="operator hyper jump / new world"):
        """Clear planner state and landscape memory, e.g. after a hyper jump to a new area.

        Gradio handler. Calls ``nav.reset_landscape_memory()`` and resets the planner
        analysis, image, history, move and tip-position state. No microscope I/O.

        Args:
            reason (str, optional): Reason recorded with the reset. Defaults to
                "operator hyper jump / new world".

        Returns:
            tuple: (report, activity_html)
                - report (dict): {"status": "cleared", "landscape_reset": ...} or
                  {"error": str, "traceback": str}.
                - activity_html (str): Refreshed activity panel HTML.
        """
        activity = self.start_tip_planner_activity(
            "clear tip planner and landscape history",
            details={"reason": str(reason)},
            pending_next="start fresh scan in new world",
        )
        try:
            reset = self.nav.reset_landscape_memory(reason=str(reason))
            self.tip_planner_state.update(
                {
                    "last_analysis": None,
                    "last_image": None,
                    "last_meta": None,
                    "last_channel": 0,
                    "history": [],
                    "last_move": None,
                    "current_tip_position": None,
                    "selected_candidate_index": 1,
                    "pending_action": "start fresh scan in new world",
                    "stop_requested": False,
                }
            )
            self.finish_tip_planner_activity(
                activity,
                status="completed",
                result={
                    "reason": str(reason),
                    "landscape_reset": reset,
                },
                pending_next="start fresh scan in new world",
            )
            return self.jsonable({"status": "cleared", "landscape_reset": reset}), self.tip_planner_activity_html()
        except Exception as exc:
            self.fail_tip_planner_activity(activity, exc, pending_next="inspect clear-history error")
            return {"error": str(exc), "traceback": traceback.format_exc()}, self.tip_planner_activity_html()

    def check_tip_planner_stop_requested(self, loop_activity=None, loop_report=None, cycle=None):
        """Check the stop flag and, if set, cancel the loop bookkeeping.

        Args:
            loop_activity (dict | None, optional): Loop activity record to finish as "cancelled". Defaults to None.
            loop_report (dict | None, optional): Loop report updated in place with status
                "cancelled_by_operator" and stop_requested_at_cycle. Defaults to None.
            cycle (int | None, optional): Current cycle number (1-based). Defaults to None.

        Returns:
            bool: True if a stop was requested (loop should break), else False.
        """
        if not self.tip_planner_state.get("stop_requested"):
            return False
        if loop_report is not None:
            loop_report["status"] = "cancelled_by_operator"
            loop_report["stop_requested_at_cycle"] = cycle
        if loop_activity and loop_activity.get("status") == "in_progress":
            self.finish_tip_planner_activity(
                loop_activity,
                status="cancelled",
                result={
                    "status": "cancelled_by_operator",
                    "reason": "operator pressed Stop Tip Tune Planner Loop",
                    "cycle": cycle,
                },
                pending_next="idle",
            )
        self.tip_planner_state["pending_action"] = "idle"
        self.tip_planner_state["loop_active"] = False
        return True

    def blank_tip_planner_figure(self, message):
        """Create a placeholder figure showing only a message.

        Args:
            message (object): Text (or exception) to display centered.

        Returns:
            matplotlib.figure.Figure: 6x4 in figure without axes.
        """
        fig, ax = plt.subplots(figsize=(6, 4), constrained_layout=True)
        ax.text(0.5, 0.5, str(message), ha="center", va="center", wrap=True)
        ax.set_axis_off()
        return fig

    def scan_is_busy_report(self):
        """Check whether scan/GVP is busy before a local ScanX/ScanY tip move.

        Reads ``rtquery('s')`` once via PySHM (read-only). Sgvp 0 (stopped) and
        5 (GVP completed) count as ready; 1 is busy; anything else or a missing
        value is treated as busy. In dry-run mode nothing is read.

        Returns:
            dict: Keys busy (bool), status_vector (list[int]), Sall, Sspm, Sgvp (int | None),
            reason (str), broad_dsp_ready_mask, note (str); in dry run only
            {"busy": False, "dry_run": True}.
        """
        if self.runner.dry_run:
            return {"busy": False, "dry_run": True}
        status_vec = self.runner.connect().rtquery("s")
        status_values = [int(value) for value in status_vec]
        sall = status_values[0] if len(status_values) > 0 else None
        sspm = status_values[1] if len(status_values) > 1 else None
        sgvp = status_values[2] if len(status_values) > 2 else None
        if sgvp is None:
            busy = True
            reason = "rtquery('s') did not return Sgvp; refusing local move."
        else:
            # Operator rule: Sgvp 0 means stopped/finished scan, Sgvp 5 means
            # completed GVP; both are ready. Sgvp 1 is busy.
            ready = int(sgvp) in (0, 5)
            busy = not ready
            if int(sgvp) == 1:
                reason = "Sgvp == 1, scan or GVP is active."
            elif ready:
                reason = "Sgvp {} is ready; local ScanX/ScanY move is allowed.".format(sgvp)
            else:
                reason = "Sgvp {} is unknown; refusing local move.".format(sgvp)
        return {
            "busy": bool(busy),
            "status_vector": status_values,
            "Sall": sall,
            "Sspm": sspm,
            "Sgvp": sgvp,
            "reason": reason,
            "broad_dsp_ready_mask": self.runner.DSP_BUSY_MASK,
            "note": (
                "ScanX/ScanY move busy check uses rtquery('s')[2] Sgvp. "
                "Sgvp 0 means stopped/finished scan, Sgvp 5 means completed "
                "GVP, and Sgvp 1 means busy. waitscan(False) may still return "
                "the stopped current line and is not used as a busy blocker."
            ),
        }

    def tip_quality_satisfied(self, quality, dfreq_report, max_abs_dfreq_Hz=4.0):
        """Decide whether tip image quality and dFreq are both acceptable.

        Args:
            quality (dict): Tip quality report; uses "verdict" (OK when
                "no_strong_double_tip_signature").
            dfreq_report (dict): dFreq interpretation; uses "dFrequency_Hz" (float | None, Hz).
            max_abs_dfreq_Hz (float, optional): Maximum acceptable abs(dFreq) in Hz. Defaults to 4.0.

        Returns:
            dict: Keys satisfied (bool), image_ok (bool), dfreq_ok (bool), verdict (str),
            dFrequency_Hz (float | None), max_abs_dfreq_Hz (float).
        """
        verdict = str(quality.get("verdict", ""))
        image_ok = verdict == "no_strong_double_tip_signature"
        df = dfreq_report.get("dFrequency_Hz")
        try:
            df_ok = df is not None and abs(float(df)) <= float(max_abs_dfreq_Hz)
        except Exception:
            df_ok = False
        return {
            "satisfied": bool(image_ok and df_ok),
            "image_ok": image_ok,
            "dfreq_ok": df_ok,
            "verdict": verdict,
            "dFrequency_Hz": df,
            "max_abs_dfreq_Hz": float(max_abs_dfreq_Hz),
        }

    def normalize_planner_landscape(self, analysis):
        """Map a planner analysis to the landscape overlay dict used by the scan plot.

        Args:
            analysis (dict): Planner analysis (flat_candidates, best_flat_candidate, hazards, ...).

        Returns:
            dict: Keys flat_candidates, candidates (same list), best_candidate, hazards,
            stepped_regions, abnormal_contrast_lines (lists of feature dicts; best_candidate dict | None).
        """
        return {
            "flat_candidates": analysis.get("flat_candidates", []),
            "candidates": analysis.get("flat_candidates", []),
            "best_candidate": analysis.get("best_flat_candidate"),
            "hazards": analysis.get("hazards", []),
            "stepped_regions": analysis.get("stepped_regions", []),
            "abnormal_contrast_lines": analysis.get("abnormal_contrast_lines", []),
        }

    def blob_feature_summary(self, analysis, candidate=None):
        """Classify detected blobs into molecule candidates, large hazards and local obstacles.

        Args:
            analysis (dict): Planner analysis whose "hazards" items carry px, py (pixels),
                feature_class, count_for_offset_stop, avoid_for_clean_area, diameter_px_est.
            candidate (dict | None, optional): Chosen flat candidate with px, py; avoid-worthy
                features within max(24, 0.75*diameter+12) px are reported as too close. Defaults to None.

        Returns:
            dict: Keys feature_count, molecule_candidate_count, large_hazard_count,
            local_avoid_count (int), large_hazards (list[dict]), molecule_candidates
            (list[dict], max 30), local_avoid_too_close_to_candidate (list[dict] with
            distance_to_candidate_px), too_close_to_clear_area (bool), rule (str).
        """
        features = list(analysis.get("hazards", []) or [])
        molecule_candidates = [
            item for item in features
            if item.get("feature_class") == "molecule_candidate"
        ]
        large_hazards = [
            item for item in features
            if item.get("count_for_offset_stop")
        ]
        local_avoid = [
            item for item in features
            if item.get("avoid_for_clean_area")
        ]
        too_close = []
        if candidate:
            cx = candidate.get("px")
            cy = candidate.get("py")
            try:
                for item in local_avoid:
                    dist_px = float(np.hypot(float(item["px"]) - float(cx), float(item["py"]) - float(cy)))
                    diameter_px = float(item.get("diameter_px_est") or 1.0)
                    if dist_px <= max(24.0, 0.75 * diameter_px + 12.0):
                        near = dict(item)
                        near["distance_to_candidate_px"] = dist_px
                        too_close.append(near)
            except Exception:
                too_close = []
        return {
            "feature_count": len(features),
            "molecule_candidate_count": len(molecule_candidates),
            "large_hazard_count": len(large_hazards),
            "local_avoid_count": len(local_avoid),
            "large_hazards": large_hazards,
            "molecule_candidates": molecule_candidates[:30],
            "local_avoid_too_close_to_candidate": too_close,
            "too_close_to_clear_area": bool(too_close),
            "rule": (
                "Small blobs with abs(dZ)<3 A are molecule candidates and do "
                "not trigger offset search. Large hazards require taller "
                "features with estimated diameter >=40 A, or avoid-worthy "
                "features too close to the chosen clean area."
            ),
        }

    def fast_tip_planner_analysis(
        self,
        image,
        meta,
        channel,
        patch_A=80.0,
        max_candidates=12,
        max_blobs=8,
        output_prefix=None,
    ):
        """Analyze planner evidence without running the heavy world-map pass.

        Pure image analysis, no microscope I/O: tip quality on a downsampled copy
        (max 384 px), major-bump hazard detection (world coordinates attached), and
        one clean flat patch candidate in local scan coordinates.

        Args:
            image (np.ndarray, shape (ny, nx), float): Scan image (topography/signal), line 0 at top.
            meta (dict | None): Fetch metadata; scan settings are resolved from it or the cache.
            channel (int): GXSM scan channel index.
            patch_A (float, optional): Flat patch edge length in A. Defaults to 80.0.
            max_candidates (int, optional): Maximum flat candidates kept. Defaults to 12.
            max_blobs (int, optional): Hazard limit; detection keeps up to max(12, 2*max_blobs) bumps.
                Defaults to 8.
            output_prefix (str | None, optional): If set, the report is written to
                ``<output_dir>/<prefix>_fast_planner_report.json``. Defaults to None.

        Returns:
            dict: Keys timestamp, analysis ("fast_tip_planner_analysis"), settings (dict),
            fetch_meta (dict), pixel_size_A (float, A/px), tip_quality (dict), hazards
            (list[dict]), line_artifact_suppression (dict), abnormal_contrast_lines (list),
            flat_candidates (list[dict] with px, py, scan_x_A, scan_y_A), best_flat_candidate,
            best_candidate (dict | None), skipped (list[str]) and optional report_path (str).
        """
        image = np.asarray(image, dtype=float)
        settings = self.scan_settings_from_meta_or_cache(meta, channel)
        meta = dict(meta or {})
        meta["settings"] = settings
        pixel = self.pixel_size_from_settings(settings, image=image)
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
            "Computed on stride-{} downsampled planner evidence.".format(
                quality_stride,
            )
        )
        hazards = self.runner.detect_major_bumps(
            image,
            max_bumps=max(12, int(max_blobs) * 2),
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
                        channel=channel,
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
            patch_x=max(16, min(64, int(round(float(patch_A) / max(pixel, 1e-9))))),
            step_px=max(4, int(round(25.0 / max(pixel, 1e-9)))),
            avoid_bumps=False,
        )
        candidates = []
        if clean_patch:
            extent = self.scan_extent_A(
                image,
                {"settings": settings, **dict(meta or {})},
                channel,
            )
            local_x, local_y = self.pixel_to_local_A(
                clean_patch["px"],
                clean_patch["py"],
                image,
                extent,
            )
            candidate = dict(clean_patch)
            candidate.update(
                {
                    "scan_x_A": float(local_x),
                    "scan_y_A": float(local_y),
                    "note": "fast planner flat patch candidate; not world-mapped",
                }
            )
            candidates.append(candidate)
        analysis = {
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "analysis": "fast_tip_planner_analysis",
            "settings": settings,
            "fetch_meta": meta,
            "pixel_size_A": pixel,
            "tip_quality": quality,
            "hazards": hazards,
            "line_artifact_suppression": line_artifact_suppression,
            "abnormal_contrast_lines": line_artifact_suppression.get("suppressed_lines", []),
            "flat_candidates": candidates[:int(max_candidates)],
            "best_flat_candidate": candidates[0] if candidates else None,
            "best_candidate": candidates[0] if candidates else None,
            "skipped": [
                "full landscape world-map analysis",
                "stepped-region segmentation",
                "abnormal-line classifier",
                "landscape memory append",
            ],
        }
        if output_prefix:
            path = self.output_dir / "{}_fast_planner_report.json".format(output_prefix)
            path.write_text(json.dumps(self.jsonable(analysis), indent=2))
            analysis["report_path"] = str(path)
        return analysis

    def suggest_escape_direction_from_hazards(self, analysis, fallback_direction="image_left_below"):
        """Suggest an image direction that moves the next frame away from hazards.

        Uses the weighted pixel centroid of avoid-worthy hazards relative to the
        image center (weight grows with count_for_offset_stop and abs(dz_peak_A)).

        Args:
            analysis (dict): Planner analysis with "hazards" (px, py, dz_peak_A, flags) and "settings"
                (PointsX, PointsY).
            fallback_direction (str, optional): Direction used when no usable hazards exist or the
                centroid is near the center. Defaults to "image_left_below".

        Returns:
            dict: Keys suggested_direction (str, e.g. "image_left", "image_right_above"), reason (str),
            hazard_count_used (int); when hazards were used also fallback_direction,
            weighted_hazard_center_px ({"px", "py"}), strongest_hazard (dict), coordinate_note.
        """
        hazards = [
            item for item in (analysis.get("hazards", []) or [])
            if item.get("count_for_offset_stop") or item.get("avoid_for_clean_area")
        ]
        if not hazards:
            return {
                "suggested_direction": str(fallback_direction),
                "reason": "No avoid-worthy hazards were available; using configured fallback direction.",
                "hazard_count_used": 0,
            }
        settings = analysis.get("settings") or {}
        try:
            center_x = float(settings.get("PointsX")) / 2.0
            center_y = float(settings.get("PointsY")) / 2.0
        except Exception:
            image = self.tip_planner_state.get("last_image")
            if image is not None:
                ny, nx = image.shape
                center_x = float(nx) / 2.0
                center_y = float(ny) / 2.0
            else:
                center_x = 0.0
                center_y = 0.0

        weighted = []
        for item in hazards:
            if item.get("px") is None or item.get("py") is None:
                continue
            weight = 1.0
            if item.get("count_for_offset_stop"):
                weight += 2.0
            try:
                weight += min(5.0, abs(float(item.get("dz_peak_A", 0.0))) / 3.0)
            except Exception:
                pass
            weighted.append((float(item["px"]), float(item["py"]), weight, item))
        if not weighted:
            return {
                "suggested_direction": str(fallback_direction),
                "reason": "Hazards had no pixel centers; using configured fallback direction.",
                "hazard_count_used": 0,
            }

        total_w = sum(item[2] for item in weighted) or 1.0
        hx = sum(px * w for px, _py, w, _item in weighted) / total_w
        hy = sum(py * w for _px, py, w, _item in weighted) / total_w
        dx = hx - center_x
        dy = hy - center_y
        tol_x = max(20.0, 0.08 * max(center_x, 1.0))
        tol_y = max(20.0, 0.08 * max(center_y, 1.0))

        horizontal = ""
        vertical = ""
        if dx > tol_x:
            horizontal = "left"
        elif dx < -tol_x:
            horizontal = "right"
        if dy > tol_y:
            vertical = "up"
        elif dy < -tol_y:
            vertical = "down"

        if horizontal and vertical:
            direction = "image_{}_above".format(horizontal) if vertical == "up" else "image_{}_below".format(horizontal)
        elif horizontal:
            direction = "image_{}".format(horizontal)
        elif vertical:
            direction = "image_{}".format(vertical)
        else:
            direction = str(fallback_direction)

        strongest = max(weighted, key=lambda item: item[2])[3]
        return {
            "suggested_direction": direction,
            "fallback_direction": str(fallback_direction),
            "reason": (
                "Move the next scan frame away from the weighted hazard center "
                "at image px=({:.1f}, {:.1f}) relative to center px=({:.1f}, {:.1f})."
            ).format(hx, hy, center_x, center_y),
            "hazard_count_used": len(weighted),
            "weighted_hazard_center_px": {"px": hx, "py": hy},
            "strongest_hazard": strongest,
            "coordinate_note": (
                "Directions are image directions; OffsetX/Y conversion still "
                "uses the scan rotation inside propose_overlapping_exploration_frame."
            ),
        }

    def _load_all_landscape_memory_entries(self, memory_file="landscape_memory.json"):
        """Load all landscape memory entries from the navigation output directory.

        Args:
            memory_file (str, optional): File name below ``nav.output_dir``. Defaults to "landscape_memory.json".

        Returns:
            list[dict]: Memory entries (list file, dict with "entries", or a single entry dict
            with "scan_frame"); empty list if missing or unreadable.
        """
        path = self.nav.output_dir / memory_file
        if not path.exists():
            return []
        try:
            data = json.loads(path.read_text())
        except Exception:
            return []
        if isinstance(data, list):
            return data
        if isinstance(data, dict) and isinstance(data.get("entries"), list):
            return data["entries"]
        if isinstance(data, dict) and data.get("scan_frame"):
            return [data]
        return []

    def _world_point_in_scan_frame(self, world_x_A, world_y_A, target):
        """Test whether a world point lies inside a (rotated) scan frame.

        Args:
            world_x_A (float): World X in A.
            world_y_A (float): World Y in A.
            target (dict): Frame with OffsetX, OffsetY, RangeX, RangeY (A) and Rotation (deg).

        Returns:
            bool: True if the point is inside the frame rectangle.
        """
        geometry = ScanGeometry.from_settings(
            {
                "OffsetX": target.get("OffsetX"),
                "OffsetY": target.get("OffsetY"),
                "RangeX": target.get("RangeX", target.get("RangeY", 0.0)),
                "RangeY": target.get("RangeY", target.get("RangeX", 0.0)),
                "PointsX": 2,
                "PointsY": 2,
                "Rotation": target.get("Rotation", target.get("Rotation_deg", 0.0)),
            }
        )
        local = geometry.world_to_local(world_x_A, world_y_A)
        return (
            abs(local.x_A) <= 0.5 * geometry.range_x_A
            and abs(local.y_A) <= 0.5 * geometry.range_y_A
        )

    def _memory_hazard_items(self, current_analysis):
        """Collect avoid-worthy hazards from the current analysis and landscape memory.

        Args:
            current_analysis (dict): Planner analysis with "hazards".

        Returns:
            list[dict]: Hazard copies with added "source" ("current_analysis" or "landscape_memory")
            and, for memory items, "memory_timestamp".
        """
        items = []
        for hazard in current_analysis.get("hazards", []) or []:
            if hazard.get("count_for_offset_stop") or hazard.get("avoid_for_clean_area"):
                item = dict(hazard)
                item["source"] = "current_analysis"
                items.append(item)
        for entry in self._load_all_landscape_memory_entries():
            for hazard in entry.get("hazards", []) or []:
                if hazard.get("count_for_offset_stop") or hazard.get("avoid_for_clean_area"):
                    item = dict(hazard)
                    item["source"] = "landscape_memory"
                    item["memory_timestamp"] = entry.get("timestamp")
                    items.append(item)
        return items

    def _hazard_weight(self, hazard):
        """Compute a heuristic avoidance weight for one hazard.

        Args:
            hazard (dict): Hazard with optional count_for_offset_stop, dz_peak_A (A), diameter_A_est (A).

        Returns:
            float: 1 + 3 (if offset-stop) + min(5, abs(dz)/3) + min(4, diameter/80).
        """
        weight = 1.0
        if hazard.get("count_for_offset_stop"):
            weight += 3.0
        try:
            weight += min(5.0, abs(float(hazard.get("dz_peak_A", 0.0))) / 3.0)
        except Exception:
            pass
        try:
            weight += min(4.0, float(hazard.get("diameter_A_est", 0.0)) / 80.0)
        except Exception:
            pass
        return weight

    def propose_hazard_avoiding_offset_shift(
        self,
        analysis,
        new_range_A,
        overlap_A,
        fallback_direction="image_left_below",
        safety_margin_A=None,
    ):
        """Compute an offset shift that puts known large hazards outside the next scan.

        This goes beyond a symbolic direction by using the weighted world
        center of current large hazards and checking prior memory hazards.  It
        returns a target plan but does not move the microscope.

        Args:
            analysis (dict): Planner analysis (hazards, optional scan_frame); otherwise the
                current scan frame footprint is read via ``nav``.
            new_range_A (float): Range of the new square frame in A.
            overlap_A (float): Requested overlap with the current frame in A.
            fallback_direction (str, optional): Symbolic direction if no hazard center is usable.
                Defaults to "image_left_below".
            safety_margin_A (float | None, optional): Margin between hazards and the frame edge in A;
                None means max(100, 0.15*new_range_A). Defaults to None.

        Returns:
            dict: On success keys recommended_plan (dict: OffsetX, OffsetY, RangeX, RangeY in A,
            Rotation in deg, direction, method, reachable, footprint_reachable,
            hazard_avoidance or avoidance_summary, score_tuple, candidate_rank),
            candidate_plans (list[dict], up to 8), escape_direction_recommendation (dict),
            reason (str), known_hazard_count, current_large_hazard_count (int). If no candidate
            could be generated: {"reachable": False, "reason": str, "escape_direction_recommendation": dict}.
        """
        frame = self.nav._normalize_memory_scan_frame(
            analysis.get("scan_frame") or self.nav.scan_frame_world_footprint()
        )
        old_offset_x = float(frame["OffsetX_A"])
        old_offset_y = float(frame["OffsetY_A"])
        old_range_x = float(frame["RangeX_A"])
        old_range_y = float(frame["RangeY_A"])
        rotation_deg = float(frame.get("Rotation_deg", 0.0))
        new_range = float(new_range_A)
        overlap = float(overlap_A)
        margin = float(safety_margin_A if safety_margin_A is not None else max(100.0, 0.15 * new_range))
        hazards = self._memory_hazard_items(analysis)

        escape = self.suggest_escape_direction_from_hazards(
            analysis,
            fallback_direction=fallback_direction,
        )
        symbolic_direction = escape.get("suggested_direction") or str(fallback_direction)
        candidates = []

        def make_target(offset_x, offset_y, method, details=None):
            """Build, score and register one candidate target frame.

            Args:
                offset_x (float): Target OffsetX in A.
                offset_y (float): Target OffsetY in A.
                method (str): Name of the method that produced the target.
                details (dict | None, optional): Extra diagnostic data. Defaults to None.

            Returns:
                dict: Target with OffsetX, OffsetY, RangeX, RangeY (A), Rotation (deg), direction,
                requested_overlap_A, method, details, footprint_reachable (dict), reachable (bool),
                hazard_avoidance (dict: inside/near lists and counts) and score_tuple
                ([unreachable, inside_count, near_count, shift_A]); also appended to candidates.
            """
            target = {
                "OffsetX": float(offset_x),
                "OffsetY": float(offset_y),
                "RangeX": new_range,
                "RangeY": new_range,
                "Rotation": rotation_deg,
                "direction": symbolic_direction,
                "requested_overlap_A": overlap,
                "method": method,
                "details": details or {},
            }
            target["footprint_reachable"] = self.nav.scan_frame_fits_reachable_area(
                target["OffsetX"],
                target["OffsetY"],
                target["RangeX"],
                target["RangeY"],
                rotation_deg=rotation_deg,
            )
            target["reachable"] = bool(target["footprint_reachable"]["fits"])
            inside = []
            near = []
            near_margin = max(150.0, margin)
            for hazard in hazards:
                wx, wy = self.nav._memory_item_world_center(hazard)
                if wx is None or wy is None:
                    continue
                rec = {
                    "source": hazard.get("source"),
                    "world_x_A": wx,
                    "world_y_A": wy,
                    "feature_class": hazard.get("feature_class"),
                    "count_for_offset_stop": hazard.get("count_for_offset_stop"),
                }
                if self._world_point_in_scan_frame(wx, wy, target):
                    inside.append(rec)
                else:
                    expanded = dict(target)
                    expanded["RangeX"] = new_range + 2.0 * near_margin
                    expanded["RangeY"] = new_range + 2.0 * near_margin
                    if self._world_point_in_scan_frame(wx, wy, expanded):
                        near.append(rec)
            target["hazard_avoidance"] = {
                "known_large_hazards_inside_new_frame": inside,
                "known_large_hazards_near_new_frame": near,
                "inside_count": len(inside),
                "near_count": len(near),
                "known_hazard_count": len(hazards),
            }
            target["score_tuple"] = [
                0 if target["reachable"] else 1,
                len(inside),
                len(near),
                float(np.hypot(target["OffsetX"] - old_offset_x, target["OffsetY"] - old_offset_y)),
            ]
            candidates.append(target)
            return target

        weighted = []
        for hazard in hazards:
            if hazard.get("source") != "current_analysis":
                continue
            wx, wy = self.nav._memory_item_world_center(hazard)
            if wx is None or wy is None:
                continue
            weighted.append((wx, wy, self._hazard_weight(hazard), hazard))

        if weighted:
            total = sum(item[2] for item in weighted) or 1.0
            hx = sum(wx * w for wx, _wy, w, _hazard in weighted) / total
            hy = sum(wy * w for _wx, wy, w, _hazard in weighted) / total
            geometry = ScanGeometry(
                range_x_A=old_range_x,
                range_y_A=old_range_y,
                points_x=2,
                points_y=2,
                offset_x_A=old_offset_x,
                offset_y_A=old_offset_y,
                rotation_deg=rotation_deg,
            )
            hazard_local = geometry.world_to_local(hx, hy)
            hazard_local_x = hazard_local.x_A
            hazard_local_y = hazard_local.y_A
            target_local = 0.5 * new_range + margin
            desired_local_shift_x = 0.0
            desired_local_shift_y = 0.0
            if abs(hazard_local_x) < target_local:
                sign_x = 1.0 if hazard_local_x >= 0 else -1.0
                desired_local_shift_x = hazard_local_x - sign_x * target_local
            if abs(hazard_local_y) < target_local:
                sign_y = 1.0 if hazard_local_y >= 0 else -1.0
                desired_local_shift_y = hazard_local_y - sign_y * target_local
            if abs(desired_local_shift_x) < 1e-9 and abs(desired_local_shift_y) < 1e-9:
                # Hazards are already outside the requested frame; use a
                # smaller overlapping step in the operator-selected direction.
                step_x = max(0.0, (old_range_x + new_range) / 2.0 - overlap)
                step_y = max(0.0, (old_range_y + new_range) / 2.0 - overlap)
                desired_local_shift_x, desired_local_shift_y = self.nav._direction_to_local_shift(
                    symbolic_direction,
                    step_x,
                    step_y,
                )
            shift_geometry = ScanGeometry(
                range_x_A=old_range_x,
                range_y_A=old_range_y,
                points_x=2,
                points_y=2,
                offset_x_A=0.0,
                offset_y_A=0.0,
                rotation_deg=rotation_deg,
            )
            world_shift = shift_geometry.local_vector_to_world(
                desired_local_shift_x,
                desired_local_shift_y,
            )
            world_shift_x = world_shift.x_A
            world_shift_y = world_shift.y_A
            make_target(
                old_offset_x + world_shift_x,
                old_offset_y + world_shift_y,
                "computed_from_weighted_current_hazard_center",
                {
                    "weighted_current_hazard_center_world_A": {"x": hx, "y": hy},
                    "weighted_current_hazard_center_local_A": {
                        "x": hazard_local_x,
                        "y": hazard_local_y,
                    },
                    "desired_local_shift_A": {
                        "x": desired_local_shift_x,
                        "y": desired_local_shift_y,
                    },
                    "safety_margin_A": margin,
                },
            )

        for direction in [
            symbolic_direction,
            "image_left",
            "image_right",
            "image_up",
            "image_down",
            "image_left_above",
            "image_left_below",
            "image_right_above",
            "image_right_below",
        ]:
            try:
                plan = self.nav.propose_overlapping_exploration_frame(
                    new_range_A=new_range,
                    overlap_A=overlap,
                    direction=direction,
                    memory_file="landscape_memory.json",
                )
                plan["method"] = "symbolic_direction"
                plan["direction"] = direction
                plan["score_tuple"] = [
                    0 if plan.get("reachable") else 1,
                    plan.get("avoidance_summary", {}).get("inside_count", 999),
                    plan.get("avoidance_summary", {}).get("near_count", 999),
                    float(np.hypot(plan["OffsetX"] - old_offset_x, plan["OffsetY"] - old_offset_y)),
                ]
                candidates.append(plan)
            except Exception:
                pass

        if not candidates:
            return {
                "reachable": False,
                "reason": "No hazard-avoiding offset candidates could be generated.",
                "escape_direction_recommendation": escape,
            }
        candidates.sort(key=lambda item: item.get("score_tuple", [999, 999, 999, 999]))
        best = candidates[0]
        best["candidate_rank"] = 1
        return {
            "recommended_plan": best,
            "candidate_plans": candidates[:8],
            "escape_direction_recommendation": escape,
            "reason": (
                "Best target chosen by footprint reachability, known large "
                "hazards inside frame, known hazards near frame, then shortest shift."
            ),
            "known_hazard_count": len(hazards),
            "current_large_hazard_count": len(weighted),
        }

    def plot_tip_planner_analysis(self, image, meta, channel, analysis, title=None):
        """Plot a scan image with planner overlays (candidates, hazards, tip position).

        Args:
            image (np.ndarray, shape (ny, nx), float): Scan image.
            meta (dict): Fetch metadata / scan settings.
            channel (int): Scan channel index.
            analysis (dict): Planner analysis (tip_quality, flat_candidates, hazards, ...).
            title (str | None, optional): Plot title. Defaults to None ("Tip planner analysis").

        Returns:
            matplotlib.figure.Figure: Annotated scan figure in A coordinates.
        """
        landscape = self.normalize_planner_landscape(analysis)
        landscape["current_tip_position"] = self.tip_planner_state.get("current_tip_position")
        landscape["selected_candidate_index"] = self.tip_planner_state.get("selected_candidate_index")
        quality = dict(analysis.get("tip_quality") or {})
        fig, _extent = self.plot_scan_image_A(
            image,
            meta,
            int(channel),
            title or "Tip planner analysis",
            "topography / signal",
            quality=quality,
            landscape=landscape,
        )
        return fig

    def _tip_planner_last_plot(self, title="Tip planner analysis, line 0 at top"):
        """Re-plot the last stored planner analysis.

        Args:
            title (str, optional): Plot title. Defaults to "Tip planner analysis, line 0 at top".

        Returns:
            matplotlib.figure.Figure: Analysis plot, or a placeholder if no analysis exists yet.
        """
        image = self.tip_planner_state.get("last_image")
        meta = self.tip_planner_state.get("last_meta") or {}
        analysis = self.tip_planner_state.get("last_analysis") or {}
        channel = self.tip_planner_state.get("last_channel", 0)
        if image is None or not analysis:
            return self.blank_tip_planner_figure("Run a planner analysis first.")
        return self.plot_tip_planner_analysis(image, meta, channel, analysis, title=title)

    def _read_tip_planner_tip_position(self):
        """Read the live GVP tip position monitors and store them as current tip position.

        Reads dsp-GVP-XS/YS/ZS/U-MONITOR through the runner (PySHM gets).

        Returns:
            dict: Keys scan_x_A, scan_y_A, z_offset_A (float | None, A), gvp_u_V (float | None, V),
            raw_monitor (dict), record (dict, ActionRecord fields), note (str).
        """
        record = self.runner.get_live_tip_position_monitor()
        monitor = (record.result_summary or {}).get("monitor") or self.runner.data.get("live_tip_position", {})
        if not monitor and isinstance(record.result_summary, dict):
            monitor = record.result_summary.get("result") or {}
        try:
            scan_x = float(monitor.get("dsp-GVP-XS-MONITOR"))
        except Exception:
            scan_x = None
        try:
            scan_y = float(monitor.get("dsp-GVP-YS-MONITOR"))
        except Exception:
            scan_y = None
        try:
            z_offset = float(monitor.get("dsp-GVP-ZS-MONITOR"))
        except Exception:
            z_offset = None
        try:
            bias = float(monitor.get("dsp-GVP-U-MONITOR"))
        except Exception:
            bias = None
        tip = {
            "scan_x_A": scan_x,
            "scan_y_A": scan_y,
            "z_offset_A": z_offset,
            "gvp_u_V": bias,
            "raw_monitor": monitor,
            "record": record.__dict__,
            "note": (
                "X/Y are live local ScanX/ScanY tip coordinates in Angstrom. "
                "They can change during raster scanning."
            ),
        }
        self.tip_planner_state["current_tip_position"] = tip
        return tip

    def tip_planner_read_tip_position(self):
        """Read and mark the current tip position on the planner plot.

        Gradio handler (Read / Mark Current Tip). Takes the microscope operation
        lock non-blocking; reads monitors only.

        Returns:
            tuple: (figure, report)
                - figure (matplotlib.figure.Figure): Last analysis plot with tip marker, or error placeholder.
                - report (dict): event, current_tip_position, selected_candidate_index; or a
                  blocked/error dict.
        """
        operation_blocked = self.acquire_microscope_operation(
            "tip planner read current tip position",
            blocking=False,
        )
        if operation_blocked:
            return self._tip_planner_last_plot(), self.jsonable(operation_blocked)
        try:
            tip = self._read_tip_planner_tip_position()
            report = {
                "event": "read_current_tip_position",
                "current_tip_position": tip,
                "selected_candidate_index": self.tip_planner_state.get("selected_candidate_index"),
            }
            self.release_microscope_operation()
            return self._tip_planner_last_plot(), self.jsonable(report)
        except Exception as exc:
            self.release_microscope_operation()
            return (
                self.blank_tip_planner_figure(exc),
                {"error": str(exc), "traceback": traceback.format_exc()},
            )

    def tip_planner_auto_read_tip_position(self, enabled):
        """Disabled timer hook for automatic tip-position refresh.

        Kept so timer wiring stays valid; never calls GXSM/SHM.

        Args:
            enabled (bool): Checkbox state (ignored).

        Returns:
            tuple: (update, report)
                - update (gradio update | None): No-op ``gr.update()`` (None if gradio is unavailable).
                - report (dict): status "disabled" and reason.
        """
        try:
            import gradio as gr
        except Exception:
            gr = None
        update = gr.update() if gr else None
        report = {
            "status": "disabled",
            "reason": (
                "Automatic tip-position refresh is disabled so timer callbacks "
                "do not call GXSM/SHM. Use Read / Mark Current Tip."
            ),
        }
        return update, report

    def _candidate_local_xy(self, candidate):
        """Return the local scan coordinates of a flat candidate.

        Args:
            candidate (dict): Candidate with scan_x_A/scan_y_A or local_scan_x_A/local_scan_y_A.

        Returns:
            tuple[float, float]: (scan_x_A, scan_y_A) in A; a missing coordinate raises TypeError.
        """
        scan_x = candidate.get("scan_x_A")
        scan_y = candidate.get("scan_y_A")
        if scan_x is None:
            scan_x = candidate.get("local_scan_x_A")
        if scan_y is None:
            scan_y = candidate.get("local_scan_y_A")
        return float(scan_x), float(scan_y)

    def _extract_plot_click_xy_A(self, evt):
        """Extract click data coordinates from a Gradio plot select event.

        Tries the event attributes/keys index, value and selected, accepting
        {x, y}, {xdata, ydata}, {"points": [{x, y}]} or a 2-sequence.

        Args:
            evt (gradio.SelectData | dict | object): Plot select event.

        Returns:
            tuple[float | None, float | None]: (x_A, y_A) in plot (local scan) coordinates, or (None, None).
        """
        values = []
        for name in ("index", "value", "selected"):
            if hasattr(evt, name):
                values.append(getattr(evt, name))
        if isinstance(evt, dict):
            values.extend([evt.get("index"), evt.get("value"), evt.get("selected")])
        for value in values:
            if value is None:
                continue
            if isinstance(value, dict):
                for x_key, y_key in (("x", "y"), ("xdata", "ydata")):
                    if x_key in value and y_key in value:
                        x_val = value[x_key]
                        y_val = value[y_key]
                        if isinstance(x_val, (list, tuple, np.ndarray)):
                            x_val = x_val[0]
                        if isinstance(y_val, (list, tuple, np.ndarray)):
                            y_val = y_val[0]
                        return float(x_val), float(y_val)
                points = value.get("points")
                if points:
                    point = points[0]
                    if isinstance(point, dict) and "x" in point and "y" in point:
                        return float(point["x"]), float(point["y"])
            if isinstance(value, (list, tuple, np.ndarray)) and len(value) >= 2:
                return float(value[0]), float(value[1])
        return None, None

    def tip_planner_select_candidate_from_plot(self, evt):
        """Select the flat candidate nearest to a plot click.

        Gradio select handler for the planner/analysis plot. No microscope I/O.

        Args:
            evt (gradio.SelectData | dict): Plot click event.

        Returns:
            tuple: (candidate_index, figure, report)
                - candidate_index (int): Selected 1-based candidate index (unchanged on error).
                - figure (matplotlib.figure.Figure): Re-plotted last analysis.
                - report (dict): Click coordinates (A), selected index, distance_to_click_A,
                  candidate and instruction; or {"error", "traceback"}.
        """
        try:
            analysis = self.tip_planner_state.get("last_analysis")
            if not analysis:
                raise ValueError("Run a planner analysis first.")
            candidates = analysis.get("flat_candidates", [])
            if not candidates:
                raise ValueError("No flat candidates are available in the last analysis.")
            click_x, click_y = self._extract_plot_click_xy_A(evt)
            if click_x is None or click_y is None:
                raise ValueError(
                    "Could not read plot click coordinates from this Gradio event."
                )
            distances = []
            for idx, candidate in enumerate(candidates, start=1):
                cand_x, cand_y = self._candidate_local_xy(candidate)
                distances.append((float(np.hypot(cand_x - click_x, cand_y - click_y)), idx, candidate))
            distance_A, idx, candidate = min(distances, key=lambda item: item[0])
            self.tip_planner_state["selected_candidate_index"] = idx
            report = {
                "event": "selected_candidate_from_plot_click",
                "clicked_scan_x_A": click_x,
                "clicked_scan_y_A": click_y,
                "selected_candidate_index": idx,
                "distance_to_click_A": distance_A,
                "candidate": candidate,
                "instruction": "Press Move Tip To Selected Candidate to move after arming Level 1.",
            }
            return idx, self._tip_planner_last_plot(), self.jsonable(report)
        except Exception as exc:
            return (
                self.tip_planner_state.get("selected_candidate_index", 1),
                self._tip_planner_last_plot(),
                {"error": str(exc), "traceback": traceback.format_exc()},
            )

    def tip_planner_move_to_candidate_update_plot(self, candidate_index, arm):
        """Move the tip to a candidate and return the refreshed plot.

        Gradio handler wrapping ``tip_planner_move_to_candidate()``.

        Args:
            candidate_index (int | float): 1-based candidate index.
            arm (bool): Arm checkbox; the move is refused when False.

        Returns:
            tuple: (figure, report)
                - figure (matplotlib.figure.Figure): Last analysis plot.
                - report (dict): Result of ``tip_planner_move_to_candidate()``.
        """
        result = self.tip_planner_move_to_candidate(candidate_index, arm)
        return self._tip_planner_last_plot(), result

    def tip_planner_analyze_current_scan(
        self,
        channel,
        lines_to_fetch,
        patch_A,
        max_candidates,
        max_blobs,
        output_prefix,
    ):
        """Fetch the current scan image and run the fast planner analysis.

        Gradio handler (Analyze Current Scan). Fetches scan lines via PySHM
        get_slice (read-only), stores image/analysis in the planner state and resets
        the selected candidate to 1. No dFreq rtquery and no tip-position reads.

        Args:
            channel (int | float): Scan channel index.
            lines_to_fetch (int | float): Max get_slice chunk lines.
            patch_A (float): Flat patch size in A.
            max_candidates (int | float): Maximum flat candidates.
            max_blobs (int | float): Large-hazard count that flags "too many blobs".
            output_prefix (str): Report file prefix below output_dir.

        Returns:
            tuple: (analysis_figure, progress_figure, report)
                - analysis_figure (matplotlib.figure.Figure): Annotated scan, or error placeholder.
                - progress_figure (matplotlib.figure.Figure): Planner progress bar chart.
                - report (dict): {"analysis": dict, "event": dict, "log_path": str} or
                  {"error", "traceback"}.
        """
        activity = self.start_tip_planner_activity(
            "analyze tip and flat candidates",
            details={
                "channel": int(channel),
                "lines_to_fetch": int(lines_to_fetch),
                "patch_A": float(patch_A),
                "max_candidates": int(max_candidates),
            },
            pending_next="select or move to a flat candidate",
        )
        try:
            prefix = str(self.output_dir / str(output_prefix))
            image, meta = self.runner.fetch_scan_image_to_line(
                channel=int(channel),
                chunk_lines=int(lines_to_fetch),
            )
            analysis = self.fast_tip_planner_analysis(
                image=image,
                meta=meta,
                channel=int(channel),
                patch_A=float(patch_A),
                max_candidates=int(max_candidates),
                max_blobs=int(max_blobs),
                output_prefix=prefix,
            )
            dfreq_report = {
                "available": False,
                "status": "skipped_fast_planner_analysis",
                "reason": (
                    "Planner Analyze avoids extra rtquery samples. Use the "
                    "Live Microscope Monitor for dFreq."
                ),
            }
            analysis["dFrequency"] = dfreq_report
            analysis["satisfaction"] = self.tip_quality_satisfied(
                analysis.get("tip_quality", {}),
                dfreq_report,
            )
            blob_summary = self.blob_feature_summary(
                analysis,
                candidate=analysis.get("best_flat_candidate"),
            )
            analysis["blob_feature_summary"] = blob_summary
            analysis["blob_stop"] = {
                "max_blobs": int(max_blobs),
                "feature_count": blob_summary["feature_count"],
                "molecule_candidate_count": blob_summary["molecule_candidate_count"],
                "large_hazard_count": blob_summary["large_hazard_count"],
                "too_close_to_clear_area": blob_summary["too_close_to_clear_area"],
                "too_many_blobs": blob_summary["large_hazard_count"] >= int(max_blobs),
            }
            self.tip_planner_state["last_image"] = image
            self.tip_planner_state["last_meta"] = meta
            self.tip_planner_state["last_channel"] = int(channel)
            self.tip_planner_state["last_analysis"] = analysis
            self.tip_planner_state["selected_candidate_index"] = 1
            analysis["current_tip_position"] = {
                "available": False,
                "status": "not_refreshed",
                "reason": (
                    "Use Read / Mark Current Tip to refresh position; fast "
                    "planner analysis avoids extra gxsm.get calls."
                ),
            }
            event = self.append_tip_planner_log(
                {
                    "event": "analysis",
                    "status": "ok",
                    "verdict": analysis.get("tip_quality", {}).get("verdict"),
                    "dFrequency": dfreq_report,
                    "hazard_count": blob_summary["large_hazard_count"],
                    "molecule_candidate_count": blob_summary["molecule_candidate_count"],
                    "candidate_count": len(analysis.get("flat_candidates", [])),
                    "best_candidate": analysis.get("best_flat_candidate"),
                    "report_plot": analysis.get("plot"),
                }
            )
            fig = self.plot_tip_planner_analysis(
                image,
                meta,
                channel,
                analysis,
                title="Tip planner analysis, line 0 at top",
            )
            report = {
                "analysis": analysis,
                "event": event,
                "log_path": str(self.tip_planner_log_path()),
            }
            self.finish_tip_planner_activity(
                activity,
                status="completed",
                result={
                    "candidate_count": len(analysis.get("flat_candidates", [])),
                    "verdict": analysis.get("tip_quality", {}).get("verdict"),
                    "large_hazard_count": blob_summary["large_hazard_count"],
                },
                pending_next="select candidate or run planner loop",
            )
            return fig, self.tip_planner_progress_figure(), self.jsonable(report)
        except Exception as exc:
            self.fail_tip_planner_activity(activity, exc, pending_next="inspect error and retry analysis")
            report = {"error": str(exc), "traceback": traceback.format_exc()}
            return (
                self.blank_tip_planner_figure(exc),
                self.tip_planner_progress_figure(),
                report,
            )

    def tip_planner_move_to_candidate(self, candidate_index, arm):
        """Move the tip (local ScanX/ScanY) to a selected flat candidate.

        Requires control level 1, the arm checkbox and a free operation lock. Refuses
        when ``scan_is_busy_report()`` reports scan/GVP busy. Writes the scan XY
        position via ``runner.move_to_scan_xy_fields_verified()`` and re-reads the
        tip position.

        Args:
            candidate_index (int | float): 1-based candidate index (clamped to the valid range).
            arm (bool): Arm checkbox.

        Returns:
            dict: On success candidate_index (int), candidate (dict), move_record (dict),
            scan_status_before_move (dict); otherwise a blocked/cancelled/error dict.
        """
        blocked = self.require_control_level(1, "move tip to flat candidate")
        if blocked:
            return blocked
        cancelled = self.require_arm(arm, "move the tip to a flat candidate")
        if cancelled:
            return cancelled
        operation_blocked = self.acquire_microscope_operation(
            "tip planner move to selected candidate",
            blocking=False,
        )
        if operation_blocked:
            return self.jsonable(operation_blocked)
        activity = self.start_tip_planner_activity(
            "move tip to selected flat candidate",
            details={"candidate_index": int(candidate_index)},
            pending_next="verify tip marker, then decide scan or GVP",
        )
        try:
            busy = self.scan_is_busy_report()
            if busy.get("busy"):
                self.finish_tip_planner_activity(
                    activity,
                    status="blocked",
                    result={"reason": "scan or GVP busy", "scan_status": busy},
                    pending_next="stop scan/GVP or wait until ready",
                )
                self.release_microscope_operation()
                return {
                    "blocked": "move tip to flat candidate",
                    "reason": (
                        "Scan appears busy. GXSM prohibits ScanX/ScanY local "
                        "tip moves while scanning; stop the scan first."
                    ),
                    "scan_status": busy,
                }
            analysis = self.tip_planner_state.get("last_analysis")
            if not analysis:
                raise ValueError("Run a tip-tune-planner analysis first.")
            candidates = analysis.get("flat_candidates", [])
            if not candidates:
                raise ValueError("No flat candidates are available in the last analysis.")
            idx = max(0, min(int(candidate_index) - 1, len(candidates) - 1))
            candidate = candidates[idx]
            rec = self.runner.move_to_scan_xy_fields_verified(
                candidate["scan_x_A"],
                candidate["scan_y_A"],
            )
            try:
                self._read_tip_planner_tip_position()
            except Exception:
                pass
            if rec.status not in ("ok", "dry-run"):
                raise RuntimeError("tip did not arrive at the candidate ({}); no dip here".format(rec.status))
            result = {
                "candidate_index": idx + 1,
                "candidate": candidate,
                "move_record": rec.__dict__,
                "scan_status_before_move": busy,
            }
            self.tip_planner_state["last_move"] = result
            self.append_tip_planner_log(
                {
                    "event": "move_tip_to_candidate",
                    "status": "ok",
                    "candidate_index": idx + 1,
                    "candidate": candidate,
                    "verified": rec.result_summary.get("verified")
                    if isinstance(rec.result_summary, dict) else None,
                }
            )
            self.finish_tip_planner_activity(
                activity,
                status="completed",
                result={
                    "candidate_index": idx + 1,
                    "verified": rec.result_summary.get("verified")
                    if isinstance(rec.result_summary, dict) else None,
                },
                pending_next="start scan, execute GVP, or rerun analysis",
            )
            self.release_microscope_operation()
            return self.jsonable(result)
        except Exception as exc:
            self.fail_tip_planner_activity(activity, exc, pending_next="inspect move error")
            self.release_microscope_operation()
            return {"error": str(exc), "traceback": traceback.format_exc()}

    def tip_planner_plan_offset_shift(self, direction, new_range_A, overlap_A):
        """Plan (without applying) an overlapping exploration frame in a direction.

        Gradio handler (Plan Offset Shift). Uses
        ``nav.propose_overlapping_exploration_frame()``; no microscope writes.

        Args:
            direction (str): Image direction, e.g. "image_left_below".
            new_range_A (float): New scan range in A.
            overlap_A (float): Overlap with the current frame in A.

        Returns:
            dict: Plan with OffsetX, OffsetY (A), Rotation, reachable (bool),
            footprint_reachable (dict), avoidance_summary, ...; or {"error", "traceback"}.
        """
        activity = self.start_tip_planner_activity(
            "plan offset shift",
            details={
                "direction": str(direction),
                "new_range_A": float(new_range_A),
                "overlap_A": float(overlap_A),
            },
            pending_next="apply offset shift if plan is acceptable",
        )
        try:
            plan = self.nav.propose_overlapping_exploration_frame(
                new_range_A=float(new_range_A),
                overlap_A=float(overlap_A),
                direction=str(direction),
            )
            reach_reason = plan.get("footprint_reachable", {}).get("reason")
            self.append_tip_planner_log(
                {
                    "event": "plan_offset_shift",
                    "status": "ok",
                    "plan": plan,
                }
            )
            self.finish_tip_planner_activity(
                activity,
                status="completed",
                result={
                    "reachable": plan.get("reachable"),
                    "reason": reach_reason,
                    "target": plan,
                },
                pending_next=(
                    "apply planned offset shift"
                    if plan.get("reachable") else
                    "choose a smaller/safer offset shift that fits XY limits"
                ),
            )
            return self.jsonable(plan)
        except Exception as exc:
            self.fail_tip_planner_activity(activity, exc, pending_next="inspect shift plan error")
            return {"error": str(exc), "traceback": traceback.format_exc()}

    def tip_planner_apply_offset_shift(
        self,
        direction,
        new_range_A,
        overlap_A,
        points,
        start_after_shift,
        arm,
    ):
        """Plan and apply an overlapping scan-offset shift in a direction.

        Gradio handler (Apply Offset Shift), also used by the loop. Requires control
        level 1, arm and the operation lock. Stops a running scan first (3 s wait),
        then sets OffsetX/Y, range and points via ``nav.setup_exploration_scan_frame()``
        and optionally starts a scan.

        Args:
            direction (str): Image direction, e.g. "image_left_below".
            new_range_A (float): New scan range in A.
            overlap_A (float): Overlap with the current frame in A.
            points (int | float): Scan points per line/lines.
            start_after_shift (bool): Start a scan after the shift.
            arm (bool): Arm checkbox.

        Returns:
            dict: plan (dict), setup_record (dict), stopped_scan_before_shift (bool) and optional
            startscan_return; or a blocked/cancelled/error dict.
        """
        blocked = self.require_control_level(1, "shift scan offset for clean-area search")
        if blocked:
            return blocked
        cancelled = self.require_arm(arm, "shift scan offset")
        if cancelled:
            return cancelled
        operation_blocked = self.acquire_microscope_operation(
            "tip planner apply offset shift",
            blocking=False,
        )
        if operation_blocked:
            return self.jsonable(operation_blocked)
        activity = self.start_tip_planner_activity(
            "apply offset shift",
            details={
                "direction": str(direction),
                "new_range_A": float(new_range_A),
                "overlap_A": float(overlap_A),
                "points": int(points),
                "start_after_shift": bool(start_after_shift),
            },
            pending_next="collect new scan and analyze landscape",
        )
        try:
            busy = self.scan_is_busy_report()
            if busy.get("busy"):
                self.runner.connect().stopscan()
                time.sleep(3.0)
            plan = self.nav.propose_overlapping_exploration_frame(
                new_range_A=float(new_range_A),
                overlap_A=float(overlap_A),
                direction=str(direction),
            )
            if not plan.get("reachable"):
                result = {
                    "blocked": "offset shift",
                    "reason": (
                        plan.get("footprint_reachable", {}).get("reason")
                        or "Target is outside reachable range."
                    ),
                    "plan": plan,
                }
                self.finish_tip_planner_activity(
                    activity,
                    status="blocked",
                    result=result,
                    pending_next="choose a smaller/safer offset shift that fits XY limits",
                )
                self.release_microscope_operation()
                return result
            rec = self.nav.setup_exploration_scan_frame(
                plan["OffsetX"],
                plan["OffsetY"],
                range_A=float(new_range_A),
                points=int(points),
                rotation_deg=plan.get("Rotation"),
            )
            result = {
                "plan": plan,
                "setup_record": rec.__dict__,
                "stopped_scan_before_shift": bool(busy.get("busy")),
            }
            if start_after_shift:
                result["startscan_return"] = self.runner.connect().startscan() if not self.runner.dry_run else "dry-run"
            self.append_tip_planner_log(
                {
                    "event": "apply_offset_shift",
                    "status": "ok",
                    "result": result,
                }
            )
            self.finish_tip_planner_activity(
                activity,
                status="completed",
                result={
                    "stopped_scan_before_shift": bool(busy.get("busy")),
                    "started_scan": bool(start_after_shift),
                    "OffsetX": plan.get("OffsetX"),
                    "OffsetY": plan.get("OffsetY"),
                },
                pending_next="wait for enough scan lines, then analyze",
            )
            self.release_microscope_operation()
            return self.jsonable(result)
        except Exception as exc:
            self.fail_tip_planner_activity(activity, exc, pending_next="inspect offset shift error")
            self.release_microscope_operation()
            return {"error": str(exc), "traceback": traceback.format_exc()}

    def tip_planner_compute_apply_hazard_avoiding_offset(
        self,
        new_range_A,
        overlap_A,
        points,
        start_after_shift,
        arm,
    ):
        """Compute a hazard-avoiding scan offset from the last analysis and apply it.

        Gradio handler. Requires control level 1, arm and the operation lock, and a
        prior planner analysis. Refuses unreachable plans or plans that still contain
        known large hazards. Stops a busy scan, sets the new frame and optionally
        starts scanning.

        Args:
            new_range_A (float): New scan range in A.
            overlap_A (float): Requested overlap in A.
            points (int | float): Scan points.
            start_after_shift (bool): Start a scan after setting the offset.
            arm (bool): Arm checkbox.

        Returns:
            tuple: (analysis_figure, progress_figure, report)
                - analysis_figure (matplotlib.figure.Figure): Last analysis plot.
                - progress_figure (matplotlib.figure.Figure): Planner progress chart.
                - report (dict): event, hazard_avoiding_offset_plan, applied_plan, setup_record,
                  scan_status_before_offset, stopped_scan_before_shift, optional startscan_return;
                  or a blocked/cancelled/error dict.
        """
        blocked = self.require_control_level(1, "compute and set blob-avoiding scan offset")
        if blocked:
            return self._tip_planner_last_plot(), self.tip_planner_progress_figure(), blocked
        cancelled = self.require_arm(arm, "compute and set blob-avoiding scan offset")
        if cancelled:
            return self._tip_planner_last_plot(), self.tip_planner_progress_figure(), cancelled
        operation_blocked = self.acquire_microscope_operation(
            "tip planner compute and set blob-avoiding offset",
            blocking=False,
        )
        if operation_blocked:
            return (
                self._tip_planner_last_plot(),
                self.tip_planner_progress_figure(),
                self.jsonable(operation_blocked),
            )
        activity = self.start_tip_planner_activity(
            "compute and set blob-avoiding scan offset",
            details={
                "new_range_A": float(new_range_A),
                "overlap_A": float(overlap_A),
                "points": int(points),
                "start_after_shift": bool(start_after_shift),
            },
            pending_next="collect new scan and analyze landscape",
        )
        try:
            analysis = self.tip_planner_state.get("last_analysis")
            if not analysis:
                raise ValueError("Run Tip Tune Planner analysis first so large blobs are known.")
            hazard_plan = self.propose_hazard_avoiding_offset_shift(
                analysis,
                new_range_A=float(new_range_A),
                overlap_A=float(overlap_A),
            )
            plan = hazard_plan.get("recommended_plan") or {}
            if not plan:
                result = {
                    "blocked": "blob_avoiding_offset",
                    "reason": "No recommended hazard-avoiding offset plan was generated.",
                    "hazard_avoiding_offset_plan": hazard_plan,
                }
                self.finish_tip_planner_activity(
                    activity,
                    status="blocked",
                    result=result,
                    pending_next="rerun analysis or clear history after hyper jump",
                )
                self.release_microscope_operation()
                return self._tip_planner_last_plot(), self.tip_planner_progress_figure(), self.jsonable(result)
            if not plan.get("reachable"):
                result = {
                    "blocked": "blob_avoiding_offset",
                    "reason": (
                        plan.get("footprint_reachable", {}).get("reason")
                        or "Computed scan frame is outside reachable OffsetX/Y limits."
                    ),
                    "hazard_avoiding_offset_plan": hazard_plan,
                }
                self.finish_tip_planner_activity(
                    activity,
                    status="blocked",
                    result=result,
                    pending_next="reduce scan range/overlap or clear history after hyper jump",
                )
                self.release_microscope_operation()
                return self._tip_planner_last_plot(), self.tip_planner_progress_figure(), self.jsonable(result)
            avoidance = plan.get("hazard_avoidance") or plan.get("avoidance_summary") or {}
            if int(avoidance.get("inside_count", 0) or 0) > 0:
                result = {
                    "blocked": "blob_avoiding_offset",
                    "reason": "Computed plan still contains known large hazards inside the new frame.",
                    "hazard_avoiding_offset_plan": hazard_plan,
                }
                self.finish_tip_planner_activity(
                    activity,
                    status="blocked",
                    result=result,
                    pending_next="try smaller range or clear landscape history after hyper jump",
                )
                self.release_microscope_operation()
                return self._tip_planner_last_plot(), self.tip_planner_progress_figure(), self.jsonable(result)
            busy = self.scan_is_busy_report()
            if busy.get("busy"):
                self.runner.connect().stopscan()
                time.sleep(3.0)
            rec = self.nav.setup_exploration_scan_frame(
                plan["OffsetX"],
                plan["OffsetY"],
                range_A=float(plan.get("RangeX", new_range_A)),
                points=int(points),
                rotation_deg=plan.get("Rotation"),
            )
            result = {
                "event": "compute_and_set_blob_avoiding_scan_offset",
                "hazard_avoiding_offset_plan": hazard_plan,
                "applied_plan": plan,
                "setup_record": rec.__dict__,
                "scan_status_before_offset": busy,
                "stopped_scan_before_shift": bool(busy.get("busy")),
            }
            if start_after_shift:
                result["startscan_return"] = (
                    self.runner.connect().startscan()
                    if not self.runner.dry_run else "dry-run"
                )
            self.append_tip_planner_log(
                {
                    "event": "compute_apply_blob_avoiding_offset",
                    "status": "ok",
                    "OffsetX": plan.get("OffsetX"),
                    "OffsetY": plan.get("OffsetY"),
                    "hazard_inside_count": avoidance.get("inside_count"),
                    "hazard_near_count": avoidance.get("near_count"),
                    "started_scan": bool(start_after_shift),
                }
            )
            self.finish_tip_planner_activity(
                activity,
                status="completed",
                result={
                    "OffsetX": plan.get("OffsetX"),
                    "OffsetY": plan.get("OffsetY"),
                    "method": plan.get("method"),
                    "started_scan": bool(start_after_shift),
                },
                pending_next="wait for enough scan lines, then analyze",
            )
            self.release_microscope_operation()
            return self._tip_planner_last_plot(), self.tip_planner_progress_figure(), self.jsonable(result)
        except Exception as exc:
            self.fail_tip_planner_activity(activity, exc, pending_next="inspect blob-avoiding offset error")
            self.release_microscope_operation()
            return (
                self._tip_planner_last_plot(),
                self.tip_planner_progress_figure(),
                {"error": str(exc), "traceback": traceback.format_exc()},
            )

    def choose_tip_action_plan(self, cycle_index, quality):
        """Choose the tip-conditioning action for a loop cycle.

        Cycle 1: bias pulse of 2 V (3 V if the strongest verdict-relevant
        autocorrelation peak corr >= 0.22); cycle 2: 3 V pulse; later cycles: a
        gentle tip dip of 5 A + 2 A per cycle after 3, capped at 9 A, at 0 V contact bias.

        Args:
            cycle_index (int): 1-based cycle number.
            quality (dict): Tip quality report with "autocorrelation_secondary_peaks"
                (items with corr, used_for_tip_verdict).

        Returns:
            dict: {"kind": "bias_pulse", "pulse_du_V": float, "reason": str} or
            {"kind": "tip_dip", "dip_depth_A": float, "contact_bias_V": float, "reason": str}.
        """
        peaks = [
            p for p in quality.get("autocorrelation_secondary_peaks", [])
            if p.get("used_for_tip_verdict")
        ]
        strongest = max([float(p.get("corr", 0.0)) for p in peaks], default=0.0)
        if cycle_index <= 1:
            pulse = 2.0 if strongest < 0.22 else 3.0
            return {"kind": "bias_pulse", "pulse_du_V": pulse, "reason": "gentle first pulse"}
        if cycle_index == 2:
            return {"kind": "bias_pulse", "pulse_du_V": 3.0, "reason": "second pulse escalation"}
        return {
            "kind": "tip_dip",
            "dip_depth_A": min(5.0 + 2.0 * max(0, cycle_index - 3), 9.0),
            "contact_bias_V": 0.0,
            "reason": "very gentle touch after pulse attempts",
        }

    def execute_tip_action_plan(self, plan, output_prefix):
        """Load and execute a tip action GVP (bias pulse or tip dip) on the instrument.

        Live action: loads the GVP program, executes DSP_VP_VP_EXECUTE, collects the
        vector probe data and reads dFreq before and after.

        Args:
            plan (dict): Plan from ``choose_tip_action_plan()``; for tip_dip
                scan_bias_V_used_for_du (V) is added in place.
            output_prefix (str): Path prefix for saved GVP program files.

        Returns:
            dict: Keys plan (dict), load_record (dict), execute_record (dict), gvp_analysis
            (dict incl. rt_dFreq_before_Hz, rt_dFreq_after_Hz, rt_dFreq_delta_Hz in Hz).

        Raises:
            ValueError: If plan["kind"] is unknown.
        """
        if plan["kind"] == "bias_pulse":
            load = self.runner.load_gvp_bias_pulse(
                float(plan["pulse_du_V"]),
                save_prefix=output_prefix,
            )
        elif plan["kind"] == "tip_dip":
            scan_bias = self.read_float_parameter("dsp-fbs-bias", fallback=0.1)
            load = self.runner.load_gvp_tip_dip(
                dip_depth_A=float(plan["dip_depth_A"]),
                contact_bias_V=float(plan.get("contact_bias_V", 0.0)),
                scan_bias_V=scan_bias,
                save_prefix=output_prefix,
            )
            plan["scan_bias_V_used_for_du"] = scan_bias
        else:
            raise ValueError("Unknown tip action kind: {}".format(plan["kind"]))
        before_df = self.runner.dFreq()
        rec = self.runner.execute_vp_probe(
            action_name="DSP_VP_VP_EXECUTE",
            wait_after_execute_s=8.0,
            ready_timeout_s=120.0,
            precheck=True,
            start_idx=0,
            end_idx=200000,
            collect_as="last_tip_planner_gvp_vpdata",
        )
        after_df = self.runner.dFreq()
        data = self.runner.data.get("last_tip_planner_gvp_vpdata")
        analysis = self.analyze_gvp_vpdata(data)
        analysis["rt_dFreq_before_Hz"] = before_df
        analysis["rt_dFreq_after_Hz"] = after_df
        analysis["rt_dFreq_delta_Hz"] = (
            None if before_df is None or after_df is None else float(after_df) - float(before_df)
        )
        return {
            "plan": plan,
            "load_record": load.__dict__,
            "execute_record": rec.__dict__,
            "gvp_analysis": analysis,
        }

    def run_tip_planner_loop(
        self,
        max_cycles,
        channel,
        min_lines,
        range_A,
        points,
        max_blobs,
        max_abs_dfreq_Hz,
        auto_shift_on_blobs,
        shift_direction,
        evidence_source,
        confirm_text,
        arm,
    ):
        """Run the automated tip-improvement loop.

        Gradio handler (Run Tip Tune Planner Loop). Each cycle collects evidence
        (new scan, running scan, or the stored planner image for cycle 1), analyzes
        tip quality, dFreq and blobs, then either stops (satisfied), handles too many
        or too-close large hazards (optional automatic offset shift), or stops the
        scan, moves to the best flat candidate and executes a pulse/dip GVP. Stop
        requests are honored between steps. Requires control level 1, arm and the
        exact confirmation text. Writes ``tip_planner_loop_report.json``.

        Args:
            max_cycles (int | float): Maximum cycles.
            channel (int | float): Scan channel index.
            min_lines (int | float): Minimum scan lines of evidence.
            range_A (float): Diagnostic scan range in A.
            points (int | float): Scan points.
            max_blobs (int | float): Large-hazard count that stops/searches elsewhere.
            max_abs_dfreq_Hz (float): Maximum acceptable abs(dFreq) in Hz.
            auto_shift_on_blobs (bool): Automatically shift the scan offset on hazards.
            shift_direction (str): Fallback image direction for shifts.
            evidence_source (str): First-cycle evidence: "start_new_scan",
                "take_over_running_scan" or "existing_image".
            confirm_text (str): Must equal ``TIP_LOOP_CONFIRMATION`` ("EXECUTE TIP LOOP").
            arm (bool): Arm checkbox.

        Returns:
            tuple: (analysis_figure, progress_figure, report)
                - analysis_figure (matplotlib.figure.Figure): Last cycle analysis plot or placeholder.
                - progress_figure (matplotlib.figure.Figure): Planner progress chart.
                - report (dict): Loop report with timestamp, parameters, cycles (list[dict]),
                  status (e.g. "satisfied", "max_cycles_reached", "stopped_for_large_blob_hazard",
                  "needs_offset_search", "cancelled_by_operator", "error"), elapsed_s, report_path;
                  or a blocked/cancelled dict.
        """
        blocked = self.require_control_level(1, "run tip-improvement planner loop")
        if blocked:
            return self.blank_tip_planner_figure("blocked"), self.tip_planner_progress_figure(), blocked
        cancelled = self.require_arm(arm, "run the tip-improvement planner loop")
        if cancelled:
            return self.blank_tip_planner_figure("cancelled"), self.tip_planner_progress_figure(), cancelled
        if str(confirm_text).strip() != self.TIP_LOOP_CONFIRMATION:
            report = {"cancelled": "Type '{}' to run the planner loop.".format(self.TIP_LOOP_CONFIRMATION)}
            return self.blank_tip_planner_figure(report["cancelled"]), self.tip_planner_progress_figure(), report

        if self.tip_planner_state.get("loop_active"):
            operation_blocked = {
                "blocked": "tip_planner_loop_active",
                "reason": (
                    "A Tip Tune Planner loop is already active. Press Stop and "
                    "wait for the current checkpoint, or restart Gradio if the "
                    "previous GXSM process crashed and left this GUI run stale."
                ),
                "current_action": self.tip_planner_state.get("current_action"),
                "pending_action": self.tip_planner_state.get("pending_action"),
            }
            return (
                self.blank_tip_planner_figure(operation_blocked["reason"]),
                self.tip_planner_progress_figure(),
                operation_blocked,
            )
        self.tip_planner_state["stop_requested"] = False
        self.tip_planner_state["loop_active"] = True
        started = time.time()
        loop_activity = self.start_tip_planner_activity(
            "run tip tune planner loop",
            details={
                "max_cycles": int(max_cycles),
                "channel": int(channel),
                "min_lines": int(min_lines),
                "range_A": float(range_A),
                "points": int(points),
                "first_cycle_evidence_source": str(evidence_source),
            },
            pending_next="cycle 1: setup scan and collect evidence",
        )
        loop_report = {
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "activity": "tip_improvement_planner_loop",
            "parameters": {
                "max_cycles": int(max_cycles),
                "channel": int(channel),
                "min_lines": int(min_lines),
                "range_A": float(range_A),
                "points": int(points),
                "max_blobs": int(max_blobs),
                "max_abs_dfreq_Hz": float(max_abs_dfreq_Hz),
                "auto_shift_on_blobs": bool(auto_shift_on_blobs),
                "shift_direction": str(shift_direction),
                "first_cycle_evidence_source": str(evidence_source),
            },
            "cycles": [],
        }
        last_fig = self.blank_tip_planner_figure("Planner did not collect an image yet.")
        try:
            for cycle in range(1, int(max_cycles) + 1):
                if self.check_tip_planner_stop_requested(loop_activity, loop_report, cycle=cycle):
                    break
                prefix = "tip_planner_cycle_{:02d}".format(cycle)
                source = str(evidence_source or "start_new_scan").strip().lower()
                if cycle > 1:
                    source = "start_new_scan"
                step = self.start_tip_planner_activity(
                    "cycle {} collect evidence".format(cycle),
                    details={
                        "cycle": cycle,
                        "range_A": float(range_A),
                        "points": int(points),
                        "evidence_source": source,
                    },
                    pending_next="cycle {}: analyze landscape and tip".format(cycle),
                )
                existing_image = None
                existing_meta = None
                existing_analysis = None
                if source in ("existing_image", "existing scan image", "use_existing_image"):
                    existing_image = self.tip_planner_state.get("last_image")
                    existing_meta = self.tip_planner_state.get("last_meta") or {}
                    existing_analysis = self.tip_planner_state.get("last_analysis") or {}
                    existing_channel = self.tip_planner_state.get("last_channel")
                    if existing_image is None or not existing_analysis:
                        missing = {
                            "status": "no_existing_scan_image",
                            "reason": (
                                "No stored planner scan image/analysis is available. "
                                "Use 'Analyze Current Scan' once, or choose 'take over "
                                "running scan' / 'start new scan'."
                            ),
                            "required_action": "run Analyze Current Scan first or change evidence source",
                        }
                        self.finish_tip_planner_activity(
                            step,
                            status="blocked",
                            result=missing,
                            pending_next=missing["required_action"],
                        )
                        loop_report["status"] = "blocked_no_existing_scan_image"
                        self.finish_tip_planner_activity(
                            loop_activity,
                            status="blocked",
                            result=missing,
                            pending_next=missing["required_action"],
                        )
                        break
                    if existing_channel is not None and int(existing_channel) != int(channel):
                        channel = int(existing_channel)
                    assessment = {
                        "name": "use_existing_planner_scan_image",
                        "kind": "tip_workflow",
                        "status": "ok",
                        "details": {
                            "channel": int(channel),
                            "source": source,
                            "note": "Used planner_state last_image/last_analysis without fetching a new scan image.",
                        },
                        "result_summary": {
                            "fetch_meta": existing_meta,
                            "quality": existing_analysis.get("tip_quality", {}),
                        },
                    }
                    workflow = {
                        "quality": existing_analysis.get("tip_quality", {}),
                        "fetch_meta": existing_meta,
                    }
                else:
                    start_scan = source not in (
                        "running_scan",
                        "take_over_running_scan",
                        "takeover_running_scan",
                        "take over running scan",
                    )
                    if start_scan:
                        self.runner.setup_scan_geometry(range_A=float(range_A), points=int(points))
                    assessment = self.runner.scan_watch_assess_tip(
                        channel=int(channel),
                        min_lines=int(min_lines),
                        start_scan=start_scan,
                        setup_scan=False,
                        range_A=float(range_A),
                        points=int(points),
                        initial_delay_s=4.0 if start_scan else 0.5,
                        poll_s=4.0,
                        timeout_s=max(90.0, float(min_lines) * 2.0),
                        output_prefix=str(self.output_dir / prefix),
                    )
                    workflow = self.runner.data.get("last_tip_workflow", {})
                self.finish_tip_planner_activity(
                    step,
                    status="completed",
                    result={
                        "assessment_status": (
                            assessment.get("status") if isinstance(assessment, dict)
                            else assessment.status
                        ),
                        "evidence_source": source,
                    },
                    pending_next="cycle {}: analyze landscape and tip".format(cycle),
                )
                if self.check_tip_planner_stop_requested(loop_activity, loop_report, cycle=cycle):
                    break
                image_path = self.output_dir / "{}_scan_image.npy".format(prefix)
                image = existing_image if existing_image is not None else (
                    np.load(image_path) if image_path.exists() else None
                )
                step = self.start_tip_planner_activity(
                    "cycle {} analyze landscape and tip".format(cycle),
                    details={"cycle": cycle, "image_available": bool(image is not None)},
                    pending_next="cycle {}: decide next action".format(cycle),
                )
                if existing_analysis is not None:
                    landscape = dict(existing_analysis)
                    landscape.setdefault("fetch_meta", existing_meta)
                    landscape["evidence_source"] = source
                else:
                    fetch_meta = workflow.get("fetch_meta", {})
                    if image is None:
                        image, fetch_meta = self.runner.fetch_scan_image_to_line(
                            channel=int(channel),
                            chunk_lines=int(min_lines),
                        )
                    landscape = self.fast_tip_planner_analysis(
                        image=image,
                        meta=fetch_meta,
                        channel=int(channel),
                        patch_A=80.0,
                        max_candidates=12,
                        max_blobs=int(max_blobs),
                        output_prefix="{}_landscape".format(prefix),
                    )
                    landscape["evidence_source"] = source
                df = self.runner.dFreq()
                dfreq_report = self.runner.interpret_dFreq(df)
                quality = workflow.get("quality") or landscape.get("tip_quality", {})
                quality["dFrequency"] = dfreq_report
                satisfaction = self.tip_quality_satisfied(
                    quality,
                    dfreq_report,
                    max_abs_dfreq_Hz=max_abs_dfreq_Hz,
                )
                blob_summary = self.blob_feature_summary(
                    landscape,
                    candidate=landscape.get("best_flat_candidate"),
                )
                hazard_count = blob_summary["large_hazard_count"]
                self.finish_tip_planner_activity(
                    step,
                    status="completed",
                    result={
                        "hazard_count": hazard_count,
                        "candidate_count": len(landscape.get("flat_candidates", [])),
                        "verdict": quality.get("verdict"),
                        "dFrequency_Hz": dfreq_report.get("dFrequency_Hz"),
                    },
                    pending_next="cycle {}: decide next action".format(cycle),
                )
                if self.check_tip_planner_stop_requested(loop_activity, loop_report, cycle=cycle):
                    break
                cycle_report = {
                    "cycle": cycle,
                    "evidence_source": source,
                    "assessment_record": (
                        assessment if isinstance(assessment, dict)
                        else assessment.__dict__
                    ),
                    "quality": quality,
                    "dFrequency": dfreq_report,
                    "satisfaction": satisfaction,
                    "hazard_count": hazard_count,
                    "blob_feature_summary": blob_summary,
                    "flat_candidates": landscape.get("flat_candidates", []),
                    "best_flat_candidate": landscape.get("best_flat_candidate"),
                    "landscape_plot": landscape.get("plot"),
                }
                loop_report["cycles"].append(cycle_report)
                self.tip_planner_state["last_analysis"] = landscape
                if image is not None:
                    last_fig = self.plot_tip_planner_analysis(
                        image,
                        workflow.get("fetch_meta", landscape.get("fetch_meta", {})),
                        channel,
                        {**landscape, "tip_quality": quality, "dFrequency": dfreq_report},
                        title="Tip planner cycle {} analysis".format(cycle),
                    )

                if satisfaction["satisfied"]:
                    cycle_report["decision"] = "stop_satisfied"
                    loop_report["status"] = "satisfied"
                    self.finish_tip_planner_activity(
                        loop_activity,
                        status="completed",
                        result={"status": "satisfied", "cycle": cycle},
                        pending_next="idle",
                    )
                    break

                if hazard_count >= int(max_blobs) or blob_summary["too_close_to_clear_area"]:
                    cycle_report["decision"] = (
                        "too_many_large_blobs"
                        if hazard_count >= int(max_blobs)
                        else "large_blob_too_close_to_clear_area"
                    )
                    escape = self.suggest_escape_direction_from_hazards(
                        landscape,
                        fallback_direction=shift_direction,
                    )
                    hazard_plan = self.propose_hazard_avoiding_offset_shift(
                        landscape,
                        new_range_A=range_A,
                        overlap_A=max(0.25 * float(range_A), 200.0),
                        fallback_direction=shift_direction,
                    )
                    plan_target = hazard_plan.get("recommended_plan") or {}
                    cycle_report["escape_direction_recommendation"] = escape
                    cycle_report["hazard_avoiding_offset_plan"] = hazard_plan
                    reason = (
                        "Large hazard count {} reached limit {}."
                        if hazard_count >= int(max_blobs)
                        else "Avoid-worthy hazard is too close to the selected clear area."
                    ).format(hazard_count, int(max_blobs))
                    recommended_next = (
                        "move offset to ({:.3g}, {:.3g}) A using computed "
                        "hazard-avoiding target, scan enough lines to confirm, "
                        "then rerun tip tune planner"
                    ).format(
                        float(plan_target.get("OffsetX", float("nan"))),
                        float(plan_target.get("OffsetY", float("nan"))),
                    ) if plan_target else (
                        "move offset {} with partial overlap, scan enough lines "
                        "to confirm, then rerun tip tune planner"
                    ).format(escape.get("suggested_direction"))
                    cycle_report["blocked_reason"] = reason
                    cycle_report["recommended_next_action"] = recommended_next
                    self.runner.connect().stopscan() if not self.runner.dry_run else None
                    if auto_shift_on_blobs:
                        auto_direction = (
                            plan_target.get("direction")
                            or escape.get("suggested_direction")
                            or shift_direction
                        )
                        self.tip_planner_state["pending_action"] = (
                            "cycle {}: apply offset shift {}".format(cycle, auto_direction)
                        )
                        if plan_target and plan_target.get("reachable"):
                            shift_activity = self.start_tip_planner_activity(
                                "apply computed hazard-avoiding offset shift",
                                details={"cycle": cycle, "target": plan_target},
                                pending_next="scan enough lines to confirm new area",
                            )
                            try:
                                rec = self.nav.setup_exploration_scan_frame(
                                    plan_target["OffsetX"],
                                    plan_target["OffsetY"],
                                    range_A=float(range_A),
                                    points=int(points),
                                    rotation_deg=plan_target.get("Rotation"),
                                )
                                shift = {
                                    "computed_hazard_avoiding_plan": hazard_plan,
                                    "setup_record": rec.__dict__,
                                    "startscan_return": (
                                        self.runner.connect().startscan()
                                        if not self.runner.dry_run else "dry-run"
                                    ),
                                }
                                self.finish_tip_planner_activity(
                                    shift_activity,
                                    status="completed",
                                    result={
                                        "OffsetX": plan_target["OffsetX"],
                                        "OffsetY": plan_target["OffsetY"],
                                        "started_scan": True,
                                    },
                                    pending_next="wait for enough scan lines, then analyze",
                                )
                            except Exception as exc:
                                self.fail_tip_planner_activity(
                                    shift_activity,
                                    exc,
                                    pending_next="choose another computed offset or clear history after hyper jump",
                                )
                                shift = {"error": str(exc), "traceback": traceback.format_exc()}
                        else:
                            shift = self.tip_planner_apply_offset_shift(
                                auto_direction,
                                range_A,
                                max(0.25 * float(range_A), 200.0),
                                points,
                                True,
                                True,
                            )
                        cycle_report["offset_shift"] = shift
                        continue
                    loop_report["status"] = "stopped_for_large_blob_hazard"
                    self.finish_tip_planner_activity(
                        loop_activity,
                        status="blocked",
                        result={
                            "status": "stopped_for_large_blob_hazard",
                            "cycle": cycle,
                            "reason": reason,
                            "large_hazard_count": hazard_count,
                            "max_blobs": int(max_blobs),
                            "suggested_direction": escape.get("suggested_direction"),
                            "recommended_next_action": recommended_next,
                            "escape_direction_recommendation": escape,
                            "hazard_avoiding_offset_plan": hazard_plan,
                        },
                        pending_next=recommended_next,
                    )
                    break

                candidate = landscape.get("best_flat_candidate")
                if not candidate:
                    cycle_report["decision"] = "no_clean_candidate"
                    loop_report["status"] = "needs_offset_search"
                    self.finish_tip_planner_activity(
                        loop_activity,
                        status="blocked",
                        result={"status": "needs_offset_search", "cycle": cycle},
                        pending_next="plan offset shift for cleaner area",
                    )
                    break

                step = self.start_tip_planner_activity(
                    "cycle {} stop scan and move to clean candidate".format(cycle),
                    details={"cycle": cycle, "candidate": candidate},
                    pending_next="cycle {}: execute tip action".format(cycle),
                )
                self.runner.stop_scan_wait_for_gvp(stop_wait_s=3.0, ready_timeout_s=20.0)
                move = self.runner.move_to_scan_xy_fields_verified(
                    candidate["scan_x_A"],
                    candidate["scan_y_A"],
                )
                if move.status not in ("ok", "dry-run"):     # never dip where the tip happens to be (2026-12-27)
                    raise RuntimeError("tip did not arrive at the clean candidate ({}); no tip action".format(move.status))
                self.finish_tip_planner_activity(
                    step,
                    status="completed",
                    result={
                        "candidate_scan_x_A": candidate.get("scan_x_A"),
                        "candidate_scan_y_A": candidate.get("scan_y_A"),
                        "verified": move.result_summary.get("verified")
                        if isinstance(move.result_summary, dict) else None,
                    },
                    pending_next="cycle {}: execute tip action".format(cycle),
                )
                if self.check_tip_planner_stop_requested(loop_activity, loop_report, cycle=cycle):
                    break
                plan = self.choose_tip_action_plan(cycle, quality)
                step = self.start_tip_planner_activity(
                    "cycle {} execute tip action".format(cycle),
                    details={"cycle": cycle, "plan": plan},
                    pending_next=(
                        "cycle {}: setup scan and collect evidence".format(cycle + 1)
                        if cycle < int(max_cycles) else "finalize planner loop"
                    ),
                )
                action = self.execute_tip_action_plan(
                    plan,
                    str(self.output_dir / "{}_{}".format(prefix, plan["kind"])),
                )
                self.finish_tip_planner_activity(
                    step,
                    status="completed",
                    result={
                        "plan": plan,
                        "gvp_delta_dFreq_Hz": action.get("gvp_analysis", {}).get("rt_dFreq_delta_Hz"),
                    },
                    pending_next=(
                        "cycle {}: setup scan and collect evidence".format(cycle + 1)
                        if cycle < int(max_cycles) else "finalize planner loop"
                    ),
                )
                cycle_report["decision"] = "executed_tip_action"
                cycle_report["move_to_candidate"] = move.__dict__
                cycle_report["tip_action"] = action
                self.append_tip_planner_log(
                    {
                        "event": "planner_cycle",
                        "cycle": cycle,
                        "decision": cycle_report["decision"],
                        "verdict": quality.get("verdict"),
                        "dFrequency": dfreq_report,
                        "hazard_count": hazard_count,
                        "molecule_candidate_count": blob_summary["molecule_candidate_count"],
                        "tip_action_plan": plan,
                    }
                )
            else:
                loop_report["status"] = "max_cycles_reached"
            loop_report.setdefault("status", "completed")
            loop_report["elapsed_s"] = time.time() - started
            report_path = self.output_dir / "tip_planner_loop_report.json"
            report_path.write_text(json.dumps(self.jsonable(loop_report), indent=2))
            loop_report["report_path"] = str(report_path)
            if loop_activity.get("status") == "in_progress":
                self.finish_tip_planner_activity(
                    loop_activity,
                    status="completed",
                    result={"status": loop_report.get("status")},
                    pending_next="idle",
                )
            self.tip_planner_state["loop_active"] = False
            self.persist_tip_planner_activity_state()
            return last_fig, self.tip_planner_progress_figure(), self.jsonable(loop_report)
        except Exception as exc:
            loop_report["status"] = "error"
            loop_report["error"] = str(exc)
            loop_report["traceback"] = traceback.format_exc()
            current = self.tip_planner_state.get("current_action")
            if current and current.get("status") == "in_progress" and current is not loop_activity:
                self.finish_tip_planner_activity(
                    current,
                    status="error",
                    result={
                        "error": str(exc),
                        "traceback": traceback.format_exc(),
                    },
                    pending_next="inspect planner error",
                )
            if loop_activity.get("status") == "in_progress":
                self.fail_tip_planner_activity(loop_activity, exc, pending_next="inspect planner error")
            self.tip_planner_state["loop_active"] = False
            self.persist_tip_planner_activity_state()
            return (
                last_fig,
                self.tip_planner_progress_figure(),
                self.jsonable(loop_report),
            )

    def tip_planner_progress_figure(self):
        """Plot the last 30 planner events as large-hazard / molecule-candidate bars.

        Returns:
            matplotlib.figure.Figure: Horizontal bar chart (or a "no events" placeholder).
        """
        history = self.tip_planner_state.get("history", [])[-30:]
        fig, ax = plt.subplots(figsize=(7, 3.5), constrained_layout=True)
        if not history:
            ax.text(0.5, 0.5, "No tip-tune-planner events yet", ha="center", va="center")
            ax.set_axis_off()
            return fig
        y = np.arange(len(history))
        labels = [str(item.get("event", "?")) for item in history]
        hazard_counts = [float(item.get("hazard_count", 0) or 0) for item in history]
        molecule_counts = [float(item.get("molecule_candidate_count", 0) or 0) for item in history]
        ax.barh(y, molecule_counts, color="#78a6c8", alpha=0.55, label="molecule candidates")
        ax.barh(y, hazard_counts, color="#d66b3d", alpha=0.75, label="large hazards")
        ax.set_yticks(y)
        ax.set_yticklabels(labels, fontsize=8)
        ax.invert_yaxis()
        ax.set_xlabel("count")
        ax.set_title("Tip Tune Planner progress log")
        ax.grid(True, axis="x", alpha=0.25)
        ax.legend(loc="lower right", fontsize=8)
        return fig
