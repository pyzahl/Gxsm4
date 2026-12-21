"""copilot_agent/tasks/followup.py -- Task 'followup': operator-requested follow-up on the last result.

Moved out of microscope_gradio_agent.py (2026-12-21 restructure)."""
import json
import time

from .. import constants as K  # K.AFM_CURRENT_LEVEL_PA is changed at runtime: one shared value
from ..constants import (
    AFM_LEVEL_MAX_BIAS_V, AFM_LEVEL_RAISED_NA, AFM_SPEED_SLOW_A_S, APPROACH_PEAK_N,
    APPROACH_PEAK_PA, I_MON_GAIN_DEFAULT,
)


class FollowupTaskMixin:
    """Task 'followup': operator-requested follow-up on the last result."""

    def agent_followup(self, which, arm):
        """Operator follow-up after the first constant-height pass: 'slow', 'closer' or 'level'.

        'slow' = rescan at AFM_SPEED_SLOW_A_S (8 A/s, noise), 'closer' = Z 15 pm closer (refused when the scaled current
        already shows APPROACH_PEAK_N peaks > APPROACH_PEAK_PA + 15 pA), 'level' = raise the AFM current level (fuzzy
        level, safety lift) 0.1 -> 0.25 nA at ~1 mV (operator, 2026-12-11: when the contrast is poor and Z already
        starts responding as 100 pA is reached). Gradio handler; needs control level 2 and arm; runs under the operation
        lock.

        Instrument: 'slow' stops and restarts the scan at the new speed; 'closer' moves the tip 15 pm down (Z
        reference); 'level' changes the current level.

        Args:
            which (str): "slow", "closer" or "level".
            arm (bool): state of the 'Arm agent actions' checkbox.

        Returns:
            tuple: (message, plan_md) -- message (str): JSON of the result dict (max 400 chars) or of the blocked dict;
            plan_md (str): plan markdown.
        """
        blocked = self.require_control_level(2, "agent follow-up") or self.require_arm(arm, "agent follow-up")
        if blocked:
            return json.dumps(blocked), self._ag_plan_md()
        def _do():
            """Do the follow-up inside the operation lock.

            Returns:
                dict: the _ag_set result ('slow' with "started": True); {"stop": str} when refused (bias not ~1 mV,
                current peaks, scan sanity); {"dry_run": True} in dry-run mode ('level', 'closer').
            """
            if which == "level":
                b = self._ag_get("dsp-fbs-bias")
                if b is None:
                    return {"dry_run": True}
                if abs(b) > AFM_LEVEL_MAX_BIAS_V:
                    return {"stop": f"bias {b * 1000:.1f} mV: the 0.25 nA level is only for constant-height AFM at ~1 mV"}
                r = self._ag_set("dsp-fbs-mx0-current-level", AFM_LEVEL_RAISED_NA)
                K.AFM_CURRENT_LEVEL_PA = AFM_LEVEL_RAISED_NA * 1000.0
                return r
            if which == "slow":
                self.runner.call_gxsm("stopscan", name="agent_stop_for_slow")
                r = self._ag_set("dsp-fbs-scan-speed-scan", AFM_SPEED_SLOW_A_S)
                chk = self._ag_scan_sanity(keep_sls=getattr(self, "_ag_afm_sls", None) is not None)
                if chk.get("stop"):
                    return chk
                self.runner.call_gxsm("startscan", name="agent_start_slow")
                return dict(r, started=True)
            z = self._ag_get("dsp-adv-dsp-zpos-ref")
            g = float((getattr(self, "_agent_plan", None) or {}).get("i_gain") or I_MON_GAIN_DEFAULT)
            v = [x * g for x in self._ag_current_samples(40, 0.02)]
            npk = sum(1 for x in v if x > APPROACH_PEAK_PA + 15)
            if npk >= APPROACH_PEAK_N:
                return {"stop": f"{npk} current peaks > {APPROACH_PEAK_PA + 15:.0f} pA (monitor x{g:.2f}) -- not going "
                                "closer"}
            if z is None:
                return {"dry_run": True}
            return self._ag_set("dsp-adv-dsp-zpos-ref", round(z - 0.15, 3))
        res = self.run_microscope_operation("agent: follow-up " + which, _do)
        pl = getattr(self, "_agent_plan", None)
        if pl:
            pl["log"].append(f"{time.strftime('%H:%M:%S')} follow-up {which}: {json.dumps(res, default=str)[:200]}")
        return json.dumps(res, default=str)[:400], self._ag_plan_md()
