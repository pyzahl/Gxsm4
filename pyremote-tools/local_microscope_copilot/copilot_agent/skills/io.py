"""copilot_agent/skills/io.py -- Basic instrument reads/writes used by the skills (through the runner).

Moved out of microscope_gradio_agent.py (2026-12-21 restructure)."""

class IoSkillMixin:
    """Basic instrument reads/writes used by the skills (through the runner)."""

    # ---- small helpers ----
    def _ag_get(self, ref):
        """Read one GXSM parameter or monitor value through the runner.

        Instrument: reads only.

        Args:
            ref (str): GXSM remote id of a PCS entry, e.g. "dsp-adv-dsp-zpos-mon" (Z, A), "dsp-fbs-bias" (V) or
                "dsp-fbs-mx0-current-set" (nA).

        Returns:
            float | None: value in the unit of the entry; None in dry-run mode.
        """
        if self.runner.dry_run:
            return None
        return float(self.runner.connect().get(ref))

    def _ag_set(self, ref, value):
        """Write one GXSM parameter through runner.set_parameter.

        Instrument: changes whatever the entry controls (gap, Z reference, scan speed, SLS window, ...); in dry-run mode
        the runner only records the request.

        Args:
            ref (str): GXSM remote id of a PCS entry, e.g. "dsp-fbs-bias" (V) or "dsp-adv-dsp-zpos-ref" (A).
            value (float | int): new value in the unit of the entry.

        Returns:
            dict: {ref: value, "status": str}; status of the runner record ("ok", "dry-run", ...) or "?".
        """
        rec = self.runner.set_parameter(ref, value)
        return {ref: value, "status": getattr(rec, "status", "?")}

    @staticmethod
    def _ag_res_ok(res):
        """Whether an operation result means the change really reached the instrument.

        A busy operation lock returns {"blocked": ...} without a "status" key; a plain status check would take that
        for success. Only a dict with status "ok" (or no status at all) and no error/blocked/stop key counts.

        Args:
            res (Any): result of run_microscope_operation(...) wrapping _ag_set or a skill.

        Returns:
            bool: True only for a successful, actually executed operation ("dry-run" status is False).
        """
        return (isinstance(res, dict) and not any(res.get(k) for k in ("error", "blocked", "stop"))
                and res.get("status") in (None, "ok"))

    @staticmethod
    def _ag_lift_failure(out, key):
        """Copy a sub-step failure to the top level of a composite skill result, so the loop stops the plan.

        The executor only looks at the top-level "error" / "blocked" / "stop" keys; a failed scan start nested as
        out["start"] = {"stop": ...} would otherwise let the plan continue as if the scan were running.

        Args:
            out (dict): composite result, modified in place.
            key (str): the sub-step whose failure stops the plan (e.g. "start").

        Returns:
            dict: out, with out["stop"] = "<key>: <reason>" added when out[key] failed.
        """
        sub = out.get(key)
        if isinstance(sub, dict):
            for k in ("error", "blocked", "stop"):
                if sub.get(k):
                    out["stop"] = f"{key}: {sub[k]}"
                    break
        return out

    def _ag_live_current_pA(self, n=40, dt_s=0.05):
        """Average the live tunnel current from the passive live-state monitor reads.

        Instrument: reads only (spm_observers.live_state, shared-memory monitors).

        Args:
            n (int, optional): number of samples. Defaults to 40.
            dt_s (float, optional): time between samples in s. Defaults to 0.05.

        Returns:
            tuple: (current_pA, state) -- current_pA (float | None): live current in pA; state (dict | None): the full
            live_state() dict. Both None in dry-run mode.
        """
        import spm_observers as O
        if self.runner.dry_run:
            return None, None
        st = O.live_state(n=n, dt_s=dt_s)
        return st.get("current_pA"), st

    def _ag_z_now_A(self):
        """Z in GXSM's convention (dsp-adv-dsp-zpos-mon, A; + = up, as for the Z-position reference) and the Z range.

        NOT the monitor-block Z: its sign is opposite (monitor +394 A while GXSM showed -418 A, 2026-12-08).

        Instrument: reads only.

        Returns:
            tuple: (z_A, zmax_A) -- z_A (float | None): current Z in A (None in dry-run mode); zmax_A (float | None):
            Z extent in A that corresponds to the full Z piezo voltage range spm_scan_watch.Z_RANGE_V (one side, +-),
            None if the monitor Z voltage reads 0.
        """
        import spm_scan_watch as W
        z = self._ag_get("dsp-adv-dsp-zpos-mon")
        m = W.read_monitors(W.z_piezo_A_per_V())
        zmax_A = abs(W.Z_RANGE_V * (m["z_A"] / m["z_V"])) if m["z_V"] else None
        return z, zmax_A

    def _ag_cur_frame(self):
        """Current scan frame of channel 0 from the scan settings.

        Instrument: reads only.

        Returns:
            tuple: (offset_x_A, offset_y_A, range_x_A, settings) -- OffsetX, OffsetY and RangeX as float in A (0.0 if
            unset) and the full scan settings dict of runner._scan_settings(0).
        """
        S = self.runner._scan_settings(0)
        return (float(S.get("OffsetX") or 0.0), float(S.get("OffsetY") or 0.0), float(S.get("RangeX") or 0.0), S)

    def _ag_live_state_frozen(self):
        """Tell whether the live dF signal is frozen (PLL not tracking).

        Instrument: reads only (spm_observers.live_state, 6 samples at 0.05 s).

        Returns:
            bool: True if live_state reports "dF_frozen"; False otherwise or when the read fails.
        """
        try:
            import spm_observers as O
            return bool(O.live_state(n=6, dt_s=0.05).get("dF_frozen"))
        except Exception:
            return False
