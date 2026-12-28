"""copilot_agent/tasks/tip.py -- Tasks 'tip_tune' (gentle dip / pulse at a clean spot, re-measure) and 'tip_check'.

Moved out of microscope_gradio_agent.py (2026-12-21 restructure)."""
from ..common import latest_session_folder


class TipTaskMixin:
    """Tasks 'tip_tune' (gentle dip / pulse at a clean spot, re-measure) and 'tip_check'."""

    # ---- tip fine tune (goal plan step 'tip_tune') ----
    def agent_plan_tip_tune(self, goal, folder=None):
        """Tip fine tune (goal plan step 'tip_tune'): gentle Z-dip on clean Au, then a re-measure scan.

        If a dip of the current tuning episode is not measured yet (e.g. GUI restart in between), only a re-measure plan
        is built (never dip twice). Otherwise a dip site is chosen (spm_goals.choose_dip_site) and shown in the
        scan-watch picture, and the plan is: stop scan, frame centre -> dip site, tip to the frame centre, load the
        Z-dip GVP (0 V, ramp gvp_defaults.tip_ramp_time_s), EXECUTE the dip (auto only with 'auto-approve dips' and
        within the auto depth limit), re-measure at the reference gap. Stores the plan in self._agent_plan and the site
        in self._ag_dip_site; nothing is executed here.

        Instrument: none here; the steps change the scan, move the tip and dip it into the surface (GVP).

        Args:
            goal (str): goal name.
            folder (str | None, optional): scan data folder; None or "" = latest session folder. Defaults to None.

        Returns:
            tuple: (message, plan_md) -- message (str): markdown summary or "no dip site" reason; plan_md (str): plan
            markdown.
        """
        import spm_goals as G
        folder = (folder or "").strip() or latest_session_folder()
        gs = G.load_state(goal)
        op, tp = gs.get("tip_operator") or {}, gs.get("tip") or {}
        if op.get("state") == "tuning" and op.get("t_dip") and \
                max(float(tp.get(k) or 0) for k in ("t_end", "t_start", "mtime")) <= op["t_dip"]:
            # a dip was done but not measured yet (e.g. GUI restart in between): measure first, never dip twice
            L = [r for r in G.ledger(goal) if r.get("kind") == "tip_tune_dip"]
            xy = L[-1]["xy"] if L else None
            if xy:
                self._agent_plan = {"kind": "tip_tune (re-measure)", "goal": goal, "next": 0, "log": [],
                                    "target": xy, "range_A": 250.0,
                                    "steps": [{"title": "Re-measure after the last dip: 250 A frame on the dip site, "
                                                        "250 px, reference gap; start scan", "level": 1, "auto": True,
                                               "fn": lambda w=xy: self._ag_step_remeasure(w)}]}
                return ("**Tip fine tune:** the last dip is not measured yet -- re-measure scan first (no new dip).",
                        self._ag_plan_md())
        site = G.choose_dip_site(goal, folder)
        if site.get("error"):
            self._ag_dip_site = None
            return f"**Tip fine tune: no dip site.** {site['error']}", self._ag_plan_md()
        self._ag_dip_site = dict(site, goal=goal)
        ramp = float(self.controller_default("gvp_defaults.tip_ramp_time_s", 30.0))
        d, xy, sp = site["depth_A"], site["site_xy_A"], site["spacing"]
        P = [{"title": "Stop scan (if running)", "level": 1, "auto": True, "fn": self._ag_step_stop},
             {"title": f"Frame centre -> dip site ({xy[0]:.0f}, {xy[1]:.0f}) A world (clean Au: "
                       f"{sp['dist_feature_A']:.0f} A from molecules, {sp['dist_candidate_A']:.0f} A from candidates, "
                       f"{sp['dist_dip_A']:.0f} A from earlier dips; found in {site['scan']})", "level": 1, "auto": True,
              "fn": lambda w=xy: self._ag_step_offset(w, 250.0)},
             {"title": "Move tip to the frame centre (the dip site)", "level": 1, "auto": True,
              "fn": self._ag_step_tip_to_center},
             {"title": f"Load Z-dip GVP: {d:.0f} A at 0 V, ramp {ramp:.0f} s", "level": 1, "auto": True,
              "fn": lambda dd=d, r=ramp: self._load_tip_tune_gvp_unlocked(0.0, dd, r)},
             {"title": f"EXECUTE Z-dip {d:.0f} A at 0 V" + ("" if site["auto_ok"] else "  (deeper than the auto limit: "
                                                                                         "your click)"),
              "level": 1, "auto": "dip" if site["auto_ok"] else False, "own_lock": True,
              "fn": lambda r=ramp, w=xy: self._ag_step_exec_dip(r, w, goal)},
             {"title": "Re-measure: 250 A frame on the dip site, 0.7 A/px, reference gap; start scan", "level": 1,
              "auto": True, "fn": lambda w=xy: self._ag_step_remeasure(w)}]
        self._agent_plan = {"kind": "tip_tune", "steps": P, "next": 0, "log": [], "target": xy, "range_A": 250.0,
                            "goal": goal}
        try:
            st = self._ag_live_state()
            st["fig"], st["fig_new"] = G.dip_site_figure(site), True       # shown in the scan-watch picture
        except Exception as e:
            self._ag_live_state()["msg"] = f"dip-site picture: {e}"
        n = site["n_dips_episode"]
        return (f"**Tip fine tune** (dip {n + 1} of this episode): site marked in the scan-watch picture (yellow star), "
                f"from {site['scan']}. After the re-measure scan the plan checks base dF against the target "
                f"({(G.load_state(goal).get('tip_operator') or {}).get('target_dF_Hz')} Hz +-0.3): back -> resume, "
                f"else the next dip ({min(d + 2, 20):.0f} A).", self._ag_plan_md())

    def agent_plan_tip_check(self, goal, folder=None):
        """The tip changed between scans: re-measure it on clean terrace far from every candidate, no dip.

        One-step plan: record the tip check, 150 A frame on a clean site (same rules as the dip site), reference gap
        100 mV / 10 pA, start scan. Stores the plan in self._agent_plan; nothing is executed here.

        Instrument: none here; the step changes the scan frame / gap and starts a scan.

        Args:
            goal (str): goal name.
            folder (str | None, optional): scan data folder; None or "" = latest session folder. Defaults to None.

        Returns:
            tuple: (message, plan_md) -- message (str): markdown summary or "no clean site" reason; plan_md (str): plan
            markdown.
        """
        import spm_goals as G
        folder = (folder or "").strip() or latest_session_folder()
        site = G.choose_dip_site(goal, folder, depth_A=1.0)          # same clean-site rules (>= 300 A from candidates)
        if site.get("error"):
            return f"**Tip check: no clean site.** {site['error']}", self._ag_plan_md()
        xy = site["site_xy_A"]
        self._agent_plan = {"kind": "tip_check", "goal": goal, "next": 0, "log": [], "target": xy, "range_A": 150.0,
                            "steps": [{"title": f"TIP CHECK on bare Au (deliberately empty): 150 A frame at ({xy[0]:.0f}, "
                                                f"{xy[1]:.0f}) A, {site['spacing']['dist_candidate_A']:.0f} A from the nearest "
                                                "candidate, 150 px, reference gap 100 mV / 10 pA -> base dF = the new tip "
                                                "reference (~2 min, no dip)", "level": 1, "auto": True,
                                       "fn": lambda w=xy, g=goal: (G.record_tip_check(g, w),
                                                                   self._ag_step_remeasure(w, 150.0))[1]}]}
        return (f"**Tip check:** the tip changed between scans -- re-measure on clean terrace at ({xy[0]:.0f}, {xy[1]:.0f}) A "
                "before any object of interest is scanned again.", self._ag_plan_md())
