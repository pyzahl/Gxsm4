"""copilot_agent/tasks/scan_frame.py -- Tasks 'zoom', 'survey' and 'afm': frame a target (STM scan policy), optionally ...

Moved out of microscope_gradio_agent.py (2026-12-21 restructure)."""
import math
import os
import time

import recognition as REC

from ..constants import (
    AFM_BORDER_FRAC, AFM_BORDER_MIN_A, AFM_JUNCTION_EXT_A, AFM_JUNCTION_FRAME_A, AFM_PIXEL_A, AFM_SPEED_DEFAULT_A_S,
    AFM_SPEED_QUICK_A_S, AFM_STAY_MAX_RANGE_A, AFM_ZADJ_FRAC, AFM_ZADJ_MIN_A, APPROACH_MAX_PM, APPROACH_PEAK_N,
    APPROACH_PEAK_PA, APPROACH_STEP_PM,
)
from ..common import _goal_ok, latest_session_folder


class ScanFrameTaskMixin:
    """Tasks 'zoom', 'survey' and 'afm': frame a target (STM scan policy), optionally followed by the AFM stages."""

    # ---- plan builders ----
    def agent_plan(self, kind, step_A, margin_frac=0.25, range_A=None, center=None, goal=None):
        """Build the 'zoom', 'survey' or 'afm' plan on a target (frame it with the STM scan policy).

        The target comes from center/goal when given (e.g. the CO-pick AFM test), else from the last proposal
        (self._agent_last: "center_xy_A" / "target_xy_A"); an AFM plan without a proposal uses the current frame centre.
        The frame is the object extent (proposal context object, contact region of a pair candidate, or proposal range /
        1.6) plus margin_frac on each side, unless range_A is given. Steps: stop scan, frame offset, scan geometry
        (spm_scan_policy.scan_setup), start scan, level check when due; for 'afm' additionally a clean check, a level
        check and the constant-height stages (_ag_afm_stage_steps). An AFM target inside a small enough current frame
        stays there (no move; only the AFM stages). AFM targets are refined on the newest saved STM image (recognition
        task "afm_target_refine"). Stores the plan in self._agent_plan; nothing is executed here.

        Instrument: none here (reads the current frame / scan settings); the plan's steps change the scan, move the tip
        and switch to constant-height AFM.

        Args:
            kind (str): plan kind: "zoom", "survey" or "afm".
            step_A (float | None): requested pixel size in A (scan policy minimum applies); None = policy default.
            margin_frac (float, optional): margin on each side as a fraction of the object extent. Defaults to 0.25.
            range_A (float | None, optional): frame range in A (from a goal playbook, margin included). Defaults to
                None.
            center (Sequence[float] | None, optional): target (world x, y) in A instead of the last proposal.
                Defaults to None.
            goal (str | None, optional): goal name used with center. Defaults to None.

        Returns:
            tuple: (message, plan_md) -- message (str): plan summary or "No target ..."; plan_md (str): plan markdown.
        """
        last = getattr(self, "_agent_last", None) or {}
        if center is not None:
            last = {"goal": goal}
        prop = last.get("proposal") or {}
        par = prop.get("parameters") or {}
        center = center or par.get("center_xy_A") or par.get("target_xy_A")
        if not center and kind == "afm" and not self.runner.dry_run:
            # no proposal: the operator (or a finished zoom) has framed the target -> AFM on the current frame centre;
            # a small frame (<= 80 A) is the window itself: test/final window = the frame minus ~1 A
            try:
                ox, oy, fr, _S = self._ag_cur_frame()
            except Exception:
                fr = 0.0
            if fr > 0:
                center = [round(ox, 1), round(oy, 1)]
                last = {"goal": last.get("goal") or getattr(self, "_ag_cur_goal", None),
                        "proposal": {"parameters": {"range_A": fr * 1.6 if fr > 80 else
                                                    (fr - 2.0 * AFM_BORDER_MIN_A - 1.0) * 1.6}}}
                prop, par = last["proposal"], last["proposal"]["parameters"]
        if not center:
            return ("No target: run 'Propose next step' first (a proposal with a target position), or frame the "
                    "target first (the AFM plan then uses the current frame centre).", self._ag_plan_md())
        # target extent: patch range of the proposal (already includes some margin) -> use the object length if known
        ctx = last.get("context") or {}
        ext = None
        for o in ctx.get("objects") or []:
            if abs(o["xy"][0] - center[0]) < 1 and abs(o["xy"][1] - center[1]) < 1:
                ext = max(o["length_A"], o["width_A"])
        jx = None
        if kind == "afm" and ext is None and not range_A:
            jx = self._ag_junction_ext(center, last.get("goal"))
            if jx:
                ext = jx["ext_A"]
        ext = ext or float(par.get("range_A") or 100.0) / 1.6
        rng = round(max(30.0, ext * (1.0 + 2.0 * margin_frac)), 1)
        if range_A:                               # frame size given by a goal playbook (already includes the margin)
            rng = float(range_A)
            ext = rng / (1.0 + 2.0 * margin_frac)
        refined = None
        if kind == "afm" and not self.runner.dry_run:
            refined = self._ag_refine_afm_target(center, ext, last.get("goal"))
            if refined:
                center = refined["xy"]
        import spm_scan_policy as SP
        # STM frames (zoom / survey) through the scan policy: pixel >= 0.7 A, points = range / pixel, speed by 1..3
        # lines/s (max 700 A/s). The AFM plan scans in STM first (finding the molecule), AFM speed is set by sf4.
        pol = SP.scan_setup(rng, float(step_A) if step_A else None, mode="stm",
                            quality="quality" if kind == "zoom" else "quick")   # zoom images are judged: ~1 line/s
        rng, step_A, pts, spd = pol["range_A"], pol["pixel_A"], pol["points"], pol["speed_A_s"]
        if jx and rng < AFM_JUNCTION_FRAME_A:        # contact target: STM overview with the neighbours as context
            pol = SP.scan_setup(AFM_JUNCTION_FRAME_A, None, mode="stm", quality="quick")
            rng, step_A, pts, spd = pol["range_A"], pol["pixel_A"], pol["points"], pol["speed_A_s"]
        P = []
        stay = None
        if kind == "afm":
            stay = self._ag_afm_stay_frame(center, ext)
        P.append({"title": "Stop scan (if running)", "level": 1, "auto": True, "fn": self._ag_step_stop})
        if stay:
            P += self._ag_afm_stage_steps(center, ext, stay, junction=jx)
            self._agent_plan = {"kind": kind, "steps": P, "next": 0, "log": [], "target": center,
                                "range_A": stay["range_A"], "goal": last.get("goal")}
            return (f"Plan '{kind}' with {len(P)} steps ready: AFM inside the current {stay['range_A']:.0f} A STM frame "
                    f"(SLS windows, the STM image stays as context). Check it, then execute step by step."
                    + self._ag_refine_note(refined), self._ag_plan_md())
        P.append({"title": f"Frame centre (OffsetX/Y) -> target ({center[0]:.1f}, {center[1]:.1f}) A", "level": 1,
                  "auto": True, "fn": lambda c=center, r=rng: self._ag_step_offset(c, r)})
        P.append({"title": f"Scan geometry: range {rng:.0f} A ("
                           + (f"STM overview around the contact {jx['cid']}, neighbours as context" if jx else
                              f"{ext:.0f} A + {int(margin_frac*100)} % margin each side") + "), "
                           f"{pts} px ({step_A:.2f} A/px), {spd:.0f} A/s (~{pol['total_min']:.0f} min)"
                           + (f" [{'; '.join(pol['notes'])}]" if pol["notes"] else ""), "level": 1, "auto": True,
                  "fn": lambda r=rng, n=pts, v=spd: self._ag_step_geometry(r, n, v)})
        P.append({"title": "Start scan", "level": 1, "auto": True, "fn": self._ag_step_start})
        g_ = last.get("goal")
        if kind != "afm" and self._ag_needs_level(g_):
            P.append({"title": f"Level check (new site: piezo creep): fast X slope over the first 64 lines, correct if "
                               f"> {self.LEVEL_MAX_SLOPE} A/A (Scan Leveling defaults)", "level": 1, "auto": True,
                      "fn": lambda g=g_: self._ag_step_level_check(g)})
        if kind == "afm":
            P.append({"title": "Check: clean scan? (line noise / jumps on the lines scanned so far)", "level": 1,
                      "auto": True, "fn": self._ag_step_check_clean})
            P.append({"title": f"Level check before constant height: fast X slope <= {self.LEVEL_MAX_SLOPE} A/A, "
                               "correct if needed (important for AFM)", "level": 1, "auto": True,
                      "fn": lambda g=last.get("goal"): self._ag_step_level_check(g)})
            P += self._ag_afm_stage_steps(center, ext, {"range_A": rng, "new_frame": True}, junction=jx)
        self._agent_plan = {"kind": kind, "steps": P, "next": 0, "log": [], "target": center, "range_A": rng,
                            "goal": last.get("goal")}
        warn = ""
        try:
            if hasattr(self, "active_sls_window") and self.active_sls_window():
                warn = ("\n\n**Warning:** SLS (sub line scan) mode is active -- the new frame would only be scanned "
                        "inside the SLS window. Switch SLS off in Scan Control (or set it to the full frame) first.")
        except Exception:
            pass
        return (f"Plan '{kind}' with {len(P)} steps ready. Check it, then execute step by step.{warn}"
                + self._ag_refine_note(refined), self._ag_plan_md())

    @staticmethod
    def _ag_refine_note(refined):
        """Message note about a refined AFM target ("" when not refined or moved by < 1 A).

        Args:
            refined (dict | None): result of _ag_refine_afm_target ("scan", "shift_A", "xy", "orig_on_molecule").

        Returns:
            str: markdown note (with leading blank line) or "".
        """
        if not refined or refined.get("shift_A", 0) < 1.0:
            return ""
        return (f"\n\nAFM target refined on {refined['scan']}: moved {refined['shift_A']:.0f} A to "
                f"({refined['xy'][0]:.0f}, {refined['xy'][1]:.0f}) A, the densest ribbon packing, on a molecule core"
                + ("" if refined.get("orig_on_molecule") else " (the candidate point was on bare substrate)") + ".")

    def _ag_refine_afm_target(self, center, ext, goal):
        """AFM target + SLS windows on the ribbons of the newest saved STM image that holds the target.

        That is the last zoom, not the candidate's centre of mass (P137, 2026-12-17). Only Topo scans of the latest
        session folder from the last 3 h with a range <= 400 A that hold the target are considered; the refinement is
        the recognition task "afm_target_refine". Records an "afm_target_refined" ledger entry. File read only (no live
        PySHM). None -> keep the candidate point.

        Instrument: none (saved scan files only).

        Args:
            center (Sequence[float]): candidate target (world x, y) in A.
            ext (float): object extent in A.
            goal (str | None): goal name for the ledger entry.

        Returns:
            dict | None: the recognizer result (at least "xy" (world A), "shift_A", "scan", "orig_on_molecule"); None
            when no image holds the target or on failure.
        """
        try:
            import spm_session_review as R
            import spm_observers as O
            folder = latest_session_folder()
            if not folder:
                return None
            best = None
            for key, ch in R.group_scan_files(folder).items():
                tc = R.pick_channel(ch, "Topo")
                if not tc:
                    continue
                mt = os.path.getmtime(ch[tc])
                if time.time() - mt > 3 * 3600 or (best and mt <= best[0]):
                    continue
                try:
                    fr = O.scan_frame(key, ch)
                    (ox, oy), (rx, ry) = fr["offset_A"], fr["range_A"]
                    if not (rx and rx <= 400.0 and abs(center[0] - ox) < rx / 2 - 10
                            and abs(center[1] - oy) < ry / 2 - 10):
                        continue                 # (rotation ignored: only a coarse 'holds the target' test)
                except Exception:
                    continue
                best = (mt, key, ch)
            if not best:
                return None
            r = REC.run("afm_target_refine", R.load_scan(best[1], best[2]), center, ext)
            if r and _goal_ok(goal):
                import spm_goals as G
                G.ledger_add(goal, {"kind": "afm_target_refined", "from_xy": list(center), **r})
            return r
        except Exception as e:
            print("afm target refine failed:", e)
            return None

    def _ag_afm_stay_frame(self, center, ext):
        """AFM inside the current STM frame (operator 2026-12-12: do not move, keep the context).

        Applies when the frame holds the object + border and is small enough for the AFM pixel (<=
        AFM_STAY_MAX_RANGE_A). None -> new frame.

        Instrument: reads only (scan settings).

        Args:
            center (Sequence[float]): target (world x, y) in A.
            ext (float): object extent in A.

        Returns:
            dict | None: {"range_A": float, "local": [x_A, y_A], "new_frame": False}; None in dry-run mode, when the
            frame does not fit or on failure.
        """
        if self.runner.dry_run:
            return None
        try:
            from microscope_coordinates import ScanGeometry
            S = self.runner._scan_settings(None)
            geo = ScanGeometry.from_settings(S)
            rng = float(geo.range_x_A)
            if not (0 < rng <= AFM_STAY_MAX_RANGE_A):
                return None
            loc = geo.world_to_local(center[0], center[1])
            half = ext / 2.0 + max(AFM_BORDER_MIN_A, AFM_BORDER_FRAC * ext)
            if abs(loc.x_A) + half > geo.range_x_A / 2.0 or abs(loc.y_A) + half > geo.range_y_A / 2.0:
                return None
            return {"range_A": rng, "local": [round(loc.x_A, 1), round(loc.y_A, 1)], "new_frame": False}
        except Exception:
            return None

    def _ag_junction_ext(self, center, goal):
        """Extent of the contact region when the AFM target is a goal pair candidate (its xy = the contact / seam).

        Across = spacing + one unit width (both units' near halves), along = overlap; clamped to AFM_JUNCTION_EXT_A.
        Only merged (touching) pairs count: on a separate pair the gap is bare substrate (Z ref too low -> crash risk).

        Instrument: none (goal state only).

        Args:
            center (Sequence[float] | None): target (world x, y) in A; a candidate within 5 A matches.
            goal (str | None): goal name.

        Returns:
            dict | None: {"cid": str, "ext_A": float, "kind": str, "across_A": float, "along_A": float}; None if the
            target is no merged pair candidate or on failure.
        """
        if not _goal_ok(goal) or not center:
            return None
        try:
            import spm_goals as G
            st = G.load_state(goal)
            best = None
            for c in (st.get("candidates") or {}).values():
                d = math.hypot(c["xy"][0] - center[0], c["xy"][1] - center[1])
                if d <= 5.0 and (best is None or d < best[0]):
                    best = (d, c)
            if not best:
                return None
            c = best[1]
            o = (c.get("obs") or [{}])[-1]
            if o.get("kind") != "merged":
                # SAFETY: Shift-F4 takes Z ref at the tip position = this xy. Only on a merged (touching) pair does the
                # contact lie ON the molecule; a 'separate' gap is bare substrate -> Z ref too low -> crash over a unit.
                return None
            w1 = float(o.get("single_width_A") or min(o.get("width_A") or [20.0]))
            across = float(o.get("spacing_A") or 0.0) + w1
            along = float(o.get("overlap_A") or 0.0)
            raw = max(across, min(along, AFM_JUNCTION_EXT_A[1]))
            ext = min(AFM_JUNCTION_EXT_A[1], max(AFM_JUNCTION_EXT_A[0], raw))
            return {"cid": c["id"], "ext_A": round(ext, 1), "kind": o.get("kind"), "across_A": round(across, 1),
                    "along_A": round(along, 1)}
        except Exception:
            return None

    def _ag_afm_stage_steps(self, center, ext, frame, junction=None):
        """The operator's constant-height sequence in SLS windows, as plan steps.

        AFM pixel -> tip on molecule -> AFM mode -> Z approach -> (1) Z-adjust window over the molecule core, 20 A/s ->
        (2) test: object + border, 20 A/s -> (3) final image of that window, 15 A/s, same Z.

        Instrument: none here (builds the steps; the steps change the scan, move the tip and the Z reference).

        Args:
            center (Sequence[float]): target (world x, y) in A.
            ext (float): object extent in A.
            frame (dict): frame of the AFM stages, at least "range_A" (float, A); "new_frame" (bool).
            junction (dict | None, optional): _ag_junction_ext result for a contact target. Defaults to None.

        Returns:
            list[dict]: step dicts {"title": str, "level": 1 | 2, "auto": bool, "fn": callable}.
        """
        border = max(AFM_BORDER_MIN_A, AFM_BORDER_FRAC * ext)
        fw = ext + 2.0 * border
        zw = min(fw, max(AFM_ZADJ_MIN_A, AFM_ZADJ_FRAC * ext))
        npx = int(round(frame["range_A"] / AFM_PIXEL_A))
        t = lambda w, v: self._ag_afm_minutes(w, w, v)
        P = [{"title": f"AFM pixel: keep the {frame['range_A']:.0f} A frame, {npx} px ({AFM_PIXEL_A} A/px) -- the STM "
                       "image stays as context", "level": 1, "auto": True, "fn": self._ag_step_afm_pixels},
             {"title": f"Stop scan and move the tip onto the molecule ({center[0]:.0f}, {center[1]:.0f}) A", "level": 1,
              "auto": True, "fn": lambda c=center: self._ag_step_tip_to_target(c)},
             {"title": "AFM mode (as Shift-F4 / sf4.py, agent copy): Z ref = averaged Z, fast-return 3, bias and "
                       "current-level from the guard table; refused when Z is not quiet", "level": 2, "auto": False,
              "fn": self._ag_step_afm_mode},
             {"title": f"Lower Z in {APPROACH_STEP_PM:.0f} pm steps through the dF minimum and back to it, or until {APPROACH_PEAK_N} peak current readings > "
                       f"{APPROACH_PEAK_PA:.0f} pA (monitor scaled by the gain from the AFM-mode step), or stop at the "
                       f"limiter plateau; never below the Shift-F4 start - {APPROACH_MAX_PM:.0f} pm", "level": 2,
              "auto": False,
              "fn": self._ag_step_z_approach},
             {"title": f"(1) Z adjust: SLS {zw:.0f} x {zw:.0f} A over the molecule core, {AFM_SPEED_QUICK_A_S:.0f} A/s "
                       f"(~{t(zw, AFM_SPEED_QUICK_A_S):.0f} min) -- watch it: only dark -> 'Z closer' while it scans "
                       "(the next lines show the new height); bonds visible -> next step", "level": 2, "auto": False,
              "fn": lambda c=center, w=zw: self._ag_step_afm_window(c, w, w, AFM_SPEED_QUICK_A_S, "z_adjust")},
             {"title": f"(2) Test: SLS {fw:.0f} x {fw:.0f} A = "
                       + (f"contact region of {junction['cid']} centred on the gap ({ext:.0f} A) + {border:.0f} A "
                          "border, neighbours left out" if junction else f"whole object + {border:.0f} A border") + ", "
                       f"{AFM_SPEED_QUICK_A_S:.0f} A/s (~{t(fw, AFM_SPEED_QUICK_A_S):.0f} min), same Z -- stop it as "
                       "soon as it looks right", "level": 2, "auto": False,
              "fn": lambda c=center, w=fw: self._ag_step_afm_window(c, w, w, AFM_SPEED_QUICK_A_S, "test")},
             {"title": f"(3) Final image: same {fw:.0f} A window, {AFM_SPEED_DEFAULT_A_S:.0f} A/s "
                       f"(~{t(fw, AFM_SPEED_DEFAULT_A_S):.0f} min), same Z", "level": 2, "auto": False,
              "fn": lambda c=center, w=fw: self._ag_step_afm_window(c, w, w, AFM_SPEED_DEFAULT_A_S, "final")}]
        return P
