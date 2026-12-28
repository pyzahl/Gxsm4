"""copilot_agent/skills/tip.py -- Tip skills: tip positioning, dips, re-measure of the tip quality.

Moved out of microscope_gradio_agent.py (2026-12-21 restructure)."""
import json
import math
import time


class TipSkillMixin:
    """Tip skills: tip positioning, dips, re-measure of the tip quality."""

    @staticmethod
    def _ag_move_result(rec, x_A, y_A):
        """Step result of a verified tip move: anything but a confirmed arrival stops the plan.

        Args:
            rec (ActionRecord): record of runner.move_to_scan_xy_fields_verified().
            x_A (float): requested local X in A.
            y_A (float): requested local Y in A.

        Returns:
            dict: {"moved_to_local": [x_A, y_A], "status": str}; without a confirmed arrival {"requested_local":
            [x_A, y_A], "status": str, "stop": str}.
        """
        want, status = [round(float(x_A), 1), round(float(y_A), 1)], str(getattr(rec, "status", "?"))
        if status in ("ok", "dry-run"):
            return {"moved_to_local": want, "status": status}
        return {"requested_local": want, "status": status,
                "stop": f"tip did not arrive at local ({want[0]}, {want[1]}) A ({status}) -- nothing further is done; "
                        "check GXSM, then Execute next step repeats the move"}

    def _ag_step_tip_to_world(self, wxy):
        """Stop the scan and move the tip to a world point inside the current frame (dip site).

        Instrument: stops the scan, switches AFM -> STM if needed (forced STM guard), moves the tip in XY within the
        frame (ScanX/ScanY, verified).

        Args:
            wxy (Sequence[float]): target point (world x, y) in A.

        Returns:
            dict: {"moved_to_local": [x_A, y_A], "status": str | dict}; {"dry_run": True} in dry-run mode; the STM
            guard's {"stop": ...}; {"error": str} when the point is within 10 A of the frame edge or outside; or
            {"stop": "scan/GVP still busy"}.
        """
        from microscope_coordinates import ScanGeometry
        self.runner.call_gxsm("stopscan", name="agent_stop_before_dip_move")
        if self.runner.dry_run:
            return {"dry_run": True}
        guard = self._ag_stm_guard("tip move to a dip site", force=True)
        if guard and guard.get("stop"):
            return guard
        geo = ScanGeometry.from_settings(self.runner._scan_settings(None))
        loc = geo.world_to_local(*wxy)
        S = self.runner._scan_settings(None)
        hx, hy = float(S.get("RangeX")) / 2, float(S.get("RangeY")) / 2
        if abs(loc.x_A) > hx - 10 or abs(loc.y_A) > hy - 10:
            return {"error": f"dip site is outside the current frame (local {loc.x_A:.0f}, {loc.y_A:.0f} A) -- "
                             f"the frame changed since the site was chosen; plan again"}
        busy = self.scan_is_busy_report()
        if busy.get("busy"):
            time.sleep(2.0)
            if self.scan_is_busy_report().get("busy"):
                return {"stop": "scan/GVP still busy"}
        rec = self.runner.move_to_scan_xy_fields_verified(float(loc.x_A), float(loc.y_A))
        return self._ag_move_result(rec, loc.x_A, loc.y_A)

    def _ag_step_exec_dip(self, ramp_s, site_xy=None, goal=None):
        """Execute the loaded Z-dip GVP (tip conditioning) and record it for the tip-tune site.

        Instrument: switches AFM -> STM if needed (forced STM guard), then executes the loaded GVP vector program: the
        tip is driven into the surface (Z-dip). Takes the operation lock itself (step "own_lock"). Records the dip and a
        discussion note for the goal when a dip site is set (self._ag_dip_site).

        Args:
            site_xy (Sequence[float] | None): planned site (world x, y) in A; the tip must really be there, else no
                dip (None also refuses). Defaults to None.
            goal (str | None, optional): goal whose candidates and dips are kept clear. Defaults to None.
            ramp_s (float): GVP ramp time in s; the completion wait is clamp(2 * ramp_s + 60 s) between the
                gvp_defaults.execute_wait_min_s and execute_wait_max_s config values (180 / 300 s by default).

        Returns:
            dict: {"executed": True, "analysis": dict | None} (GVP trace analysis); {"error": str} when the GVP was not
            executed (blocked / cancelled / error); or the {"stop": ...} of the STM guard or of the position check.
        """
        import spm_goals as G
        guard = None if self.runner.dry_run else self._ag_stm_guard("Z-dip (GVP)", force=True)
        if guard and guard.get("stop"):
            return guard
        if not self.runner.dry_run:                  # last look, after the guard: is the tip at the planned site?
            pos = self._ag_dip_position_check(site_xy, goal)
            if pos.get("stop"):
                return pos
        wait = min(float(self.controller_default("gvp_defaults.execute_wait_max_s", 300.0)),
                   max(float(self.controller_default("gvp_defaults.execute_wait_min_s", 180.0)), 2.0 * ramp_s + 60.0))
        fig, rep = self.execute_loaded_gvp_with_plot(self.safety_limits()["gvp_execute_extra_confirmation"], wait,
                                                     arm=True)
        if isinstance(rep, dict) and (rep.get("error") or rep.get("blocked") or rep.get("cancelled")):
            return {"error": "dip not executed: " + json.dumps(rep, default=str)[:200]}
        site = getattr(self, "_ag_dip_site", None)
        an = (rep or {}).get("analysis") if isinstance(rep, dict) else None
        if site:
            G.record_tip_dip(site["goal"], site, an or "executed")
            G.discussion_add(site["goal"], "system", f"(agent) Z-dip {site['depth_A']:.0f} A at 0 V executed at "
                                                     f"({site['site_xy_A'][0]:.0f}, {site['site_xy_A'][1]:.0f}) A")
        return {"executed": True, "analysis": an}

    def _ag_step_remeasure(self, wxy, rng=250.0, pts=None):
        """Re-measure scan after a dip / tip check: frame on the site, reference gap, start the scan.

        Instrument: changes the scan (frame offset, range / points / speed from spm_scan_policy.scan_setup in STM mode),
        sets the reference gap 100 mV / 10 pA and starts an STM scan.

        Args:
            wxy (Sequence[float]): frame centre (world x, y) in A.
            rng (float, optional): requested frame range in A (the scan policy may adjust it). Defaults to 250.0.
            pts (int | None, optional): not used (points come from the scan policy). Defaults to None.

        Returns:
            dict: {"offset": dict, "geometry": dict, "start": dict} with the sub-step results; or the offset / geometry
            result holding "error" / "stop".
        """
        import spm_scan_policy as SP
        pol = SP.scan_setup(rng, None, mode="stm")
        r = self._ag_step_offset(wxy, pol["range_A"])
        if r.get("error"):
            return r
        g = self._ag_step_geometry(pol["range_A"], pol["points"], pol["speed_A_s"])
        if g.get("error"):
            return g
        for ref, v in (("dsp-fbs-bias", 0.1), ("dsp-fbs-mx0-current-set", 0.01)):    # reference gap 100 mV / 10 pA
            self._ag_set(ref, v)
        s = self._ag_step_start()
        return self._ag_lift_failure({"offset": r, "geometry": g, "start": s}, "start")

    def _ag_step_tip_to_center(self):
        """Stop the scan and move the tip to the frame centre (local 0, 0).

        Instrument: stops the scan and moves the tip in XY within the frame (ScanX/ScanY, verified). No STM guard here.

        Returns:
            dict: {"moved_to_local": [0.0, 0.0], "status": str | dict}; or {"stop": str} when scan/GVP stays busy
            after 2 s.
        """
        self.runner.call_gxsm("stopscan", name="agent_stop_before_move")
        busy = self.scan_is_busy_report()
        if busy.get("busy"):
            time.sleep(2.0)
            busy = self.scan_is_busy_report()
            if busy.get("busy"):
                return {"stop": "scan/GVP still busy: " + busy.get("reason", "")}
        rec = self.runner.move_to_scan_xy_fields_verified(0.0, 0.0)
        return self._ag_move_result(rec, 0.0, 0.0)

    def _ag_step_tip_to_target(self, center):
        """Stop the scan and move the tip onto the target molecule (local scan coordinates of the world point).

        Instrument: stops the scan, switches AFM -> STM first for larger moves (STM guard; small moves stay in AFM
        inside an AFM plan), moves the tip in XY within the frame (ScanX/ScanY, verified).

        Args:
            center (Sequence[float]): target point (world x, y) in A.

        Returns:
            dict: {"moved_to_local": [x_A, y_A], "status": str | dict} plus the guard's {"afm_to_stm": str} when it
            switched; {"dry_run": True} in dry-run mode; {"stop": str} when scan/GVP stays busy or the guard stops.
        """
        if self.runner.dry_run:
            return {"dry_run": True}
        from microscope_coordinates import ScanGeometry
        self.runner.call_gxsm("stopscan", name="agent_stop_before_move")
        busy = self.scan_is_busy_report()
        if busy.get("busy"):
            time.sleep(2.0)
            busy = self.scan_is_busy_report()
            if busy.get("busy"):
                return {"stop": "scan/GVP still busy: " + busy.get("reason", "")}
        loc = ScanGeometry.from_settings(self.runner._scan_settings(None)).world_to_local(center[0], center[1])
        guard = self._ag_stm_guard(f"tip move to ({center[0]:.0f}, {center[1]:.0f}) A",
                                   move_A=math.hypot(loc.x_A, loc.y_A))
        if guard and guard.get("stop"):
            return guard
        rec = self.runner.move_to_scan_xy_fields_verified(round(loc.x_A, 1), round(loc.y_A, 1))
        return {**(guard or {}), **self._ag_move_result(rec, loc.x_A, loc.y_A)}
