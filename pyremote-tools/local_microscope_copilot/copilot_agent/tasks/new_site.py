"""copilot_agent/tasks/new_site.py -- Task 'hyperjump': retract, coarse move to a fresh site, re-approach.

Moved out of microscope_gradio_agent.py (2026-12-21 restructure)."""

class NewSiteTaskMixin:
    """Task 'hyperjump': retract, coarse move to a fresh site, re-approach."""

    def agent_plan_hyperjump(self, goal=None):
        """Operator procedure (2026-12-08): hyperjump plan -- safe retract, XY coarse move, re-approach, new site.

        a) stop scan, check: Z-position reference ~+800 A (>= +1200 A above the current Z; if not possible or out of
        range: stop), b) current level = current setpoint (gxsm set_current_level_zcontrol) to force Z up to the
        reference, c) set the Z reference, d) verify Z went up, e) XY coarse move (THV5, level 3), f) re-approach,
        g) new site. Steps marked auto "xy" run by themselves only with the 'allow XY coarse' switch. Stores the plan in
        self._agent_plan; nothing is executed here.

        Instrument: none here; the steps retract the tip (Z reference up), drive the XY COARSE MOTOR and re-approach.

        Args:
            goal (str | None, optional): goal name. Defaults to None.

        Returns:
            tuple: (message, plan_md) -- message (str): markdown summary; plan_md (str): plan markdown.
        """
        P = [{"title": "a) Stop scan", "level": 1, "auto": "xy", "fn": self._ag_step_stop},
             {"title": f"Check: target Z reference = max({self.HJ_Z_REF_A:+.0f} A, Z + {self.HJ_MIN_RISE_A:.0f} A), "
                       f"must be inside the Z range (else STOP)", "level": 1, "auto": True,
              "fn": self._ag_step_hj_check},
             {"title": "b) Current level = current setpoint (set_current_level_zcontrol): current-limited constant height",
              "level": 2, "auto": "xy", "fn": self._ag_step_hj_current_level},
             {"title": f"c) Set Z-position reference to max({self.HJ_Z_REF_A:+.0f} A, Z + {self.HJ_MIN_RISE_A:.0f} A)",
              "level": 2, "auto": "xy",
              "fn": lambda: self._ag_set("dsp-adv-dsp-zpos-ref", round(getattr(self, "_hj_target", self.HJ_Z_REF_A), 2))},
             {"title": "d) Verify: Z (GXSM zpos-mon) rose to near the reference, within 30 s", "level": 1, "auto": True,
              "fn": self._ag_step_hj_verify_up},
             {"title": f"e) COARSE MOVE ('do coarse START -2 {self._hj_steps()} 80.0 1000.0'): THV5 preset, then Y "
                       f"{-self._hj_steps():+d} steps at 80 V / 1000 us per step, then STOP; then GXSM offset 0,0 -- only with the tip high up",
              "level": 3, "auto": "xy", "fn": self._ag_step_hj_coarse},
             {"title": "f) Re-approach: current level 0 (set_current_level_0) -> normal feedback; wait until "
                       "tunnelling again (Z settled, current > 2 pA, Z not at its range end)", "level": 2, "auto": "xy",
              "fn": self._ag_step_hj_reapproach},
             {"title": "g) New site (map memory starts fresh); the plan continues with a map at offset 0,0",
              "level": 1, "auto": "xy", "fn": lambda g=goal: self._ag_step_hj_new_site(g)}]
        self._agent_plan = {"kind": "hyperjump", "goal": goal, "next": 0, "log": [], "target": None, "steps": P}
        return ("**Hyperjump (part 1, operator procedure):** safe retract before a coarse move. Each instrument step "
                "needs your click; the coarse move itself is still manual.", self._ag_plan_md())

    def _hj_steps(self):
        """Number of coarse steps per hyperjump: GUI option, 1..10, default 2 (direction -2 = -Y, fixed for now).

        Returns:
            int: coarse steps (self._ag_hj_steps clamped to 1..10; HJ_STEPS when unset or invalid).
        """
        try:
            n = int(getattr(self, "_ag_hj_steps", self.HJ_STEPS) or self.HJ_STEPS)
        except (TypeError, ValueError):
            n = self.HJ_STEPS
        return max(1, min(10, n))

    def agent_new_site(self, goal, text=""):
        """Operator: 'a coarse move was done (manual or auto) -- continue with a cleared map memory'.

        Instrument: none (goal state only, via _ag_fresh_site).

        Args:
            goal (str | None): goal name.
            text (str, optional): first scan of the new site (name / number); "" = none. Defaults to "".

        Returns:
            str: markdown message (new site set, or why not).
        """
        import spm_goals as G
        scan = (text or "").strip() or None
        r = self._ag_fresh_site(goal, scan, "coarse move (operator)")
        if not r.get("ok"):
            return f"**New site not set:** {r.get('error') or r.get('note')}"
        G.discussion_add(goal, "operator", f"(coarse move) {r['msg']} -- map memory cleared, plan restarts with mapping")
        return (f"**New site: {r['msg']}.** Map memory cleared (old frames, candidates, hazards, targets no longer "
                "count; kept in the record). The plan restarts with mapping: first map at offset 0,0, level check "
                "first. Press **Start / continue plan**.")
