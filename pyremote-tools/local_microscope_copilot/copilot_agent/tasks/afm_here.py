"""copilot_agent/tasks/afm_here.py -- Task 'afm_here': AFM windows over the features of the current frame.

Moved out of microscope_gradio_agent.py (2026-12-21 restructure)."""

from ..constants import (
    AFM_BORDER_FRAC, AFM_BORDER_MIN_A, AFM_HERE_MAX_FEATURES, AFM_SPEED_DEFAULT_A_S,
)
from ..common import _goal_ok


class AfmHereTaskMixin:
    """Task 'afm_here': AFM windows over the features of the current frame."""

    # ---- 'AFM here': keep the operator's AFM mode and location (operator, 2026-12-14) ----
    def agent_afm_here(self, goal):
        """On request: keep the current AFM mode and location and image features in SLS windows.

        Keep the current AFM mode (the operator's bias, current level, Z ref, pixel) and stay at this frame: rescan the
        operator's SLS window and image the features of interest inside the frame (goal candidates of this site and
        pending operator targets, up to AFM_HERE_MAX_FEATURES) in SLS windows, same Z. Z tuning with the follow-up
        buttons (closer / slow / level). Every step needs a click (Level 2); after the plan the agent waits (no
        automatic move away). Anything larger switches back to STM first. Stores the plan (kind "afm_here") in
        self._agent_plan and records it in the ledger; nothing is executed here.

        Instrument: reads only (mode, frame, SLS window); the steps rescan / scan SLS windows in constant height.

        Args:
            goal (str | None): goal name.

        Returns:
            tuple: (message, plan_md) -- message (str): markdown summary or why not (dry run, not in AFM mode);
            plan_md (str): plan markdown.
        """
        import spm_goals as G
        if self.runner.dry_run:
            return "**AFM here:** dry run -- nothing to keep.", self._ag_plan_md()
        s = self._ag_afm_state() or {}
        if s.get("error") or not s.get("afm"):
            return (f"**AFM here:** the instrument is not in AFM mode ({s}). For the full sequence from STM use "
                    "'#n afm' / 'Pxx afm'.", self._ag_plan_md())
        from microscope_coordinates import ScanGeometry
        ox, oy, rng, S = self._ag_cur_frame()
        geo = ScanGeometry.from_settings(S)
        px = geo.step_x_A
        win = self.active_sls_window() if hasattr(self, "active_sls_window") else None
        wc, ww = None, None
        if win:
            c = geo.pixel_to_world(win["xs"] + win["xn"] / 2.0, win["ys"] + win["yn"] / 2.0)
            wc = [round(c.x_A, 1), round(c.y_A, 1)]
            ww = [round(win["xn"] * geo.step_x_A, 1), round(win["yn"] * geo.step_y_A, 1)]
        feats = []
        try:
            A = G.assess(goal) if _goal_ok(goal) else {"candidates": []}
            st = G.load_state(goal) if _goal_ok(goal) else {}
            pool = [(c["id"], c["xy"], float(c.get("length_A") or 60.0)) for c in A["candidates"]
                    if c.get("this_site") and c.get("status") not in ("not touching", "rejected", "shifted (not target)")]
            pool += [(t["id"], t["xy"], float(t.get("length_A") or 60.0)) for t in st.get("operator_targets") or []
                     if t.get("status") == "pending"]
            for cid, xy, L in pool:
                loc = geo.world_to_local(xy[0], xy[1])
                if abs(loc.x_A) < rng / 2 - 8 and abs(loc.y_A) < float(S.get("RangeY") or rng) / 2 - 8:
                    feats.append((cid, xy, L))
        except Exception:
            pass
        feats = feats[:AFM_HERE_MAX_FEATURES]
        P = [{"title": f"Keep AFM as you set it: bias {s['bias_mV']} mV, current level {s['level_nA']} nA, Z ref as "
                       f"is, {px:.3f} A/px in the {rng:.0f} A frame (no new sf4, no move)", "level": 2, "auto": False,
              "fn": self._ag_step_afm_keep}]
        if win:
            P.append({"title": f"Rescan your SLS window ({win['xn']} x {win['yn']} px"
                               + (f" = {ww[0]:.0f} x {ww[1]:.0f} A at ({wc[0]:.0f}, {wc[1]:.0f})" if ww else "")
                               + f") at {AFM_SPEED_DEFAULT_A_S:.0f} A/s, same Z -- Z closer / slow / level: follow-up "
                                 "buttons while it scans", "level": 2, "auto": False,
                      "fn": lambda: self._ag_step_afm_rescan(AFM_SPEED_DEFAULT_A_S)})
        for cid, xy, L in feats:
            w = L + 2.0 * max(AFM_BORDER_MIN_A, AFM_BORDER_FRAC * L)
            P.append({"title": f"AFM window over {cid} ({xy[0]:.0f}, {xy[1]:.0f}) A: {w:.0f} x {w:.0f} A, "
                               f"{AFM_SPEED_DEFAULT_A_S:.0f} A/s (~{self._ag_afm_minutes(w, w, AFM_SPEED_DEFAULT_A_S, px):.0f}"
                               " min), same Z", "level": 2, "auto": False,
                      "fn": lambda c=xy, w=w, i=cid: self._ag_step_afm_window(c, w, w, AFM_SPEED_DEFAULT_A_S, f"here {i}")})
        self._agent_plan = {"kind": "afm_here", "steps": P, "next": 0, "log": [], "target": wc or [ox, oy],
                            "range_A": rng, "goal": goal if _goal_ok(goal) else None}
        self._ag_live_state().pop("user_stopped", None)
        self._ag_handback()
        self._ag_ledger({"kind": "agent_plan", "plan": "afm_here", "steps": [x["title"] for x in P],
                         "mode": s, "frame": [ox, oy, rng], "sls": win}, goal=goal)
        nf = "" if feats else (" No goal candidate / target lies inside this frame -- give one with 'afm x y [len]' "
                               "or a live number, or just rescan your window.")
        return (f"**AFM here:** plan with {len(P)} steps at this location, your AFM settings kept. Each step needs "
                f"your click; afterwards the agent waits here. Anything that moves the frame, changes the range or "
                f"starts an STM scan switches back to STM first.{nf}", self._ag_plan_md())

    def _ag_afm_here_add(self, goal, xy, L, label, wh=None):
        """Steer 'afm x y [len]' / '#n afm' in AFM mode: add an SLS window over the point to the 'AFM here' plan.

        Applies while in AFM mode and the point lies in the current frame (8 A off the edges); the 'AFM here' plan is
        built first if needed. A drawn rectangle is used exactly as drawn; otherwise the window is L plus a border on
        each side. None = not applicable (normal AFM request).

        Instrument: reads only (mode, frame); the added step scans the window in constant height.

        Args:
            goal (str | None): goal name.
            xy (Sequence[float]): window centre (world x, y) in A.
            L (float): feature length in A.
            label (str): feature label for the step title.
            wh (Sequence[float] | None, optional): drawn rectangle (width, height) in A. Defaults to None.

        Returns:
            str | None: markdown message (window added, or the point is outside the frame); None in dry-run mode or
            when not in AFM mode.
        """
        if self.runner.dry_run:
            return None
        s = self._ag_afm_state() or {}
        if s.get("error") or not s.get("afm"):
            return None
        from microscope_coordinates import ScanGeometry
        ox, oy, rng, S = self._ag_cur_frame()
        loc = ScanGeometry.from_settings(S).world_to_local(xy[0], xy[1])
        if abs(loc.x_A) > rng / 2 - 8 or abs(loc.y_A) > float(S.get("RangeY") or rng) / 2 - 8:
            return (f"**AFM mode:** {label} at ({xy[0]:.0f}, {xy[1]:.0f}) A is outside the current {rng:.0f} A frame -- "
                    "that is a larger move: switch to STM first (Abort -> STM) or leave AFM to the plan, which "
                    "switches back to STM by itself before moving.")
        pl = getattr(self, "_agent_plan", None)
        msg = ""
        if not pl or pl.get("kind") != "afm_here":
            msg = self.agent_afm_here(goal)[0] + "\n\n"
            pl = getattr(self, "_agent_plan", None)
            if not pl or pl.get("kind") != "afm_here":
                return msg
        if wh and wh[0] > 0 and wh[1] > 0:                  # drawn rectangle: exactly as drawn, no border
            w, h, how = float(wh[0]), float(wh[1]), "your rectangle"
        else:
            w = h = float(L) + 2.0 * max(AFM_BORDER_MIN_A, AFM_BORDER_FRAC * float(L))
            how = "your request"
        px = ScanGeometry.from_settings(S).step_x_A
        pl["steps"].append({"title": f"AFM window over {label} ({xy[0]:.0f}, {xy[1]:.0f}) A: {w:.0f} x {h:.0f} A, "
                                     f"{AFM_SPEED_DEFAULT_A_S:.0f} A/s (~{self._ag_afm_minutes(w, h, AFM_SPEED_DEFAULT_A_S, px):.0f}"
                                     f" min), same Z ({how})", "level": 2, "auto": False,
                            "fn": lambda c=list(xy), w=w, h=h: self._ag_step_afm_window(c, w, h, AFM_SPEED_DEFAULT_A_S,
                                                                                        "here operator")})
        self._ag_ledger({"kind": "operator_afm_here_window", "xy": list(xy), "w_A": round(w, 1), "h_A": round(h, 1),
                         "label": label}, goal=goal)
        return msg + (f"**AFM here:** window {w:.0f} x {h:.0f} A over {label} added as step {len(pl['steps'])} "
                      "(click to run, same Z).")
