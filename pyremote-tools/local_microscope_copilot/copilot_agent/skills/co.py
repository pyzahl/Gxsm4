"""copilot_agent/skills/co.py -- CO pickup skills: pickup scan and gap settings.

Moved out of microscope_gradio_agent.py (2026-12-21 restructure)."""

class CoSkillMixin:
    """CO pickup skills: pickup scan and gap settings."""

    def _ag_step_co_scan(self, goal, xy):
        """One CO pickup scan at xy with the co_tip.md settings (+ rule gap changes), hard limits checked.

        Instrument: changes the scan (frame offset, range / points, scan speed), the gap (bias, current setpoint)
        and starts a scan. Counts the scan as started in the goal's CO-pick record.

        Args:
            goal (str): goal name (its co_pick parameters and counters are used).
            xy (Sequence[float]): frame centre (world x, y) in A.

        Returns:
            dict: {"offset": dict, "geometry": dict, "gap": dict, "start": dict} with the results of the sub-steps; or
            the first sub-step result that holds "error" / "stop", or {"error": "hard limit: ..."} when the parameters
            violate spm_scan_policy.check_co_pick.
        """
        import spm_goals as G
        import spm_scan_policy as SP
        P, _ = G.co_pick_params(goal)
        P.update(G.co_pick_count(goal).get("gap") or {})
        bad = SP.check_co_pick(P)
        if bad:
            return {"error": "hard limit: " + "; ".join(bad)}
        rng = float(P["range_A"])
        pts = int(round(rng / float(P["pixel_A"])))
        out = {"offset": self._ag_step_offset(xy, rng)}
        if out["offset"].get("error"):
            return out["offset"]
        g = self._ag_step_geometry(rng, pts, float(P["speed_A_s"]))
        if g.get("error"):
            return g
        gap = self._ag_step_co_gap(float(P["bias_mV"]) / 1000.0, float(P["current_pA"]) / 1000.0)
        if gap.get("error"):
            return gap
        G.co_pick_scan_started(goal)
        out.update(geometry=g, gap=gap, start=self._ag_step_start())
        return self._ag_lift_failure(out, "start")

    def _ag_step_co_gap(self, bias_V, current_nA):
        """Set the CO pickup gap after re-checking the hard limits (spm_scan_policy.CO_PICK_LIMITS).

        Instrument: changes the gap (current setpoint dsp-fbs-mx0-current-set and bias dsp-fbs-bias).

        Args:
            bias_V (float): bias in V (|bias| checked in mV against the limits).
            current_nA (float): current setpoint in nA (checked in pA against the limits).

        Returns:
            dict: merged _ag_set results {"dsp-fbs-mx0-current-set": nA, "dsp-fbs-bias": V, "status": str}; or
            {"error": str} when a value is outside the hard limits (nothing sent).
        """
        import spm_scan_policy as SP
        L = SP.CO_PICK_LIMITS                         # re-checked right before sending (hard limits)
        if not (L["bias_mV_abs"][0] <= abs(bias_V) * 1000 <= L["bias_mV_abs"][1]) or \
                not (L["current_pA"][0] <= current_nA * 1000 <= L["current_pA"][1]):
            return {"error": f"CO gap {bias_V * 1000:.0f} mV / {current_nA * 1000:.1f} pA outside the hard limits"}
        out = {}
        out.update(self._ag_set("dsp-fbs-mx0-current-set", round(current_nA, 5)))
        out.update(self._ag_set("dsp-fbs-bias", round(bias_V, 4)))
        return out
